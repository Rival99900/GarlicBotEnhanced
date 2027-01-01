"""Components V2 cards.

Every message GarlicBot writes itself (status, error codes, tickets, mod-log,
DMs) is a card: a coloured container with a title, a few blocks of text,
separators and link buttons.

Discord limits a Components V2 message to 4000 characters of text in total,
so cards are trimmed to fit instead of failing to send. Short AI answers are
normal messages: see answers.answer_messages and reply_text.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass

import discord
from discord import ui

from . import config

TEXT_LIMIT = 4000
MESSAGE_LIMIT = 2000  # a normal message, without a card
TITLE_LIMIT = 256
NO_PINGS = discord.AllowedMentions.none()
# Who the answer to the current message is for, when a member asked the bot to help somebody else.
# (members, notify them): set for every message in bot.on_message.
answer_for: ContextVar[tuple[tuple, bool]] = ContextVar("answer_for", default=((), False))
ALERT_ID = "garlicbot:queue:alert"
LOG_FOOTER = "-# 🧄 GarlicBot"
AI_LOG_FOOTER = "-# 🧄 GarlicBot AI"  # staff cards need no wiki link
AI_FOOTER = f"-# 🧄 GarlicBot AI · [Wiki]({config.WIKI_URL})"
FOOTER = f"-# 🧄 GarlicBot · [Wiki]({config.WIKI_URL})"  # on cards that are not written by the AI
FOOTER_RE = re.compile(r"-# 🧄 GarlicBot(?: AI)?(?: · (?:Powered by the )?\[Wiki\]\([^)]*\))?")


class Colors:
    BRAND = 0xE9C46A  # garlic
    OK = 0x57F287
    INFO = config.AI_COLOR  # the GarlicSaves blue
    WARN = 0xFEE75C
    ORANGE = 0xE67E22
    ERROR = 0xED4245
    DARK_RED = 0x992D22
    PURPLE = 0x9B59B6
    MUTED = 0x95A5A6


@dataclass(frozen=True)
class Link:
    label: str
    url: str
    emoji: str | None = None


WIKI_LINK = Link("Wiki", config.WIKI_URL, "📖")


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


def link_button(link: Link) -> ui.Button:
    return ui.Button(label=_clip(link.label, 80), url=link.url, emoji=link.emoji)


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
            row.add_item(link_button(link))
        container.add_item(row)
    if actions:
        container.add_item(ui.ActionRow(*actions))

    layout = view if view is not None else ui.LayoutView(timeout=None)
    layout.add_item(container)
    return layout


def alert_section(text: str) -> ui.Section:
    """A short text about the queue with "Notify me" on its right, inside the card.

    The button takes a third of a phone screen, so long lines belong in the next block.

    Handled by queue_alerts through on_interaction, so it works on every old card and after a restart.
    """
    return ui.Section(text, accessory=ui.Button(
        label="Notify me", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id=ALERT_ID))


def with_footer(view: ui.LayoutView, footer: str = FOOTER) -> ui.LayoutView:
    """Add a small line at the bottom of a card, unless it has one or is full."""
    text = view_text(view)
    containers = [item for item in view.children if isinstance(item, ui.Container)]
    if config.WIKI_URL in view_links(view):
        footer = footer.split(" · ")[0]  # the wiki already has a button
    if containers and not FOOTER_RE.search(text) and len(text) + len(footer) < TEXT_LIMIT:
        containers[-1].add_item(ui.TextDisplay(footer))
    return view


def with_mention(view: ui.LayoutView, users) -> ui.LayoutView:
    """Mention members above the card, unless something is there already."""
    items = list(view.children)
    if items and not isinstance(items[0], ui.TextDisplay):
        view.clear_items()
        for item in (ui.TextDisplay(" ".join(f"<@{user.id}>" for user in list(users)[:5])), *items):
            view.add_item(item)
    return view


def signed_card(*args, **kwargs) -> ui.LayoutView:
    """card() with the footer, for cards that are sent without reply_card or send_card."""
    return with_footer(card(*args, **kwargs))


async def reply_card(message: discord.Message, view: ui.LayoutView, *, footer: bool = True, **kwargs) -> discord.Message:
    """Reply with a card, with the normal reply ping of Discord.

    When a member asked the bot to help somebody else, that person is mentioned above
    the card instead, and it is not a reply, so the member who asked is left out.
    """
    if footer:
        with_footer(view)
    helped, notify = answer_for.get()
    if helped:
        with_mention(view, helped)
        kwargs.pop("mention_author", None)
        kwargs.setdefault("allowed_mentions", discord.AllowedMentions(
            everyone=False, roles=False, users=list(helped) if notify else [], replied_user=False))
        return await message.channel.send(view=view, **kwargs)
    mentioned = isinstance(next(iter(view.children), None), ui.TextDisplay)  # AI answers have it above the card
    kwargs.setdefault("mention_author", not mentioned)
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions(
        everyone=False, roles=False, users=False, replied_user=not mentioned))
    return await message.reply(view=view, **kwargs)


async def reply_text(message: discord.Message, text: str, **kwargs) -> discord.Message:
    """Reply with a normal message, for something short that needs no card. Pings the same members as reply_card."""
    helped, notify = answer_for.get()
    kwargs.setdefault("suppress_embeds", True)  # no big preview under a link
    if helped:
        kwargs.setdefault("allowed_mentions", discord.AllowedMentions(
            everyone=False, roles=False, users=list(helped) if notify else [], replied_user=False))
        names = " ".join(f"<@{user.id}>" for user in list(helped)[:5])
        return await message.channel.send(f"{names} {text}"[:MESSAGE_LIMIT], **kwargs)
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions(everyone=False, roles=False, users=False, replied_user=True))
    return await message.reply(text[:MESSAGE_LIMIT], mention_author=True, **kwargs)


async def send_card(destination: discord.abc.Messageable, view: ui.LayoutView, *, footer: bool = True,
                    **kwargs) -> discord.Message:
    if footer:
        with_footer(view)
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
