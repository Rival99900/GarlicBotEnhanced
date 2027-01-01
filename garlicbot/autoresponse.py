"""Editable, owner-managed automatic queue responses."""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from pathlib import Path

import discord
from discord import app_commands

from . import config
from .config import log
from .members import has_priority
from .status import fetch_status, free_blocks, priority_block, status_card
from .ui import SEP, WIKI_LINK, Colors, Link, alert_section, answer_for, card, reply_card

FILE = Path(os.environ.get("GARLICBOT_AUTORESPONSE_FILE", "~/.garlicbot_autoresponse.json")).expanduser()
DEFAULTS = {
    "enabled": True,
    "editor_ids": [],
    "triggers": ["free queue", "free processing", "free decrypt", "decrypt for free",
                 "garlic is down", "garlic down", "garlicsaves is down", "garlicsaves down",
                 "garlic isn't working", "garlicsaves isn't working", "free alternative",
                 "another way to decrypt saves"],
    "title": "GarlicSaves - Queue Notice",
    "message": "The free save queue is paused. Check live stats for reopening. PPR has a separate allowance.",
    "color": "#E67E22",
    "button": "Get Priority",
    "url": config.PRIORITY_URL,
    "cooldown": 30,
    "channel_cooldown": 15,
    "duplicate_cooldown": 60,
    "status_cache_seconds": 10,
    "allowed_channels": [],
    "excluded_channels": [],
    "followup_seconds": 90,
    "context_matching": True,
    "variant2_title": "GarlicSaves - Queue Notice",
    "variant2_message": "The free save queue is paused. Check live stats for reopening. PPR has a separate allowance.",
    "variant2_color": "#E67E22",
    "variant2_button": "Get Priority",
    "variant2_url": config.PRIORITY_URL,
    "variant2_enabled": False,
    "reopening_title": "GarlicSaves - Free Queue",
    "reopening_message": "Check live stats for the free save queue. Priority has its own queue.",
    "reopening_eta": "No ETA yet",
    "payment_title": "GarlicSaves - Free Queue",
    "payment_message": "Check live stats for the free save queue. For payment help, use Account on GarlicSaves.",
    "payment_color": "#5865F2",
    "payment_button": "Live stats",
    "payment_url": config.STATS_PAGE_URL,
    "payment_triggers": ["not available in my country", "payment was declined", "payment declined", "payment method not supported", "unsupported payment method", "cannot afford priority", "can't afford priority"],
    "notice_stats_button": "Live stats",
    "notice_stats_url": config.STATS_PAGE_URL,
    "reopening_color": "#5865F2",
    "reopening_button": "Get Priority",
    "reopening_url": config.PRIORITY_URL,
    "service_triggers": [],
    "priority_triggers": [],
    "priority_title": "👑 GarlicSaves Priority",
    "priority_message": "Get access to the Priority queue for faster save processing.",
    "priority_details": ("⭐ **$5 | Monthly Priority**\n"
                         "✓ 25 GB of private backups. The $5 one-time pass can switch to monthly for $0 today in Account if eligible.\n\n"
                         "👑 **$15 | Four-month Supporter**\n"
                         "✓ 120 days, one payment and 25 GB of private backups\n\n"
                         "👑 **$39.99 | Annual Supporter**\n"
                         "✓ 365 days, one payment and 25 GB of private backups\n\n"
                         "-# 2 active save jobs and 15 API jobs/min, including PPR. See plans for other passes."),
    "priority_color": "#D4AF37",
    "priority_button": "Get Priority",
    "priority_url": config.PRIORITY_URL,
    "queue_title": f"[GarlicSaves]({config.SITE_URL}) is online",
    "queue_message": "",
    "queue_color": "#57F287",
    "queue_button": "Live stats",
    "queue_url": config.STATS_PAGE_URL,
    "queue_priority_button": "Get Priority",
    "queue_priority_url": config.PRIORITY_URL,
    "queue_outage_title": f"[GarlicSaves]({config.SITE_URL}) may be having issues",
    "queue_unreachable_title": f"[GarlicSaves]({config.SITE_URL}) is unreachable",
    "queue_outage_message": "",
    "queue_outage_color": "#FEE75C",
    "queue_unreachable_color": "#ED4245",
    "reopening_triggers": ["when is free going to be back", "when will free reopen", "any eta for the free queue"],
}
_last: dict[tuple[int, int, str], float] = {}
_next_variant = 1
_channel_last = {}
_card_last = {}
_intent_last = {}  # (channel, question) -> last answer
_codes = {}  # (channel, member) -> [(time, error code)]
CODES_AT_ONCE, CODES_SECONDS = 3, 30
_context = {}
_cached_status = None
_status_lock = asyncio.Lock()


