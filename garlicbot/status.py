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
from .ui import SEP, WIKI_LINK, Colors, Link, alert_section, card, escape

FETCH_TIMEOUT = 15
BUSY_QUEUE = 100

DEFAULT_CLOSED_MESSAGE = "The free save queue is paused. Check live stats for reopening. Free PPR has a separate allowance."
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
        return QueueState("🔴", "Paused", Colors.ERROR, reopens)
    if stats.get("free_queue_closed") is not False and type(stats.get("free_queued")) is not int:
        return QueueState("⚪", "Unknown", Colors.MUTED)
    if stats.get("workers_online") == 0:
        return QueueState("🟡", "No workers", Colors.WARN)
    if _count(stats.get("free_queued")) >= BUSY_QUEUE:
        return QueueState("🟡", "Busy", Colors.WARN)
    return QueueState("🟢", "Open", Colors.OK)


# The same three blocks are on every queue card, so they all read the same way.

def _waiting(stats: dict, kind: str) -> str:
    line = f"**{count(stats, f'{kind}_queued')}** waiting"
    running = stats.get(f"{kind}_running")
    return line + (f" · **{running:,}** running" if type(running) is int and running >= 0 else "")


def capacity_bar(stats: dict) -> str:
    """How full the free queue is. The limit counts waiting and running jobs together."""
    queued = stats.get("free_queued")
    if type(queued) is not int or config.FREE_QUEUE_LIMIT < 1:
        return ""
    used, limit = _count(queued) + _count(stats.get("free_running")), config.FREE_QUEUE_LIMIT
    filled = min(10, -(-10 * used // limit))  # one job already shows something
    return f"{'▰' * filled}{'▱' * (10 - filled)} {used:,} / {limit:,} jobs"


def free_blocks(stats: dict) -> list:
    """The state beside "Notify me", then the numbers on the full width."""
    state = queue_state(stats)
    lines = [_waiting(stats, "free")]
    if bar := capacity_bar(stats):
        lines.append(bar)
    if state.reopens_at:
        lines.append(f"Reopens <t:{state.reopens_at}:R>")
    return [alert_section(f"### {state.icon} Free queue\n**{state.label}**"), "\n".join(lines)]


def priority_block(stats: dict) -> str:
    closed = stats.get("priority_queue_closed") is True
    return f"### {'🔴' if closed else '⭐'} Priority queue\n**{'Paused' if closed else 'Open'}** · {_waiting(stats, 'priority')}"


def activity_block(stats: dict) -> str:
    """Short pairs, so nothing wraps in the middle of a number on a phone."""
    rates = stats.get("stats") if isinstance(stats.get("stats"), dict) else {}

    def rate(key: str) -> str:
        value = rates.get(key)
        return f"{value:,.0f}" if isinstance(value, (int, float)) else "—"

    return (f"👷 **{count(stats, 'workers_online')}** workers · 👥 **{count(stats, 'online_now')}** online\n"
            f"💾 **{rate('save_submissions_per_min')}** saves/min · 🔑 **{rate('ppr_submissions_per_min')}** PPR/min")


def assessment(stats: dict, ppr_delay: bool = False) -> str:
    free_queue = _count(stats.get("free_queued", stats.get("queued", 0)))
    if ppr_delay:
        return (
            "PPR runs separately from the free save queue. Free accounts currently get "
            "**15 requests per rolling 12 hours**. Check [Account](https://garlicsaves.com/account) "
            "for your usage and next available time. If you still have requests left, "
            "check the transfer error and live stats before retrying."
        )
    if stats.get("free_queue_closed") is True:
        return escape(closed_message())
    if free_queue >= 100:
        return "The free queue is very high, so free jobs may be delayed. Priority is typically faster."
    if stats.get("workers_online") == 0:
        return "No volunteer workers are online right now. Priority is typically faster."
    return ""  # open and calm: the numbers say it all


def status_card(result: StatusResult, ppr_delay: bool = False, show_priority: bool = True):
    from .autoresponse import DEFAULTS, load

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
    message = assessment(stats, ppr_delay)
    if not show_priority:
        message = message.replace(" Priority is typically faster.", "")
    # The colour follows the queue, unless the owner chose one.
    color = (queue_state(stats).color if settings["queue_color"] == DEFAULTS["queue_color"]
             else int(settings["queue_color"][1:], 16))
    return card(
        settings["queue_title"],
        *free_blocks(stats), priority_block(stats),
        SEP, activity_block(stats),
        *([SEP, message] if message else []),
        settings["queue_message"],
        color=color,
        links=[*(links if show_priority and not ppr_delay else links[:1]), WIKI_LINK],
    )
