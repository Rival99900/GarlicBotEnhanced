"""GarlicSaves status card from the public statistics (GET /api/v1/stats)."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from . import config
from .ui import WIKI_LINK, Colors, Link, card, escape, fields, with_alert_button

FETCH_TIMEOUT = 15
BUSY_QUEUE = 100

DEFAULT_CLOSED_MESSAGE = "The free queue is currently suspended until further notice. Priority remains available."
CLOSED_MESSAGE_FILE = Path(os.environ.get(
    "GARLICBOT_QUEUE_MESSAGE_FILE", "~/.garlicbot_queue_message.txt")).expanduser()


def closed_message() -> str:
    try:
        value = CLOSED_MESSAGE_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return DEFAULT_CLOSED_MESSAGE
    return value if 0 < len(value) <= 500 else DEFAULT_CLOSED_MESSAGE


def save_closed_message(value: str) -> None:
    value = value.strip()
    if not 0 < len(value) <= 500:
        raise ValueError("Message must be 1 to 500 characters.")
    CLOSED_MESSAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=CLOSED_MESSAGE_FILE.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(value)
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, CLOSED_MESSAGE_FILE)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass
class StatusResult:
    ok: bool
    elapsed: float
    http_status: int | None = None
    stats: dict = field(default_factory=dict)


async def fetch_status() -> StatusResult:
    started = time.monotonic()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(config.STATUS_URL, timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT)) as response:
                elapsed = time.monotonic() - started
                if response.status != 200:
                    return StatusResult(False, elapsed, response.status)
                try:
                    stats = await response.json(content_type=None)
                except ValueError:
                    return StatusResult(False, elapsed, response.status)
                if not isinstance(stats, dict):
                    return StatusResult(False, elapsed, response.status)
                return StatusResult(True, elapsed, 200, stats)
    except (asyncio.TimeoutError, aiohttp.ClientError):
        return StatusResult(False, time.monotonic() - started)


def _count(value) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def count(stats: dict, key: str) -> str:
    """A number for display. The API sends null when it has no value: never show "None"."""
    value = stats.get(key)
    return f"{value:,}" if type(value) is int and value >= 0 else "—"


@dataclass(frozen=True)
class QueueState:
    icon: str
    label: str
    color: int
    reopens_at: int | None = None


def queue_state(stats: dict) -> QueueState:
    """Whether the free queue takes jobs, in one word and one colour."""
    if stats.get("free_queue_closed") is True:
        seconds = stats.get("free_queue_reopen_in")
        reopens = int(time.time()) + seconds if type(seconds) is int and seconds > 0 else None
        return QueueState("🔴", "Closed", Colors.ERROR, reopens)
    if stats.get("free_queue_closed") is not False and type(stats.get("free_queued")) is not int:
        return QueueState("⚪", "Unknown", Colors.MUTED)
    if stats.get("workers_online") == 0:
        return QueueState("🟡", "No workers", Colors.WARN)
    if _count(stats.get("free_queued")) >= BUSY_QUEUE:
        return QueueState("🟡", "Busy", Colors.WARN)
    return QueueState("🟢", "Open", Colors.OK)


def assessment(stats: dict, ppr_delay: bool = False) -> str:
    rates = stats.get("stats") if isinstance(stats.get("stats"), dict) else {}
    free_queue = _count(stats.get("free_queued", stats.get("queued", 0)))
    workers = _count(stats.get("workers_online"))
    users_online = _count(stats.get("online_now"))
    ppr_rate = rates.get("ppr_submissions_per_min", 0)
    if ppr_delay:
        return (
            "Delayed PPR is usually queue congestion, not a broken save or transfer. "
            f"There are {workers} workers serving {users_online} users online, with PPR requests arriving at {ppr_rate}/min. "
            "The workers cannot keep up, so free PPR jobs wait for available capacity. "
            "Do not keep resubmitting; it adds more load and does not move you ahead. Priority is typically faster."
        )
    if stats.get("free_queue_closed") is True:
        return escape(closed_message())
    if free_queue >= 100:
        return "The free queue is very high, so free jobs may be delayed. Priority is typically faster."
    if workers == 0:
        return "No volunteer workers are online right now. Priority is typically faster."
    return "Free jobs are processing. Priority is typically faster."


def status_card(result: StatusResult, ppr_delay: bool = False, show_priority: bool = True):
    from .autoresponse import load

    settings = load()
    links = [Link(settings["queue_button"], settings["queue_url"], "📊"),
             Link(settings["queue_priority_button"], settings["queue_priority_url"], "⚡")]
    if not result.ok and result.http_status is None:
        return card(
            settings["queue_unreachable_title"],
            f"I couldn't reach the GarlicSaves stats in **{result.elapsed:.2f}s**. The site may be down or unreachable.",
            settings["queue_outage_message"],
            color=int(settings["queue_unreachable_color"][1:], 16),
            links=links[:1],
        )
    if not result.ok:
        return card(
            settings["queue_outage_title"],
            f"The stats returned **HTTP {result.http_status}** in **{result.elapsed:.2f}s**.",
            settings["queue_outage_message"],
            color=int(settings["queue_outage_color"][1:], 16),
            links=links[:1],
        )

    stats = result.stats
    rates = stats.get("stats") if isinstance(stats.get("stats"), dict) else {}
    free_queue = _count(stats.get("free_queued", stats.get("queued", 0)))
    workers = _count(stats.get("workers_online"))
    closed = stats.get("free_queue_closed") is True
    busy = free_queue >= 100 or workers == 0 or ppr_delay
    free_indicator = "🔴" if closed else "🟡" if busy else "🟢"
    free_state = "closed" if closed else "high demand" if busy else "open"
    free_label = f"{free_queue} ({free_state})"

    # Keep the three rate metrics on the same line when space allows.
    summary = fields([
        ("Workers", workers),
        ("Users", _count(stats.get("online_now"))),
    ], per_line=2) + "\n" + fields([
        ("Saves/min", rates.get("save_submissions_per_min", 0)),
        ("PPR/min", rates.get("ppr_submissions_per_min", 0)),
        ("Completed/min", rates.get("spm", 0)),
    ], per_line=3)

    return with_alert_button(card(
        settings["queue_title"],
        f"{free_indicator} **Free queue:** {free_label} · ⭐ **Priority queue:** {_count(stats.get('priority_queued'))}\n"
        + summary,
        assessment(stats, ppr_delay).replace(" Priority is typically faster.", "") if not show_priority else assessment(stats, ppr_delay),
        settings["queue_message"],
        color=int(settings["queue_color"][1:], 16),
        links=[*(links if show_priority else links[:1]), WIKI_LINK],
    ))
