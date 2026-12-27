"""Settings for GarlicBot.

Everything the bot needs to know about its server lives here. Values that can
change between deployments read an environment variable first and fall back to
the GarlicSaves server defaults.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if re.fullmatch(r"[0-9]{1,20}", value) else default


def _data_file(name: str) -> Path:
    """Bundled data lives in data/. Private files that are not committed
    (source context, PlayStation error database) may still sit next to the
    old single-file bot, so the repository root is checked too."""
    for folder in (DATA_DIR, ROOT):
        candidate = folder / name
        if candidate.exists():
            return candidate
    return DATA_DIR / name


# AI providers
KIMI_BIN = os.environ.get("KIMI_BIN", "kimi")
KIMI_MODEL = "kimi-code/kimi-for-coding-highspeed"
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
CLAUDE_MODEL = "sonnet"
GEMINI_MODEL = "gemini-4-hydrogen"
GEMINI_FALLBACK_MODEL = "gemini-3-flash-preview"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
OLLAMA_MODEL = "qwen3:8b"
OLLAMA_CONTEXT_LIMIT = 400_000

AI_DEADLINE = _env_int("GARLICBOT_AI_DEADLINE", 150)  # seconds for all providers together

# Server layout
LOG_CHANNEL_NAME = "mod-log"
HELP_CHANNEL = "issues-and-help"
SUMMARY_CHANNELS = ["issues-and-help", "testing", "general", "saves"]
WELCOME_CHANNEL_ID = _env_int("GARLICBOT_WELCOME_CHANNEL_ID", 1576283430902173736)
MODDED_OUTFITS_CHANNEL_ID = _env_int("GARLICBOT_MODDED_OUTFITS_CHANNEL_ID", 1576773753671655454)
QUEUE_STATUS_CHANNEL = os.environ.get("GARLICBOT_STATUS_CHANNEL_NAME", "queue-status")
QUEUE_MONITOR_ENABLED = os.environ.get("GARLICBOT_QUEUE_MONITOR", "0") == "1"
QUEUE_CANARY_ENABLED = os.environ.get("GARLICBOT_QUEUE_CANARY", "0") == "1"
FORUM_CLEANUP_ENABLED = os.environ.get("GARLICBOT_FORUM_CLEANUP", "0") == "1"
FORUM_CLEANUP_CHANNELS = [
    name.strip() for name in os.environ.get("GARLICBOT_FORUM_CLEANUP_CHANNELS", "troublesome-saves").split(",")
    if name.strip()
]
FORUM_CLEANUP_CHANNEL_IDS = frozenset(
    int(part) for part in os.environ.get("GARLICBOT_FORUM_CLEANUP_CHANNEL_IDS", "1571545161698246748").split(",")
    if re.fullmatch(r"[0-9]{1,20}", part.strip())
)
FORUM_INACTIVE_DAYS = _env_int("GARLICBOT_FORUM_INACTIVE_DAYS", 7)

# Data files
ERROR_CODES_FILE = _data_file("error_codes.json")
KNOWLEDGE_FILE = _data_file("garlicbot-knowledge.md")
SOURCE_CONTEXT_FILE = _data_file("garlicbot-source-context.md")
GT_ERROR_CODES_FILE = DATA_DIR / "gt_error_codes.json"
TICKET_STATE_FILE = Path(os.environ.get(
    "GARLICBOT_TICKET_STATE", os.path.expanduser("~/.garlic_ticket_state.json")))
LOG_FILE = os.path.expanduser(os.environ.get("GARLICBOT_LOG_FILE", "~/.garlic_discord_mod.log"))

# Links
SITE_URL = "https://garlicsaves.com"
STATUS_URL = f"{SITE_URL}/api/v1/stats"
STATS_PAGE_URL = f"{SITE_URL}/stats"
PRIORITY_URL = f"{SITE_URL}/donate/priority"
ERROR_LOOKUP_URL = f"{SITE_URL}/tools/error-lookup"
ERROR_SEARCH_API = f"{SITE_URL}/tools/api/error-search"
RELEASES_URL = "https://github.com/earthonion/GarlicTransfer/releases/latest"

# Only links to these sites (and their subdomains) become buttons in AI answers.
TRUSTED_LINK_HOSTS = ("garlicsaves.com", "etawen.dev", "earthonion.com", "github.com")

# GarlicSaves takes up to 500 waiting jobs in its free queue.
FREE_QUEUE_LIMIT = 500

# Moderation
# Bots allowed to ask for a moderation action, by user ID. Empty by default, so
# nothing changes until a deployment opts in. Only mutes are ever accepted; see
# moderation.apply_to_member.
MOD_REQUEST_BOTS = frozenset(
    int(part) for part in os.environ.get("GARLICBOT_MOD_REQUEST_BOTS", "").replace(";", ",").split(",")
    if re.fullmatch(r"[0-9]{1,20}", part.strip())
)

MUTE_DURATIONS = {
    "mute_5m": timedelta(minutes=5),
    "mute_30m": timedelta(minutes=30),
    "mute_1h": timedelta(hours=1),
}
MUTE_LABELS = {
    "mute_5m": "5 minutes",
    "mute_30m": "30 minutes",
    "mute_1h": "1 hour",
}

# Rate limits
REACT_COOLDOWN = 600  # at most one reaction every 10 minutes
REACT_CHANCE = 0.03  # 3% of messages get a reaction when off cooldown
MENTION_COOLDOWN = 30  # seconds per user for public @mentions

# Attachments sent to the vision model
IMAGE_CONTENT_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
MAX_IMAGE_SIZE = 10 * 1024 * 1024
MAX_IMAGES = 4


def setup_logging() -> logging.Logger:
    """File log plus console, like the original bot. Safe to call twice."""
    log = logging.getLogger("garlic-discord-mod")
    if getattr(log, "_garlicbot_ready", False):
        return log
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        filename=LOG_FILE, filemode="a")
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(console)
    log._garlicbot_ready = True
    return log


log = logging.getLogger("garlic-discord-mod")
