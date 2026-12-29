"""The same message sent again and again by one member, in one or several channels.

By default staff get one card in the mod-log and the bot stops answering the
repeats. With GARLICBOT_SPAM_ACTION=mute the repeats are also deleted and the
member is muted for five minutes. Staff and members with a role are never
checked, like in the rest of the moderation.
"""
from __future__ import annotations

import re
import time
from collections import deque

import discord

from . import config, moderation
from .config import log
from .members import has_roles, is_staff
from .support import without_mentions
from .ui import SEP, Colors, card, escape, fields

REPORT_AGAIN_SECONDS = 600
REASON = "Sending the same message repeatedly"

_recent: dict[tuple[int, int], deque] = {}  # (server, member) -> (time, text, message)
_reported: dict[tuple[int, int], float] = {}


def _key_text(text: str) -> str:
    """Case, punctuation and mentions don't make a message different."""
    return " ".join(re.findall(r"\w+", without_mentions(text).casefold())) or text.strip()


def repeats(message, now: float) -> list:
    """Remember the message and return every recent copy of it, this one included."""
    for key in [key for key, items in _recent.items() if now - items[-1][0] > config.SPAM_SECONDS]:
        del _recent[key]
    items = _recent.setdefault((message.guild.id, message.author.id), deque(maxlen=20))
    text = _key_text(message.content)
    items.append((now, text, message))
    return [item[2] for item in items if item[1] == text and now - item[0] <= config.SPAM_SECONDS]


def report_card(member, copies: list):
    channels = list(dict.fromkeys(moderation.channel_label(copy.channel) for copy in copies))
    return card("🔁 Repeated messages",
                fields([("User", member.mention), ("Channels", ", ".join(channels[:5]))], per_line=2),
                f"Sent the same message {len(copies)} times within {config.SPAM_SECONDS} seconds. Nothing was deleted.",
                SEP, f"**Message**\n{escape(copies[-1].content[:1000])}",
                f"User ID {member.id}", color=Colors.WARN)


async def handle(message: discord.Message) -> bool:
    """True when the message is spam and needs no other answer."""
    member = message.author
    if config.SPAM_ACTION == "off" or has_roles(member) or is_staff(member):
        return False
    now = time.monotonic()
    copies = repeats(message, now)
    if len(copies) < config.SPAM_REPEATS:
        return False
    key = (message.guild.id, member.id)
    log_channel = moderation.find_log_channel(message.guild)

    if config.SPAM_ACTION == "mute":
        _recent.pop(key, None)
        log.info("  SPAM by %s: muted, %d copies removed", member.display_name, len(copies))
        outcome = await moderation.apply(message, {"action": "mute_5m", "reason": REASON})
        for copy in copies[:-1]:
            try:
                await copy.delete()
            except discord.HTTPException:
                pass  # already gone, or not allowed: the last one is in the mod-log
        await moderation.post_mod_log(log_channel, moderation.mod_log_card(
            outcome.action, member, moderation.channel_label(message.channel), f"{REASON} ({len(copies)} times)",
            message.content, problems=outcome.problems))
        return True

    if now - _reported.get(key, float("-inf")) >= REPORT_AGAIN_SECONDS:
        for old in [old for old, when in _reported.items() if now - when > REPORT_AGAIN_SECONDS]:
            del _reported[old]
        _reported[key] = now
        log.info("  SPAM by %s: reported", member.display_name)
        await moderation.post_mod_log(log_channel, report_card(member, copies))
    return True
