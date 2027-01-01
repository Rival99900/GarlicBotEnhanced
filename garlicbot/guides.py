"""/wiki: the guides of the wiki as pictures inside a card.

Every page of the wiki has the same parts: what you need, numbered steps, how to check
the result and what can go wrong. They are read from the same copy the AI uses, so the
cards follow the wiki.

A card for one member is private and changes in place. A helper can show a guide to
everyone: that card stays as it is, and its buttons open a private copy for whoever
presses them. What a button opens is in its custom_id, so old cards work after a restart.
"""
from __future__ import annotations

import asyncio
import io
import itertools
import re
import time
from dataclasses import dataclass
from functools import lru_cache

import discord
from discord import app_commands, ui

from . import config, pictures, playstation_errors, wiki
from .config import log
from .games import joined, words
from .gt_discord import GT_ERROR_RE, response_text
from .knowledge import word_set
from .members import may_show_guides
from .ui import (
    FOOTER,
    NO_PINGS,
    SEP,
    Colors,
    Link,
    _clip,
    _walk_items,
    card,
    escape,
    link_button,
    numbered,
    with_footer,
)

PREFIX = "garlicbot:wiki:"
SELECT_ID = PREFIX + "select"
# On a guide shown to everyone and its private copies: going back to the start closes the copy,
# because the same card is right there.
COPY = "+"
# A card for one member starts with @ and their ID: nobody else can use its buttons.
MARK_RE = re.compile(r"(?:@(\d{15,20}))?(\+)?")
TEXT_LIMIT, LONG_TEXT, SCREEN_LIMIT = 1500, 3000, 900
SCREEN_HEIGHT = 640
SHARE_SECONDS = 10  # between two shown cards from one helper
CHANNEL_CARDS, CHANNEL_SECONDS = 3, 60  # shown cards in one channel, from everybody together
SAME_SECONDS = 120  # before the same guide is shown again in a channel, or the same member is mentioned again
PRESSES, PRESS_SECONDS = 12, 20  # buttons pressed by one member
LOAD_SECONDS = 1  # Discord waits three seconds for an answer
WRONG, NEED, CHECK, KNOW, RELATED = ("If something goes wrong", "What you need", "Check the result", "Good to know", "Related guides")
NAME_RE = re.compile(r"[^A-Za-z0-9_.-]")  # not in a code or its technical name
WAY_LIMIT = 76  # an ID of a button has up to 100 characters
BACK_SLOT = 8  # the button that leaves an opened guide
LINKS = 5  # buttons for the links of one card
# Where to read on when the advice has no link of its own.
SOLUTIONS = {"CE-120064-3": "save-missing", "CE-107105-4": "save-missing", "CE-33112-0": "save-missing"}
NETWORK_SOLUTION = "locate-ps5"
PLAIN_COLUMNS = ("Meaning", "What to do", "What to try", "Type", "Library", "Path")
GROUPS = (
    ("🚀 Getting started", ("setup-app", "locate-ps5", "account-id", "title-id", "queue", "terms")),
    ("🎮 Move saves", ("ps5-to-pc", "pc-to-ps5", "guided-save", "local-files", "backup-extract", "jailbroken-ps5")),
    ("💾 Change saves", ("resign", "decrypt", "encrypt", "encrypt-decrypt", "create-save", "region", "unreal-editor", "apollo", "save-decrypters")),
    ("🧯 Problems", ("save-missing", "error-codes", "history", "skins-privacy")),
)

_shown: list[tuple[float, int, int, str, int]] = []  # when, helper, channel, guide, member
_presses: dict[int, list[float]] = {}
_loading: set[asyncio.Task] = set()
_gt_codes = None  # the DiagnosticStore of the bot, with the edits from /gt_errors


@dataclass(frozen=True)
class Part:
    title: str
    text: str
    steps: tuple[str, ...] = ()
    note: str = ""  # text under the steps


@dataclass(frozen=True)
class Guide:
    anchor: str
    title: str
    url: str
    intro: str
    need: str
    ways: tuple[Part, ...]  # parts with numbered steps
    problems: tuple[Part, ...]
    check: str
    know: str
    other: tuple[Part, ...]


# Reading ------------------------------------------------------------------

def plain(text: str) -> str:
    """Without markdown, for the labels of buttons and menus."""
    text = re.sub(r"(?<!\\)\[((?:\\.|[^\[\]\\]){0,300})\]\([^()\s]*\)", r"\1", text)
    return re.sub(r"\\(.)", r"\1", re.sub(r"\*\*|(?<!\\)`", "", text)).strip()


def _lines(rich: str) -> list[str]:
    """One line per heading, paragraph, list item or table row. Text inside an item belongs to that item."""
    lines: list[str] = []
    columns: list[str] = []
    in_item = False
    for raw in rich.split("\n"):
        line = re.sub(r"(?<=\S) {2,}", " ", raw).rstrip()
        line = re.sub(r"(\]\([^()\s]+\))(?=[^\W\d_])", r"\1 · ", line)  # a label beside the link, without a space on the page
        bare = line.strip()
        if bare == wiki.LIST_END:
            in_item = False
        elif not bare or plain(bare) == "Back to contents" or bare == "****":
            continue
        elif bare.startswith(wiki.ROW):
            cells = [cell.strip() for cell in bare[1:].split(wiki.CELL)[1:]]
            heading = all(cell.startswith(wiki.HEAD) for cell in cells)
            cells = [cell for cell in (cell.lstrip(wiki.HEAD).strip() for cell in cells) if cell]
            if heading:
                columns = [cell.lstrip(wiki.HEAD).strip() for cell in cells]
            elif cells:
                # "yes" or "93%" alone says nothing.
                cells[1:] = [f"{column}: {cell}" if len(plain(cell)) <= 20 and column and column not in PLAIN_COLUMNS else cell
                             for cell, column in itertools.zip_longest(cells[1:], columns[1:len(cells)], fillvalue="")]
                # The codes of both consoles are in one cell.
                cells[0] = re.sub(r"`\s*(PS[45])", r"` / \1", re.sub(r"(PS[45])\s*`", r"\1 `", cells[0]))
                lines.append("- " + " · ".join([cells[0] if "**" in cells[0] else f"**{cells[0]}**", *cells[1:]]))
            in_item = False
        elif re.match(r"#{2,3} ", bare):
            lines.append(bare)
            in_item = False
        elif re.match(r" *(?:\d+\.|-)(?: |$)", line):
            lines.append(line)
            in_item = True
        elif in_item:
            # "1." alone: the text of the item is in a paragraph of its own.
            lines[-1] = lines[-1].rstrip() + (" " if re.fullmatch(r" *(?:\d+\.|-) *", lines[-1]) else "\n") + bare
        else:
            lines.append(bare)
    return lines


