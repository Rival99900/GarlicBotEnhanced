"""✅ / ❌ under AI answers, so staff can see which ones were wrong.

Answers and votes are kept in a small local database for 90 days. The first ❌
on an answer posts the question and the answer in the staff channel, and that
card then lists every member who chose ❌.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import discord

from . import config
from .answers import tidy
from .config import log
from .ui import AI_LOG_FOOTER, NO_PINGS, SEP, Colors, Link, card, escape, send_card, with_footer

GOOD, BAD = "✅", "❌"
KEEP_SECONDS = 90 * 86400
MAX_NAMES = 30
UPDATE_SECONDS = 15  # a staff card is edited at most this often, however fast members click
_lock = asyncio.Lock()
_last_update: dict[int, float] = {}
_waiting: dict[int, asyncio.Task] = {}


def _open() -> sqlite3.Connection:
    path = Path(os.environ.get("GARLICBOT_FEEDBACK_FILE", "~/.garlicbot_feedback.sqlite3")).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS answers (message TEXT PRIMARY KEY, question TEXT, answer TEXT, "
               "created REAL, report_channel TEXT, report_message TEXT)")
    columns = {row[1] for row in db.execute("PRAGMA table_info(answers)")}
    for name in {"report_channel", "report_message"} - columns:  # database of an earlier version
        db.execute(f"ALTER TABLE answers ADD COLUMN {name} TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS votes (message TEXT, user TEXT, vote TEXT, PRIMARY KEY (message, user))")
    return db


def remember(message_id: int, question: str, answer: str) -> None:
    with closing(_open()) as db, db:
        db.execute("DELETE FROM answers WHERE created < ?", (time.time() - KEEP_SECONDS,))
        db.execute("DELETE FROM votes WHERE message NOT IN (SELECT message FROM answers)")
        db.execute("INSERT OR REPLACE INTO answers (message, question, answer, created) VALUES (?, ?, ?, ?)",
                   (str(message_id), question[:1000], answer[:3000], time.time()))


def vote(message_id: int, user_id: int, emoji: str) -> bool:
    """Save one vote per member, the latest one. False when the message is not an AI answer."""
    with closing(_open()) as db, db:
        if not db.execute("SELECT 1 FROM answers WHERE message = ?", (str(message_id),)).fetchone():
            return False
        db.execute("INSERT OR REPLACE INTO votes VALUES (?, ?, ?)", (str(message_id), str(user_id), emoji))
        return True


def unvote(message_id: int, user_id: int, emoji: str) -> bool:
    with closing(_open()) as db, db:
        return db.execute("DELETE FROM votes WHERE message = ? AND user = ? AND vote = ?",
                          (str(message_id), str(user_id), emoji)).rowcount == 1


def _report_data(message_id: int):
    """(question, answer, report channel, report message, members who chose ❌ in order)."""
    with closing(_open()) as db, db:
        row = db.execute("SELECT question, answer, report_channel, report_message FROM answers WHERE message = ?",
                         (str(message_id),)).fetchone()
        users = db.execute("SELECT user FROM votes WHERE message = ? AND vote = ? ORDER BY rowid",
                           (str(message_id), BAD)).fetchall()
    return (*row, [user for user, in users]) if row else None


def _save_report(message_id: int, channel_id: int, report_id: int) -> None:
    with closing(_open()) as db, db:
        db.execute("UPDATE answers SET report_channel = ?, report_message = ? WHERE message = ?",
                   (str(channel_id), str(report_id), str(message_id)))


def totals() -> tuple[int, int]:
    try:
        with closing(_open()) as db, db:
            counts = dict(db.execute("SELECT vote, COUNT(*) FROM votes GROUP BY vote").fetchall())
    except (OSError, sqlite3.Error):
        return 0, 0
    return counts.get(GOOD, 0), counts.get(BAD, 0)


async def ask(sent, question: str, answer: str) -> None:
    """Put both reactions under an answer. A failure never affects the answer."""
    try:
        remember(sent.id, question, answer)
        for emoji in (GOOD, BAD):
            await sent.add_reaction(emoji)
    except (OSError, sqlite3.Error, discord.HTTPException) as exc:
        log.warning("feedback not available for an answer: %s", exc)


def report_card(question: str, answer: str, users: list[str], url: str):
    names = ", ".join(f"<@{user}>" for user in users[:MAX_NAMES])
    if len(users) > MAX_NAMES:
        names += f" and {len(users) - MAX_NAMES} more"
    view = card("AI answer marked as wrong or not working", f"**Question**\n{escape(question[:800])}",
                f"**Answer**\n{tidy(answer[:1500])}", SEP,
                f"**Marked by ({len(users)}):** {names}" if users else "**Marked by:** Nobody, reaction was removed.",
                color=Colors.ERROR if users else Colors.MUTED, links=[Link("Go to answer", url)])
    return with_footer(view, AI_LOG_FOOTER)


async def _update_report(payload, bot) -> None:
    """Post the staff card at the first ❌, then keep its list of members up to date."""
    data = _report_data(payload.message_id)
    if data is None:
        return
    question, answer, channel_id, report_id, users = data
    url = f"https://discord.com/channels/{payload.guild_id}/{payload.channel_id}/{payload.message_id}"
    if report_id:
        channel = bot.get_channel(int(channel_id))
        if channel is not None:
            await channel.get_partial_message(int(report_id)).edit(
                view=report_card(question, answer, users, url), allowed_mentions=NO_PINGS)
        return
    guild = bot.get_guild(payload.guild_id) if payload.guild_id else None
    channel = discord.utils.get(getattr(guild, "text_channels", None) or [], name=config.FEEDBACK_CHANNEL)
    if not users:
        return
    if channel is None:
        log.warning("an answer was marked ❌, but there is no #%s channel to report it in", config.FEEDBACK_CHANNEL)
        return
    sent = await send_card(channel, report_card(question, answer, users, url))
    _save_report(payload.message_id, channel.id, sent.id)


async def _update_later(payload, bot, delay: float) -> None:
    await asyncio.sleep(delay)
    _waiting.pop(payload.message_id, None)
    try:
        async with _lock:
            _last_update[payload.message_id] = time.monotonic()
            await _update_report(payload, bot)
    except (OSError, sqlite3.Error, discord.HTTPException) as exc:
        log.warning("feedback report not updated: %s", exc)


async def _update_soon(payload, bot) -> None:
    """Update now, or once the last update is old enough. Clicks in between share one update."""
    message_id, now = payload.message_id, time.monotonic()
    if message_id in _waiting:
        return
    for old in [old for old, when in _last_update.items() if now - when > UPDATE_SECONDS]:
        del _last_update[old]
    if message_id in _last_update:
        delay = _last_update[message_id] + UPDATE_SECONDS - now
        _waiting[message_id] = asyncio.create_task(_update_later(payload, bot, delay))
        return
    _last_update[message_id] = now
    await _update_report(payload, bot)


async def _reaction(payload, bot, change) -> None:
    emoji = str(payload.emoji)
    if emoji not in (GOOD, BAD) or payload.user_id == bot.user.id or getattr(
            getattr(payload, "member", None), "bot", False):
        return
    try:
        async with _lock:  # two votes at once must not post two cards
            if change(payload.message_id, payload.user_id, emoji):
                await _update_soon(payload, bot)
    except (OSError, sqlite3.Error, discord.HTTPException) as exc:
        log.warning("feedback vote not fully handled: %s", exc)


async def reaction_added(payload, bot) -> None:
    await _reaction(payload, bot, vote)


async def reaction_removed(payload, bot) -> None:
    await _reaction(payload, bot, unvote)
