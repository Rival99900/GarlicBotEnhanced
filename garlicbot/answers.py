"""AI answers as Components V2 cards.

The AI writes Discord Markdown. This module turns that text into cards: the
first heading becomes the title, "---" becomes a divider, trailing links become
buttons, and the few things Discord does not render (tables, images, deep
headings, HTML line breaks) are rewritten so nobody sees raw markup.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urlsplit

from . import config
from .ui import SEP, Colors, Link, card, subtext

CHUNK_LIMIT = 3500  # leaves room for the title and the footer in Discord's 4000
MAX_BLOCKS = 12
MAX_BUTTONS = 5
FOOTER = subtext("🧄 GarlicBot AI")  # the same in every language, like the answers

FENCE_RE = re.compile(r"^\s*```([\w+#-]*)")
HEADING_RE = re.compile(r"^(#{1,3}) +(\S.*?)\s*#*$")
DEEP_HEADING_RE = re.compile(r"^#{4,6} +(\S.*?)\s*#*$")
DIVIDER_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\((https?://[^)\s]+)\)")
LINK_LINE_RE = re.compile(r"^\s*(?:[-*] )?\[([^\]\n]{1,80})\]\(<?(https://[^)\s>]+)>?\)\s*$")
MASS_MENTION_RE = re.compile(r"@(everyone|here)\b", re.I)


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _table(lines: list[str]) -> list[str]:
    """Discord has no tables: one bullet per row, "**first cell** · header: value"."""
    header, *rows = (_cells(line) for line in lines if not TABLE_RULE_RE.match(line))
    result = []
    for row in rows:
        details = " · ".join(f"{name}: {value}" if name else value
                             for name, value in zip(header[1:], row[1:], strict=False) if value)
        first = row[0].strip("*") if row else ""
        result.append("- " + " · ".join(part for part in (f"**{first}**" if first else "", details) if part))
    return result


def tidy(text: str) -> str:
    """Discord-safe Markdown. Code blocks are left exactly as they are."""
    source = text.replace("\r\n", "\n").strip().split("\n")
    lines: list[str] = []
    in_code = False
    index = 0
    while index < len(source):
        line = source[index]
        if FENCE_RE.match(line):
            # "```code```" on one line opens and closes at once.
            if line.count("```") % 2:
                in_code = not in_code
            lines.append(line)
            index += 1
            continue
        if in_code:
            lines.append(line)
            index += 1
            continue
        if "|" in line and index + 1 < len(source) and "|" in source[index + 1] and TABLE_RULE_RE.match(source[index + 1]):
            end = index
            while end < len(source) and "|" in source[end]:
                end += 1
            lines += _table(source[index:end])
            index = end
            continue
        line = re.sub(r"<br\s*/?>", "\n", line, flags=re.I)
        line = IMAGE_RE.sub(lambda match: f"[{match[1] or 'Image'}]({match[2]})", line)
        line = DEEP_HEADING_RE.sub(lambda match: f"**{match[1].strip('*')}**", line)
        line = MASS_MENTION_RE.sub("@\u200b\\1", line)
        lines.append(line.rstrip())
        index += 1
    if in_code:
        lines.append("```")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() if "```" not in text else "\n".join(lines).strip()


def message_chunks(text: str, limit: int = 1900) -> Iterator[str]:
    """Split at line or word ends. A code block cut in two is closed and reopened."""
    remaining = text.strip()
    while len(remaining) > limit:
        room = limit - 4  # for the closing fence
        split_at = max(remaining.rfind("\n", 0, room), remaining.rfind(" ", 0, room))
        if split_at < limit // 2:
            split_at = room
        language = _open_fence(remaining[:split_at])
        if language is not None and (line_end := remaining.rfind("\n", 0, room)) > limit // 4:
            split_at = line_end  # code is only cut between lines
            language = _open_fence(remaining[:split_at])
        chunk = remaining[:split_at].rstrip()
        remaining = remaining[split_at:]
        if language is None:
            remaining = remaining.lstrip()
        else:
            chunk += "\n```"
            remaining = f"```{language}\n" + remaining.lstrip("\n")
        if chunk:
            yield chunk
    if remaining:
        yield remaining


def _open_fence(text: str) -> str | None:
    """The language of the code block still open at the end of the text."""
    language = None
    for line in text.split("\n"):
        match = FENCE_RE.match(line)
        if match and line.count("```") % 2:
            language = match[1] if language is None else None
    return language


def _trusted(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == name or host.endswith("." + name) for name in config.TRUSTED_LINK_HOSTS)


def _take_buttons(text: str) -> tuple[str, list[Link]]:
    """Links alone on the last lines become buttons, for known sites only."""
    lines = text.split("\n")
    links: list[Link] = []
    while lines and len(links) < MAX_BUTTONS:
        match = LINK_LINE_RE.match(lines[-1])
        if match and _trusted(match[2]) and len(match[2]) <= 512:
            links.insert(0, Link(re.sub(r"[*_`]", "", match[1]).strip() or "Open", match[2]))
        elif lines[-1].strip():
            break
        lines.pop()
    remaining = "\n".join(lines).rstrip()
    # An answer that is only a link keeps its text: a card cannot be just a button.
    return (remaining, links) if remaining else (text, [])


def _blocks(text: str) -> list:
    """Text split at "---" lines, outside code blocks."""
    blocks: list = []
    current: list[str] = []
    in_code = False

    def flush():
        value = "\n".join(current).strip("\n")
        current.clear()
        if value.strip():
            blocks.append(value)

    for line in text.split("\n"):
        if FENCE_RE.match(line) and line.count("```") % 2:
            in_code = not in_code
        if not in_code and DIVIDER_RE.match(line) and len(blocks) < MAX_BLOCKS:
            flush()
            if blocks and blocks[-1] is not SEP:
                blocks.append(SEP)
            continue
        current.append(line)
    flush()
    while blocks and blocks[-1] is SEP:
        blocks.pop()
    return blocks


def answer_cards(answer: str, *, footer: str | None = FOOTER) -> list:
    """One card per part. The title is on the first, footer and buttons on the last."""
    text, links = _take_buttons(tidy(answer))
    title = None
    first, _, rest = text.partition("\n")
    if HEADING_RE.match(first) and rest.strip():
        title, text = first, rest.strip("\n")
    chunks = list(message_chunks(text, CHUNK_LIMIT))
    cards = []
    for index, chunk in enumerate(chunks):
        last = index == len(chunks) - 1
        cards.append(card(title if index == 0 else None, *_blocks(chunk), footer if last else None,
                          color=Colors.BRAND, links=links if last else ()))
    return cards


def answer_text_only(answer: str) -> list:
    """The same cards without the AI note, for messages staff ask the bot to post."""
    return answer_cards(answer, footer=None)
