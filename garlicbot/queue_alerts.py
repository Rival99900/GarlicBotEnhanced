"""🔔 "Notify me" on the queue cards: one private message when the closed free queue reopens.

An alert is only set while the queue is closed, is sent once and ends after
24 hours. The statistics are only checked while somebody is waiting.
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
from .status import StatusResult, count, fetch_status
from .ui import ALERT_ID, WIKI_LINK, Colors, Link, card, with_footer

KEEP_SECONDS = 24 * 3600
CLICK_SECONDS = 5
STATUS_SECONDS = 10  # members who press at the same time share one request to GarlicSaves
CONFIRM_AGAIN_SECONDS = 1800  # turning it off and on again does not send another private message
SEND_PAUSE = 1.0  # between two private messages
MAX_PER_CHECK = 50

_last_click: dict[int, float] = {}
_confirmed: dict[int, float] = {}
_status: tuple[float, StatusResult] | None = None
_status_lock = asyncio.Lock()


def _open() -> sqlite3.Connection:
    path = Path(os.environ.get("GARLICBOT_QUEUE_ALERTS_FILE", "~/.garlicbot_queue_alerts.sqlite3")).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS reopen_alerts (user TEXT PRIMARY KEY, created REAL)")
    return db


def add(user_id: int) -> None:
    with closing(_open()) as db, db:
        db.execute("INSERT OR REPLACE INTO reopen_alerts VALUES (?, ?)", (str(user_id), time.time()))


def remove(user_id: int) -> bool:
    with closing(_open()) as db, db:
        return db.execute("DELETE FROM reopen_alerts WHERE user = ?", (str(user_id),)).rowcount == 1


def waiting() -> list[int]:
    """Members with an alert, the longest wait first."""
    with closing(_open()) as db, db:
        db.execute("DELETE FROM reopen_alerts WHERE created < ?", (time.time() - KEEP_SECONDS,))
        return [int(user) for user, in db.execute("SELECT user FROM reopen_alerts ORDER BY created")]


def is_open(stats: dict) -> bool:
    workers = stats.get("workers_online")
    return config.QUEUE_ALERT_TEST or (stats.get("free_queue_closed") is False and type(workers) is int and workers > 0)


def _links() -> list[Link]:
    return [Link("Open GarlicSaves", config.SITE_URL, "🧄"), Link("Live stats", config.STATS_PAGE_URL, "📊")]


def _notice(title: str, *blocks: str, links: list[Link] | None = None, **options):
    """A card about alerts, with the wiki button and the footer."""
    return with_footer(card(title, *blocks, links=[*(links or []), WIKI_LINK], **options))


def alert_card(stats: dict):
    return _notice(
        "🧄 It's garlic time! The free queue is back",
        f"**{count(stats, 'free_queued')}** waiting · **{count(stats, 'workers_online')}** workers online",
        "It can fill up again quickly. This was a one-time alert: press **Notify me** the next time it closes.",
        color=Colors.OK, links=_links())


async def button_pressed(interaction: discord.Interaction) -> None:
    """Turn the alert on, or off when it was on."""
    user, now = interaction.user, time.monotonic()
    if now - _last_click.get(user.id, float("-inf")) < CLICK_SECONDS:
        await interaction.response.send_message(
            view=_notice("One moment", "Try again in a few seconds.", color=Colors.MUTED), ephemeral=True)
        return
    for old in [old for old, when in _last_click.items() if now - when > CLICK_SECONDS]:
        del _last_click[old]
    _last_click[user.id] = now
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        view = await _toggle(user)
    except (OSError, sqlite3.Error) as exc:
        log.warning("queue alert not saved: %s", exc)
        view = _notice("Alert not saved", "Something went wrong on my side. Try again later.", color=Colors.ERROR)
    await interaction.followup.send(view=view, ephemeral=True)


async def _current_status() -> StatusResult:
    global _status
    async with _status_lock:
        if _status is None or time.monotonic() - _status[0] >= STATUS_SECONDS:
            result = await fetch_status()
            _status = (time.monotonic(), result)
        return _status[1]


async def _toggle(user):
    if remove(user.id):
        return _notice("🔕 Queue alert turned off", "I won't message you about the queue.", color=Colors.MUTED)
    result = await _current_status()
    if not result.ok:
        return _notice("No live numbers right now", "GarlicSaves didn't answer, so I can't set an alert. Try again soon.",
                    color=Colors.WARN)
    stats = result.stats
    closed = stats.get("free_queue_closed")
    if closed is not True and not config.QUEUE_ALERT_TEST:
        if closed is not False:
            return _notice("Queue status unknown", "I can't tell whether the free queue is closed. Try again soon.",
                           color=Colors.WARN, links=_links())
        queued = stats.get("free_queued")
        now_waiting = "nobody waiting" if queued == 0 else f"**{count(stats, 'free_queued')}** waiting"
        return _notice("🟢 It's open, jump right in", f"The free queue is open with {now_waiting}, so there's no need for an alert.",
                       color=Colors.OK, links=_links())
    now = time.monotonic()
    for old in [old for old, sent in _confirmed.items() if now - sent > CONFIRM_AGAIN_SECONDS]:
        del _confirmed[old]
    try:
        # Also shows right away whether this member accepts private messages.
        if user.id not in _confirmed:
            await user.send(view=_notice(
                "🔔 I'll tell you when the queue reopens", "You'll get one message here when the free queue is open again. The alert ends after 24 hours.",
                "Press **Notify me** again to turn it off.", color=Colors.INFO))
    except discord.HTTPException:
        return _notice("📪 Your DMs are closed", "I can't message you, so no alert was set. To fix it:\n"
                    "1. **PC:** right-click the server's icon. **Phone:** hold the server's icon.\n"
                    "2. Open **Privacy Settings** and turn on **Direct Messages**.\n"
                    "3. If you blocked me, unblock me.\n"
                    "4. Press **Notify me** again.", color=Colors.WARN)
    _confirmed[user.id] = now
    add(user.id)
    return _notice("🔔 I'll tell you when the queue reopens", "You'll get one private message. Press **Notify me** again to turn it off.", color=Colors.OK)


async def _send(bot, user_id: int, stats: dict) -> None:
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        # A member may opt out during the rate-limit pause or the fetch above.
        with closing(_open()) as db:
            if not db.execute("SELECT 1 FROM reopen_alerts WHERE user=? AND created>=?",
                              (str(user_id), time.time() - KEEP_SECONDS)).fetchone():
                return
        await user.send(view=alert_card(stats))
    except (discord.Forbidden, discord.NotFound):
        pass  # direct messages closed since, or no such account any more
    except discord.HTTPException as exc:
        log.warning("queue alert not sent, trying again at the next check: %s", exc)
        return
    remove(user_id)


async def check(bot, result: StatusResult | None = None) -> int:
    """Send every alert that is due. Returns how many were handled."""
    members = waiting()
    if not members:
        return 0
    result = result or await fetch_status()
    if not result.ok:
        return 0
    ready = members[:MAX_PER_CHECK] if is_open(result.stats) else []
    for index, user in enumerate(ready):
        if index:
            await asyncio.sleep(SEND_PAUSE)
        await _send(bot, user, result.stats)
    if ready:
        log.info("queue alerts: %d handled, %d still waiting", len(ready), len(members) - len(ready))
    return len(ready)


def is_alert_button(interaction) -> bool:
    return (interaction.type == discord.InteractionType.component
            and (interaction.data or {}).get("custom_id") == ALERT_ID)