def _part(title: str, lines: list[str]) -> Part:
    steps: list[str] = []
    end = len(lines)
    for place, line in enumerate(lines):
        if match := re.match(r"(\d+)\. (.*)", line, re.S):
            if int(match[1]) != len(steps) + 1:
                end = place
                break  # a second list
            steps.append(match[2])
        elif steps and line.startswith(" "):
            steps[-1] += "\n" + line.strip()
        elif steps:
            end = place
            break
    return Part(plain(title), "\n".join(lines), *((tuple(steps), "\n".join(lines[end:])) if len(steps) > 1 else ()))


@lru_cache(maxsize=200)
def _read(anchor: str, title: str, url: str, rich: str) -> Guide:
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in _lines(rich):
        if line.startswith("## "):
            sections.append((plain(line[3:]), []))
        else:
            sections[-1][1].append(line)
    texts = {name.casefold(): "\n".join(lines) for name, lines in sections if name}
    ways, problems, other = [], [], []
    for name, lines in sections[1:]:
        if name.casefold() == WRONG.casefold():
            heading, block = None, []
            for line in [*lines, "### "]:
                if line.startswith("### ") or line == "###":
                    if heading and block:
                        problems.append(_part(heading, block))
                    heading, block = line[4:], []
                else:
                    block.append(line)
        elif name.casefold() not in {part.casefold() for part in (NEED, CHECK, KNOW, RELATED)}:
            part = _part(name, lines)
            (ways if part.steps else other).append(part)
    return Guide(anchor, title, url, "\n".join(sections[0][1]), texts.get(NEED.casefold(), ""), tuple(ways), tuple(problems),
                 texts.get(CHECK.casefold(), ""), texts.get(KNOW.casefold(), ""), tuple(part for part in other if part.text))


def guides() -> dict[str, Guide]:
    return {topic.anchor: _read(topic.anchor, topic.title, topic.url, topic.rich)
            for topic in wiki.topics() if not topic.anchor.startswith("goal-")}


def _is_tool(guide: Guide, part: Part) -> bool:
    """A form on the page, such as the search for error codes. The copy of the wiki only has a link to it."""
    return f"]({guide.url})" in part.text and len(part.text) < 400


# Finding ------------------------------------------------------------------

@lru_cache(maxsize=2000)  # asked again for every letter that is typed
def _same(text: str) -> str:
    return joined(words(plain(text)))


def _has(text: str, wanted: str) -> bool:
    """Two or three letters have to start a word: "ce" is not in "succeeded"."""
    if len(wanted) > 3:
        return wanted in _same(text)
    return any(word.startswith(wanted) for word in words(plain(text)))


@lru_cache(maxsize=4)
def _wiki_codes(guide: Guide) -> tuple[tuple[str, str, str], ...]:
    """(code, meaning, what to open) for the codes in the tables of the wiki."""
    codes = []
    for part in guide.other:
        for line in part.text.split("\n"):
            cells = line.removeprefix("- ").split(" · ")
            for code in re.findall(r"`([^`]+)`", cells[0]) if line.startswith("- ") and len(cells) > 1 else ():
                complete = playstation_errors.find_code(code) == code
                codes.append((code, plain(cells[1]), code if complete else f"=e:{code}"))
    return tuple(codes)


def _wiki_row(guide: Guide, code: str) -> tuple[str, str]:
    """(meaning, what to do) from the tables of the wiki. They have NW-102264 for NW-102264-4."""
    names = {f"`{code}`", f"`{re.sub(r'-[0-9]$', '', code)}`"}
    for part in guide.other:
        for line in part.text.split("\n"):
            first, *cells = line.removeprefix("- ").split(" · ")
            if cells and any(name in first for name in names):
                return cells[0].removesuffix(r"\*").strip(), " · ".join(cells[1:])
    return "", ""


async def _code_choices(text: str) -> list[tuple[str, str]]:
    """(what to open, its name) for the start of an error code. The codes that the wiki explains come first."""
    if text.strip().upper().startswith("GT-") or text.strip().upper() == "GT":
        return [(code, f"{code} · {_gt_codes.get(code)['title']}") for code in (_gt_codes.list_codes() if _gt_codes else ())
                if code.startswith(text.strip().upper())]
    start = playstation_errors.code_start(text)
    if not start:
        return []
    page = guides().get("error-codes")
    known = [(target, f"{code} · {meaning}") for code, meaning, target in (_wiki_codes(page) if page else ())
             if code.upper().startswith(start.upper()) or (start[0].isdigit() and start[:2] != "0x" and start in code)]
    seen = {name.partition(" · ")[0] for _, name in known}
    return known + [(code, f"{code} · {meaning}" if meaning else code)
                    for code, meaning in await playstation_errors.suggestions(start) if code not in seen]


