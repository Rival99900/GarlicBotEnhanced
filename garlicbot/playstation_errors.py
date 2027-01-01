"""PlayStation error codes (CE-…, NP-…, NW-…, 0x80…, SCE_…).

Codes are looked up with the same search the GarlicSaves error lookup page
uses (/tools/api/error-search), so the bot shows the result people see on the
site. When GarlicSaves can't be reached, the optional local database
(error_codes.json) is used; with neither, the card links to the lookup page.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from functools import lru_cache
from urllib.parse import urlencode

import aiohttp

from . import config
from .config import log
from .ui import SEP, Colors, Link, card, escape, numbered, subtext

ERROR_CODE_RE = re.compile(
    r"\b([A-Z]{2}-\d{4,6}-\d)\b|"          # CE-30001-4, NP-12345-6, CE-107101-0
    r"\b(0x[0-9a-fA-F]{8})\b|"              # 0x80020001
    r"\b(SCE_[A-Z0-9]+_[A-Z0-9_]+)\b",      # SCE_KERNEL_ERROR_EPERM (not sce_sys)
    re.I,
)

QUEUE_BACKED_UP = "NW-102254-4"
BACKED_UP = (
    "GarlicSaves is backed up",
    "Check the live service status and your [Account](https://garlicsaves.com/account) for PPR availability.",
    "Free PPR has a separate allowance from the free save queue. If you reached your limit, wait for the time shown in Account.",
)
SEARCH_TIMEOUT = 6
CACHE_SECONDS = 3600
CACHE_SIZE = 512
MISSING_SCE = "description not found"
_cache: dict[str, tuple[float, list[dict]]] = {}
# Suggestions while somebody types a code. "ps5" is not the start of one.
CODE_START_RE = re.compile(r"(ce|np|nw)|(?!ps\d)([a-z]{2})-?(\d{1,6})(-\d?)?|0x[0-9a-f]{0,8}|sce_\w*|\d{4,6}(?:-\d?)?", re.I)
SUGGEST_SECONDS = 1.5  # Discord waits three seconds
SUGGEST_AT_ONCE = 4
_suggested: dict[str, tuple[float, list[tuple[str, str]]]] = {}
_suggesting: set[str] = set()
SUGGEST_PER_MINUTE = 60  # requests for everybody together
_suggest_times: list[float] = []
_suggest_pause = 0.0

# What the PS5 shows for codes people often bring to the server.
HINTS = {
    "CE-112025-1": (
        "On the PS5: *Can't find your other console.* The PS5 searched for the PC or phone running "
        "GarlicTransfer and never reached it."
    ),
}
# Codes with a known fix that the GarlicSaves lookup may not list: (title, explanation, steps).
FIXES = {
    "CE-120064-3": (
        "There is nothing to transfer",
        "This save already exists on the console.",
        ["On the PS5, open **Settings > Storage > Saved Data**.",
         "Back up the existing save if you want to keep it, then delete it.",
         "Upload again with GarlicTransfer."],
    ),
}
DATA_TRANSFER_HINT = "This is a Data Transfer error: the PS5 and the device running GarlicTransfer lost each other."
NETWORK_STEPS = [
    "On Windows, set your network to **Private**.",
    "Allow GarlicTransfer through the firewall on **Private networks**.",
    "Keep the PC and the PS5 on the same normal home network. Avoid guest Wi-Fi, VPNs, hotspots and AP/client isolation.",
    "Enable **Network discovery** and **File and printer sharing**.",
]


def find_code(text: str) -> str | None:
    match = ERROR_CODE_RE.search(text or "")
    return (match.group(1) or match.group(2) or match.group(3)) if match else None


def normalize_code(code: str) -> str:
    """CE-…/SCE_… in capitals, hex as 0x + capitals (0x80020001 stays readable)."""
    value = (code or "").strip().upper()
    return "0x" + value[2:] if value.startswith("0X") else value


def lookup_url(code: str) -> str:
    return f"{config.ERROR_LOOKUP_URL}?{urlencode({'q': normalize_code(code), 'platform': 'all'})}"


@lru_cache(maxsize=1)
def _database() -> tuple[dict, ...]:
    try:
        entries = json.loads(config.ERROR_CODES_FILE.read_text("utf-8"))
    except FileNotFoundError:
        log.info("no local PlayStation error database (%s); using the GarlicSaves lookup link",
                 config.ERROR_CODES_FILE.name)
        return ()
    except (OSError, ValueError) as exc:
        log.warning("PlayStation error database unreadable: %s", exc)
        return ()
    if not isinstance(entries, list):
        log.warning("PlayStation error database is not a list; ignored")
        return ()
    log.info("loaded %d PlayStation error codes", len(entries))
    return tuple(entry for entry in entries if isinstance(entry, dict))


def lookup(query: str, limit: int = 5) -> list[dict]:
    """Exact matches first, then prefix, then substring (code, hex, SCE name, description)."""
    q = (query or "").strip().lower()
    if not q:
        return []
    exact, prefix, sub = [], [], []
    for entry in _database():
        keys = [str(entry.get(name, "")).lower() for name in ("code", "hex", "sce")]
        desc = str(entry.get("desc", "")).lower()
        if q in keys:
            exact.append(entry)
        elif any(key.startswith(q) for key in keys if key):
            prefix.append(entry)
        elif any(q in key for key in keys if key) or q in desc:
            sub.append(entry)
        if len(exact) + len(prefix) + len(sub) >= 15:
            break
    return (exact + prefix + sub)[:limit]


def _clean(entry: dict) -> dict:
    """One result with its fields as text; placeholders become empty."""
    item = {key: str(entry.get(key) or "").strip() for key in ("code", "hex", "sce", "desc", "platform")}
    if item["sce"].lower().startswith(MISSING_SCE):
        item["sce"] = ""
    return item


def _remember(key: str, results: list[dict]) -> None:
    if len(_cache) >= CACHE_SIZE:
        del _cache[min(_cache, key=lambda name: _cache[name][0])]
    _cache[key] = (time.monotonic(), results)


async def remote_search(code: str, limit: int = 5) -> list[dict] | None:
    """Results from GarlicSaves, [] when it has none, None when it can't be reached."""
    key = normalize_code(code)
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(config.ERROR_SEARCH_API, params={"q": key},
                                   timeout=aiohttp.ClientTimeout(total=SEARCH_TIMEOUT)) as response:
                if response.status != 200:
                    log.warning("GarlicSaves error search answered HTTP %s for %s", response.status, key)
                    return None
                payload = await response.json(content_type=None)
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        log.warning("GarlicSaves error search failed for %s: %s", key, exc or type(exc).__name__)
        return None
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        log.warning("GarlicSaves error search sent an unexpected answer for %s", key)
        return None
    results = [_clean(row) for row in rows if isinstance(row, dict)][:limit]
    _remember(key, results)
    return results