def load():
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            # Upgrade untouched legacy card defaults without replacing owner edits.
            legacy = {
                "title": ("GarlicSaves Priority 👑", "Free Queue Temporarily Suspended"),
                "message": ("Free processing is unavailable until further notice.",
                            "Free save processing is unavailable until further notice.\n\n"
                            "Priority processing remains operational.",
                            "The free queue is currently suspended until further notice.\n\n"
                            "Priority users can continue processing saves through GarlicSaves.\n\n"
                            "Priority does not fix network or save errors."),
                "color": ("#ED4245", "#D4AF37"),
                "variant2_title": ("⚠️ Free Access Unavailable",),
                "variant2_message": ("The free queue is paused until further notice. "
                                     "You can still process saves with Priority.",),
                "variant2_color": ("#ED4245",),
                "variant2_button": ("Continue with Priority",),
            }
            if data.get("layout_version") != 2:
                for key, old_values in legacy.items():
                    if data.get(key) in old_values:
                        data[key] = DEFAULTS[key]
                data["layout_version"] = 2
            for field in ("payment_url", "notice_stats_url", "queue_url"):
                if data.get(field) == config.STATUS_URL:  # raw JSON, not a page
                    data[field] = DEFAULTS[field]
            if data.get("reopening_title") == "Free Queue - Reopening":
                data["reopening_title"] = DEFAULTS["reopening_title"]
            if data.get("reopening_message") == ("There is currently no confirmed date for the free queue to return.\n"
                                                  "Priority remains available in the meantime."):
                data["reopening_message"] = DEFAULTS["reopening_message"]
            for field in ("message", "variant2_message"):
                if data.get(field) == "Suspended until further notice":
                    data[field] = DEFAULTS[field]
            if data.get("reopening_message") == ("No ETA yet for the free queue. "
                                                  "You can still process your saves with Priority in the meantime."):
                data["reopening_message"] = DEFAULTS["reopening_message"]
            if data.get("priority_details") in (
                    ("🎟️ **$1 | Single use**\n"
                         "✓ 20 successful API jobs, including PPR\n"
                         "✓ Failed jobs don’t use up your allowance\n\n"
                         "⭐ **$5 | 30 days (Recommended)**\n"
                         "✓ Unlimited successful API jobs\n"
                         "✓ Process 2 save jobs at once\n\n"
                         "❤️ **Support GarlicSaves**\n"
                         "-# 15 API jobs/min, including PPR. Jobs count as operations, not individual saves. "
                         "Priority does not fix network, app or save errors."),
                    ("🎟️ **$1 | Single use**\n"
                         "✓ 20 successful API jobs, including PPR\n"
                         "✓ Failed jobs don’t use up your allowance\n\n"
                         "⭐ **$5 | 30 days (Recommended)**\n"
                         "✓ Unlimited successful API jobs\n"
                         "✓ Process 2 save jobs at once\n"
                         "❤️ **Support GarlicSaves**\n"
                         "-# 15 API jobs/min, including PPR. Jobs count as operations, not individual saves. "
                         "Priority does not fix network, app or save errors."),
                    ("🎟️ **$1 | Single use**\n"
                         "✓ 20 successful API jobs, including PPR\n"
                         "✓ Failed jobs don’t use up your allowance\n\n"
                         "⭐ **$5 | 30 days (Recommended)**\n"
                         "✓ Unlimited successful API jobs\n"
                         "✓ Process 2 save jobs at once\n\n"
                         "❤️ **Support GarlicSaves**\n\n"
                         "-# 15 API jobs/min, including PPR. Jobs count as operations, not individual saves. "
                         "Priority does not fix network, app or save errors."),
                    ("🎟️ **$1 | Single use**\n"
                         "✓ 20 successful API jobs, including PPR\n"
                         "✓ Failed jobs don’t use up your allowance\n\n"
                         "⭐ **$5 | 30 days (Recommended)**\n"
                         "✓ Unlimited successful API jobs\n"
                         "✓ Process 2 save jobs at once\n\n"
                         "🎮 **Supported features**\n"
                         "✓ PS4 & PS5 save processing\n"
                         "✓ Encrypt, decrypt, resign & re-region\n\n"
                         "-# 15 API jobs/min, including PPR. Jobs count as operations, not individual saves. "
                         "Priority does not fix network, app or save errors."),
                    ("🎟️ **$1 | Single use**\n"
                         "✓ 20 successful API jobs, including PPR\n"
                         "✓ Failed jobs don’t use up your allowance\n\n"
                         "⭐ **$5 | 30 days (Recommended)**\n"
                         "✓ Unlimited successful API jobs\n"
                         "✓ Process 2 save jobs at once\n\n"
                         "🎮 **Supported features**\n"
                         "✓ PS4 & PS5 save processing\n"
                         "✓ Encrypt, decrypt, resign & re-region\n"
                         "✓ PPR for supported transfers\n"
                         "✓ Create saves from supported raw files\n\n"
                         "-# 15 API jobs/min, including PPR. Jobs count as operations, not individual saves. "
                         "Priority does not fix network, app or save errors."),
                    ("**$1 · Single use**\n"
                         "• 20 successful API jobs, including PPR\n"
                         "• Failed jobs do not consume your allowance\n\n"
                         "**$5 · 30 days (Recommended)**\n"
                         "• Unlimited successful API jobs\n"
                         "• 2 active save jobs at a time\n\n"
                         "**What you can do**\n"
                         "• PS4 and PS5 save processing\n"
                         "• Encrypt, decrypt, resign and re-region saves\n"
                         "• PPR requests for supported transfers\n"
                         "• Create saves from supported raw files\n\n"
                         "15 API jobs/minute, including PPR. Jobs are API operations, not save counts. "
                         "Priority does not fix client, network or save errors."),
                    "⚡ **Faster queue access**\n⭐ **Dedicated Priority queue**\n❤️ **Support GarlicSaves**",
                    "⚡ **Faster queue access**\n⭐ **Dedicated Priority queue**\n❤️ **Support GarlicSaves**\n\n"
                    "**$1** · 20 successful API jobs\n"
                    "**$5** · Unlimited API jobs for 30 days **(Recommended)**\nRate limits apply.",
                    "**$1 · Single use**\nUp to 20 successful API jobs, including PPR. Non-refundable.\n\n"
                    "**$5 · Unlimited for 30 days (Recommended)**\nSubscription or one-time purchase.\n\n"
                    "• 15 API jobs per minute, including PPR\n"
                    "• Jobs are API operations, not individual saves\n"
                    "• Does not fix network, console or save errors",
            ):
                data["priority_details"] = DEFAULTS["priority_details"]
            if "$10 | 65 days" in data.get("priority_details", "") and "$3 | 24-hour pass" in data["priority_details"]:
                data["priority_details"] = DEFAULTS["priority_details"]
            return {**DEFAULTS, **data}
    except (OSError, ValueError):
        pass
    return dict(DEFAULTS)


