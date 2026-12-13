"""AI answers to @mentions and replies, plus the occasional emoji reaction."""
from __future__ import annotations

import os
import re
import tempfile
import time
from datetime import datetime, timezone

import discord

from . import ai, config, knowledge
from .config import log
from .members import is_staff
from .prompts import HISTORY_PROMPT, MODLOG_PROMPT, REACT_PROMPT
from .support import HELP_KEYWORDS_RE
from .ui import Colors, card, message_text, reply_card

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
            elif msg.content:
                author = "garlicbot" if msg.author.id == bot_user.id else f"{msg.author.display_name} (<@{msg.author.id}>)"
                lines.append(f"{author}: {msg.content[:200]}")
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


async def reply(message: discord.Message, text: str, bot_user, is_modlog: bool = False) -> None:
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
            await reply_card(message, no_answer_card())
            return
        destination = target or message.channel
        chunks = list(message_chunks(answer))
        if outbound:
            for chunk in chunks:
                await destination.send(chunk)
            if target and target.id != message.channel.id:
                await message.reply(f"Sent in {target.mention}", mention_author=False)
        elif chunks:
            await message.reply(chunks[0])
            for chunk in chunks[1:]:
                await message.channel.send(chunk)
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