def find(text: str) -> list[tuple[str, str]]:
    """(what to open, its name) for a title, a problem, an error message or a question. The best first."""
    pages = guides()
    if text in pages:
        return [(f"o:{text}", pages[text].title)]
    wanted, asked = _same(text), word_set(text)
    if not wanted:
        return []
    scored = []
    picked = {topic.anchor: 30 - place for place, topic in enumerate(wiki.pick(text, 8))}
    for guide in pages.values():
        title = _same(guide.title)
        shared = len(asked & word_set(guide.title))
        score = 100 if title == wanted else 60 if title.startswith(wanted) else 45 if _has(guide.title, wanted) else 0
        score = max(score, picked.get(guide.anchor, 0) + 8 * shared)
        if score:
            scored.append((score, f"o:{guide.anchor}", guide.title))
        for number, problem in enumerate(guide.problems):
            name = _same(problem.title)
            common = len(asked & word_set(problem.title))
            score = (95 if name == wanted else 55 if _has(problem.title, wanted) or (len(name) > 12 and name in wanted)
                     else 50 if len(wanted) > 8 and wanted in _same(problem.text) else 0)
            if not score and common >= 2:
                score = 30 + 8 * common
            if score:
                scored.append((score, f"p:{guide.anchor}:{number}", f"{problem.title} · {guide.title}"))
        for number, part in enumerate(guide.other):
            if _is_tool(guide, part):
                continue
            screen = next((place for place, text in enumerate(_screens(part.text)) if wanted in _same(text)), None)
            if (len(wanted) > 4 or re.search(r"\d\d", wanted)) and screen is not None:
                scored.append((48, f"i:{guide.anchor}:{number}:{screen}", f"{part.title} · {guide.title}"))
    scored.sort(key=lambda item: -item[0])
    return [(target, name) for _, target, name in scored]


# Cards --------------------------------------------------------------------

def _footer(url: str = config.WIKI_URL, powered: bool = True) -> str:
    """The footer of the bot. The wiki link opens the page of the card."""
    footer = FOOTER.replace(f"]({config.WIKI_URL})", f"]({url})")
    return footer.replace("[Wiki]", "Powered by the [Wiki]") if powered else footer


def _button(label: str, target: str, slot: int, emoji: str | None = None, style=discord.ButtonStyle.secondary, disabled=False) -> ui.Button:
    # The slot keeps two buttons with the same target apart.
    return ui.Button(label=_clip(label, 80), emoji=emoji, style=style, disabled=disabled, custom_id=f"{PREFIX}{slot}:{target}")


def _menu(label: str, options: list[tuple[str, str]], slot: int) -> ui.ActionRow:
    return ui.ActionRow(ui.Select(
        custom_id=f"{SELECT_ID}:{slot}", placeholder=_clip(label, 150),
        options=[discord.SelectOption(label=_clip(name, 100), value=target) for target, name in options[:25]]))


def _text(text: str, limit: int = TEXT_LIMIT) -> str:
    """The text when it fits. Otherwise cut after a line or a sentence, so not inside a link."""
    if len(text) <= limit:
        return text
    cut = max(text.rfind("\n", 200, limit), text.rfind(". ", 200, limit) + 1)
    return text[:cut if cut > 0 else limit].rstrip() + "\n-# The rest is on the full page."


def _screens(text: str) -> list[str]:
    """A long list, such as the error codes, in parts that are easy to read."""
    screens = [""]
    for line in text.split("\n"):
        if screens[-1] and len(screens[-1]) + len(line) > SCREEN_LIMIT:
            screens.append("")
        screens[-1] += ("\n" if screens[-1] else "") + line
    return screens


def menu_card(shared: bool = False, missing: str = "") -> ui.LayoutView:
    pages = guides()
    rows, used = [], set()
    groups = [*GROUPS, ("🧰 More", tuple(anchor for anchor in pages if not any(anchor in group for _, group in GROUPS)))]
    for slot, (label, anchors) in enumerate(groups):
        options = [(f"o:{anchor}", pages[anchor].title) for anchor in anchors if anchor in pages and anchor not in used]
        used.update(anchors)
        if options:
            rows.append(_menu(label, options, slot))
    text = f"I found nothing about **{missing}**. Pick a guide:" if missing else "Pick a guide, or search for a problem or an error code."
    return with_footer(card("📖 GarlicSaves wiki", text, "-# Your own copy opens, only you see it." if shared else None, *rows,
                            color=Colors.INFO, actions=[_button("Search", "f", 9, "🔎", discord.ButtonStyle.primary)]), _footer())


def _way_target(guide: Guide, way: int, step: int) -> str:
    return f"s:{guide.anchor}:{way}:{step}"


LINK_RE = re.compile(r"(?<!\\)\[((?:\\.|[^\[\]\\]){1,300})\]\((https://[^()\s]{1,500})\)")


def _link_buttons(drawn: list, origin: str = "", own: str = "", primary: bool = False) -> list[ui.Button]:
    """The links of a card as buttons, because nobody can click on a picture. Other guides open in the card."""
    texts = [text for _, *values in drawn for value in values for text in (value if isinstance(value, list) else [value]) if isinstance(text, str)]
    pages, seen, buttons = guides(), {own}, []
    for label, url in LINK_RE.findall("\n".join(texts)):
        anchor = url.removeprefix(config.WIKI_URL + "/").rstrip("/") if url.startswith(config.WIKI_URL + "/") else ""
        key = anchor if anchor in pages else url
        if key in seen or len(buttons) >= LINKS:
            continue
        seen.add(key)
        label = plain(label)
        if anchor in pages:
            buttons.append(_guide_button(pages[anchor], origin, len(buttons), primary and not buttons))
        else:
            if label.islower() and " " not in label and "." not in label:  # "warns" says too little
                label = url.removeprefix("https://").rstrip("/")
            buttons.append(link_button(Link(_clip(label, 80), url)))
    return buttons


def _with_way(target: str, way: str) -> str:
    """A target and the way back, such as s:region:0:0|e:CE-33111-9. The oldest stops go when the ID gets too long."""
    stops = [stop for stop in way.split("|") if stop]
    while stops and len("|".join([target, *stops])) > WAY_LIMIT:
        stops.pop()
    return "|".join([target, *stops])


def _carry(view, way: str) -> None:
    """Every button of an opened guide keeps the way back."""
    for item in _walk_items(view.children) if view is not None and way else ():
        custom_id = getattr(item, "custom_id", None) or ""
        if custom_id.startswith(SELECT_ID):
            for option in item.options:
                option.value = _with_way(option.value, way)
        elif custom_id.startswith(PREFIX):
            slot, _, target = custom_id[len(PREFIX):].partition(":")
            if int(slot) != BACK_SLOT and target not in ("q", "f") and not target.startswith("g:"):
                item.custom_id = f"{PREFIX}{slot}:{_with_way(target, way)}"