def save(data):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=FILE.parent, delete=False) as f:
        path = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
        except BaseException:
            f.close()
            path.unlink(missing_ok=True)
            raise
    try:
        os.replace(path, FILE)
    finally:
        path.unlink(missing_ok=True)


def primary_owner():
    # The primary owner is configured by the deployment, not by the editor list.
    raw = os.environ.get("GARLICBOT_PRIMARY_OWNER_ID", "").strip()
    if not raw:
        raw = os.environ.get("GT_DIAGNOSTICS_OWNER_IDS", "").split(",")[0].strip()
    return int(raw) if re.fullmatch(r"[1-9][0-9]{16,19}", raw) else None


def editor_authorized(interaction, actor=None, owner_only=False):
    owner = primary_owner()
    if interaction.guild is not None:
        return False
    user = interaction.user.id
    if actor is not None and user != actor:
        return False
    return user == owner or (not owner_only and user in load().get("editor_ids", []))


def change_access(user_id, add):
    owner = primary_owner()
    if owner is None or not re.fullmatch(r"[1-9][0-9]{16,19}", user_id.strip()):
        raise ValueError("Enter a valid Discord user ID.")
    user = int(user_id)
    if user == owner:
        raise ValueError("The primary owner cannot be added or removed.")
    settings = load()
    editors = list(settings.get("editor_ids", []))
    if add and user not in editors:
        if len(editors) >= 100:
            raise ValueError("Maximum of 100 editors.")
        editors.append(user)
    elif not add:
        editors = [item for item in editors if item != user]
    settings["editor_ids"] = editors
    save(settings)


def normalize(text):
    return " ".join(re.findall(r"[\w']+", text.casefold().replace("’", "'")))


def payment_limited(text, phrases=None):
    value = normalize(text)
    phrases = DEFAULTS["payment_triggers"] if phrases is None else phrases
    return (any(normalize(p) and (" " + normalize(p) + " ") in (" " + value + " ") for p in phrases)
            or bool(re.search(r"\b(?:can'?t|cannot|cant|unable to|don'?t have|do not have)\s+(?:buy|pay|afford|purchase|upgrade|a supported payment method)\b", value)
                    and re.search(r"\b(?:priority|free|queue|country|payment|garlicsaves|garlic|card)\b", value)))


def free_help_requested(value, text):
    """Require a request or a concise availability report, not just queue words."""
    value = value.strip()
    if re.search(r"\b(?:basically|reminds me of|is like|looks like|feels like|compared to|just a joke|free can be|rename|name it|call it)\b", value):
        return False
    if re.fullmatch(r"free(?: queue| processing| decrypt| alternative)?", value):
        return True
    if re.search(r"\b(?:when|eta|how long|what date|what time|any update)\b", value):
        return True
    if re.search(r"^(?:(?:hey|bro|yo|please|guys)\s+)*(?:is|are|can|could|does|do|how|where|why|will|would|any|what)\b", value):
        return True
    if re.search(r"\bfree(?: queue| processing)?\s+(?:(?:is|still|is still)\s+)?(?:down|offline|closed|suspended|unavailable|not working|isn't working|doesn't work|dont work|don't work)\b", value):
        return True
    return "?" in text and bool(re.search(r"\b(?:available|open|back|working|decrypt|process|access|queue)\b", value))


