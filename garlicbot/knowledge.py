"""Text files the AI reads: the knowledge base and the private source context.

Both are read once and cached. A missing or unreadable file is logged once and
treated as empty, so the bot keeps answering.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import cache
from pathlib import Path

from . import config
from .config import log


@cache
def _read(path: Path, label: str) -> str:
    try:
        text = path.read_text("utf-8")
    except OSError as exc:
        log.warning("%s not loaded (%s): %s", label, path.name, exc.strerror or exc)
        return ""
    log.info("loaded %s (%d chars)", label, len(text))
    return text


def knowledge() -> str:
    return _read(config.KNOWLEDGE_FILE, "knowledge base")


def source_context() -> str:
    return _read(config.SOURCE_CONTEXT_FILE, "source context")


# Search, for when no AI provider answers -----------------------------------

WORD_RE = re.compile(r"[a-z0-9_.-]{3,}")
COMMON_WORDS = frozenset("""
the and for you your with that this from what when where which does have has are was were not but can cannot
how why who will would should could get got use using need want help please thanks hey just like know it's its
i'm my me we our they them there here about into onto some any all one two out off then than too very really
work works working fix issue problem question garlic garlicsaves garlicbot garlictransfer save saves
""".split())


def _words(text: str) -> set[str]:
    words = {word.strip("._-") for word in WORD_RE.findall(text.lower())}
    # "transfers" finds "transfer", "decrypting" finds "decrypt".
    return {re.sub(r"(?:ing|ed|s)$", "", word) if len(word) > 5 else word
            for word in words if len(word) > 2 and word not in COMMON_WORDS}


# Lines of the guide written for the AI, not for members.
INSTRUCTION_RE = re.compile(r"\b(?:lead with|tell them|do not (?:tell|guess|invent|assume)|ask for the exact|link the latest|"
                            r"unless the user|for basic windows users|you are garlicbot)\b", re.I)


@cache
def _entries(text: str) -> tuple[tuple[str, str, frozenset[str]], ...]:
    """(section, line, words) for each bullet, step or sentence line of the guide."""
    section = ""
    found = []
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("#"):
            section = line.lstrip("# ")
        elif len(line) > 30 and section and not line.startswith(("---", "`", "|")) and not INSTRUCTION_RE.search(line):
            line = re.sub(r"^(?:[-*]|\d+\.)\s+", "", line)
            found.append((section, line, frozenset(_words(f"{section} {line}"))))
    return tuple(found)


def search(question: str, limit: int = 3) -> tuple[str, list[str]] | None:
    """The best section of the public guide and its closest lines, or None.

    Only the knowledge base is searched: the source context is private.
    """
    wanted = _words(question)
    entries = _entries(knowledge())
    if not wanted or not entries:
        return None
    frequency = Counter(word for _section, _line, words in entries for word in words)
    scored = []
    for position, (section, line, words) in enumerate(entries):
        common = wanted & words
        score = sum(math.log(len(entries) / frequency[word]) for word in common)
        # One shared everyday word is a coincidence, not an answer.
        if len(common) >= 2 or (len(wanted) == 1 and common and score > 3.5):
            scored.append((score, -position, section, line))
    if not scored:
        return None
    scored.sort(reverse=True)
    best, _position, section, _line = scored[0]
    if best < 4:
        return None
    return section, [line for score, _, name, line in scored if name == section and score >= best / 2][:limit]


def reload() -> None:
    _read.cache_clear()
    _entries.cache_clear()