def _guide_button(guide: Guide, origin: str, slot: int, primary: bool = False) -> ui.Button:
    """Opens another guide. Its "Go back" returns to origin."""
    return _button(guide.title, _with_way(f"g:{guide.anchor}", origin), slot, "📖", discord.ButtonStyle.primary if primary else discord.ButtonStyle.secondary)


def _with_lines(blocks: list) -> list:
    """Without a picture: a line between the parts of the text and above the buttons."""
    result = []
    for block in filter(None, blocks):
        result += [SEP, block] if result and isinstance(block, str) else [block]
    return [*result, SEP] if result else []


def _card(guide: Guide, blocks: list, buttons: list[ui.Button], target: str, shared: bool, helper: bool, drawn: list, picture: bool, color=Colors.INFO,
          way: str = ""):
    """blocks are the card as text, drawn is the same for pictures.py. With a picture only the menus of blocks are needed."""
    title = f"📖 {guide.title}"
    if picture:
        said = plain("\n".join(block for block in blocks if isinstance(block, str)))
        gallery = ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{pictures.NAME}", description=_clip(f"{guide.title}\n{said}", 1000)))
        title, blocks = None, [gallery, *(block for block in blocks if isinstance(block, ui.Item))]
    rows = [ui.ActionRow(*buttons[start:start + 5]) for start in range(0, len(buttons), 5)]
    if links := _link_buttons(drawn, "" if shared else _with_way(target, way), guide.anchor):
        rows += [SEP, ui.ActionRow(*links)] if rows else [ui.ActionRow(*links)]  # first the steps, then where the text links to
    last = []
    if helper and not shared:
        last = [_button("Send to chat", f"x:{target}", 9), _button("Send to someone", f"w:{target}", 9)]
    texts = [block for block in blocks if block] if picture else _with_lines(blocks)
    view = with_footer(card(title, *texts, *rows,
                            "-# Press a button to get your own copy. Only you see it." if shared else None,
                            *([SEP, ui.ActionRow(*last)] if last else []), color=color),
                       _footer(guide.url))
    view.drawn = [("title", plain(guide.title)), *drawn]
    return view