def match_key(text, triggers, context_matching=True, reopening_triggers=None, service_triggers=(), priority_triggers=(), payment_triggers=None):
    normalized = " " + normalize(text) + " "
    if normalized.strip() == "free queue":
        return None
    # Refund and billing discussions need staff assistance, not sales cards.
    if re.search(r"\b(?:refund\w*|chargeback\w*|pirate a paid service|paid cooldown|paid coldown)\b", normalized):
        return None
    if re.search(r"\b(?:for everyone asking|people asking|stop asking|instead of asking|keep asking|everyone asking)\b", normalized):
        return None
    if re.search(r"\b(?:bring back|open the queue|ban gta saves)\b", normalized) and "?" not in text:
        return None
    # Speculation and answers in ongoing queue discussions are not support requests.
    if re.search(r"^\s*(?:idk|i don'?t know|i dunno|not sure|i think|i guess|probably)\b", normalized) and "?" not in text:
        return None
    # Demands to reopen free access are not availability questions.
    if re.search(r"\b(?:open|reopen|bring)\s+(?:the\s+)?free(?:\s+queue)?\s+(?:back(?:\s+up)?|up|again)\b", normalized):
        if not re.search(r"\b(?:when|why|how long|eta|what time|what date|any update|can you|could you|will you)\b", normalized):
            return None
    if payment_limited(text, payment_triggers):
        if re.search(r"\b(?:free|queue|when|eta|working|back)\b", normalized):
            return "payment"
        return None
    if context_matching:
        normalized = re.sub(r"\b(?:que|queu)\b", "queue", normalized)
        normalized = re.sub(r"\bpriority q\b", "priority queue", normalized)
        normalized = re.sub(r"\bhow (?:tf|the hell|the fuck)\b", "how", normalized)
        normalized = re.sub(r"\b(?:priorty|prioriy|prior|prio)\b", "priority", normalized)
        normalized = re.sub(r"\bgarlicsave\b", "garlicsaves", normalized)
        normalized = re.sub(r"\btmr\b", "tomorrow", normalized)
        if (re.search(r"^\s*(?:(?:hey|bro|yo|please|guys)\s+)*(?:is|are|does|can|will)\b", normalized)
                and re.search(r"\bpriority(?: queue)?\b", normalized)
                and re.search(r"\b(?:suspended|closed|down|offline|available|working|open|disabled|unavailable|still work)\b", normalized)):
            return "priority_status"
        if re.fullmatch(r"\s*(?:(?:hey|yo|bro|pls|plz|please)\s+)*(?:priority(?: queue)? (?:link|url)|(?:link|url) (?:for |to )?priority(?: queue)?)(?:\s+(?:pls|plz|please))?\s*", normalized):
            return "priority"
        purchase_question = re.search(r"^\s*(?:(?:hey|bro|yo|please|guys)\s+)*(?:how|where|can i|link)\b", normalized)
        if purchase_question and (
                re.search(r"\b(?:upgrade|buy|pay|purchase|get)\b", normalized)
                and (re.search(r"(?:\$\s*5\b|\b5\s*\$|\b5\s+dollars?\b)", text, re.I)
                     or re.search(r"\b(?:paid queue|fast access|paid access)\b", normalized))
                or re.search(r"\bskip (?:the )?free queue\b", normalized)):
            return "priority"
        if (re.search(r"^\s*(?:(?:hey|bro|yo|please|guys)\s+)*(?:how|where|can i|link)\b", normalized)
                # The buying word must be about Priority itself, not just in the same sentence.
                and re.search(r"\b(?:buy|get|pay for|purchase)\s+(?:(?!my\b)\w+\s+){0,3}(?:priority|queue bypass)\b"
                              r"|\b(?:link|url)\s+(?:\w+\s+){0,3}(?:priority|queue bypass)\b"
                              r"|\b(?:priority|queue bypass)\s+(?:queue\s+)?(?:link|url)\b", normalized)
                and not re.search(r"\b(?:mail|shipping|delivery)\b", normalized)):
            return "priority"
        if "?" not in text and re.search(r"^\s*(?:it|that)\s+(?:won't|wont|will not|will never)\b", normalized):
            return None
        if (re.search(r"^\s*(?:is|will|does|can)\b", normalized)
                and re.search(r"\bfree(?: queue)?\b", normalized)
                and re.search(r"\b(?:reopen(?:ing|ed|s)?|re open(?:ing)?|open(?:ing)?|com(?:e|ing) back)\b", normalized)
                and re.search(r"\b(?:today|tomorrow|tonight|soon|this week)\b", normalized)):
            return "reopening"
        if re.search(r"\b(?:been encrypting|been decrypting|been resigning)\b", normalized) and re.search(
                r"\b(?:what's going on|whats going on|why|stuck|minutes|mins)\b", normalized):
            return "service"
    for intent, phrases in (("service", service_triggers), ("priority", priority_triggers)):
        if any(normalize(t) and (" " + normalize(t) + " ") in normalized for t in phrases):
            return intent
    if reopening_triggers is None:
        reopening_triggers = DEFAULTS["reopening_triggers"] if context_matching else []
    if any(normalize(t) and (" " + normalize(t) + " ") in normalized for t in reopening_triggers):
        return "reopening"
    if context_matching:
        if re.fullmatch(r"(?:any )?eta (?:for |on )?(?:the )?free(?: queue)?|free(?: queue)? eta", normalized.strip()):
            return "reopening"
        if (re.search(r"\bfree\b", normalized)
                and re.search(r"\b(?:when|eta|how long|what date|what time|any update)\b", normalized)
                and re.search(r"\b(?:back|return|reopen|open|available|up|queue|resume|working)\b", normalized)
                and not re.search(r"\b(?:free games?|free nitro|free giveaway|free shipping)\b", normalized)):
            return "reopening"
        operations = re.search(
            r"\b(?:resign(?:e|ing|ed)?|re sign|encrypt(?:ion|ing|ed)?|decrypt(?:ion|ing|ed)?|"
            r"save processing|save garage|adding saves?|uploading saves?|signing saves?)\b", normalized)
        unavailable = re.search(
            r"\b(?:down|downed|offline|unavailable|not working|isn't working|doesn't work|"
            r"not available|disabled|back up|working again)\b", normalized)
        if operations and unavailable:
            return "service"
        # Save Garage is another project: who has access to it is not a question about this queue.
        if re.search(r"\bsave garage\b", normalized) and not unavailable:
            return None
        if re.search(r"\b(?:without priority|without paying|no priority|non priority)\b", normalized) and (
                operations or re.search(r"\b(?:saves?|process|processing|work|working)\b", normalized)):
            return "free"
        if re.search(r"\b(?:garlic|garlicsaves|garlic saves)\b", normalized) and re.search(
                r"\b(?:down|downed|offline|not working|isn't working|back up|unavailable)\b", normalized):
            return "service"
        if free_help_requested(normalized, text) and re.search(r"\bfree\b", normalized) and re.search(
                r"\b(?:queue|processing|decrypt|decrypting|back up|back|available|working again|"
                r"open again|reopen|closed|suspended|alternative|up)\b", normalized):
            # Avoid unrelated free products, giveaways and other casual conversation.
            if not re.search(r"\b(?:free games?|free nitro|free giveaway|free shipping)\b", normalized):
                return "free"
        if re.search(r"\b(?:another|alternative|other)\b", normalized) and re.search(
                r"\b(?:decrypt|decrypting|resign|resigning)\b", normalized):
            return "alternative"
    for trigger in triggers:
        phrase = normalize(trigger)
        if phrase and (" " + phrase + " ") in normalized:
            if phrase in DEFAULTS["triggers"] and "free" in phrase.split() and not free_help_requested(normalized, text):
                continue
            return "phrase:" + phrase
    return None


