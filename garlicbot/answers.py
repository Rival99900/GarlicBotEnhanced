"""AI answers as a normal message or as cards, whichever fits.

A short answer without structure is a normal message, like any member writes. An answer
with a title, steps, sections or code is a card: a line between the sections, the links
at the end as buttons, and more than one card when it is too long for Discord.

The AI writes Discord Markdown. This module rewrites the few things Discord does not
render (tables, images, deep headings, dividers, HTML line breaks), so nobody sees raw markup.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from urllib.parse import urlsplit

from discord import ui

from . import config
from .ui import AI_FOOTER, SEP, Link, card, with_footer

CARD_LIMIT = 3700  # Discord allows 4000, with the footer and the mentions
PLAIN_LIMIT, PLAIN_LINES = 600, 6  # a normal message allows 2000, but a long one is easier to read as a card
MAX_SECTIONS = 8  # a card holds 40 components
MAX_BUTTONS = 3

FENCE_RE = re.compile(r"^\s*```([\w+#-]*)")
DEEP_HEADING_RE = re.compile(r"^#{4,6} +(\S.*?)\s*#*$")
DIVIDER_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\((https?://[^)\s]+)\)")
HEADING_RE = re.compile(r"#{1,3} +\S")
LIST_RE = re.compile(r"\s*(?:[-*•]|\d+[.)]) +\S")
# What makes an answer a card. Two bullets or a side note still read well in a normal message.
STRUCTURE_RE = re.compile(r"^(?:#{1,3} +\S|\s*\d+[.)] +\S|\s*```)", re.M)
# A line with nothing but a link, such as "- [Resign](https://...)".
LINK_LINE_RE = re.compile(r"\s*(?:[-*•] +)?(?:\*\*)?\[([^\]\n]{1,80})\]\((https://[^)\s]{1,500})\)(?:\*\*)?[.]?\s*")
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
        if "|" in line and not TABLE_RULE_RE.match(line) and index + 1 < len(source) and "|" in source[index + 1] and TABLE_RULE_RE.match(source[index + 1]):
            end = index
            while end < len(source) and "|" in source[end]:
                end += 1
            lines += _table(source[index:end])
            index = end
            continue
        if DIVIDER_RE.match(line):  # shown as raw dashes
            if lines and lines[-1]:
                lines.append("")
            index += 1
            continue
        line = re.sub(r"<br\s*/?>", "\n", line, flags=re.I)
        line = IMAGE_RE.sub(lambda match: f"[{match[1] or 'Image'}]({match[2]})", line)
        line = DEEP_HEADING_RE.sub(lambda match: f"**{match[1].strip('*')}**", line)
        line = MASS_MENTION_RE.sub("@\u200b\\1", line)
        lines.append(line.rstrip())
        index += 1
    if in_code:
        lines.append("```")
    return "\n".join(_without_gaps("\n".join(lines).split("\n"))).strip()


def _without_gaps(lines: list[str]) -> list[str]:
    """Discord shows every empty line, and titles and lists have their own space already."""
    kept: list[str] = []
    in_code = False
    for index, line in enumerate(lines):
        if FENCE_RE.match(line) and line.count("```") % 2:
            in_code = not in_code
        if not line.strip() and not in_code:
            before = kept[-1] if kept else ""
            after = next((other for other in lines[index + 1:] if other.strip()), "")
            if not before.strip() or HEADING_RE.match(before) or HEADING_RE.match(after) or (
                    LIST_RE.match(before) and LIST_RE.match(after)):
                continue
        kept.append(line)
    return kept


def message_chunks(text: str, limit: int = CARD_LIMIT) -> Iterator[str]:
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


def _sections(text: str) -> list[str]:
    """The text cut before every title, but not inside code. The title at the top keeps its first lines."""
    sections, in_code = [[]], False
    for line in text.split("\n"):
        if not in_code and HEADING_RE.match(line) and any(part.strip() for part in sections[-1]) and len(sections) < MAX_SECTIONS:
            sections.append([])
        if FENCE_RE.match(line) and line.count("```") % 2:
            in_code = not in_code
        sections[-1].append(line)
    return ["\n".join(section).strip() for section in sections]


def _trusted(url: str) -> bool:
    """Our own pages. A button hides the address, so any other link stays in the text."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return (host == "garlicsaves.com" or host.endswith(".garlicsaves.com")
            or host == "github.com" and parts.path.lower().startswith("/earthonion/"))


def split_links(text: str) -> tuple[str, list[Link]]:
    """(the text without the lines of links at its end, those links), to show them as buttons."""
    lines, links = text.rstrip().split("\n"), []
    note = lines.pop() if len(lines) > 1 and lines[-1].startswith("-# ") else ""
    while len(lines) > 1 and len(links) < MAX_BUTTONS:
        match = LINK_LINE_RE.fullmatch(lines[-1])
        if not match or not _trusted(match[2]):
            break
        links.insert(0, Link(match[1].replace("*", "").strip() or "Open", match[2]))
        lines.pop()
        while len(lines) > 1 and not lines[-1].strip():
            lines.pop()
    if not links:
        return text, []
    # "Useful links:" says nothing above buttons.
    if len(lines) > 1 and re.fullmatch(r"(?:#{1,3} +|\*\*)?[^\s.]+(?: [^\s.]+)?:?\**:?", lines[-1].strip()) and (
            HEADING_RE.match(lines[-1]) or lines[-1].rstrip("* ").endswith(":")):
        lines.pop()
    return "\n".join([*lines, *([note] if note else [])]).strip(), links


def is_plain(text: str) -> bool:
    """Whether a tidy answer reads better as a normal message than as a card."""
    lines = text.split("\n")
    return (len(text) <= PLAIN_LIMIT and len(lines) <= PLAIN_LINES and not STRUCTURE_RE.search(text)
            and sum(bool(LIST_RE.match(line)) for line in lines) < 3)


def bot_card(text: str, footer: str | None = AI_FOOTER, mention: str = "", links: Sequence[Link] = ()):
    """What GarlicBot says itself in a conversation: the mention is above the card."""
    view = ui.LayoutView(timeout=None)
    if mention:
        view.add_item(ui.TextDisplay(mention))
    blocks = []
    for section in _sections(text):
        blocks += [SEP, section] if blocks else [section]
    card(None, *blocks, color=config.AI_COLOR, links=links, view=view)
    return with_footer(view, footer) if footer else view


def without_opening_mentions(answer: str, users) -> str:
    """The AI often starts a line with the member it answers, who is already mentioned above the card."""
    ids = "|".join(str(user.id) for user in users)
    if not ids:
        return answer
    return re.sub(rf"(?m)^(?:<@!?(?:{ids})>[,:]?[ \t]*)+", "", answer).strip() or answer


def answer_cards(answer: str, mention: str = "") -> list:
    """The answer as one or more cards, each within Discord's limit.

    The mention is above the first card, the buttons and the footer are in the last one.
    """
    text, links = split_links(tidy(answer))
    chunks = list(message_chunks(text)) or [answer]
    last = len(chunks) - 1
    return [bot_card(chunk, AI_FOOTER if index == last else None, "" if index else mention, links if index == last else ())
            for index, chunk in enumerate(chunks)]


def answer_messages(answer: str, mention: str = "") -> list:
    """The answer in the form that fits: [text] for a normal message, else the cards of answer_cards."""
    text = tidy(answer)
    return [text] if is_plain(text) else answer_cards(answer, mention)