def _groups(steps: tuple[str, ...]) -> list[int]:
    """The first step of every screen. About as much as fits on the screen of a phone."""
    starts, height = [], 0
    for number, step in enumerate(steps):
        tall = 26 + 26 * sum(len(plain(line)) // 42 + 1 for line in step.split("\n"))
        if not starts or height + tall > SCREEN_HEIGHT:
            starts.append(number)
            height = 0
        height += tall
    return starts


def _listed(text: str) -> list[tuple]:
    """A part of a page for pictures.py: table rows in a box, the rest as text."""
    blocks: list[tuple] = []
    for line in text.split("\n"):
        kind = "rows" if line.startswith("- ") and " · " in line else "text"
        if blocks and blocks[-1][0] == kind:
            blocks[-1][1].append(line)
        else:
            blocks.append((kind, [line]))
    return [(kind, lines if kind == "rows" else "\n".join(lines)) for kind, lines in blocks]


def build(target: str, *, shared: bool = False, helper: bool = False, picture: bool = False) -> ui.LayoutView | None:
    """The card for a target with the way back after a "|": see _build and _with_way."""
    base, _, way = target.partition("|")
    way = _with_way("", way)[1:]  # not longer than fits in a button
    view = _build(base, way, shared, helper, picture)
    _carry(view, way)
    return view


def _build(target: str, origin: str, shared: bool, helper: bool, picture: bool) -> ui.LayoutView | None:
    """The card for a target, None when it is gone from the wiki.

    m the menu, o:page, g:page|where the link was, s:page:way:step, i:page:part:screen, c:page:way the check after the last step,
    l:page the problems, p:page:problem. The last two can end with :way:step, where the member came from.
    """
    kind, *rest = target.split(":")
    if kind == "g":  # a guide opened from a link
        kind, target = "o", "o" + target[1:]
    if kind == "m":
        return menu_card(shared)
    guide = guides().get(rest[0]) if rest else None
    if guide is None or not all(part.isdecimal() for part in rest[1:]):
        return None
    numbers = [int(part) for part in rest[1:]]
    primary = discord.ButtonStyle.primary
    start = f"o:{guide.anchor}"

    def go_back(where: str) -> ui.Button:
        return _button("Go back", where, 4, "◀️")

    def trouble_from(way: int | None = None, step: int = 0) -> list[ui.Button]:
        came_from = "" if way is None else f":{way}:{step}"
        return [_button("Something went wrong", f"l:{guide.anchor}{came_from}", 3, "⚠️")] if guide.problems else []

    def step_of(came_from: list[int]) -> tuple[int, int] | None:
        if len(came_from) != 2 or came_from[0] >= len(guide.ways):
            return None
        return came_from[0], min(came_from[1], len(guide.ways[came_from[0]].steps) - 1)

    def show(blocks, buttons, drawn, color=Colors.INFO):
        return _card(guide, blocks, buttons, target, shared, helper, drawn, picture, color, origin)

    if kind == "o":
        starts = [_button(way.title if way.title != "Step by step" else "Start", _way_target(guide, number, 0), number, "🧄", primary)
                  for number, way in enumerate(guide.ways[:3])]
        more = [_button(part.title, f"i:{guide.anchor}:{number}:0", 5, "📄")
                for number, part in enumerate(guide.other[:6]) if not _is_tool(guide, part)]
        for part in guide.other:
            if _is_tool(guide, part) and guide.anchor == "error-codes":
                starts.insert(0, _button(part.title, "q", 6, "🔎", primary))
            elif _is_tool(guide, part):
                more.append(link_button(Link(part.title, guide.url, "🔎")))
        return show([_text(guide.intro), f"**{NEED}**\n{_text(guide.need)}" if guide.need else None], [*([_button("Go back", origin, BACK_SLOT, "◀️")] if origin else []), *starts, *trouble_from(), *more],
                    _listed(guide.intro) + ([("heading", NEED), ("text", guide.need)] if guide.need else []))

    if kind == "i" and len(numbers) == 2 and numbers[0] < len(guide.other):
        part = guide.other[numbers[0]]
        screens = _screens(part.text)
        number = min(numbers[1], len(screens) - 1)
        place = f" · {number + 1} of {len(screens)}" if len(screens) > 1 else ""
        before = go_back(f"i:{guide.anchor}:{numbers[0]}:{number - 1}" if number else start)
        after = ([_button("Next", f"i:{guide.anchor}:{numbers[0]}:{number + 1}", 1, "▶️", primary)] if number < len(screens) - 1 else [])
        return show([f"**{part.title}**{place}", _text(screens[number])], [before, *after, *trouble_from()],
                    [("heading", part.title + place), *_listed(screens[number])])

    if kind == "s" and len(numbers) == 2 and numbers[0] < len(guide.ways):
        way = guide.ways[numbers[0]]
        groups = _groups(way.steps)
        screen = max(index for index, first in enumerate(groups) if first <= numbers[1])
        first, end = groups[screen], [*groups, len(way.steps)][screen + 1]
        before = go_back(_way_target(guide, numbers[0], groups[screen - 1]) if screen else start)
        after = []
        if end < len(way.steps):
            after = [_button("Next", _way_target(guide, numbers[0], end), 1, "▶️", primary)]
        elif guide.check or guide.know:
            after = [_button("Done", f"c:{guide.anchor}:{numbers[0]}", 1, "✅", discord.ButtonStyle.success)]
        place = f" · {first + 1}-{end} of {len(way.steps)}" if len(groups) > 1 else ""
        steps = way.steps[first:end]
        note = way.note if end == len(way.steps) else ""
        return show([f"**{way.title}**{place}", _text("\n".join(f"**{first + 1 + index}.** {step}" for index, step in enumerate(steps)), LONG_TEXT),
                     _text(note, 600)], [before, *after, *trouble_from(numbers[0], first)],
                    [("heading", way.title + place), ("steps", first + 1, list(steps)), *(_listed(note) if note else ())])

    if kind == "c":
        last_step = step_of([*numbers, 10 ** 6])
        drawn = [("heading", CHECK), ("text", guide.check)] if guide.check else [("heading", "That was the last step")]
        return show([f"**{CHECK}**\n{_text(guide.check)}" if guide.check else "**That was the last step**",
                     f"**{KNOW}**\n{_text(guide.know)}" if guide.know else None],
                    [go_back(_way_target(guide, *last_step) if last_step else start), *trouble_from(*(last_step or ()))],
                    drawn + ([("note", KNOW, guide.know)] if guide.know else []), Colors.OK)

    if kind == "l" and guide.problems:
        step = step_of(numbers)
        came_from = f":{step[0]}:{step[1]}" if step else ""
        options = [(f"p:{guide.anchor}:{number}{came_from}", problem.title) for number, problem in enumerate(guide.problems)]
        return show(["**What went wrong?**", _menu("Pick your problem", options, 0)],
                    [go_back(_way_target(guide, *step) if step else start)],
                    [("heading", WRONG), ("problems", [problem.title for problem in guide.problems])], Colors.WARN)

    if kind == "p" and numbers and numbers[0] < len(guide.problems):
        problem = guide.problems[numbers[0]]
        step = step_of(numbers[1:])
        back = go_back(f"l:{guide.anchor}" + (f":{step[0]}:{step[1]}" if step else ""))
        onward = (_button("Back to the steps", _way_target(guide, *step), 1, "▶️", primary) if step
                  else _button("Start of the guide", start, 1, "🏠"))
        return show([f"### ⚠️ {problem.title}", _text(problem.text)], [back, onward],
                    [("heading", problem.title), ("steps", 1, list(problem.steps)) if problem.steps and problem.text.count("\n") < len(problem.steps)
                     else ("text", problem.text)], Colors.WARN)
    return None


def _mark(view, mark: str) -> None:
    for item in _walk_items(view.children) if view is not None and mark else ():
        custom_id = getattr(item, "custom_id", None) or ""
        if custom_id.startswith(PREFIX):
            item.custom_id = PREFIX + mark + custom_id[len(PREFIX):]


def _outside(text: str) -> str:
    """Text from the error lookup: no markdown and no links."""
    return re.sub(r"([\[\]])", r"\\\1", escape(" ".join(text.split())[:300]))


def _known_kind(code: str) -> bool:
    page = guides().get("error-codes")
    return bool(len(code) <= 100 and (GT_ERROR_RE.fullmatch(code) or playstation_errors.find_code(code) == code
                                      or any(code == known for known, _, _ in (_wiki_codes(page) if page else ()))))


def _still(view):
    """on_interaction handles the buttons. Without this, discord.py would keep every card in memory."""
    if view is not None:
        view.stop()
    return view


async def _explain(code: str, seconds: float) -> tuple[list[tuple], list[Link], bool]:
    """(blocks for pictures.py, links, is the code known)."""
    if GT_ERROR_RE.fullmatch(code):
        entry = _gt_codes.get(code) if _gt_codes else None
        if not entry:
            return [("heading", "Unknown GarlicTransfer code"), ("text", "Check the code again.")], [], False
        return [("heading", _outside(entry["title"])), ("text", escape(response_text(entry)).replace("[", r"\["))], [], True

    complete = playstation_errors.find_code(code) == code
    lookup = [Link("Look up on GarlicSaves", playstation_errors.lookup_url(code), "🔎")] if complete else []
    if code == playstation_errors.QUEUE_BACKED_UP:
        title, *texts = playstation_errors.BACKED_UP
        links = [Link("Get Priority", config.PRIORITY_URL, "⚡"), Link("Live queue", config.STATS_PAGE_URL, "📊")]
        return [("heading", title), *(("text", text) for text in texts)], links, True
    if fix := playstation_errors.FIXES.get(code):
        title, explanation, steps = fix
        return [("heading", title), ("text", explanation), ("note", "What to do", numbered(steps))], lookup, True

    results, source = [], "garlicsaves"
    try:
        if complete:
            results, source = await asyncio.wait_for(playstation_errors.search(code), seconds)
    except (TimeoutError, asyncio.TimeoutError):
        results, source = [], "offline"
    page = guides().get("error-codes")
    meaning, fix = _wiki_row(page, code) if page else ("", "")
    first = results[0] if results else {"desc": "", "sce": ""}
    meaning = meaning or _outside(first["desc"] or (playstation_errors._sce_label(first["sce"]) if first["sce"] else ""))
    network = code.startswith("NW-") or any(item["sce"].startswith("SCE_DATA_TRANSFER_") for item in results)
    if not (meaning or results or network):
        if source == "offline":
            return [("heading", "Lookup unavailable"), ("text", "I couldn't reach the GarlicSaves error lookup. Try again in a minute.")], lookup, False
        return [("heading", "No match"), ("text", "GarlicSaves has no entry for this code. Check that it is typed exactly as the console shows it.")], lookup, False
    blocks = [("heading", meaning or "Network connection issue")]
    if hint := playstation_errors.HINTS.get(code):
        blocks.append(("text", hint.replace("*", "")))
    if fix:
        blocks.append(("note", "What to do", fix))
    elif network:
        blocks.append(("note", "What to do", numbered(playstation_errors.NETWORK_STEPS)))
    if results:
        blocks.append(("rows", ["- " + " · ".join(filter(None, (
            f"**{NAME_RE.sub('', item['platform']).upper() or 'PlayStation'} `{NAME_RE.sub('', item['code']) or code}`**",
            item["hex"] and f"`{NAME_RE.sub('', item['hex'])}`", item["sce"] and f"`{NAME_RE.sub('', item['sce'])}`", "" if item["desc"].casefold() == plain(meaning).casefold() else _outside(item["desc"])))) for item in results]))
    return blocks, lookup, True


async def _make_code(code: str, shared: bool, helper: bool, seconds: float,
                     member: object = None, powered: bool = True) -> tuple[ui.LayoutView | None, list[discord.File]]:
    code, _, way = code.partition("|")
    if not _known_kind(code):
        return None, []
    here = _with_way(f"e:{code}", way)
    drawn, links, known = await _explain(code, seconds)
    solutions = _link_buttons(drawn, "" if shared else here, primary=True) if known else []
    if code == playstation_errors.QUEUE_BACKED_UP or any(kind == "note" for kind, *_ in drawn) and not solutions:
        network = code.startswith("NW-") or any(playstation_errors.NETWORK_STEPS[0] in str(value) for _, *value in drawn)
        anchor = "queue" if code == playstation_errors.QUEUE_BACKED_UP else SOLUTIONS.get(code) or (NETWORK_SOLUTION if network else "")
        if anchor in guides():
            solutions.insert(0, _guide_button(guides()[anchor], "" if shared else here, 7, primary=True))
    said = []
    for kind, *values in drawn:
        said.append({"heading": "**{}**", "note": "**{}**\n{}"}.get(kind, "{}").format(
            *("\n".join(value) if isinstance(value, list) else value for value in values)))
    data = await pictures.draw([("title", code), *drawn])
    title, files = code, []
    if data:
        files = [discord.File(io.BytesIO(data), pictures.NAME)]
        description = _clip(plain("\n".join([code, *said])), 1000)
        title, said = None, [ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{pictures.NAME}", description=description))]
    buttons = []
    if helper and known and not shared and len(code) <= 75:  # an ID of a button has up to 100 characters
        buttons = [_button("Send to chat", f"x:{here}", 9), _button("Send to someone", f"w:{here}", 9)]
    rows = [ui.ActionRow(*row) for row in (solutions, [link_button(link) for link in links], buttons) if row]
    if shared and any(getattr(item, "custom_id", None) for item in solutions):
        rows.append("-# Press a button to get your own copy. Only you see it.")
    if not data:
        said = _with_lines(["\n".join(said[:2]), *said[2:]])  # the meaning belongs to its title
    view = with_footer(card(title, *said, *rows, color=Colors.INFO), _footer(f"{config.WIKI_URL}/error-codes/", powered))
    _mark(view, f"@{member.id}" if member else "")
    return _still(view), files


async def make(target: str, *, shared: bool = False, helper: bool = False, copy: bool = False,
               member: object = None, seconds: float = 1.5, powered: bool = True) -> tuple[ui.LayoutView | None, list[discord.File]]:
    """The card and its picture. Without a picture, when it can't be made, the card has the text."""
    if target.startswith("e:"):
        return await _make_code(target[2:], shared, helper, seconds, member, powered)
    view, files = build(target, shared=shared, helper=helper), []
    if drawn := getattr(view, "drawn", None):
        if data := await pictures.draw(drawn):
            view = build(target, shared=shared, helper=helper, picture=True)
            files = [discord.File(io.BytesIO(data), pictures.NAME)]
    mark = f"@{member.id}" if member else ""
    if target.startswith("g:") and "|" not in target:
        copy = False  # its start is another card than the one that was shown
    if copy or (shared and target.startswith("o:")):
        mark += COPY
    _mark(view, mark)
    return _still(view), files


def _note(title: str, text: str, color=Colors.WARN):
    return with_footer(card(title, text, color=color), _footer())


# Discord ------------------------------------------------------------------

def _refresh() -> asyncio.Task:
    task = asyncio.create_task(wiki.refresh())
    _loading.add(task)
    task.add_done_callback(_loading.discard)
    return task


async def ready() -> bool:
    """Whether there is a copy of the wiki. An old one is used while the new one loads."""
    task = _refresh()
    if not wiki.topics():
        await asyncio.wait({task}, timeout=LOAD_SECONDS)
    return bool(wiki.topics())


def _refused(interaction, guide: str, member) -> str:
    """Why this card can't be shown to others now. Empty when it can, and then it counts."""
    now, helper, channel = time.monotonic(), interaction.user.id, getattr(interaction.channel, "id", 0)
    permissions = getattr(interaction, "permissions", None)
    thread = isinstance(interaction.channel, discord.Thread)
    if permissions is not None and not (permissions.send_messages_in_threads if thread else permissions.send_messages):
        return "You can't write in this channel."
    _shown[:] = [card for card in _shown if now - card[0] < max(SAME_SECONDS, CHANNEL_SECONDS, SHARE_SECONDS)]
    guide, who = ":".join(guide.split(":")[:2]), member.id if member else 0
    for when, by, where, what, to in _shown:
        ago = now - when
        if by == helper and ago < SHARE_SECONDS:
            return f"You can send one guide every {SHARE_SECONDS} seconds."
        if who and to == who and ago < SAME_SECONDS:
            return "This member got a guide a moment ago."
        if where == channel and what == guide and to == who and ago < SAME_SECONDS:
            return "This guide was sent here a moment ago."
    if sum(where == channel and now - when < CHANNEL_SECONDS for when, _, where, _, _ in _shown) >= CHANNEL_CARDS:
        return "There were a few guides in this channel already. Try again in a minute."
    _shown.append((now, helper, channel, guide, who))
    return ""


def _too_many_presses(user) -> int:
    """0, or how many buttons this member pressed when that is too many."""
    now = time.monotonic()
    if len(_presses) > 500:
        for old in [old for old, times in _presses.items() if now - times[-1] >= PRESS_SECONDS]:
            del _presses[old]
    times = [when for when in _presses.get(user.id, ()) if now - when < PRESS_SECONDS][-PRESSES - 2:]
    _presses[user.id] = [*times, now]
    return len(times) + 1 if len(times) >= PRESSES else 0


NOT_LOADED = ("The wiki is still loading", "Try again in a few seconds, or open it with the link below.")


async def run(interaction: discord.Interaction, topic: str) -> None:
    async def private(view, files=()) -> None:
        await interaction.response.send_message(view=view, files=list(files), ephemeral=True, allowed_mentions=NO_PINGS)

    if not topic.startswith("=") and (GT_ERROR_RE.search(topic) or playstation_errors.find_code(topic)):
        await _error_code(interaction, topic)
        return
    if not await ready():
        await private(_note(*NOT_LOADED))
        return
    topic = topic.strip()
    page = guides().get("error-codes")
    known = next((code for code, _, _ in (_wiki_codes(page) if page else ()) if code.casefold() == topic.casefold()), "")
    found = (topic[1:] if topic.startswith("=") else f"e:{known}" if known  # a code such as 0x11, only in the wiki
             else next((target for target, _ in find(topic)), ""))
    view, files = await make(found, helper=interaction.guild is not None and may_show_guides(interaction.user))
    if view is None:
        shown = discord.utils.escape_markdown(_clip(" ".join(topic.split()), 80))
        view = _still(menu_card(missing="that" if topic.startswith("=") else shown))
    await private(view, files)


class SearchForm(ui.Modal):
    """Search from a card. The answer is the same as for /wiki with this text."""

    def __init__(self, codes: bool = False):
        super().__init__(title="Look up an error code" if codes else "Search the wiki", timeout=300)
        self.text = ui.TextInput(placeholder="CE-107113-3" if codes else "pair, resign, CE-107113-3…", min_length=2, max_length=300)
        self.add_item(ui.Label(
            text="Error code" if codes else "What are you looking for?", component=self.text,
            description="Exactly as the PS4, PS5 or the app shows it." if codes else "A guide, a problem, an error message or an error code."))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await run(interaction, self.text.value.strip().lstrip("="))


async def _error_code(interaction, text: str) -> None:
    """A PlayStation or GarlicTransfer code: what the wiki, GarlicSaves and the app know about it."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    await ready()
    gt_code = GT_ERROR_RE.search(text)
    code = gt_code[0].upper() if gt_code else playstation_errors.normalize_code(playstation_errors.find_code(text))
    view, files = await make(f"e:{code}", helper=interaction.guild is not None and may_show_guides(interaction.user), seconds=10)
    await interaction.followup.send(view=view, files=files, ephemeral=True, allowed_mentions=NO_PINGS)


def is_wiki_button(interaction) -> bool:
    return (interaction.type == discord.InteractionType.component
            and str((interaction.data or {}).get("custom_id") or "").startswith(PREFIX))


async def pressed(interaction: discord.Interaction) -> None:
    try:
        await _pressed(interaction)
    except discord.HTTPException as exc:  # a closed card, or Discord gave up waiting
        log.warning("wiki: could not answer a button: %s", exc)


async def _pressed(interaction: discord.Interaction) -> None:
    """A button or menu of a card: changes a private card, or opens a private copy of a public one."""
    data = interaction.data or {}
    custom_id = str(data.get("custom_id") or "")
    mark = MARK_RE.match(custom_id, len(PREFIX))
    meant_for, copy = mark[1], bool(mark[2])
    custom_id = PREFIX + custom_id[mark.end():]
    target = (data.get("values") or [""])[0] if custom_id.startswith(SELECT_ID) else custom_id[len(PREFIX):].partition(":")[2]
    own = bool(interaction.message and interaction.message.flags.ephemeral) or interaction.guild is None
    helper = interaction.guild is not None and may_show_guides(interaction.user)

    async def private(view, files=()) -> None:
        await interaction.response.send_message(view=view, files=list(files), ephemeral=True, allowed_mentions=NO_PINGS)

    presses = _too_many_presses(interaction.user)
    if presses:
        if presses == PRESSES + 1:
            await private(_note("Slow down", f"Wait {PRESS_SECONDS} seconds before you press more buttons."))
        else:
            await interaction.response.defer()
        return
    if meant_for and meant_for != str(interaction.user.id):
        await private(_note("This guide is for someone else", "Use `/wiki` to open your own."))
        return
    if target in ("q", "f"):
        await interaction.response.send_modal(SearchForm(codes=target == "q"))
        return
    if not await ready():
        await private(_note(*NOT_LOADED))
        return
    if target[:2] in ("x:", "w:", "u:"):
        await _share(interaction, target[0], target[2:], private)
        return
    if copy and own and target.startswith("o:") and "|" not in target:
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass  # dismissed already
        return
    if own and target.startswith("e:"):  # may ask GarlicSaves again
        await interaction.response.defer()
        view, files = await make(target, helper=helper, seconds=6)
        await interaction.edit_original_response(view=view or _still(menu_card()), attachments=files, allowed_mentions=NO_PINGS)
        return
    view, files = await make(target, helper=helper, copy=copy)
    if view is None:
        view = _still(menu_card())  # the page or the step is gone from the wiki
    if own:
        await interaction.response.edit_message(view=view, attachments=files, allowed_mentions=NO_PINGS)
    else:
        await private(view, files)


async def _share(interaction, kind: str, target: str, private) -> None:
    """The buttons of helpers: x shows the guide to everyone, w asks for a member, u shows it to that member."""
    if interaction.guild is None or not may_show_guides(interaction.user):
        await private(_note("Not possible", "Only helpers and mods can send a guide to others."))
        return
    if kind == "w":
        await interaction.response.edit_message(view=_member_card(target), attachments=[], allowed_mentions=NO_PINGS)
        return
    await interaction.response.defer()  # finding the member and drawing can take longer than Discord waits

    async def tell(title: str, text: str) -> None:
        await interaction.followup.send(view=_note(title, text), ephemeral=True, allowed_mentions=NO_PINGS)

    here, member = target, None
    target = target.partition("|")[0]
    if kind == "u":
        member = await _picked(interaction)
        if member is None or member.bot or member.id == interaction.user.id:
            await tell("Not sent", "Pick another member of this server.")
            return
    view, files = await make(target, shared=True, member=member, seconds=6)
    if view is None:
        await tell("Not possible", "This guide is not on the wiki anymore.")
        return
    if refused := _refused(interaction, target, member):
        await tell("Not sent", refused)
        return
    items = list(view.children)
    view.clear_items()
    top = [ui.TextDisplay(f"<@{member.id}>, this should help:")] if member else []
    for item in (*top, *items, ui.TextDisplay(f"-# Sent by <@{interaction.user.id}>")):
        view.add_item(item)
    try:
        await interaction.channel.send(view=view, files=files, allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, users=[member] if member else False, replied_user=False))
    except (discord.HTTPException, AttributeError) as exc:
        log.warning("wiki: could not show a guide: %s", exc)
        await tell("Not possible", "I can't write in this channel.")
    if member:  # from the list of members back to the guide
        own, own_files = await make(here, helper=True)
        await interaction.edit_original_response(view=own, attachments=own_files, allowed_mentions=NO_PINGS)


def _member_card(target: str) -> ui.LayoutView:
    return _still(with_footer(card("Who needs this?", "It is posted in this channel and mentions them. If it has buttons, only they can use them.",
                            ui.ActionRow(ui.UserSelect(custom_id=f"{PREFIX}9:u:{target}", placeholder="Pick a member")),
                            color=Colors.INFO, actions=[_button("Go back", target, 4, "◀️")]), _footer()))


async def _picked(interaction):
    value = str(((interaction.data or {}).get("values") or [""])[0])
    if not value.isdecimal():
        return None
    if member := interaction.guild.get_member(int(value)):
        return member
    try:
        return await asyncio.wait_for(interaction.guild.fetch_member(int(value)), LOAD_SECONDS)
    except (TimeoutError, asyncio.TimeoutError, discord.DiscordException):
        return None


async def suggest(interaction: discord.Interaction, current: str) -> list:
    if current.strip():
        options = find(current)[:25]
    else:
        pages = guides()
        options = [(f"o:{anchor}", pages[anchor].title) for _, group in GROUPS for anchor in group if anchor in pages]
        options = [("m", "All guides"), *options][:25]
    gt_code = GT_ERROR_RE.search(current)
    code = gt_code[0].upper() if gt_code else playstation_errors.normalize_code(playstation_errors.find_code(current) or "")
    if code:
        choices = [app_commands.Choice(name=f"🔎 Look up {code}"[:100], value=code[:100])]
    else:
        choices = [app_commands.Choice(name=_clip("🔎 " + name, 100), value=target[:100])
                   for target, name in (await _code_choices(current))[:25]]
    return choices + [app_commands.Choice(name=_clip(("⚠️ " if target.startswith("p:") else "📖 ") + name, 100), value="=" + target)
            for target, name in options[:25 - len(choices)]]


def exact_code(text: str) -> str:
    """The code when the text is nothing but a code, also one that only the wiki has, such as 0x11."""
    text = text.strip()
    if GT_ERROR_RE.fullmatch(text):
        return text.upper()
    if playstation_errors.find_code(text) == text:
        return playstation_errors.normalize_code(text)
    page = guides().get("error-codes")
    return next((code for code, _, _ in (_wiki_codes(page) if page else ()) if code.casefold() == text.casefold()), "")


async def suggest_codes(interaction: discord.Interaction, current: str) -> list:
    """Codes for /error while typing. Before that, the ones that the wiki explains."""
    if current.strip():
        found = await _code_choices(current)
    else:
        page = guides().get("error-codes")
        found = [(target, f"{code} · {meaning}") for code, meaning, target in (_wiki_codes(page) if page else ())]
    return [app_commands.Choice(name=_clip(name, 100), value=target.removeprefix("=e:")[:100]) for target, name in found[:25]]


def register(bot, gt_codes) -> None:
    global _gt_codes
    _gt_codes = gt_codes

    @bot.tree.command(name="wiki", description="Guides and error messages of the wiki")
    # Discord shows the options of a command to everybody, so showing it to others is on the card.
    @app_commands.describe(topic="Pick a guide, or type a problem, an error message or an error code")
    @app_commands.autocomplete(topic=suggest)
    @app_commands.checks.cooldown(5, 20)
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=False)
    async def wiki_command(interaction: discord.Interaction, topic: app_commands.Range[str, 1, 500]):
        await run(interaction, topic)