def matches(text, triggers, context_matching=True):
    return match_key(text, triggers, context_matching) is not None


def linked_title(title, url):
    return title.replace("GarlicSaves", f"[GarlicSaves]({url})", 1) if "GarlicSaves" in title else title


def count_label(stats, key):
    value = stats.get(key)
    return str(value) if type(value) is int and value >= 0 else "Unknown"


def response_card(settings, variant=1, stats=None):
    prefix = "variant2_" if variant == 2 else ""
    stats = {**(stats or {}), "free_queue_closed": True}
    return card(linked_title(settings[prefix + "title"], settings[prefix + "url"]),
                *free_blocks(stats), priority_block(stats),
                SEP, settings[prefix + "message"].replace("\n\n", "\n"),
                color=int(settings[prefix + "color"][1:], 16),
                links=[Link(settings["notice_stats_button"], settings["notice_stats_url"], "📊"),
                       Link(settings[prefix + "button"], settings[prefix + "url"], "⚡"), WIKI_LINK])


def reopening_card(settings):
    summary = f"🕒 **Reopening:** {settings['reopening_eta']}\n⭐ **Priority:** Available"
    return card(linked_title(settings["reopening_title"], settings["reopening_url"]), alert_section("### 🔴 Free queue\n**Paused**"), summary,
                settings["reopening_message"], color=int(settings["reopening_color"][1:], 16),
                links=[Link(settings["reopening_button"], settings["reopening_url"], "⚡"), WIKI_LINK])