def code_start(text: str) -> str:
    """The start of a code as the site writes it: "ce107" is "CE-107". Empty when it is something else."""
    match = CODE_START_RE.fullmatch(text.strip())
    if not match:
        return ""
    if match[1]:
        return match[1].upper() + "-"
    if match[2]:
        return f"{match[2].upper()}-{match[3]}{match[4] or ''}"
    return normalize_code(match[0])


async def suggestions(start: str) -> list[tuple[str, str]]:
    """(code, meaning) of the codes that start with this, from GarlicSaves. Empty when it is slow or busy."""
    global _suggest_pause
    now = time.monotonic()
    known = _suggested.get(start)
    if known and now - known[0] < CACHE_SECONDS:
        return known[1]
    _suggest_times[:] = [when for when in _suggest_times if now - when < 60]
    if start in _suggesting or len(_suggesting) >= SUGGEST_AT_ONCE or len(_suggest_times) >= SUGGEST_PER_MINUTE or now < _suggest_pause:
        return []
    _suggest_times.append(now)
    _suggesting.add(start)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(config.ERROR_SEARCH_API, params={"q": start},
                                   timeout=aiohttp.ClientTimeout(total=SUGGEST_SECONDS)) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                payload = await response.json(content_type=None)
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        log.warning("no suggestions for error codes: %s", exc or type(exc).__name__)
        _suggest_pause = now + 30
        return []
    finally:
        _suggesting.discard(start)
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    found: dict[str, str] = {}
    for item in (_clean(row) for row in rows if isinstance(row, dict)):
        for code in (item["code"], item["hex"], item["sce"]):
            # Digits alone are the middle of a code.
            if ERROR_CODE_RE.fullmatch(code) and (code.upper().startswith(start.upper()) or (start[0].isdigit() and start[:2] != "0x" and start in code)):
                found.setdefault(normalize_code(code), item["desc"] or (_sce_label(item["sce"]) if item["sce"] else ""))
                break
    if len(_suggested) >= CACHE_SIZE:
        del _suggested[next(iter(_suggested))]
    _suggested[start] = (now, sorted(found.items())[:25])
    return _suggested[start][1]


