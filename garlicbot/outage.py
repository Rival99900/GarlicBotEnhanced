"""Tells staff when several members have the same problem at the same time.

Two sources: error codes and clear "is it down" messages in the chat, and the
problem the AI recognised while it answered, which also covers screenshots.
Each member counts once. The mod-log gets one card per problem, and that card
is updated while more members report it.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import discord

from . import autoresponse, config, moderation, playstation_errors, support
from .config import log
from .gt_discord import GT_ERROR_RE
from .members import is_staff
from .ui import LOG_FOOTER, NO_PINGS, SEP, Colors, card, send_card, with_footer

QUIET_SECONDS = 3600  # one card per problem in this time
UPDATE_SECONDS = 15
MAX_LINKS, MAX_NAMES = 5, 15

PROBLEMS = {
    "site-down": "GarlicSaves is down or not loading",
    "queue-stuck": "Jobs are stuck or very slow",
    "keys-timeout": "The transfer keys don't arrive in time",
    "ps5-not-found": "The PS5 isn't found",
    "transfer-failed": "Transfers stop or fail",
    "save-missing": "The save doesn't appear after uploading",
    "resign-failed": "Re-signing fails",
    "decrypt-failed": "Decrypting fails",
    "encrypt-failed": "Encrypting fails",
    "login-failed": "Members can't sign in",
    "priority-missing": "Priority is missing after paying",
    "app-crash": "GarlicTransfer crashes or doesn't open",
}
LABEL_RE = re.compile(r"\s*\[\[\s*problem\s*:\s*([a-z0-9-]*)[^\]\n]*\]{0,2}", re.I)


@dataclass
class _Report:
    message: object
    created: float
    updated: float
    members: dict = field(default_factory=dict)  # member id -> link


_seen: dict[tuple[int, str], dict[int, tuple[float, str]]] = {}  # (server, problem) -> member -> (time, link)
_reports: dict[tuple[int, str], _Report] = {}


def split_label(answer: str) -> tuple[str, str]:
    """The answer without the hidden label of the AI, and the label when it is a known one."""
    match = LABEL_RE.search(answer)
    label = match[1].lower() if match else ""
    return LABEL_RE.sub("", answer).strip(), label if label in PROBLEMS else ""


def find_code(text: str) -> str:
    if match := GT_ERROR_RE.search(text):
        return match[0].upper()
    code = playstation_errors.find_code(text)
    return playstation_errors.normalize_code(code) if code else ""


def problem_in_chat(text: str) -> str:
    """A code, or a problem that can be told from the words alone."""
    if code := find_code(text):
        return code
    settings = autoresponse.load()
    if autoresponse.match_key(text, [], True, [], settings["service_triggers"], [], settings["payment_triggers"]) == "service":
        return "site-down"
    if support.PPR_DELAY_RE.search(text):
        return "queue-stuck"
    return ""


def _card(problem: str, members: dict):
    names = ", ".join(f"<@{member}>" for member in list(members)[:MAX_NAMES])
    if len(members) > MAX_NAMES:
        names += f" and {len(members) - MAX_NAMES} more"
    links = [link for link in members.values() if link][-MAX_LINKS:]
    count = f"**{len(members)} {'person' if len(members) == 1 else 'people'}** hit the same wall:"
    return with_footer(card(
        "🧄 Something smells off" + (" (test)" if config.OUTAGE_MEMBERS == 1 else ""),
        f"{count} {PROBLEMS.get(problem) or f'`{problem}`'}",
        SEP, f"**Who:** {names}",
        "**Where:** " + " · ".join(f"[message {index}]({link})" for index, link in enumerate(links, 1)) if links else None,
        color=Colors.ORANGE), LOG_FOOTER)


async def note(guild, member, problem: str, link: str = "") -> None:
    """Count one member with a problem, and tell staff when there are enough."""
    if not problem or guild is None or config.OUTAGE_MEMBERS < 1 or getattr(member, "bot", False):
        return
    testing = config.OUTAGE_MEMBERS == 1
    if is_staff(member) and not testing:
        return
    now, window = time.monotonic(), config.OUTAGE_MINUTES * 60
    for key in list(_seen):
        _seen[key] = {user: item for user, item in _seen[key].items() if now - item[0] <= window}
        if not _seen[key]:
            del _seen[key]
    for key in [key for key, report in _reports.items() if now - report.created > QUIET_SECONDS]:
        del _reports[key]

    key = (guild.id, problem)
    members = _seen.setdefault(key, {})
    members[member.id] = (now, link)
    report = _reports.get(key)
    try:
        if report:
            report.members[member.id] = link
            if report.message and now - report.updated >= UPDATE_SECONDS:
                channel = moderation.find_log_channel(guild)
                if channel is None or report.message.channel.id != channel.id:
                    return
                report.updated = now
                await report.message.edit(view=_card(problem, report.members), allowed_mentions=NO_PINGS)
            return
        if len(members) < config.OUTAGE_MEMBERS:
            return
        channel = moderation.find_log_channel(guild)
        if channel is None:
            log.warning("%d members have the same problem (%s), but there is no #%s", len(members), problem,
                        config.LOG_CHANNEL_NAME)
            return
        # Saved before sending, so members who write meanwhile don't cause a second card.
        report = _reports[key] = _Report(None, now, now, {user: item[1] for user, item in members.items()})
        log.info("  OUTAGE? %d members: %s", len(members), problem)
        try:
            report.message = await send_card(channel, _card(problem, report.members))
        except discord.HTTPException:
            del _reports[key]
            raise
    except discord.HTTPException as exc:
        log.warning("problem report not posted: %s", exc)


async def note_message(message, text: str) -> None:
    if config.OUTAGE_MEMBERS >= 1:
        await note(message.guild, message.author, problem_in_chat(text), getattr(message, "jump_url", ""))


async def note_answer(message, author, answer: str, label: str, from_image: bool) -> None:
    """After an AI answer. A code only counts when the AI read it in the screenshot."""
    code = find_code(answer) if from_image else ""
    await note(message.guild, author, code or label, getattr(message, "jump_url", ""))