def priority_availability_card(result):
    stats = result.stats if result.ok else {}
    closed = stats.get("priority_queue_closed")
    free = stats.get("free_queue_closed")
    if closed is True:
        priority = "🔴 **Priority queue:** Suspended"
        message = "Priority processing is currently suspended."
        color = Colors.WARN
    elif closed is False:
        priority = "🟢 **Priority queue:** Open"
        message = ("Only the free queue is suspended. Priority users can still submit jobs."
                   if free is True else "Priority users can submit jobs.")
        color = 0x57F287
    else:
        priority = "🟡 **Priority queue:** Unconfirmed"
        message = ("The free queue is paused separately from Priority. Check live stats for updates."
                   if result.ok else "Unable to reach live stats. Try again shortly.")
        color = Colors.WARN
    free_label = ("🔴 **Free queue:** Paused" if free is True else
                  "🟢 **Free queue:** Open" if free is False else "⚪ **Free queue:** Unconfirmed")
    metrics = (f"⭐ **Priority jobs queued:** {count_label(stats, 'priority_queued')}\n"
               f"**Workers:** {count_label(stats, 'workers_online')} · **Users:** {count_label(stats, 'online_now')}")
    return card("GarlicSaves - Priority Queue", priority + "\n" + free_label,
                metrics, message, color=color, links=[Link("Live stats", config.STATS_PAGE_URL, "📊")])


def payment_card(settings, result=None):
    if result is None or (result.ok and result.stats.get("free_queue_closed") is True):
        summary = "🔴 **Status:** Paused\n" + f"🕒 **Reopening:** {settings['reopening_eta']}"
        message = settings["payment_message"]
    elif result.ok and result.stats.get("free_queue_closed") is False:
        summary = "🟢 **Status:** Open"
        message = "Free queue access is currently open."
    else:
        summary = "⚠️ **Status:** Unconfirmed"
        message = "Free queue availability could not be confirmed. Check live stats for updates."
    return card(settings["payment_title"], summary, message,
                color=int(settings["payment_color"][1:], 16),
                links=[Link(settings["payment_button"], settings["payment_url"], "📊")])


def next_response(settings, stats):
    global _next_variant
    variant = _next_variant if settings["variant2_enabled"] else 1
    _next_variant = 2 if variant == 1 else 1
    return response_card(settings, variant, stats)


async def cached_status(settings):
    global _cached_status
    async with _status_lock:
        now = time.monotonic()
        if _cached_status is not None and now - _cached_status[0] < settings["status_cache_seconds"]:
            return _cached_status[1]
        result = await fetch_status()
        _cached_status = (time.monotonic(), result)
        return result


def about_queue(text) -> bool:
    """Is this a question the live queue numbers answer?"""
    settings = load()
    intent = match_key(text, settings["triggers"], settings["context_matching"], settings["reopening_triggers"],
                       settings["service_triggers"], settings["priority_triggers"], settings["payment_triggers"])
    return bool(settings["enabled"] and intent and intent not in ("priority", "payment", "alternative"))


def channel_allowed(message, settings):
    channel = message.channel.id
    parent = getattr(message.channel, "parent_id", None)
    ids = {channel, parent}
    return (not ids.intersection(settings["excluded_channels"])
            and (not settings["allowed_channels"] or bool(ids.intersection(settings["allowed_channels"]))))


def followup_intent(text, previous):
    value = normalize(text)
    if previous and re.fullmatch(r"(?:where (?:do|can) i (?:pay|buy|get it)(?: ion see it)?|where you buy it at(?: ion see it)?)", value):
        return "priority"
    if previous in ("service", "free", "reopening") and re.fullmatch(
            r"(?:why (?:is it )?down|is there a chance it gets fixed (?:tmr|tomorrow|today)(?: or today)?|when (?:will it|is it going to) (?:be fixed|come back))", value):
        return "reopening" if previous in ("free", "reopening") else "service"
    return None


