"""Moderation actions for deterministic rules and AI verdicts.

Actions: delete, mute_5m / mute_30m / mute_1h, ban, rename. The member gets a
DM card, the mod-log gets a card with what happened, including any action the
bot could not carry out (missing permission, Discord error).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import discord

from . import ai, config
from .config import MUTE_DURATIONS, MUTE_LABELS, log
from .prompts import MODERATION_PROMPT
from .ui import LOG_FOOTER, SEP, Colors, card, escape, fields, send_card, with_footer

ACTION_STYLE = {
    "delete": ("🗑️ Deleted", Colors.INFO),
    "mute_5m": ("🔇 Muted 5m", Colors.ORANGE),
    "mute_30m": ("🔇 Muted 30m", Colors.ERROR),
    "mute_1h": ("🔇 Muted 1h", Colors.DARK_RED),
    "ban": ("🔨 Banned", 0x23272A),
    "rename": ("✏️ Renamed", Colors.PURPLE),
}
NEAR_MISS_WORDS = ("violation", "flag", "rude", "hostile", "borderline", "considered", "close")
JSON_OBJECT_RE = re.compile(r'\{[^{}]*"flag"[^{}]*\}')
PRIORITY_BEGGING_RES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"^\s*free\s+prio(?:rity)?\s*[.!?🙏]*$",
    r"\b(?:give|gift|buy|donate|slide)\s+(?:me|us)\s+(?:a\s+)?(?:free\s+)?prio(?:rity)?(?:\s+key)?\b",
    r"\bhook\s+(?:me|us)\s+up\s+with\s+(?:a\s+)?(?:free\s+)?prio(?:rity)?(?:\s+key)?\b",
    r"\b(?:can|could)\s+(?:i|u|someone|somebody|anyone|anybody)\s+(?:get|have|receive)\s+(?:some\s+)?free\s+prio(?:rity)?\b",
    r"\b(?:can|could)\s+(?:i|u|someone|somebody|anyone|anybody)\s+(?:get|have|receive)\s+(?:some\s+)?prio(?:rity)?\s+for\s+free\b",
    r"\bfree\s+prio(?:rity)?\s+(?:please|pls|plz|🙏)",
    r"\b(?:please|pls|plz)\s+(?:can\s+)?(?:give\s+me\s+|get\s+me\s+)?free\s+prio(?:rity)?\b",
    r"\bprio(?:rity)?\s+for\s+free\s+(?:please|pls|plz)\b",
    r"\bi\s+(?:want|need)\s+free\s+prio(?:rity)?\b",
    r"\bi\s+(?:only\s+)?(?:want|need)\s+(?:a\s+)?prio(?:rity)?\s+key\b",
))


FREE_QUEUE_BEGGING_RES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"^\s*(?:reopen|open|bring\s+back)\s+(?:the\s+)?free\s+queue(?:\s+(?:now|again))?\s*[.!]?$",
    r"\b(?:please|pls|plz)\s+(?:reopen|open|bring\s+back)\s+(?:the\s+)?free\s+queue\b",
    r"\b(?:reopen|open|bring\s+back)\s+(?:the\s+)?free\s+queue\s+(?:please|pls|plz)\b",
    r"\b(?:can|could)\s+(?:you|u|you\s+guys)\s+(?:please\s+)?(?:reopen|open|bring\s+back)\s+(?:the\s+)?free\s+queue\b",
    r"\b(?:let|allow)\s+(?:me|us)\s+(?:use|have)\s+(?:the\s+)?free\s+queue\s+again\b",
    r"\b(?:give|bring)\s+us\s+(?:the\s+)?free\s+queue\s+back\b",
    r"\bwe\s+(?:want|need)\s+(?:the\s+)?free\s+queue\s+back\b",
    r"\b(?:give|gift|slide|send)\s+(?:me|us)\s+(?:the\s+)?free\s+queue\b",
    r"\b(?:can|could)\s+(?:i|u)\s+(?:get|have)\s+(?:the\s+)?free\s+queue\b",
    r"\b(?:please|pls|plz)\s+(?:can\s+)?(?:have\s+|get\s+)?free\s+queue\b",
    r"\bfree\s+queue\s+(?:please|pls|plz|🙏)",
    r"\bi\s+(?:want|need)\s+(?:the\s+)?free\s+queue\b",
))


def is_priority_begging(text: str) -> bool:
    normalized = " ".join(text.split())
    return any(pattern.search(normalized) for pattern in PRIORITY_BEGGING_RES)


def is_free_queue_begging(text: str) -> bool:
    normalized = " ".join(text.split())
    return any(pattern.search(normalized) for pattern in FREE_QUEUE_BEGGING_RES)


def parse_verdict(raw: str | None) -> dict:
    """The AI answer as {"flag", "reason", "action", "_thinking"}. Never raises."""
    if not raw:
        return {"flag": False, "reason": "err: no response", "_thinking": ""}
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.M)
    cleaned = re.sub(r"```\s*$", "", cleaned, flags=re.M).strip()
    thinking = ""
    try:
        match = JSON_OBJECT_RE.search(cleaned)
        if match:
            thinking = cleaned[:match.start()].strip()
            verdict = json.loads(match.group())
        else:
            verdict = json.loads(cleaned)
    except ValueError as exc:
        log.warning("moderation JSON parse err: %s | raw: %s", exc, raw[:200])
        return {"flag": False, "reason": "parse err", "_thinking": raw[:500]}
    if not isinstance(verdict, dict):
        return {"flag": False, "reason": "parse err", "_thinking": raw[:500]}
    verdict["_thinking"] = thinking
    return verdict


async def check(text: str) -> dict:
    return parse_verdict(await ai.ask(MODERATION_PROMPT + text, allow_ollama=False, lane="background"))


def is_near_miss(thinking: str) -> bool:
    lowered = thinking.lower()
    return any(word in lowered for word in NEAR_MISS_WORDS)


# Cards --------------------------------------------------------------------

def mod_log_card(action: str, member, channel: str, reason: str, text: str,
                 thinking: str = "", problems: list[str] | None = None):
    title, color = ACTION_STYLE.get(action, (f"🔴 {action}", Colors.MUTED))
    blocks = [
        fields([("User", member.mention), ("Channel", channel)], per_line=2),
        f"**Reason:** {escape(reason)}",
        SEP,
        f"**Message**\n{escape(text[:1000])}",
    ]
    if thinking:
        blocks += [SEP, f"**Thinking**\n{escape(thinking[:1000])}"]
    if problems:
        blocks += [SEP, "⚠️ " + "\n⚠️ ".join(problems)]
    return card(title, *blocks, color=color)


def near_miss_card(member, channel: str, text: str, thinking: str):
    return card(
        "🟡 Considered but allowed",
        fields([("User", member.mention), ("Channel", channel)], per_line=2),
        SEP,
        f"**Message**\n{escape(text[:1000])}",
        f"**Thinking**\n{escape(thinking[:1000])}",
        color=Colors.WARN,
    )


def member_notice_card(action: str, reason: str, channel_name: str, message_removed: bool = True):
    """What the member receives by DM."""
    reason_line = f"**Reason:** {escape(reason)}"
    appeal = "If you think this was a mistake, contact a server admin."
    if action == "rename":
        return card("Your nickname was changed",
                    "It went against the server rules.", reason_line, SEP, appeal, color=Colors.PURPLE)
    if action == "ban":
        return card("You have been banned from the server", reason_line, color=0x23272A)
    label = MUTE_LABELS.get(action)
    title = "Your message was removed" if message_removed else "You have been muted"
    detail = (f"Your message in **#{escape(channel_name)}** was removed and you've been muted for **{label}**."
              if message_removed else f"You've been muted in **#{escape(channel_name)}** for **{label}**.")
    return card(title, detail, reason_line, SEP, appeal, color=Colors.ORANGE)


# Actions ------------------------------------------------------------------

@dataclass
class Outcome:
    action: str
    problems: list[str] = field(default_factory=list)


async def _try(problems: list[str], what: str, operation) -> bool:
    try:
        await operation
        return True
    except discord.Forbidden:
        problems.append(f"Couldn't {what}: missing permission.")
    except discord.HTTPException as exc:
        problems.append(f"Couldn't {what}: Discord error {exc.status}.")
    return False


async def _dm(member, view) -> None:
    try:
        await member.send(view=with_footer(view, LOG_FOOTER))
    except discord.HTTPException:
        pass  # DMs closed: nothing else to do


async def apply(message: discord.Message, verdict: dict, remove_message: bool = True) -> Outcome:
    """Apply the punishment and optionally delete the message. Every failure is recorded."""
    member = message.author
    reason = str(verdict.get("reason") or "rule violation")[:500]
    action = verdict.get("action", "delete")
    outcome = Outcome(action)
    problems = outcome.problems

    if remove_message and await _try(problems, "delete the message", message.delete()):
        log.info("  deleted message")

    if not isinstance(member, discord.Member):
        return outcome

    if action == "rename":
        if await _try(problems, "rename the member", member.edit(nick="reformed", reason=reason)):
            log.info("  renamed %s to 'reformed'", member.display_name)
        await _dm(member, member_notice_card(action, reason, message.channel.name))
    elif action == "ban":
        await _dm(member, member_notice_card(action, reason, message.channel.name))
        if await _try(problems, "ban the member", member.ban(reason=reason, delete_message_seconds=86400)):
            log.info("  BANNED %s: %s", member.display_name, reason)
    elif action in MUTE_DURATIONS:
        if await _try(problems, "time out the member",
                      member.timeout(MUTE_DURATIONS[action], reason=reason)):
            log.info("  muted %s for %s", member.display_name, MUTE_LABELS[action])
        await _dm(member, member_notice_card(action, reason, message.channel.name, remove_message))
    # "delete" or an unknown action: the message is already gone when removal was requested.

    for problem in problems:
        log.warning("  %s", problem)
    return outcome


async def apply_to_member(member: discord.Member, action: str, reason: str,
                          channel_name: str) -> Outcome:
    """Time out a member who is not the author of the triggering message.

    apply() punishes message.author, which is the right thing for a message the
    bot judged itself. A request from another bot names someone else, so the
    member is passed in directly.

    Only mutes are accepted. A requesting bot must not be able to ask for a ban,
    whatever it sends.
    """
    outcome = Outcome(action)
    if action not in MUTE_DURATIONS:
        outcome.problems.append(f"Refused {action!r}: only mutes can be requested.")
        log.warning("  %s", outcome.problems[-1])
        return outcome

    if await _try(outcome.problems, "time out the member",
                  member.timeout(MUTE_DURATIONS[action], reason=reason)):
        log.info("  muted %s for %s (requested)", member.display_name, MUTE_LABELS[action])
    await _dm(member, member_notice_card(action, reason, channel_name, False))

    for problem in outcome.problems:
        log.warning("  %s", problem)
    return outcome


async def post_mod_log(log_channel, view) -> None:
    if log_channel is None:
        return
    try:
        await send_card(log_channel, with_footer(view, LOG_FOOTER))
    except discord.HTTPException as exc:
        log.warning("  mod-log post failed: %s", exc)


def channel_label(channel) -> str:
    """A clickable channel mention when Discord gives one, else #name."""
    mention = getattr(channel, "mention", None)
    return mention if isinstance(mention, str) else f"#{getattr(channel, 'name', '?')}"


def staff_channel(guild, name):
    """Fail closed on ambiguous names, public access and non-staff grants."""
    matches = [c for c in getattr(guild, "text_channels", ()) if c.name == name]
    if len(matches) != 1:
        return None
    channel = matches[0]
    default = channel.guild.default_role
    if channel.overwrites_for(default).view_channel is not False:
        return None
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is not True or target == channel.guild.me:
            continue
        role = channel.guild.get_role(target.id)
        if role is None or not (role.permissions.administrator or role.permissions.manage_messages):
            return None
    return channel


def find_log_channel(guild):
    return staff_channel(guild, config.LOG_CHANNEL_NAME)
