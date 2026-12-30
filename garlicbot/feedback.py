"""✅ / ❌ under AI answers, so staff can see which ones were wrong.

Store only message IDs, timestamps and votes. Staff receive a link back to the
original Discord message, so its own channel permissions still apply.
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
from .config import log
from .moderation import staff_channel
from .ui import AI_LOG_FOOTER, NO_PINGS, Colors, Link, card, send_card, with_footer

GOOD, BAD = "✅", "❌"
KEEP_SECONDS = 90 * 86400
UPDATE_SECONDS = 15  # a staff card is edited at most this often, however fast members click
_lock = asyncio.Lock()
_last_update: dict[int, float] = {}
_waiting: dict[int, asyncio.Task] = {}


def _open() -> sqlite3.Connection:
    path = Path(os.environ.get("GARLICBOT_FEEDBACK_FILE", "~/.garlicbot_feedback.sqlite3")).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS answers (message TEXT PRIMARY KEY, "
               "created REAL, report_channel TEXT, report_message TEXT)")
    columns = {row[1] for row in db.execute("PRAGMA table_info(answers)")}
    for name in {"report_channel", "report_message"} - columns:  # database of an earlier version
        db.execute(f"ALTER TABLE answers ADD COLUMN {name} TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS votes (message TEXT, user TEXT, vote TEXT, PRIMARY KEY (message, user))")
    return db


def prune() -> None:
    with closing(_open()) as db, db:
        db.execute("DELETE FROM answers WHERE created < ?", (time.time() - KEEP_SECONDS,))
        db.execute("DELETE FROM votes WHERE message NOT IN (SELECT message FROM answers)")


def remember(message_id: int) -> None:
    with closing(_open()) as db, db:
        db.execute("INSERT OR IGNORE INTO answers (message, created) VALUES (?, ?)",
                   (str(message_id), time.time()))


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
    with closing(_open()) as db:
        return db.execute(
            "SELECT report_channel, report_message, "
            "(SELECT COUNT(*) FROM votes WHERE message = answers.message AND vote = ?) "
            "FROM answers WHERE message = ? AND created >= ?",
            (BAD, str(message_id), time.time() - KEEP_SECONDS)).fetchone()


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


async def ask(sent) -> None:
    """Put both reactions under an answer. A failure never affects the answer."""
    try:
        remember(sent.id)
        for emoji in (GOOD, BAD):
            await sent.add_reaction(emoji)
    except (OSError, sqlite3.Error, discord.HTTPException) as exc:
        log.warning("feedback not available for an answer: %s", exc)


def report_card(count: int, url: str):
    view = card("AI answer feedback", f"Negative votes: {count}",
                color=Colors.ERROR if count else Colors.MUTED, links=[Link("Go to answer", url)])
    return with_footer(view, AI_LOG_FOOTER)


async def _update_report(payload, bot) -> None:
    data = _report_data(payload.message_id)
    if data is None or not payload.guild_id:
        return
    channel_id, report_id, count = data
    if not count and not report_id:
        return
    guild = bot.get_guild(payload.guild_id)
    channel = staff_channel(guild, config.FEEDBACK_CHANNEL)
    if channel is None or (report_id and str(channel.id) != channel_id):
        log.warning("No verified staff channel for #%s feedback", config.FEEDBACK_CHANNEL)
        return
    url = f"https://discord.com/channels/{payload.guild_id}/{payload.channel_id}/{payload.message_id}"
    view = report_card(count, url)
    if report_id:
        await channel.get_partial_message(int(report_id)).edit(view=view, allowed_mentions=NO_PINGS)
    else:
        sent = await send_card(channel, view)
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