async def respond(message, text):
    settings = load()
    if not settings["enabled"] or not channel_allowed(message, settings):
        return False
    intent = match_key(text, settings["triggers"], settings["context_matching"], settings["reopening_triggers"],
                       settings["service_triggers"], settings["priority_triggers"], settings["payment_triggers"])
    now = time.monotonic()
    channel = message.channel.id
    actor = (channel, message.author.id)
    previous = _context.get(actor)
    if intent is None and not payment_limited(text, settings["payment_triggers"]) and settings["context_matching"] and previous and now - previous[0] < settings["followup_seconds"]:
        intent = followup_intent(text, previous[1])
    if intent is None:
        return False
    if has_priority(message.author) and intent == "priority":
        return False  # no sales card for them; if they mentioned the bot, it helps instead
    _context[actor] = (now, intent)
    key = (*actor, intent)
    for cache in (_last, _channel_last, _card_last, _intent_last):
        for old in list(cache):
            if now - cache[old] > 3600:
                del cache[old]
    for old in list(_context):
        if now - _context[old][0] > 3600:
            del _context[old]
    if (now - _last.get(key, float("-inf")) < settings["cooldown"]
            or now - _channel_last.get(channel, float("-inf")) < settings["channel_cooldown"]):
        recent = max(settings["cooldown"], settings["duplicate_cooldown"])
        if now - _intent_last.get((channel, intent), float("-inf")) < recent:
            await point_up(message)
            return True
        return False  # another card was just sent here: a mention still gets its own answer
    _last[key] = now
    _intent_last[(channel, intent)] = now
    _channel_last[channel] = now
    if intent == "priority":
        from .support import priority_card

        await send_once(message, priority_card(), "priority", settings, now)
        return True
    result = await cached_status(settings)
    if intent == "priority_status":
        await send_once(message, priority_availability_card(result), "priority_status", settings, now)
    elif intent == "payment":
        await send_once(message, payment_card(settings, result), "payment", settings, now)
    elif has_priority(message.author):
        await send_once(message, status_card(result, show_priority=False), "status", settings, now)
    elif result.ok and result.stats.get("free_queue_closed") is True:
        view = (status_card(result) if intent == "service" else reopening_card(settings)
                if intent == "reopening" else next_response(settings, result.stats))
        await send_once(message, view, intent if intent in ("service", "reopening") else "free", settings, now)
    elif result.ok and result.stats.get("free_queue_closed") is not False:
        await send_once(message, card("Queue status unavailable",
                                       "GarlicSaves responded, but free queue availability could not be confirmed.",
                                       color=Colors.WARN, links=[Link("Live stats", config.STATS_PAGE_URL)]),
                         "unknown", settings, now)
    else:
        await send_once(message, status_card(result), "status", settings, now)
    return True


async def point_up(message, emoji="👆"):
    """The answer is just above: a 👆 instead of the same card again."""
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException as exc:
        log.warning("could not react with %s: %s", emoji, exc)


async def may_explain_code(message, code) -> bool:
    """Error codes: the same one once, and a few different ones in a row. More gets a reaction, not a card."""
    now = time.monotonic()
    code = (code, *(user.id for user in answer_for.get()[0]))  # the same code for somebody else is a new answer
    for key in [key for key, seen in _codes.items() if now - seen[-1][0] >= CODES_SECONDS]:
        del _codes[key]
    seen = [(when, old) for when, old in _codes.get((message.channel.id, message.author.id), ()) if now - when < CODES_SECONDS]
    if any(old == code for _, old in seen):
        await point_up(message)
        return False
    if len(seen) >= CODES_AT_ONCE:
        await point_up(message, "⏳")
        return False
    _codes[(message.channel.id, message.author.id)] = [*seen, (now, code)]
    return True


async def send_once(message, view, kind, settings, now):
    """One card of a kind per channel in a while, whoever asks. Later questions get a 👆 to the card above."""
    key = (message.channel.id, "free_availability" if kind in ("free", "reopening") else kind)
    if now - _card_last.get(key, float("-inf")) < settings["duplicate_cooldown"]:
        await point_up(message)
        return
    _card_last[key] = now
    await reply_card(message, view)


def edit_setting(field, value):
    settings = load()
    value = value.strip()
    base_field = field.removeprefix("variant2_").removeprefix("reopening_").removeprefix("priority_").removeprefix("queue_").removeprefix("payment_")
    if field in ("queue_priority_button", "queue_priority_url", "queue_outage_title", "queue_unreachable_title",
                 "queue_outage_message", "queue_outage_color", "queue_unreachable_color"):
        base_field = field.rsplit("_", 1)[-1]
    if field in ("notice_stats_button", "notice_stats_url"):
        base_field = field.rsplit("_", 1)[-1]
    if field == "reopening_eta":
        base_field = "message"
    if field not in DEFAULTS or field == "editor_ids":
        raise ValueError()
    if field.startswith("variant2_") and base_field not in ("title", "message", "color", "button", "url", "enabled"):
        raise ValueError()
    if field.startswith("reopening_") and base_field not in ("title", "message", "color", "button", "url", "triggers"):
        raise ValueError()
    if field in ("triggers", "reopening_triggers", "service_triggers", "priority_triggers", "payment_triggers"):
        phrases = list(dict.fromkeys(t.strip() for t in value.split(",") if t.strip()))
        if len(phrases) > 50 or any(len(t) > 120 or not normalize(t) for t in phrases):
            raise ValueError()
        settings[field] = phrases
    elif base_field == "color":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError()
        settings[field] = value
    elif field in ("cooldown", "channel_cooldown", "duplicate_cooldown", "status_cache_seconds", "followup_seconds"):
        seconds = int(value)
        if not 0 <= seconds <= 3600:
            raise ValueError()
        settings[field] = seconds
    elif field in ("allowed_channels", "excluded_channels"):
        ids = [item.strip() for item in value.split(",") if item.strip()]
        if len(ids) > 100 or any(not re.fullmatch(r"[1-9][0-9]{16,19}", item) for item in ids):
            raise ValueError()
        settings[field] = list(dict.fromkeys(map(int, ids)))
    elif base_field in ("enabled", "context_matching"):
        if value.lower() not in ("true", "false"):
            raise ValueError()
        settings[field] = value.lower() == "true"
    elif base_field in ("title", "message", "button", "url", "details"):
        limits = {"title": 200, "message": 3000, "button": 80, "url": 512, "details": 3000}
        if not (0 if base_field in ("message", "details") and field.startswith(("queue_", "priority_")) else 1) <= len(value) <= limits[base_field]:
            raise ValueError()
        if base_field == "url" and not re.fullmatch(r"https://[^\s]+", value):
            raise ValueError()
        settings[field] = value
    else:
        raise ValueError()
    save(settings)


