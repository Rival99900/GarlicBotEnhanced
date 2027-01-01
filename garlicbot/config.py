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

FREE_QUEUE_LIMIT = _env_int("GARLICBOT_FREE_QUEUE_LIMIT", 500)  # shared by all free users, 0 hides the bar
GUIDE_ONLY = os.environ.get("GARLICBOT_GUIDE_ONLY") == "1"
AI_DEADLINE = _env_int("GARLICBOT_AI_DEADLINE", 150)  # seconds for all providers together

# Server layout
LOG_CHANNEL_NAME = "mod-log"
HELP_CHANNEL = os.environ.get("GARLICBOT_HELP_CHANNEL", "issues-and-help")  # tickets start here, when it exists
FEEDBACK_CHANNEL = os.environ.get("GARLICBOT_FEEDBACK_CHANNEL", "ai-logs")  # answers marked with a red X
SAVES_CHANNEL = os.environ.get("GARLICBOT_SAVES_CHANNEL", "saves")  # the only channel for /savedb, emojis in its name are fine
# Who may show a /wiki guide to others: members with a role whose name contains one of these, or with this ID.
# Administrators and Admin and Mod roles always can (members.py).
HELPER_ROLES = frozenset(
    part.strip().casefold() for part in os.environ.get("GARLICBOT_HELPER_ROLES", "helper,developer,tester").split(",") if part.strip())
SUMMARY_CHANNELS = [HELP_CHANNEL, "testing", "general", "saves"]
WELCOME_CHANNEL_ID = _env_int("GARLICBOT_WELCOME_CHANNEL_ID", 1576283430902173736)
MODDED_OUTFITS_CHANNEL_ID = _env_int("GARLICBOT_MODDED_OUTFITS_CHANNEL_ID", 1576773753671655454)
QUEUE_STATUS_CHANNEL = os.environ.get("GARLICBOT_STATUS_CHANNEL_NAME", "queue-status")
QUEUE_ALERT_TEST = os.environ.get("GARLICBOT_QUEUE_ALERT_TEST", "0") == "1"  # "Notify me" acts as if the queue was closed, then reopened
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
SUPPORT_URL = f"{SITE_URL}/about#help"
PRIORITY_URL = "https://garlicsaves.com/plans/priority"
ERROR_LOOKUP_URL = f"{SITE_URL}/tools/error-lookup"
ERROR_SEARCH_API = f"{SITE_URL}/tools/api/error-search"
TITLE_SEARCH_API = f"{SITE_URL}/tools/api/title-search"
SAVEDB_URL = f"{SITE_URL}/savedb"
SAVEDB_API = f"{SITE_URL}/api/v1/savedb"
WIKI_URL = "https://wiki.garlicsaves.com"
WIKI_HANDBOOK_URL = f"{WIKI_URL}/handbook.html"
RELEASES_URL = "https://github.com/earthonion/GarlicTransfer/releases/latest"

# Colour of the cards with AI answers, error codes and information: the GarlicSaves blue.
_color = os.environ.get("GARLICBOT_AI_COLOR", "").strip().lstrip("#")
AI_COLOR = int(_color, 16) if re.fullmatch(r"[0-9a-fA-F]{6}", _color) else 0x3B82F6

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

# The same message several times: "report" tells staff, "mute" also deletes the
# copies and mutes for 5 minutes, "off" does nothing.
SPAM_ACTION = os.environ.get("GARLICBOT_SPAM_ACTION", "report").strip().lower()
SPAM_REPEATS = max(2, _env_int("GARLICBOT_SPAM_REPEATS", 4))
SPAM_SECONDS = _env_int("GARLICBOT_SPAM_SECONDS", 60)

# Staff are told when this many members have the same problem within this time. 0 turns it off.
# 1 is for testing: one member is enough, and staff count too.
OUTAGE_MEMBERS = _env_int("GARLICBOT_OUTAGE_MEMBERS", 5)
OUTAGE_MINUTES = max(1, _env_int("GARLICBOT_OUTAGE_MINUTES", 15))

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
