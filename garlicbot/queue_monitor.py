"""Live queue channel (#queue-status) and timed save-operation canaries.

One message per server is kept up to date. Each refresh publishes the public
statistics first, then times the canaries once (not once per server) and
publishes again, so a slow canary never holds back the queue numbers.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import discord

from . import config
from .config import log
from .status import StatusResult, count, fetch_status, queue_state
from .ui import SEP, WIKI_LINK, Colors, Link, card, subtext, with_alert_button, with_footer

OPERATIONS = ("encrypt", "decrypt", "resign")
CANARY_TIMEOUT = 90
STATE_FILE = Path(os.environ.get("GARLICBOT_QUEUE_MONITOR_STATE", "~/.garlic_queue_monitor.json")).expanduser()
CANARY_KEY_FILE = Path(os.environ.get("GARLICBOT_CANARY_KEY_FILE", "~/.garlic_canary.key")).expanduser()
CANARY_SAVE_FILE = Path(os.environ.get("GARLICBOT_CANARY_SAVE_FILE", "~/.garlic_canary_save.zip")).expanduser()
CANARY_ENCRYPTED_FILE = Path(os.environ.get("GARLICBOT_CANARY_ENCRYPTED_FILE", "~/.garlic_canary_encrypted.zip")).expanduser()
CANARY_ACCOUNT_ID = os.environ.get("GARLICBOT_CANARY_ACCOUNT_ID", "0123456789abcdef")
HISTORY_SIZE = 12  # one hour of canaries at five minutes each
SLOW_FACTOR = 3  # a run this many times over the average is marked slow
REFRESH_ID = "garlicbot:queue:refresh"
REFRESH_COOLDOWN = 20
REFRESH_MINUTES = 5
_monitor_lock = asyncio.Lock()
_manual_refresh: dict[int, float] = {}


def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary, STATE_FILE)


def _channel_overwrites(guild) -> dict:
    everyone = discord.PermissionOverwrite(read_messages=True, send_messages=False, read_message_history=True)
    bot_access = discord.PermissionOverwrite(
        read_messages=True, send_messages=True, read_message_history=True, manage_messages=True,
    )
    return {guild.default_role: everyone, guild.me: bot_access}


async def ensure_status_message(guild):
    state = load_state()
    guild_state = state.setdefault("guilds", {}).setdefault(str(guild.id), {})
    channel = discord.utils.get(guild.text_channels, name=config.QUEUE_STATUS_CHANNEL)
    if channel is None:
        channel = await guild.create_text_channel(
            config.QUEUE_STATUS_CHANNEL,
            topic="GarlicSaves queue and save-operation status, refreshed every five minutes.",
            overwrites=_channel_overwrites(guild),
            reason="Persistent GarlicSaves queue status",
        )
    if guild_state.get("channel_id") != str(channel.id):
        guild_state["channel_id"] = str(channel.id)
        guild_state["message_id"] = None
    message = None
    if guild_state.get("message_id"):
        try:
            message = await channel.fetch_message(int(guild_state["message_id"]))
        except discord.NotFound:
            message = None
    if message is None:
        message = await channel.send(view=card("🧄 GarlicSaves live queue", "Loading the current numbers…", color=Colors.INFO))
    guild_state["message_id"] = str(message.id)
    save_state(state)
    return channel, message


def _timestamp(value: str | None) -> int | None:
    try:
        return int(datetime.fromisoformat(value).timestamp()) if value else None
    except (TypeError, ValueError):
        return None


def _seconds(latest: dict) -> float | None:
    value = latest.get("seconds")
    return float(value) if isinstance(value, (int, float)) else None


def operation_line(operation: str, latest: dict | None, history: list | None = None) -> str:
    """One short line per operation, so nothing wraps on a phone."""
    label = f"**{operation.title()}**"
    if not latest:
        return f"⚪ {label} · not tested yet"
    seconds = _seconds(latest)
    if not latest.get("ok") or seconds is None:
        at = _timestamp(latest.get("at"))
        return f"🔴 {label} · failed" + (f" <t:{at}:R>" if at else "")
    past = [value for value in history or [] if isinstance(value, (int, float))]
    line = f"{label} · `{seconds:.2f}s`"
    if len(past) >= 3:
        average = sum(past) / len(past)
        line += f" · avg `{average:.2f}s`"
        if seconds > 5 and seconds > average * SLOW_FACTOR:
            return "🟡 " + line + " · slow"
    return "🟢 " + line


def _queue_block(stats: dict) -> str:
    state = queue_state(stats)
    lines = [f"### {state.icon} Free queue · {state.label}", f"**{count(stats, 'free_queued')}** waiting"]
    running = stats.get("free_running")
    if isinstance(running, int):
        lines[-1] += f" · **{running}** running"
    if state.reopens_at:
        lines.append(f"Reopens <t:{state.reopens_at}:R>")
    return "\n".join(lines)


def _priority_block(stats: dict) -> str:
    closed = stats.get("priority_queue_closed") is True
    line = f"**{count(stats, 'priority_queued')}** waiting"
    running = stats.get("priority_running")
    if isinstance(running, int):
        line += f" · **{running}** running"
    return f"### {'🔴' if closed else '⭐'} Priority queue · {'Closed' if closed else 'Open'}\n{line}"


def _activity_block(stats: dict) -> str:
    rates = stats.get("stats") if isinstance(stats.get("stats"), dict) else {}

    def rate(key: str) -> str:
        value = rates.get(key)
        return f"{value:,.0f}" if isinstance(value, (int, float)) else "—"

    return "\n".join((
        f"👷 **{count(stats, 'workers_online')}** workers online",
        f"💾 **{rate('save_submissions_per_min')}** saves per minute",
        f"🔑 **{rate('ppr_submissions_per_min')}** PPR per minute",
    ))


class MonitorControls(discord.ui.LayoutView):
    """The live card. Without content it only holds the Refresh button: that
    instance is registered in setup_hook so the button survives restarts."""

    def __init__(self):
        super().__init__(timeout=None)
        self.refresh_button = discord.ui.Button(
            label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, custom_id=REFRESH_ID)
        self.refresh_button.callback = refresh_from_button


def monitor_controls() -> MonitorControls:
    view = MonitorControls()
    view.add_item(discord.ui.ActionRow(view.refresh_button))
    return view


def _buttons(view: MonitorControls, *links: Link) -> discord.ui.ActionRow:
    return discord.ui.ActionRow(
        *(discord.ui.Button(label=link.label, url=link.url, emoji=link.emoji) for link in links), view.refresh_button)


def monitor_card(result: StatusResult, state: dict, now: int | None = None):
    view = MonitorControls()
    now = int(time.time()) if now is None else now
    updated = subtext(f"Updated <t:{now}:R> · refreshes every {REFRESH_MINUTES} minutes")
    if not result.ok:
        detail = f"answered **HTTP {result.http_status}**" if result.http_status else "can't be reached"
        return with_footer(card("🧄 GarlicSaves live queue", updated, SEP,
                    f"### 🔴 No live numbers\nThe GarlicSaves statistics {detail} right now.",
                    _buttons(view, Link("Open GarlicSaves", config.SITE_URL, "🧄")),
                    color=Colors.ERROR, view=view))
    stats = result.stats
    blocks: list = [updated, SEP, _queue_block(stats), _priority_block(stats)]
    canary = state.get("canary") if isinstance(state.get("canary"), dict) else {}
    results = canary.get("results") or {}
    if config.QUEUE_CANARY_ENABLED or results:
        history = canary.get("history") or {}
        blocks += [SEP, "### ⏱️ Test saves\n" + "\n".join(
            operation_line(operation, results.get(operation), history.get(operation)) for operation in OPERATIONS)]
    blocks += [SEP, _activity_block(stats),
               _buttons(view, Link("Stats", config.STATS_PAGE_URL, "📊"), Link("Priority", config.PRIORITY_URL, "⚡"), WIKI_LINK)]
    failing = [operation for operation in OPERATIONS if results.get(operation) and not results[operation].get("ok")]
    color = Colors.ORANGE if failing else queue_state(stats).color
    return with_footer(with_alert_button(card("🧄 GarlicSaves live queue", *blocks, color=color, view=view)))


def status_location(guild) -> tuple[str, str] | None:
    """(channel mention, link to the live message) when the monitor runs and its channel exists."""
    if not config.QUEUE_MONITOR_ENABLED:
        return None  # an old channel would show old numbers
    channel = discord.utils.get(getattr(guild, "text_channels", None) or [], name=config.QUEUE_STATUS_CHANNEL)
    if channel is None:
        return None
    url = f"https://discord.com/channels/{guild.id}/{channel.id}"
    saved = load_state().get("guilds", {}).get(str(guild.id), {})
    if saved.get("channel_id") == str(channel.id) and saved.get("message_id"):
        url += f"/{saved['message_id']}"
    return f"<#{channel.id}>", url


def pointer_card(location: tuple[str, str], result: StatusResult):
    """Short answer to "@garlicbot queue": the state now, and where to follow it."""
    mention, url = location
    if result.ok:
        state = queue_state(result.stats)
        title, color = f"{state.icon} Free queue · {state.label}", state.color
        line = (f"**{count(result.stats, 'free_queued')}** free jobs waiting · "
                f"**{count(result.stats, 'priority_queued')}** Priority.")
        if state.reopens_at:
            line += f" Reopens <t:{state.reopens_at}:R>."
    else:
        title, color, line = "🔴 No live numbers right now", Colors.ERROR, "The GarlicSaves statistics didn't answer."
    return with_alert_button(card(title, f"{line}\nFollow the queue live in {mention}.", color=color,
                links=[Link("Open live queue", url, "📊"), WIKI_LINK]))


def _canary_source(operation: str) -> Path:
    return CANARY_SAVE_FILE if operation == "encrypt" else CANARY_ENCRYPTED_FILE


async def _submit_and_wait(session: aiohttp.ClientSession, operation: str) -> float:
    started = time.monotonic()
    source = _canary_source(operation)
    form = aiohttp.FormData()
    form.add_field("operation", operation)
    if operation in ("encrypt", "resign"):
        form.add_field("account_id", CANARY_ACCOUNT_ID)
    if operation == "encrypt":
        form.add_field("saveblocks", "96")
    if operation == "decrypt":
        form.add_field("include_sce_sys", "true")
    form.add_field("files", source.read_bytes(), filename="canary.zip", content_type="application/zip")
    async with session.post(f"{config.SITE_URL}/api/v1/jobs", data=form) as response:
        body = await response.json(content_type=None)
        if response.status >= 400:
            raise RuntimeError(body.get("error", f"HTTP {response.status}"))
    job_id = body["job_id"]
    deadline = started + CANARY_TIMEOUT
    while time.monotonic() < deadline:
        async with session.get(f"{config.SITE_URL}/api/v1/jobs/{job_id}") as response:
            status = await response.json(content_type=None)
        if status.get("status") == "failed":
            raise RuntimeError(status.get("error", "job failed"))
        if status.get("status") == "done":
            break
        await asyncio.sleep(0.5)
    else:
        raise TimeoutError(f"{operation} exceeded {CANARY_TIMEOUT}s")
    async with session.get(f"{config.SITE_URL}/api/v1/jobs/{job_id}/result") as response:
        if response.status != 200:
            raise RuntimeError(f"result HTTP {response.status}")
        result = await response.read()
    if operation in ("encrypt", "resign"):
        CANARY_ENCRYPTED_FILE.write_bytes(result)
    return time.monotonic() - started


async def _run_canary_operation(session: aiohttp.ClientSession, operation: str) -> dict:
    latest = {"at": datetime.now(timezone.utc).isoformat(), "ok": False}
    try:
        latest["seconds"] = await _submit_and_wait(session, operation)
        latest["ok"] = True
    except (OSError, ValueError, RuntimeError, TimeoutError, KeyError, TypeError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
        latest["error"] = str(exc)[:300]
        log.warning("queue canary %s failed: %s", operation, exc)
    return latest


def _record(state: dict, operation: str, latest: dict) -> None:
    canary = state.setdefault("canary", {})
    canary.setdefault("results", {})[operation] = latest
    if latest.get("ok"):
        history = canary.setdefault("history", {}).setdefault(operation, [])
        history.append(round(latest["seconds"], 3))
        del history[:-HISTORY_SIZE]


async def run_next_canary(state: dict) -> None:
    try:
        key = CANARY_KEY_FILE.read_text(encoding="utf-8").strip()
        if not key or not CANARY_SAVE_FILE.is_file():
            raise RuntimeError("canary is not configured")
        async with aiohttp.ClientSession(headers={"X-Worker-Key": key}) as session:
            if not CANARY_ENCRYPTED_FILE.is_file():
                _record(state, "encrypt", await _run_canary_operation(session, "encrypt"))
                save_state(state)
                return
            for operation in OPERATIONS:
                _record(state, operation, await _run_canary_operation(session, operation))
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("queue canary setup failed: %s", exc)
    save_state(state)


async def _publish(guilds, result: StatusResult) -> None:
    for guild in guilds:
        try:
            _channel, message = await ensure_status_message(guild)
            await message.edit(view=monitor_card(result, load_state()))
        except (discord.HTTPException, OSError, ValueError) as exc:
            log.warning("queue monitor refresh failed in %s: %s", guild.name, exc)


async def refresh(guilds) -> None:
    async with _monitor_lock:
        await _publish(guilds, await fetch_status())
        if not config.QUEUE_CANARY_ENABLED:
            return
        state = load_state()
        await run_next_canary(state)
        await _publish(guilds, await fetch_status())


async def refresh_from_button(interaction: discord.Interaction) -> None:
    """Refresh button: new statistics only, the canaries keep their own pace."""
    key, now = interaction.message.id, time.monotonic()
    wait = REFRESH_COOLDOWN - (now - _manual_refresh.get(key, float("-inf")))
    if wait > 0:
        await interaction.response.send_message(
            view=card("Already up to date", f"Try again in {int(wait) + 1} seconds.", color=Colors.MUTED), ephemeral=True)
        return
    _manual_refresh[key] = now
    await interaction.response.defer()
    await interaction.edit_original_response(view=monitor_card(await fetch_status(), load_state()))
