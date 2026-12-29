"""AI answers as blue cards.

The AI writes Discord Markdown. This module rewrites the few things Discord
does not render (tables, images, deep headings, dividers, HTML line breaks) so
nobody sees raw markup, and splits answers that are too long for one card.
"""
from __future__ import annotations

import re
from collections.abc import Iterator

from discord import ui

from . import config
from .ui import AI_FOOTER, card, with_footer

CARD_LIMIT = 3700  # Discord allows 4000, with the footer and the mentions

FENCE_RE = re.compile(r"^\s*```([\w+#-]*)")
DEEP_HEADING_RE = re.compile(r"^#{4,6} +(\S.*?)\s*#*$")
DIVIDER_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\((https?://[^)\s]+)\)")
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
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() if "```" not in text else "\n".join(lines).strip()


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


def bot_card(text: str, footer: str | None = AI_FOOTER, mention: str = ""):
    """What GarlicBot says itself in a conversation: the mention is above the card."""
    view = ui.LayoutView(timeout=None)
    if mention:
        view.add_item(ui.TextDisplay(mention))
    card(None, text, color=config.AI_COLOR, view=view)
    return with_footer(view, footer) if footer else view


def without_opening_mentions(answer: str, users) -> str:
    """The AI often starts a line with the member it answers, who is already mentioned above the card."""
    ids = "|".join(str(user.id) for user in users)
    if not ids:
        return answer
    return re.sub(rf"(?m)^(?:<@!?(?:{ids})>[,:]?[ \t]*)+", "", answer).strip() or answer


def answer_cards(answer: str, mention: str = "") -> list:
    """The answer as one or more cards, each within Discord's limit.

    The mention is above the first card, the footer in the last one.
    """
    chunks = list(message_chunks(tidy(answer))) or [answer]
    last = len(chunks) - 1
    return [bot_card(chunk, AI_FOOTER if index == last else None, "" if index else mention)
            for index, chunk in enumerate(chunks)]