async def search(code: str) -> tuple[list[dict], str]:
    """(results, source): source is "garlicsaves", "local" or "offline"."""
    remote = await remote_search(code)
    if remote is not None:
        return remote, "garlicsaves"
    local = [_clean(entry) for entry in lookup(code)]
    if local:
        return local, "local"
    return [], "offline"


def _sce_label(sce: str) -> str:
    """SCE_DATA_TRANSFER_ERROR_SEARCH_TIMEOUT -> 'Data transfer: search timeout'."""
    name = sce.removeprefix("SCE_")
    module, _, reason = name.partition("_ERROR_")
    words = (reason or module).replace("_", " ").lower()
    if reason and module:
        return f"{module.replace('_', ' ').capitalize()}: {words}"
    return words.capitalize()


def _result_block(item: dict, title: str = "") -> str:
    platform = item["platform"].upper() or "?"
    line = f"**[{platform}] {escape(item['code'] or '—')}**"
    if item["hex"]:
        line += f" · `{item['hex']}`"
    details = [line]
    if item["sce"]:
        details.append(f"`{item['sce']}`")
    if item["desc"] and item["desc"] != title:
        details.append(escape(item["desc"]))
    return "\n".join(details)


def _network_steps() -> str:
    return "**What to do**\n" + numbered(NETWORK_STEPS)


def error_card(code: str, results: list[dict] | None = None, source: str = "garlicsaves"):
    """The card for one PlayStation code. results come from search()."""
    normalized = normalize_code(code)
    lookup_link = Link("Look up on GarlicSaves", lookup_url(normalized), "🔎")
    results = results or []

    if normalized == QUEUE_BACKED_UP:
        return card(
            f"{normalized} · {BACKED_UP[0]}",
            *BACKED_UP[1:],
            color=Colors.WARN,
            links=[Link("Get Priority", config.PRIORITY_URL, "⚡"), Link("Live queue", config.STATS_PAGE_URL, "📊")],
        )

    if fix := FIXES.get(normalized):
        title, explanation, steps = fix
        return card(f"{normalized} · {title}", explanation, "**What to do**\n" + numbered(steps),
                    color=Colors.INFO, links=[lookup_link])

    data_transfer = any(item["sce"].startswith("SCE_DATA_TRANSFER_") for item in results)
    network = normalized.startswith("NW-") or data_transfer

    if not results:
        if normalized.startswith("NW-"):
            return card(
                f"{normalized} · Network connection issue",
                "This code usually means the PC and the PS5 could not reach each other.",
                SEP,
                _network_steps(),
                color=Colors.INFO,
                links=[lookup_link],
            )
        if source == "offline":
            return card(
                f"{escape(normalized)} · Lookup unavailable",
                "I couldn't reach the GarlicSaves error lookup right now. Try the button, or ask again in a minute.",
                color=Colors.INFO,
                links=[lookup_link],
            )
        return card(
            f"{escape(normalized)} · No match",
            "GarlicSaves has no entry for this code. Check that it is typed exactly as the PS5 shows it.",
            color=Colors.INFO,
            links=[lookup_link],
        )

    first = results[0]
    title = first["desc"] or (_sce_label(first["sce"]) if first["sce"] else "")
    if len(results) > 1:
        title = f"{len(results)} results"
    spaced: list = []
    for item in results:
        if spaced:
            spaced.append(SEP)
        spaced.append(_result_block(item, title))
    hint = HINTS.get(normalized) or (DATA_TRANSFER_HINT if data_transfer else None)
    if hint or network:
        spaced.append(SEP)
        if hint:
            spaced.append(hint)
        if network:
            spaced.append(_network_steps())
    spaced.append(subtext("From the GarlicSaves error lookup" if source == "garlicsaves"
                          else "From the local error list (GarlicSaves was unreachable)"))
    return card(
        f"{escape(normalized)} · {escape(title)}" if title else escape(normalized),
        *spaced,
        color=Colors.INFO,
        links=[lookup_link],
    )


async def error_reply(code: str):
    """Look the code up, then build its card."""
    if normalize_code(code) == QUEUE_BACKED_UP or normalize_code(code) in FIXES:
        return error_card(code)
    return error_card(code, *await search(code))
