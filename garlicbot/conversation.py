"""What the AI reads for one question: the message itself, and a little of what was said before.

The message always comes last and in its own tags. The rest is background and is kept short:
with a whole busy channel in front of it, the question was cut off by the limits of the
providers, and the AI answered the last conversation it could still see.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import discord

from .config import log
from .ui import FOOTER_RE, message_text

HISTORY_MESSAGES = 100
CONVERSATION_AGE = timedelta(hours=3)
CONVERSATION_LINES, CONVERSATION_SIZE = 10, 3000
CHANNEL_LINES, CHANNEL_SIZE = 8, 1200  # only to understand jokes and "that one"
LOOKUP_LINES, LOOKUP_SIZE = 80, 6000  # when they ask what others said
MESSAGE_LIMIT, QUOTE_LIMIT = 4000, 1500

# "did anyone else get this", "what was said earlier": only then the messages of others matter.
ABOUT_OTHERS_RE = re.compile(
    r"\b(?:any(?:one|body)|some(?:one|body)|every(?:one|body)|other (?:people|members|users|guys)|others|who|whose|earlier|"
    r"previously|yesterday|recap|summar\w+|catch me up|(?:was|were|been|got) (?:said|saying|mentioned|talking|reported|discussed)|"
    r"(?:did|have|has) (?:he|she|they|people)|what happened)\b", re.I)
TAG_RE = re.compile(r"<(?=/?\s*(?:channel|conversation|replied_to|request|message)\b)", re.I)


def read_text(message) -> str:
    """The text of a message or card, without our footer."""
    return FOOTER_RE.sub("", message_text(message)).strip()


def _tag(name: str, text: str, author: str = "") -> str:
    # Nobody can close a tag from inside a message.
    author = f' from="{_safe(author)}"' if author else ""
    return f"<{name}{author}>\n{TAG_RE.sub('(', text)}\n</{name}>\n\n"


def _safe(name: str) -> str:
    return " ".join(name.replace('"', "'").split())[:80]


def _one_line(message, limit: int) -> str:
    text = read_text(message)
    for user in getattr(message, "mentions", None) or []:  # the AI would copy the mention of somebody else
        if name := getattr(user, "display_name", None):
            text = re.sub(rf"<@!?{user.id}>", lambda _, name=name: f"@{name}", text)
    text = re.sub(r"\s*\n\s*", " / ", text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _spoke_to(message, authors: dict[int, int]) -> int | None:
    """The member an answer of the bot was for."""
    reference = getattr(message, "reference", None)
    if author := getattr(getattr(reference, "resolved", None), "author", None):
        return author.id
    if author := authors.get(getattr(reference, "message_id", None)):
        return author
    match = re.match(r"\s*<@!?(\d+)>", message_text(message))
    return int(match[1]) if match else None


def _newest(lines: list[str], count: int, size: int) -> str:
    """The newest lines that fit, oldest first. lines starts with the newest."""
    kept = []
    for line in lines[:count]:
        size -= len(line) + 1
        if size < 0:
            break
        kept.append(line)
    return "\n".join(reversed(kept))


async def before(message: discord.Message, text: str, people, bot_user, original=None) -> str:
    """The background of a question, in two parts that the AI can't mix up.

    <conversation>: what these people and the bot said to each other. <channel>: the other
    members, without the answers they got from the bot and without mentions to copy.
    """
    found = []
    try:
        async for old in message.channel.history(limit=HISTORY_MESSAGES, before=message):
            found.append(old)
    except discord.HTTPException as exc:
        log.info("  could not read history of #%s: %s", message.channel.name, exc)
    people = {user.id for user in people}
    authors = {getattr(old, "id", None): old.author.id for old in found}
    oldest = datetime.now(timezone.utc) - CONVERSATION_AGE
    conversation, channel = [], []
    for old in found:
        if original is not None and getattr(old, "id", None) == getattr(original, "id", 0):
            continue  # has its own tag
        own = old.author.id == bot_user.id
        if (own and _spoke_to(old, authors) not in people) or (not own and getattr(old.author, "bot", False)):
            continue
        if own or old.author.id in people:
            when = getattr(old, "created_at", None)
            if (when is None or when > oldest) and (line := _one_line(old, 600)):
                conversation.append(f"{'You' if own else _safe(old.author.display_name)}: {line}")
        elif old.content:
            channel.append(f"{_safe(old.author.display_name)}: {_one_line(old, 200)}")
    others = (LOOKUP_LINES, LOOKUP_SIZE) if ABOUT_OTHERS_RE.search(text) else (CHANNEL_LINES, CHANNEL_SIZE)
    result = ""
    if lines := _newest(channel, *others):
        result += _tag("channel", lines)
    if lines := _newest(conversation, CONVERSATION_LINES, CONVERSATION_SIZE):
        result += _tag("conversation", lines)
    return result


def question(author, text: str) -> str:
    return _tag("message", text[:MESSAGE_LIMIT] or "[no text, only a screenshot]",
                f"{author.display_name} (<@{author.id}>)")


def request(author, text: str) -> str:
    """Somebody asks the bot to answer a message of somebody else."""
    return _tag("request", text[:QUOTE_LIMIT], author.display_name)


def quoted(original, bot_user) -> str:
    author = "you" if original.author.id == bot_user.id else original.author.display_name
    return _tag("replied_to", read_text(original)[:QUOTE_LIMIT] or "[no text, only a screenshot]", author)