def reset_setting(field):
    if field not in DEFAULTS or field == "editor_ids":
        raise ValueError("Unknown setting.")
    settings = load()
    settings[field] = DEFAULTS[field]
    save(settings)


def register(bot):
    group = app_commands.Group(name="autoresponse", description="Manage automatic queue responses")

    async def check(interaction):
        if editor_authorized(interaction):
            return True
        await interaction.response.send_message("Not authorized.", ephemeral=True)
        return False

    async def open_editor(interaction: discord.Interaction):
        if await check(interaction):
            from .response_editor import EditorView

            await interaction.response.send_message("Choose a card or setting to edit.",
                                                    view=EditorView(interaction.user.id), ephemeral=True)

    @group.command(name="manage", description="Open the private card editor")
    async def manage(interaction: discord.Interaction):
        await open_editor(interaction)

    @bot.tree.command(name="cards", description="Open the private card and trigger editor")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=False, dms=True, private_channels=True)
    async def cards(interaction: discord.Interaction):
        await open_editor(interaction)

    @group.command(name="access", description="Manage card editor access by Discord user ID")
    async def access(interaction: discord.Interaction, action: str = "list", user_id: str = ""):
        if not editor_authorized(interaction, owner_only=True):
            await interaction.response.send_message("Only the primary owner can manage access.", ephemeral=True)
            return
        if action == "list":
            ids = [primary_owner(), *load().get("editor_ids", [])]
            await interaction.response.send_message("Owner and editors: " + ", ".join(map(str, ids)),
                                                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            if action not in ("add", "remove"):
                raise ValueError("Use add, remove or list.")
            change_access(user_id, action == "add")
        except (OSError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        config.log.info("Card editor access %s by %s", action, interaction.user.id)
        await interaction.response.send_message("Access updated.", ephemeral=True)

    @group.command(name="edit", description="Change the automatic response settings")
    async def edit(interaction: discord.Interaction, field: str, value: str):
        if not await check(interaction):
            return
        try:
            edit_setting(field, value)
        except (OSError, ValueError):
            await interaction.response.send_message("Invalid setting or unable to save.", ephemeral=True)
            return
        config.log.info("autoresponse setting %s edited by %s", field, interaction.user.id)
        await interaction.response.send_message("Saved.", ephemeral=True)

    @group.command(name="preview", description="Preview the saved automatic response")
    async def preview(interaction: discord.Interaction, variant: app_commands.Range[int, 1, 6] = 1):
        if await check(interaction):
            if variant == 6:
                view = payment_card(load())
            elif variant == 4:
                from .support import priority_card

                view = priority_card()
            elif variant == 5:
                await interaction.response.defer(ephemeral=True)
                await interaction.followup.send(view=status_card(await fetch_status()), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
                return
            else:
                view = reopening_card(load()) if variant == 3 else response_card(load(), variant)
            await interaction.response.send_message(view=view, ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="reset", description="Reset one editable setting to its default")
    async def reset(interaction: discord.Interaction, field: str):
        if not await check(interaction):
            return
        try:
            reset_setting(field)
        except (OSError, ValueError):
            await interaction.response.send_message("Unknown setting or unable to save.", ephemeral=True)
            return
        await interaction.response.send_message("Reset.", ephemeral=True)

    @group.command(name="test", description="Test a trigger without sending a public reply")
    async def test(interaction: discord.Interaction, message: str):
        if await check(interaction):
            settings = load()
            intent = match_key(message, settings["triggers"], settings["context_matching"], settings["reopening_triggers"],
                       settings["service_triggers"], settings["priority_triggers"], settings["payment_triggers"])
            result = f"Trigger matched: {intent}" if settings["enabled"] and intent else "No active match."
            await interaction.response.send_message(result,
                                                    ephemeral=True)

    @group.command(name="list", description="Show current automatic response settings")
    async def show(interaction: discord.Interaction):
        await open_editor(interaction)

    app_commands.allowed_installs(guilds=True, users=True)(group)
    app_commands.allowed_contexts(guilds=False, dms=True, private_channels=True)(group)
    bot.tree.add_command(group)
