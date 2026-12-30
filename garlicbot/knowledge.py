"""Text files the AI reads: the knowledge base and the private source context.

Both are read once and cached. A missing or unreadable file is logged once and
treated as empty, so the bot keeps answering.
"""
from __future__ import annotations

import re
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


# Words, to find the wiki topics that fit a question ------------------------

WORD_RE = re.compile(r"[a-z0-9_.-]{3,}")
COMMON_WORDS = frozenset("""
the and for you your with that this from what when where which does have has are was were not but can cannot
how why who will would should could get got use using need want help please thanks hey just like know it's its
i'm my me we our they them there here about into onto some any all one two out off then than too very really
work works working fix issue problem question garlic garlicsaves garlicbot garlictransfer save saves
""".split())


def word_set(text: str) -> set[str]:
    words = {word.strip("._-") for word in WORD_RE.findall(text.lower().replace("re-", "re"))}  # "re-sign" is "resign"
    # "transfers" finds "transfer", "decrypting" finds "decrypt".
    return {re.sub(r"(?:ing|ed|s)$", "", word) if len(word) > 5 else word
            for word in words if len(word) > 2 and word not in COMMON_WORDS}


def reload() -> None:
    _read.cache_clear()
