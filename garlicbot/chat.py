"""AI answers to @mentions and replies, plus the occasional emoji reaction."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import discord

from . import ai, config, knowledge
from .config import log
from .members import has_priority, is_staff
from .prompts import HISTORY_PROMPT, MODLOG_PROMPT, REACT_PROMPT
from .support import HELP_KEYWORDS_RE
from .ui import Colors, card, message_text, reply_card, send_card

SUMMARY_RE = re.compile(r"\b(summar|recap|report|issues?\s+reported|what.+reported|digest)\b", re.I)
LEAKED_MARKUP_RE = re.compile(r"</?(?:result|antml:[a-z_]+|function_calls?|invoke)[^>]*>")
ZERO_WIDTH_RE = re.compile("[​‌‍﻿]")
OUTBOUND_WORDS_RE = re.compile(r"\b(ask|tell|message|say to|let .+ know)\b", re.I)

_last_react = 0.0


def message_chunks(text: str, limit: int = 1900):
    remaining = text.strip()
    while len(remaining) > limit:
        split_at = max(remaining.rfind("\n", 0, limit), remaining.rfind(" ", 0, limit))
        if split_at < limit // 2:
            split_at = limit
        chunk = remaining[:split_at].rstrip()
        if chunk:
            yield chunk
        remaining = remaining[split_at:].lstrip()
    if remaining:
        yield remaining


def no_answer_card():
    return card(
        "Support temporarily unavailable",
        "I couldn't get a response from the available AI services. Try again later or ask in #issues-and-help.",
        color=Colors.MUTED,
    )


async def download_images(message: discord.Message) -> list[str]:
    """Image attachments saved to temporary files for the vision model."""
    paths = []
    for attachment in message.attachments:
        content_type = (attachment.content_type or "").split(";")[0].strip()
        suffix = config.IMAGE_CONTENT_TYPES.get(content_type)
        if not suffix or attachment.size > config.MAX_IMAGE_SIZE:
            continue
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="discord_img_")
        os.close(fd)
        try:
            await attachment.save(path)
        except (discord.HTTPException, OSError) as exc:
            log.warning("  attachment download failed: %s", exc)
            _remove(path)
            continue
        paths.append(path)
        log.info("  saved attachment %s (%d bytes)", attachment.filename, attachment.size)
        if len(paths) >= config.MAX_IMAGES:
            break
    return paths


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


async def _channel_today(channel, cutoff) -> list[str]:
    lines = []
    try:
        async for msg in channel.history(limit=300, after=cutoff, oldest_first=True):
            if not msg.author.bot and msg.content:
                lines.append(f"{msg.author.display_name}: {msg.content[:250]}")
    except discord.HTTPException as exc:
        log.info("  could not read #%s for the summary: %s", channel.name, exc)
    return lines


async def _history(message: discord.Message, text: str, bot_user, is_modlog: bool) -> list[str]:
    lines = []
    try:
        async for msg in message.channel.history(limit=15 if is_modlog else 100, before=message):
            if is_modlog and (msg.embeds or msg.components):
                lines.append(message_text(msg).replace("\n", " | ")[:600])
            elif msg.content or (msg.author.id == bot_user.id and (msg.embeds or msg.components)):
                author = "garlicbot" if msg.author.id == bot_user.id else f"{msg.author.display_name} (<@{msg.author.id}>)"
                lines.append(f"{author}: {message_text(msg)[:600]}")
    except discord.HTTPException as exc:
        log.info("  could not read history of #%s: %s", message.channel.name, exc)

    if is_modlog and SUMMARY_RE.search(text) and message.guild:
        cutoff = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        sections = []
        for name in config.SUMMARY_CHANNELS:
            channel = discord.utils.get(message.guild.text_channels, name=name)
            if channel and (today := await _channel_today(channel, cutoff)):
                sections.append(f"--- #{name} (today, {len(today)} messages) ---\n" + "\n".join(today))
        if sections:
            lines.insert(0, "CROSS-CHANNEL MESSAGES FROM TODAY:\n" + "\n\n".join(sections) + "\n--- end cross-channel ---")
    return lines


def _target_channel(message: discord.Message, text: str):
    """Staff can say 'in #channel' to have the answer posted there."""
    if not is_staff(message.author):
        return None
    if message.channel_mentions:
        return message.channel_mentions[0]
    if message.guild:
        match = re.search(r"\bin\s+#?(\w[\w-]*)", ZERO_WIDTH_RE.sub("", text), re.I)
        if match:
            return discord.utils.get(message.guild.text_channels, name=match.group(1).lower())
    return None


def claim_ai_message(bot_id: int, message_id: int) -> bool:
    """Atomic same-host deduplication across bot processes sharing this database."""
    path = Path(os.environ.get("GARLICBOT_AI_CLAIMS_FILE", "~/.garlicbot_ai_claims.sqlite3")).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS claims (bot TEXT, message TEXT, created REAL, PRIMARY KEY (bot, message))")
            db.execute("DELETE FROM claims WHERE created < ?", (time.time() - 86400,))
            result = db.execute("INSERT OR IGNORE INTO claims VALUES (?, ?, ?)",
                                (str(bot_id), str(message_id), time.time()))
            return result.rowcount == 1
    except (OSError, sqlite3.Error) as exc:
        log.error("AI message claim unavailable: %s", type(exc).__name__)
        return False


async def already_replied(message, bot_user) -> bool:
    """Best-effort protection against replies from an older deployment."""
    try:
        async for recent in message.channel.history(limit=100, after=message, oldest_first=False):
            ref = getattr(recent, "reference", None)
            if recent.author.id == bot_user.id and getattr(ref, "message_id", None) == message.id:
                return True
    except discord.HTTPException:
        pass
    return False


def answer_card(answer):
    return card("GarlicBot", discord.utils.escape_mentions(answer), color=Colors.INFO)


async def reply(message: discord.Message, text: str, bot_user, is_modlog: bool = False) -> None:
    if not claim_ai_message(bot_user.id, message.id):
        log.info("Skipping duplicate or unclaimed AI message %s", message.id)
        return
    if await already_replied(message, bot_user):
        return
    lines = await _history(message, text, bot_user, is_modlog)
    context = ""
    if lines:
        lines.reverse()
        context = "Channel history (oldest first):\n" + "\n".join(lines) + "\n\n"

    image_paths = await download_images(message)
    base_prompt = MODLOG_PROMPT if is_modlog else HISTORY_PROMPT
    if image_paths:
        base_prompt += "The user attached screenshot(s). Examine them and factor what you see into your answer.\n\n"
    prompt = base_prompt + context + f"{message.author.display_name} (<@{message.author.id}>): {text}\n\ngarlicbot:"

    system_prompt = None if is_modlog else knowledge.knowledge()
    if not is_modlog and (message.channel.name == config.HELP_CHANNEL or HELP_KEYWORDS_RE.search(text)):
        system_prompt = (system_prompt or "") + "\n\n" + knowledge.source_context()

    if not is_modlog and has_priority(message.author):
        system_prompt = (system_prompt or "") + "\n\nThe requesting member already has the Priority queue role. Do not recommend purchasing Priority or ask whether they have it. Provide relevant troubleshooting instead."

    target = _target_channel(message, text)
    other_mentions = [user for user in message.mentions if user.id != bot_user.id]
    outbound = bool(target) or bool(other_mentions)
    if not outbound and is_staff(message.author):
        outbound = bool(OUTBOUND_WORDS_RE.search(text))

    try:
        answer = await ai.claude_call(prompt, system_prompt=system_prompt or None, image_paths=image_paths or None)
        answer = LEAKED_MARKUP_RE.sub("", answer or "").strip()
        if not answer:
            log.warning("No usable AI answer for message %s", message.id)
            # No intermediate failure is published. All providers have finished.
            if not await already_replied(message, bot_user):
                await reply_card(message, no_answer_card())
            return
        if await already_replied(message, bot_user):
            return
        destination = target or message.channel
        chunks = list(message_chunks(answer, limit=3800))
        if outbound:
            for chunk in chunks:
                await send_card(destination, answer_card(chunk))
            if target and target.id != message.channel.id:
                await reply_card(message, card("Message sent", f"Sent in {target.mention}", color=Colors.INFO))
        elif chunks:
            await reply_card(message, answer_card(chunks[0]))
            for chunk in chunks[1:]:
                await send_card(message.channel, answer_card(chunk))
        log.info("  chat reply in #%s to %s (dest=#%s)", message.channel.name,
                 message.author.display_name, destination.name)
    except discord.HTTPException as exc:
        log.warning("chat reply failed: %s", exc)
    finally:
        for path in image_paths:
            _remove(path)


def react_ready(text: str, chance: float, roll: float) -> bool:
    return time.time() - _last_react > config.REACT_COOLDOWN and roll < chance and len(text) > 10


async def maybe_react(message: discord.Message, text: str) -> None:
    global _last_react
    raw = await ai.claude_call(REACT_PROMPT + text)
    emoji = (raw or "").strip()
    if not emoji or "skip" in emoji.lower() or len(emoji) > 4:
        return
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException as exc:
        log.debug("react failed: %s", exc)
        return
    _last_react = time.time()
    log.info("  reacted %s to %s in #%s", emoji, message.author.display_name, message.channel.name)
