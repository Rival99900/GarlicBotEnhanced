"""Components V2 cards.

Every message GarlicBot writes itself (status, error codes, tickets, mod-log,
DMs) is a card: a coloured container with a title, a few blocks of text,
separators and link buttons. AI chat answers also use cards.

Discord limits a Components V2 message to 4000 characters of text in total,
so cards are trimmed to fit instead of failing to send.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import discord
from discord import ui

TEXT_LIMIT = 4000
TITLE_LIMIT = 256
NO_PINGS = discord.AllowedMentions.none()


class Colors:
    BRAND = 0xE9C46A  # garlic
    OK = 0x57F287
    INFO = 0x5865F2
    WARN = 0xFEE75C
    ORANGE = 0xE67E22
    ERROR = 0xED4245
    DARK_RED = 0x992D22
    PURPLE = 0x9B59B6
    MUTED = 0x95A5A6


SEVERITY_COLORS = {
    "INFO": Colors.INFO,
    "WARNING": Colors.WARN,
    "ERROR": Colors.ERROR,
    "CRITICAL": Colors.DARK_RED,
}


@dataclass(frozen=True)
class Link:
    label: str
    url: str
    emoji: str | None = None


class _Separator:
    """Marker for a divider line between two blocks."""


SEP = _Separator()
Block = str | _Separator | ui.Item | None


def escape(value: object) -> str:
    """User or AI text shown inside a card: no markdown, no mentions."""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))


def subtext(value: str) -> str:
    return f"-# {value}"


def bullet_list(items: Iterable[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def numbered(items: Iterable[str]) -> str:
    return "\n".join(f"{index}. {item}" for index, item in enumerate(items, 1))


def fields(pairs: Sequence[tuple[str, object]], per_line: int = 1) -> str:
    """'**Label:** value' pairs, several per line when per_line > 1."""
    parts = [f"**{label}:** {value}" for label, value in pairs if value not in (None, "")]
    lines = [" · ".join(parts[i:i + per_line]) for i in range(0, len(parts), per_line)]
    return "\n".join(lines)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _fit(texts: list[str]) -> list[str]:
    """Trim the longest blocks first until the card fits Discord's limit."""
    total = sum(len(text) for text in texts)
    if total <= TEXT_LIMIT:
        return texts
    texts = list(texts)
    overflow = total - TEXT_LIMIT
    for index in sorted(range(len(texts)), key=lambda i: len(texts[i]), reverse=True):
        if overflow <= 0:
            break
        cut = min(overflow + 1, len(texts[index]) - 40)
        if cut <= 0:
            continue
        before = len(texts[index])
        texts[index] = _clip(texts[index], before - cut)
        overflow -= before - len(texts[index])
    return texts


def card(
    title: str | None,
    *blocks: Block,
    color: int = Colors.BRAND,
    footer: str | None = None,
    links: Sequence[Link] = (),
    thumbnail: str | None = None,
    actions: Sequence[ui.Item] = (),
    view: ui.LayoutView | None = None,
) -> ui.LayoutView:
    """Build a card.

    blocks: strings become text, SEP a divider, ui items are added as they are.
    title: shown as a level 3 heading, unless it already starts with "# ", "## "
    or "### ". None gives a card without a title.
    links: URL buttons under the text. actions: interactive items (buttons,
    selects) in their own row. thumbnail: image shown right of the title.
    """
    if title and not re.match(r"#{1,3} ", title):
        title = "### " + title
    strings = [block for block in blocks if isinstance(block, str) and block]
    if not title:
        thumbnail = None  # the image sits beside the title
    fitted = iter(_fit([_clip(title, TITLE_LIMIT + 4), *strings] if title else strings))
    title = next(fitted) if title else None

    container = ui.Container(accent_color=color)
    blocks = [block for block in blocks if block is not None and block != ""]
    if thumbnail:
        # A section holds up to three texts beside the image: the title and the
        # first text blocks, so the image does not leave a gap under the title.
        beside = [ui.TextDisplay(title)]
        while blocks and isinstance(blocks[0], str) and len(beside) < 3:
            blocks.pop(0)
            beside.append(ui.TextDisplay(next(fitted)))
        container.add_item(ui.Section(*beside, accessory=ui.Thumbnail(thumbnail)))
    elif title:
        container.add_item(ui.TextDisplay(title))

    previous_sep = False
    for block in blocks:
        if isinstance(block, _Separator):
            if not previous_sep:
                container.add_item(ui.Separator())
            previous_sep = True
            continue
        previous_sep = False
        if isinstance(block, str):
            container.add_item(ui.TextDisplay(next(fitted)))
        else:
            container.add_item(block)

    if links:
        row = ui.ActionRow()
        for link in links[:5]:
            row.add_item(ui.Button(label=_clip(link.label, 80), url=link.url, emoji=link.emoji))
        container.add_item(row)
    if actions:
        container.add_item(ui.ActionRow(*actions))

    layout = view if view is not None else ui.LayoutView(timeout=None)
    layout.add_item(container)
    return layout


async def reply_card(message: discord.Message, view: ui.LayoutView, **kwargs) -> discord.Message:
    kwargs.setdefault("mention_author", False)
    kwargs.setdefault("allowed_mentions", NO_PINGS)
    return await message.reply(view=view, **kwargs)


async def send_card(destination: discord.abc.Messageable, view: ui.LayoutView, **kwargs) -> discord.Message:
    kwargs.setdefault("allowed_mentions", NO_PINGS)
    return await destination.send(view=view, **kwargs)


# Reading cards back -------------------------------------------------------

def _walk_items(items):
    for item in items:
        yield item
        children = getattr(item, "children", None)
        if children:
            yield from _walk_items(children)
        accessory = getattr(item, "accessory", None)
        if accessory is not None:
            yield accessory


def view_text(view: ui.LayoutView) -> str:
    """All text of a card we built, in order (tests and logs)."""
    return "\n".join(item.content for item in _walk_items(view.children)
                     if isinstance(item, ui.TextDisplay))


def view_links(view: ui.LayoutView) -> list[str]:
    return [item.url for item in _walk_items(view.children)
            if isinstance(item, ui.Button) and item.url]


def view_color(view: ui.LayoutView) -> int | None:
    for item in view.children:
        if isinstance(item, ui.Container):
            colour = item.accent_colour
            return colour.value if isinstance(colour, discord.Colour) else colour
    return None


def message_text(message: discord.Message) -> str:
    """Text of a received message: content, old embeds or Components V2."""
    parts = [message.content] if message.content else []
    for embed in getattr(message, "embeds", []) or []:
        values = [embed.title or "", *(field.value for field in embed.fields if field.value)]
        parts.append(" | ".join(value for value in values if value))
    for component in _walk_items(getattr(message, "components", []) or []):
        content = getattr(component, "content", None)
        if isinstance(content, str) and content:
            parts.append(content)
    return "\n".join(parts)
