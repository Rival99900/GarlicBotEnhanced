"""Persistent queue channel and rotating save-operation canaries."""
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
from .status import StatusResult, fetch_status
from .ui import Colors, Link, card, escape

OPERATIONS = ("encrypt", "decrypt", "resign")
CANARY_TIMEOUT = 90
STATE_FILE = Path(os.environ.get("GARLICBOT_QUEUE_MONITOR_STATE", "~/.garlic_queue_monitor.json")).expanduser()
CANARY_KEY_FILE = Path(os.environ.get("GARLICBOT_CANARY_KEY_FILE", "~/.garlic_canary.key")).expanduser()
CANARY_SAVE_FILE = Path(os.environ.get("GARLICBOT_CANARY_SAVE_FILE", "~/.garlic_canary_save.zip")).expanduser()
CANARY_ENCRYPTED_FILE = Path(os.environ.get("GARLICBOT_CANARY_ENCRYPTED_FILE", "~/.garlic_canary_encrypted.zip")).expanduser()
CANARY_ACCOUNT_ID = os.environ.get("GARLICBOT_CANARY_ACCOUNT_ID", "0123456789abcdef")
_monitor_lock = asyncio.Lock()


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
        message = await channel.send(view=card("GarlicSaves live queue", "Loading the current queue status…", color=Colors.INFO))
    guild_state["message_id"] = str(message.id)
    save_state(state)
    return channel, message


def _age_seconds(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    try:
        return max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)).total_seconds()))
    except ValueError:
        return None


def monitor_card(result: StatusResult, state: dict):
    if not result.ok:
        detail = f"HTTP {result.http_status}" if result.http_status else "unreachable"
        return card("GarlicSaves live queue", f"The stats endpoint is **{detail}** after **{result.elapsed:.2f}s**.",
                    color=Colors.ERROR, links=[Link("Open GarlicSaves", config.SITE_URL, "🧄")])
    stats = result.stats
    rates = stats.get("stats") if isinstance(stats.get("stats"), dict) else {}
    free = stats.get("free_queued", stats.get("queued", 0))
    priority = stats.get("priority_queued", 0)
    workers = stats.get("workers_online", 0)
    speed_lines = []
    results = state.get("canary", {}).get("results", {})
    for operation in OPERATIONS:
        latest = results.get(operation)
        if not latest:
            speed_lines.append(f"⚪ **{operation.title()}:** waiting for first test")
            continue
        age = _age_seconds(latest.get("at"))
        age_text = f"{age // 60}m ago" if age is not None else "previously"
        if latest.get("ok"):
            speed_lines.append(f"🟢 **{operation.title()}:** {latest['seconds']:.2f}s · {age_text}")
        else:
            speed_lines.append(f"🔴 **{operation.title()}:** failed · {age_text}")
    description = (
        f"🟢 **Free queue:** {free} · ⭐ **Priority queue:** {priority}\n"
        f"👷 **Workers:** {workers} · 💾 **Saves/min:** {rates.get('save_submissions_per_min', 0)}"
        f" · 🔑 **PPR/min:** {rates.get('ppr_submissions_per_min', 0)}\n\n"
        + "\n".join(speed_lines)
    )
    return card(
        "GarlicSaves live queue",
        description,
        "Encrypt, decrypt, and resign are timed on every refresh.",
        color=Colors.BRAND,
        footer="Refreshes every 5 minutes",
        links=[Link("Queue status", config.STATUS_URL, "📊"), Link("Priority", config.PRIORITY_URL, "⚡")],
    )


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


async def run_next_canary(state: dict) -> None:
    results = state.setdefault("canary", {}).setdefault("results", {})
    try:
        key = CANARY_KEY_FILE.read_text(encoding="utf-8").strip()
        if not key or not CANARY_SAVE_FILE.is_file():
            raise RuntimeError("canary is not configured")
        async with aiohttp.ClientSession(headers={"X-Worker-Key": key}) as session:
            if not CANARY_ENCRYPTED_FILE.is_file():
                results["encrypt"] = await _run_canary_operation(session, "encrypt")
                save_state(state)
                return
            completed = await asyncio.gather(
                *(_run_canary_operation(session, operation) for operation in OPERATIONS)
            )
            results.update(zip(OPERATIONS, completed, strict=True))
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("queue canary setup failed: %s", exc)
    save_state(state)


async def refresh(guilds) -> None:
    async with _monitor_lock:
        for guild in guilds:
            try:
                _channel, message = await ensure_status_message(guild)
                state = load_state()
                if config.QUEUE_CANARY_ENABLED:
                    await run_next_canary(state)
                result = await fetch_status()
                await message.edit(view=monitor_card(result, state))
            except (discord.HTTPException, OSError, ValueError) as exc:
                log.warning("queue monitor refresh failed in %s: %s", guild.name, exc)
