"""Draws the guides of the wiki as pictures that look like its pages.

Made with Pillow from the text of the wiki, so no browser is needed. The layout is as
narrow as on a phone, because that is how wide Discord shows a picture there.

A picture is a list of blocks: ("title", text), ("text", text), ("small", text), ("heading", text),
("steps", first number, steps), ("rows", lines), ("note", title, text) and ("problems", titles).
Texts have the markdown of guides.py: **bold**, `code` and [links](url).
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import sys
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from .config import log

FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
SCALE = 2
WIDTH, MARGIN, MAX_HEIGHT = 520, 26, 1600
MAX_TEXT = 12000
BACKGROUND, BOX, LINE = "#0c0d12", "#10131c", "#262a36"
TEXT, SOFT, STRONG, LINK = "#b6bac8", "#9297a8", "#ffffff", "#aaa6ff"
ACCENT, CYAN, CODE = "#5b5ae4", "#22d3ee", "#1d2130"
NAME = "wiki.png"
KEPT = 60
DRAW_SECONDS = 1.5  # Discord waits three seconds for an answer

_warned = False
_painters = ThreadPoolExecutor(2, "wiki")  # many clicks at once wait here, not in the rest of the bot
_kept: OrderedDict[str, bytes] = OrderedDict()
_TOKEN_RE = re.compile(r"\\(.)|(\*\*)|`([^`]*)`|\[((?:\\.|[^\]\\])*)\]\([^)]*\)", re.S)


def _spans(text: str) -> list[tuple[str, str]]:
    """(text, style) pieces. Styles: text, strong, code, link."""
    spans, bold, end = [], False, 0
    for match in _TOKEN_RE.finditer(text):
        spans.append((text[end:match.start()], "strong" if bold else "text"))
        end = match.end()
        if match[1]:
            spans.append((match[1], "strong" if bold else "text"))
        elif match[2]:
            bold = not bold
        elif match[3] is not None:
            spans.append((match[3], "code"))
        else:
            spans.append((re.sub(r"\\(.)|\*\*|`", r"\1", match[4]), "link"))
    spans.append((text[end:], "strong" if bold else "text"))
    return [span for span in spans if span[0]]


class _Page:
    def __init__(self):
        from PIL import Image, ImageDraw, ImageFont
        self.image = Image.new("RGB", (WIDTH * SCALE, MAX_HEIGHT * SCALE), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)
        self.y = MARGIN
        self._fonts: dict = {}
        self._truetype = ImageFont.truetype

    def font(self, size: float, style: str = "text"):
        name = {"text": "Inter-Regular.otf", "link": "Inter-Regular.otf", "code": "Inter-Regular.otf",
                "strong": "Inter-SemiBold.otf", "title": "BricolageGrotesque-Bold.ttf"}[style]
        if (name, size) not in self._fonts:
            self._fonts[name, size] = self._truetype(os.path.join(FONTS, name), round(size * SCALE))
        return self._fonts[name, size]

    def _lines(self, text: str, size: float, width: float, base: str) -> list[list[tuple[str, str, float]]]:
        """Words with their style and place, one list per line."""
        lines = []
        for paragraph in text.split("\n"):
            line, x = [], 0.0
            # A word can hold several styles, such as "**Paired**.", and is never broken between them.
            word: list[tuple[str, str]] = []
            words = []
            for piece, style in _spans(paragraph):
                style = base if style == "text" else style
                for part in re.split(r"( +)", piece) if style != "code" else [piece]:
                    if part and not part.strip():
                        words.append(word)
                        word = []
                    elif part:
                        word.append((part, style))
            words.append(word)
            space = self.font(size, base if base == "title" else "text").getlength(" ") / SCALE
            for word in filter(None, words):
                pieces = [(part, style, self._width(part, size, style)) for part, style in word]
                total = sum(piece[2] for piece in pieces)
                if total > width:  # a path or link without spaces
                    pieces = [(letter, style, self._width(letter, size, style)) for part, style, _ in pieces for letter in part]
                    total = 0
                if line and x + total > width:
                    lines.append(line)
                    line, x = [], 0.0
                for part, style, wide in pieces:
                    if line and x + wide > width:
                        lines.append(line)
                        line, x = [], 0.0
                    line.append((part, style, x))
                    x += wide
                x += space
            lines.append(line)
        return lines

    def _width(self, text: str, size: float, style: str) -> float:
        extra = 8 if style == "code" and len(text) > 1 else 0
        return self.font(size - (1 if style == "code" else 0), style).getlength(text) / SCALE + extra

    def height(self, text: str, size: float, width: float, leading: float = 1.6, base: str = "text") -> float:
        return len(self._lines(text, size, width, base)) * size * leading

    def write(self, text: str, size: float, x: float, width: float, *, color=TEXT, leading: float = 1.6, base: str = "text") -> None:
        for line in self._lines(text, size, width, base):
            baseline = self.y + size * (leading / 2 + 0.36)
            for place, (part, style, left) in enumerate(line):
                at, font = (x + left) * SCALE, self.font(size, style)
                bottom = baseline * SCALE
                if style == "code":
                    font = self.font(size - 1, style)
                    wide = self._width(part, size, style)
                    if len(part) > 1:
                        self.draw.rounded_rectangle((at, (baseline - size * 1.02) * SCALE, at + wide * SCALE, (baseline + size * 0.38) * SCALE),
                                                    4 * SCALE, fill=CODE)
                        at += 4 * SCALE
                fill = {"strong": STRONG, "code": "#dfe2ee", "link": LINK}.get(style, color)
                self.draw.text((at, bottom), part, font=font, fill=fill, anchor="ls")
                if style == "link":
                    end = left + self._width(part, size, style)
                    if place + 1 < len(line) and line[place + 1][1] == "link":
                        end = line[place + 1][2]  # also under the space
                    self.draw.line((at, bottom + 3 * SCALE, (x + end) * SCALE, bottom + 3 * SCALE), fill=LINK, width=SCALE)
            self.y += size * leading

    def box(self, top: float, bottom: float, *, outline=LINE, fill=BOX) -> None:
        self.draw.rounded_rectangle((MARGIN * SCALE, top * SCALE, (WIDTH - MARGIN) * SCALE, bottom * SCALE), 10 * SCALE, fill=fill, outline=outline, width=SCALE)

    def rule(self, left: float = MARGIN, right: float = WIDTH - MARGIN) -> None:
        self.draw.line((left * SCALE, self.y * SCALE, right * SCALE, self.y * SCALE), fill=LINE, width=SCALE)

    def arrow(self, x: float, size: float) -> None:
        middle = self.y + size * 0.8
        self.draw.line([((x + dx) * SCALE, (middle + dy) * SCALE) for dx, dy in ((0, -4), (4, 0), (0, 4))], fill=CYAN, width=2 * SCALE, joint="curve")

    # Blocks

    def title(self, text):
        self.write(text, 27, MARGIN, WIDTH - 2 * MARGIN, color="#f1f1f4", leading=1.2, base="title")
        self.y += 8

    def heading(self, text):
        self.y += 10
        self.write(text, 19, MARGIN, WIDTH - 2 * MARGIN, color="#ececf0", leading=1.3, base="title")
        self.y += 8

    def small(self, text):
        self.write(text, 13, MARGIN, WIDTH - 2 * MARGIN, color=SOFT)
        self.y += 4

    def text(self, text, left: float = MARGIN, right: float = WIDTH - MARGIN):
        for line in text.split("\n"):
            bullet = re.match(r"( *)(?:- |(\d+)\. )(.*)", line)
            if not bullet:
                self.write(line, 16, left, right - left)
                self.y += 6
                continue
            indent = left + 9 * len(bullet[1])
            if bullet[2]:
                top = self.y
                self.write(f"**{bullet[2]}.**", 16, indent, 30)
                self.y = top
                self.write(bullet[3], 16, indent + 26, right - indent - 26)
            else:
                self.arrow(indent + 3, 16)
                self.write(bullet[3], 16, indent + 20, right - indent - 20)
            self.y += 6

    def steps(self, first, steps):
        left, right = MARGIN + 62, WIDTH - MARGIN - 16
        heights = [max(32, self.height(step, 16, right - left)) + 26 for step in steps]
        self.box(self.y, self.y + sum(heights))
        for place, (step, height) in enumerate(zip(steps, heights, strict=True)):
            top = self.y
            if place:
                self.rule(MARGIN + 1, WIDTH - MARGIN - 1)
            badge = (MARGIN + 16, top + 13, MARGIN + 46, top + 43)
            self.draw.rounded_rectangle([side * SCALE for side in badge], 7 * SCALE, fill=ACCENT)
            self.draw.text(((MARGIN + 31) * SCALE, (top + 28) * SCALE), str(first + place), font=self.font(14, "strong"), fill=STRONG, anchor="mm")
            self.y = top + 15
            self.write(step, 16, left, right - left)
            self.y = top + height
        self.y += 10

    def rows(self, rows):
        """A table: the first cell on a line of its own."""
        left, right = MARGIN + 16, WIDTH - MARGIN - 16
        texts = [(first, rest.replace(" · ", "\n")) for first, _, rest in (re.sub(r"^- ", "", row).partition(" · ") for row in rows)]
        heights = [self.height(first, 15, right - left) + (self.height(rest, 15, right - left, 1.5) if rest else 0) + 24 for first, rest in texts]
        self.box(self.y, self.y + sum(heights))
        for place, ((first, rest), height) in enumerate(zip(texts, heights, strict=True)):
            top = self.y
            if place:
                self.rule(MARGIN + 1, WIDTH - MARGIN - 1)
            self.y = top + 12
            self.write(first, 15, left, right - left)
            if rest:
                self.write(rest, 15, left, right - left, leading=1.5)
            self.y = top + height
        self.y += 10

    def note(self, title, text):
        # Measured first: the box is under the text.
        top = self.y = self.y + 6
        self.y = top + 14
        self._note_text(title, text)
        bottom = self.y + 8
        self.box(top, bottom, outline="#0e4450", fill="#0c1116")
        self.y = top + 14
        self._note_text(title, text)
        self.y = bottom + 10

    def _note_text(self, title, text):
        self.write(title, 15, MARGIN + 16, WIDTH - 2 * MARGIN - 32, color=CYAN, leading=1.4, base="title")
        self.y += 4
        self.text(text, MARGIN + 16, WIDTH - MARGIN - 16)

    def problems(self, titles):
        for title in titles:
            self.rule()
            self.y += 11
            self.arrow(MARGIN + 4, 16)
            self.write(title, 16, MARGIN + 26, WIDTH - 2 * MARGIN - 26, color="#eceef5")
            self.y += 11
        self.rule()
        self.y += 10


def paint(blocks: list[tuple]) -> bytes:
    if len(repr(blocks)) > MAX_TEXT:
        raise ValueError("too much text for a picture")
    page = _Page()
    for kind, *values in blocks:
        getattr(page, kind)(*values)
    if page.y > MAX_HEIGHT - MARGIN:
        raise ValueError("the page is too long for a picture")
    image = page.image.crop((0, 0, WIDTH * SCALE, round((page.y + MARGIN - 10) * SCALE)))
    data = io.BytesIO()
    image.quantize(64, method=2, dither=0).save(data, "PNG")
    return data.getvalue()


async def draw(blocks: list[tuple]) -> bytes | None:
    """The picture, or None when it can't be made: the card then has the text."""
    key = repr(blocks)
    if key in _kept:
        _kept.move_to_end(key)
        return _kept[key]
    try:
        picture = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_painters, paint, blocks), DRAW_SECONDS)
    except ImportError:
        global _warned
        if not _warned:
            _warned = True
            log.warning('wiki: Pillow is not installed, so guides are sent as text. Stop the bot and run: & "%s" -m pip install Pillow', sys.executable)
        return None
    except Exception as exc:
        log.warning("wiki: no picture, sending the text: %s: %s", type(exc).__name__, exc)
        return None
    _kept[key] = picture
    while len(_kept) > KEPT:
        _kept.popitem(last=False)
    return picture
