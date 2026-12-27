"""AI answers to @mentions and replies, plus the occasional emoji reaction."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

import discord

from . import ai, config, knowledge, queue_monitor
from .answers import FOOTER, answer_cards, answer_text_only
from .config import log
from .members import has_priority, is_staff
from .prompts import DISCORD_STYLE, HISTORY_PROMPT, LANGUAGE_RULE, MODLOG_PROMPT, REACT_PROMPT
from .support import help_wanted
from .ui import Colors, bullet_list, card, message_text, reply_card, send_card, subtext

SUMMARY_RE = re.compile(r"\b(summar|recap|report|issues?\s+reported|what.+reported|digest)\b", re.I)
LEAKED_MARKUP_RE = re.compile(r"</?(?:result|antml:[a-z_]+|function_calls?|invoke)[^>]*>")
ZERO_WIDTH_RE = re.compile("[​‌‍﻿]")
OUTBOUND_WORDS_RE = re.compile(r"\b(ask|tell|message|say to|let .+ know)\b", re.I)

_last_react = 0.0


def no_answer_card(question: str = "", guild=None):
    """No AI provider answered: the closest part of the guide, or where to ask."""
    help_channel = discord.utils.get(getattr(guild, "text_channels", None) or [], name=config.HELP_CHANNEL)
    where = f"<#{help_channel.id}>" if help_channel else f"#{config.HELP_CHANNEL}"
    found = knowledge.search(question)
    if found:
        section, lines = found
        return card(
            section, *([bullet_list(lines)] if len(lines) > 1 else lines),
            subtext(f"Straight from the GarlicSaves guide, the AI is busy. Not it? Ask in {where}."),
            color=Colors.BRAND,
        )
    return card(
        "I don't have an answer right now",
        f"The AI didn't reply this time. Mention me again in a minute, or ask in {where}: people there can help.",
        subtext("Error codes, Priority and queue questions still work without the AI."),
        color=Colors.MUTED,
    )


@asynccontextmanager
async def _typing(channel):
    """Show "GarlicBot is typing" while the AI works. Never blocks an answer."""
    indicator = None
    try:
        indicator = channel.typing()
        await indicator.__aenter__()
    except (AttributeError, discord.HTTPException):
        indicator = None
    try:
        yield
    finally:
        if indicator is not None:
            await indicator.__aexit__(None, None, None)


async def download_images(message: discord.Message, folder: str) -> list[str]:
    """Image attachments saved in the folder for the vision model."""
    paths = []
    for attachment in message.attachments:
        content_type = (attachment.content_type or "").split(";")[0].strip()
        suffix = config.IMAGE_CONTENT_TYPES.get(content_type)
        if not suffix or attachment.size > config.MAX_IMAGE_SIZE:
            continue
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="discord_img_", dir=folder)
        os.close(fd)
        try:
            await attachment.save(path)
        except (discord.HTTPException, OSError) as exc:
            log.warning("  attachment download failed: %s", exc)
            continue
        paths.append(path)
        log.info("  saved attachment %s (%d bytes)", attachment.filename, attachment.size)
        if len(paths) >= config.MAX_IMAGES:
            break
    return paths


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
                text_of = message_text(msg).replace(FOOTER, "").strip()
                lines.append(f"{author}: {text_of[:600]}")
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

    with tempfile.TemporaryDirectory(prefix="garlicbot_images_") as folder:
        async with _typing(message.channel):
            # The AI may only read inside this folder, so it holds nothing else.
            images = await download_images(message, os.path.realpath(folder))
            answer = await _ask(message, text, context, images, bot_user, is_modlog)
    if await already_replied(message, bot_user):
        return
    try:
        if answer:
            await _publish(message, text, answer, bot_user)
        else:
            log.warning("No usable AI answer for message %s", message.id)
            await reply_card(message, no_answer_card(text, message.guild))
    except discord.HTTPException as exc:
        log.warning("chat reply failed: %s", exc)


async def _ask(message, text, context, images, bot_user, is_modlog) -> str:
    base_prompt = (MODLOG_PROMPT if is_modlog else HISTORY_PROMPT) + DISCORD_STYLE
    if images:
        base_prompt += "The user attached screenshot(s). Examine them and factor what you see into your answer.\n\n"
    prompt = base_prompt + context + f"{message.author.display_name} (<@{message.author.id}>): {text}\n\n{LANGUAGE_RULE}\n\ngarlicbot:"

    # Notes about this question come first: a very long context is cut at the end.
    system = []
    if not is_modlog:
        if has_priority(message.author):
            system.append("The requesting member already has the Priority queue role. Do not recommend purchasing "
                          "Priority or ask whether they have it. Provide relevant troubleshooting instead.")
        if live := queue_monitor.status_location(message.guild):
            system.append(f"The live queue is posted in {live[0]}. Write that channel exactly like this when you "
                          "point to it. You do not have the current numbers yourself.")
        system.append(knowledge.knowledge())
        if message.channel.name == config.HELP_CHANNEL or help_wanted(text):
            system.append(knowledge.source_context())
    system_prompt = "\n\n".join(part for part in system if part)

    answer = await ai.claude_call(prompt, system_prompt=system_prompt or None, image_paths=images or None)
    return LEAKED_MARKUP_RE.sub("", answer or "").strip()


async def _publish(message, text, answer, bot_user) -> None:
    """Reply to the member, or post for staff who asked to tell someone something."""
    target = _target_channel(message, text)
    others = [user for user in message.mentions if user.id != bot_user.id]
    outbound = is_staff(message.author) and bool(target or others or OUTBOUND_WORDS_RE.search(text))
    destination = target or message.channel
    if outbound:
        # Only the people the staff member mentioned are notified, never a role or @everyone.
        pings = discord.AllowedMentions(everyone=False, roles=False, users=others, replied_user=False)
        for view in answer_text_only(answer):
            await send_card(destination, view, allowed_mentions=pings)
        if target and target.id != message.channel.id:
            await reply_card(message, card("Message sent", f"Posted in {target.mention}.", color=Colors.OK))
    else:
        first, *rest = answer_cards(answer)
        await reply_card(message, first)
        for view in rest:
            await send_card(message.channel, view)
    log.info("  chat reply in #%s to %s (dest=#%s)", message.channel.name,
             message.author.display_name, destination.name)


def react_ready(text: str, chance: float, roll: float) -> bool:
    return time.time() - _last_react > config.REACT_COOLDOWN and roll < chance and len(text) > 10


async def maybe_react(message: discord.Message, text: str) -> None:
    global _last_react
    raw = await ai.claude_call(REACT_PROMPT + text, lane="background")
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
