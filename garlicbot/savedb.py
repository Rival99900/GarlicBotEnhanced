"""/savedb: search the community saves of GarlicSaves, only in the saves channel.

The Save DB API only knows exact title IDs, so a name is first looked up with the
title search of the website, the same one as /tools/title-lookup. Needs the
GarlicSaves key of /free-save. Nothing is downloaded: members open the save on the site.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import unicodedata
from dataclasses import dataclass

import aiohttp
import discord
from discord import app_commands, ui

from . import config, free_save, games
from .config import log
from .ui import NO_PINGS, SEP, WIKI_LINK, Colors, Link, card, escape, link_button, with_footer

SEARCH_TIMEOUT = 15
SUGGEST_TIMEOUT = 2.2  # Discord waits three seconds for suggestions
SUGGEST_PAUSE = 0.3  # the website waits this long while somebody types too
TITLE_SECONDS, SAVES_SECONDS = 3600, 600
CACHE_SIZE = 500
MAX_TITLES = 40  # one game has a title ID for every region and edition
TITLE_LIMIT = 20  # the title search stops here
GUESS_SECONDS = 12  # no new guess after this long
SIMILAR = 0.6
FAST_SECONDS = 1.5  # most answers are ready before Discord needs a "thinking" message
PER_PAGE = 5
VIEW_TIMEOUT = 600
COOLDOWN = 10
# Searches are answered for everyone, until the channel would fill up. Then only the member who searched sees them.
PUBLIC_SECONDS = 120
PUBLIC_PER_MEMBER, PUBLIC_PER_CHANNEL = 2, 6
MAX_RUNNING = 10
KEY_PAUSE = 300  # after a refused key
TITLE_ID_RE = re.compile(r"(PPSA|CUSA)[\s_-]?(\d{5})", re.I)
URL_RE = re.compile(r"(?:https?://|www\.|discord\.gg/)\S+", re.I)

_titles: dict[str, tuple[float, list]] = {}
_saves: dict[str, tuple[float, list]] = {}
_slots = asyncio.Semaphore(4)  # requests to GarlicSaves at the same time
_suggest_slots = asyncio.Semaphore(2)  # typing never delays a search
_typing: dict[int, str] = {}
_running: set[int] = set()
_public: list[tuple[float, int, int, tuple]] = []  # (time, channel, member, search)
_pause: tuple[float, SearchError] | None = None


class SearchError(Exception):
    """A failure with a message the member can read."""


class KeyRefused(SearchError):
    """Asking again with this key is useless."""


@dataclass(frozen=True)
class Title:
    id: str
    name: str
    platform: str
    region: str


@dataclass(frozen=True)
class Save:
    id: int
    game: str
    title_id: str
    platform: str
    region: str
    description: str
    score: int


# Channel ------------------------------------------------------------------

def _plain(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def is_saves_channel(channel) -> bool:
    """"💾・saves" counts as "saves", "troublesome-saves" does not. Threads count with their channel."""
    wanted = _plain(config.SAVES_CHANNEL)
    return any(_plain(getattr(place, "name", None) or "") == wanted
               for place in (channel, getattr(channel, "parent", None)) if place is not None)


def _wrong_channel_card(guild):
    found = next((channel for channel in getattr(guild, "text_channels", None) or [] if is_saves_channel(channel)), None)
    where = found.mention if found else f"a channel called **{escape(config.SAVES_CHANNEL)}**"
    return with_footer(card("Not in this channel", f"Save search only works in {where}.", color=Colors.WARN))


# GarlicSaves --------------------------------------------------------------

def _key() -> str:
    try:
        key = free_save.KEY_FILE.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        if not isinstance(exc, FileNotFoundError):
            log.error("savedb: can't read %s: %s", free_save.KEY_FILE, type(exc).__name__)
        key = ""
    return key or os.environ.get("GARLICBOT_SAVE_WORKER_KEY", "").strip()


def _headers() -> dict[str, str]:
    headers = {"X-Worker-Key": _key()}
    if free_save.INSTALLATION_ID:
        headers["X-Installation-Id"] = free_save.INSTALLATION_ID
    return headers


def _remember(cache: dict, key: str, value: list) -> list:
    while len(cache) >= CACHE_SIZE:
        del cache[next(iter(cache))]
    cache[key] = (time.monotonic(), value)
    return value


def _cached(cache: dict, key: str, seconds: float):
    when, value = cache.get(key, (float("-inf"), None))
    return value if time.monotonic() - when < seconds else None


def _stop_asking(seconds: float, problem: SearchError) -> SearchError:
    """Every member gets the same answer for a while, without a request to GarlicSaves."""
    global _pause
    _pause = (time.monotonic() + seconds, problem)
    return problem


async def _get(session, url: str, params: dict, headers=None, slots=None) -> dict:
    if _pause and time.monotonic() < _pause[0] and (headers or not isinstance(_pause[1], KeyRefused)):
        raise type(_pause[1])(str(_pause[1]))
    # No redirects: the key must never go to another address.
    try:
        async with slots or _slots, session.get(url, params=params, headers=headers, allow_redirects=False,
                                       timeout=aiohttp.ClientTimeout(total=SEARCH_TIMEOUT)) as response:
            if response.status == 429:
                wait = str(response.headers.get("Retry-After") or "")
                raise _stop_asking(min(int(wait), 300) if wait.isdecimal() else 30,
                                   SearchError("GarlicSaves is busy. Try again in a minute."))
            if headers and response.status in (401, 403):
                log.error("savedb: GarlicSaves refused the key (HTTP %s). Get one with: python -m garlicbot.login", response.status)
                raise _stop_asking(KEY_PAUSE, KeyRefused(
                    "Save search is not set up correctly. Staff can find the reason in the bot's log."))
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            body = await response.json(content_type=None)
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        log.warning("savedb: %s failed: %s", url, exc or type(exc).__name__)
        raise SearchError("GarlicSaves didn't answer. Try again soon.") from exc
    if not isinstance(body, dict):
        raise SearchError("GarlicSaves didn't answer. Try again soon.")
    return body


async def _title_rows(session, pattern: str, slots=None) -> list[Title]:
    found = _cached(_titles, pattern, TITLE_SECONDS)
    if found is None:
        rows = (await _get(session, config.TITLE_SEARCH_API, {"q": pattern}, slots=slots)).get("results")
        found = []
        for row in rows if isinstance(rows, list) else []:
            match = TITLE_ID_RE.fullmatch(str(row.get("title_id") or "")) if isinstance(row, dict) else None
            if match and row.get("name"):
                found.append(Title((match[1] + match[2]).upper(), str(row["name"])[:200],
                                   str(row.get("platform") or "").upper()[:3], str(row.get("region") or "")[:10]))
        _remember(_titles, pattern, found)
    return found


async def find_titles(session, meant: list[list[str]], *, typing: bool = False) -> tuple[list[Title], bool]:
    """(titles, whether there may be more), the closest names first and every game once before the next region."""
    slots = _suggest_slots if typing else None
    found: dict[str, Title] = {}
    more = False

    async def look(name, searches, optional=False) -> bool:
        full = False
        answers = await asyncio.gather(*(_title_rows(session, search, slots) for search in searches), return_exceptions=True)
        for answer in answers:
            if isinstance(answer, BaseException):
                if optional and isinstance(answer, SearchError):
                    continue
                raise answer
            full = full or len(answer) >= TITLE_LIMIT
            found.update((title.id, title) for title in answer if games.matches(title.name, name))
        return full

    for name in meant:
        strict, loose = games.patterns(name), games.patterns(name, strict=False)
        full = await look(name, strict)
        if not full and loose != strict:
            full = await look(name, loose)  # "Modern Warfare® III" has a symbol before the number
        if full and (not typing or games.is_series(name)):
            searches = [pattern for part in games.parts(name) for pattern in games.patterns(part)]
            await look(name, searches, optional=True)
        more = more or full

    by_name: dict[str, list[Title]] = {}
    for title in found.values():
        by_name.setdefault(games.key(title.name), []).append(title)
    starts = tuple(games.joined(name) for name in meant)
    ordered = sorted(by_name.items(), key=lambda item: (item[0] not in starts,
                                                        not item[0].startswith(starts), len(item[0])))
    groups = [sorted(titles, key=lambda title: title.platform != "PS5") for _, titles in ordered]
    turns = max(map(len, groups), default=0)
    return [group[turn] for turn in range(turns) for group in groups if turn < len(group)], more


async def _saves_of(session, title: Title) -> list[Save]:
    found = _cached(_saves, title.id, SAVES_SECONDS)
    if found is None:
        rows = (await _get(session, config.SAVEDB_API, {"title_id": title.id}, _headers())).get("entries")
        found = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or type(row.get("id")) is not int:
                continue
            score = row.get("score")
            found.append(Save(row["id"], title.name or str(row.get("title") or title.id)[:200], title.id,
                              str(row.get("platform") or title.platform).upper()[:3], title.region,
                              str(row.get("description") or ""), score if type(score) is int else 0))
        _remember(_saves, title.id, found)
    return found


@dataclass(frozen=True)
class Found:
    name: str
    saves: list  # the best score first
    known: bool  # there is a game with that name
    more: bool = False  # not every game with that name was checked
    note: str = ""  # why these saves are not exactly what was asked for


async def _saves_for(session, titles: list[Title]) -> list[Save]:
    # The first one alone: a refused key fails here, not once for every region.
    results = []
    if titles:
        try:
            results.append(await _saves_of(session, titles[0]))
        except KeyRefused:
            raise
        except SearchError as exc:
            results.append(exc)
    results += await asyncio.gather(*(_saves_of(session, title) for title in titles[1:]), return_exceptions=True)
    problems = [result for result in results if isinstance(result, BaseException)]
    for problem in problems:
        if not isinstance(problem, SearchError):
            raise problem
    if problems and len(problems) == len(results):
        raise problems[0]
    saves = {save.id: save for result in results if isinstance(result, list) for save in result}
    return sorted(saves.values(), key=lambda save: (-save.score, -save.id))


async def search(game: str, platform: str | None = None) -> Found:
    """The saves of a game. Without any: a likely typo, the same series or the other console, with a note."""
    started = time.monotonic()
    async with aiohttp.ClientSession() as session:
        if match := TITLE_ID_RE.fullmatch(game.strip()):
            name = (match[1] + match[2]).upper()
            return Found(name, await _saves_for(session, [Title(name, "", "", "")]), True)
        name = " ".join(game.split())
        if len("".join(games.words(name))) < 2:
            raise SearchError("Write at least two letters of the game's name.")
        known, other_console = False, None
        for number, meant in enumerate([games.names(name), *games.guesses(name)]):
            if number and time.monotonic() - started > GUESS_SECONDS:
                break
            titles, more = await find_titles(session, meant)
            if number:  # a guess: only titles that look like what was written, or the same series
                titles = [title for title in titles if games.similar(title.name, name) >= SIMILAR]
            if platform:
                titles.sort(key=lambda title: title.platform != platform)
            known = known or bool(titles) and not number
            more = more or len(titles) > MAX_TITLES
            saves = await _saves_for(session, titles[:MAX_TITLES])
            wanted = [save for save in saves if not platform or save.platform == platform]
            close = escape(name)
            if wanted:
                note = ("" if not number else f"Nobody has shared a save for **{close}** yet. These are the closest games:" if known
                        else f"I couldn't find **{close}**. Did you mean one of these?")
                return Found(name, wanted, known, more, note)
            if saves and not other_console:
                other_console = Found(name, saves, known, more, f"There are none for {platform}. These are for the other console:")
    return other_console or Found(name, [], known, more)


# Cards --------------------------------------------------------------------

def _save_row(save: Save, name_it: bool) -> ui.Section:
    """One save with its own button. name_it: the card has saves of more than one game."""
    # Written by members of the website, so links in it are not shown.
    words = " ".join(URL_RE.sub("(link removed)", save.description).split())
    words = words if len(words) <= 150 else words[:149].rstrip() + "…"
    details = " · ".join(part for part in (
        save.platform, save.region, f"`{save.title_id}`", f"👍\u00a0{save.score}" if save.score > 0 else "") if part)
    lines = [f"**{escape(save.game)}**"] if name_it else []
    return ui.Section("\n".join([*lines, escape(words) or "*No description*", f"-# {details}"]),
                      accessory=link_button(Link("Open", f"{config.SAVEDB_URL}/{save.id}")))


def _database_link() -> Link:
    return Link("Open Save DB", config.SAVEDB_URL, "💾")


def _message_card(title: str, text: str, color=Colors.MUTED):
    return with_footer(card(title, text, color=color, links=[_database_link(), WIKI_LINK]))


MORE_TEXT = "Many games match that. Write more of the name, like the number, to be sure nothing is missing."


class SavesView(ui.LayoutView):
    """The saves that were found, five at a time. Only the member who searched turns the pages."""

    def __init__(self, found: Found, user_id: int):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.name, self.saves, self.more, self.user_id = found.name, found.saves, found.more, user_id
        self.note = found.note
        called = {save.game for save in self.saves}
        self.one_game = len(called) == 1
        if self.one_game:
            self.name = called.pop()
        self.page, self.message = 0, None
        self.build()

    @property
    def pages(self) -> int:
        return (len(self.saves) + PER_PAGE - 1) // PER_PAGE

    def build(self, buttons: bool = True) -> None:
        """Title, one row per save with a line above it, the pages, then the links."""
        self.clear_items()
        title = "### 💾 " + ("Closest saves" if self.note and not self.one_game else escape(self.name))
        count = f"-# {len(self.saves)} community save" + ("s" if len(self.saves) != 1 else "")
        rows = []
        for save in self.saves[self.page * PER_PAGE:(self.page + 1) * PER_PAGE]:
            rows += [SEP, _save_row(save, not self.one_game)]
        pages = ui.ActionRow(*self._page_buttons()) if buttons and self.pages > 1 else None
        if not pages and self.pages > 1:
            count += f" · page {self.page + 1} of {self.pages}"
        tip = "-# Pick the platform and region of your game, and back up your own save first."
        card(None, f"{title}\n{count}", self.note, *rows, pages, SEP, f"{MORE_TEXT}\n{tip}" if self.more else tip,
             color=Colors.INFO, links=[_database_link(), WIKI_LINK], view=self)
        with_footer(self)

    def _page_buttons(self) -> list[ui.Button]:
        before, after = (ui.Button(emoji=emoji, style=discord.ButtonStyle.primary, disabled=not 0 <= self.page + step < self.pages)
                         for emoji, step in (("◀️", -1), ("▶️", 1)))
        before.callback, after.callback = self._turn(-1), self._turn(1)
        place = ui.Button(label=f"Page {self.page + 1} of {self.pages}", style=discord.ButtonStyle.secondary, disabled=True)
        return [before, place, after]

    def _turn(self, step: int):
        async def turn(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.user_id:
                await interaction.response.send_message(
                    view=_message_card("This is not your search", "Use `/savedb` to start your own."), ephemeral=True)
                return
            self.page = min(max(self.page + step, 0), self.pages - 1)
            self.build()
            await interaction.response.edit_message(view=self, allowed_mentions=NO_PINGS)
        return turn

    async def on_timeout(self) -> None:
        if self.message and self.pages > 1:
            self.build(buttons=False)
            try:
                await self.message.edit(view=self, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass  # deleted, or too old to edit


# Command ------------------------------------------------------------------

def _may_post(channel_id: int, user_id: int, wanted: tuple) -> bool:
    """Whether everyone sees this answer: not twice the same one, and only a few from one member or in one channel."""
    now = time.monotonic()
    _public[:] = [post for post in _public if now - post[0] < PUBLIC_SECONDS]
    here = [post for post in _public if post[1] == channel_id]
    return (len(here) < PUBLIC_PER_CHANNEL and sum(post[2] == user_id for post in here) < PUBLIC_PER_MEMBER
            and all(post[3] != wanted for post in here))


async def run(interaction: discord.Interaction, game: str, platform: str | None = None) -> None:
    user_id, channel = interaction.user.id, interaction.channel
    problem = None
    if not is_saves_channel(channel):
        problem = _wrong_channel_card(interaction.guild)
    elif user_id in _running:
        problem = _message_card("One search at a time", "Your last search is still running.")
    elif len(_running) >= MAX_RUNNING:
        problem = _message_card("Many people are searching", "Try again in a few seconds.", Colors.WARN)
    if problem:
        await interaction.response.send_message(view=problem, ephemeral=True, allowed_mentions=NO_PINGS)
        return
    _running.add(user_id)
    try:
        await _answer(interaction, game, platform)
    finally:
        _running.discard(user_id)


async def _find(game: str, platform: str | None, user_id: int):
    """(card, whether everyone may see it)"""
    try:
        found = await search(game, platform)
    except SearchError as exc:
        return _message_card("No search right now", str(exc), Colors.WARN), False
    except Exception:
        log.exception("savedb: the search failed")
        return _message_card("No search right now", "Something went wrong on my side. The error was logged.", Colors.ERROR), False
    if found.saves:
        return SavesView(found, user_id), not found.note  # a guess is only shown to the member who searched
    on = f" on {platform}" if platform else ""
    if found.known:
        text = f"Nobody has shared one{on}. If you have a good one, you can add it to Save DB."
        return _message_card(f"No saves for {escape(found.name)} yet", MORE_TEXT if found.more else text), False
    return _message_card(f"I don't know {escape(found.name)}", f"No game with that name{on}. Write a part of the full name, "
                         "like `god of war`, or the title ID, like `PPSA12345`."), False


async def _answer(interaction: discord.Interaction, game: str, platform: str | None) -> None:
    user_id, channel = interaction.user.id, interaction.channel
    wanted = (games.key(game), platform)
    public = _may_post(channel.id, user_id, wanted)
    if public:
        post = (time.monotonic(), channel.id, user_id, wanted)
        _public.append(post)
    task = asyncio.create_task(_find(game, platform, user_id))
    try:
        await asyncio.wait({task}, timeout=FAST_SECONDS)
        waiting = not task.done()
        if waiting:
            await interaction.response.defer(ephemeral=not public, thinking=True)
        view, good = await task
    finally:
        task.cancel()  # only matters when Discord refused the message above
    if public and not good:
        # Only results are for everyone. This also keeps the bot from repeating whatever a member typed.
        if post in _public:
            _public.remove(post)
        public = False
        if waiting:
            try:
                await interaction.delete_original_response()
            except discord.HTTPException as exc:
                log.warning("savedb: could not remove the waiting message: %s", exc)
    if waiting:
        sent = await interaction.followup.send(view=view, ephemeral=not public, allowed_mentions=NO_PINGS, wait=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=not public, allowed_mentions=NO_PINGS)
        sent = await interaction.original_response() if isinstance(view, SavesView) and view.pages > 1 else None
    if isinstance(view, SavesView) and sent:
        # A public card is edited as a normal message, because an interaction ends after 15 minutes.
        view.message = channel.get_partial_message(sent.id) if public else sent


async def suggest(interaction: discord.Interaction, current: str) -> list:
    """Names of games while the member types."""
    name = " ".join(current.split())
    if (len("".join(games.words(name))) < 3 and not games.is_series(games.names(name)[0] if games.names(name) else [])
            or TITLE_ID_RE.match(name) or not is_saves_channel(interaction.channel)):
        return []
    _typing[interaction.user.id] = name
    await asyncio.sleep(SUGGEST_PAUSE)
    if _typing.get(interaction.user.id) != name:
        return []  # still typing
    _typing.pop(interaction.user.id, None)
    try:
        async with aiohttp.ClientSession() as session:
            titles, _ = await asyncio.wait_for(find_titles(session, games.names(name), typing=True), SUGGEST_TIMEOUT)
    except (SearchError, asyncio.TimeoutError):
        return []
    choices: dict[str, str] = {}
    for title in titles:
        if len(title.name) <= 100:
            choices.setdefault(games.key(title.name), title.name)
    return [app_commands.Choice(name=choice, value=choice) for choice in list(choices.values())[:25]]


def register(bot) -> None:
    if not _key():
        log.info("/savedb is off: no GarlicSaves key in %s. Get one with: python -m garlicbot.login", free_save.KEY_FILE)
        return

    @bot.tree.command(name="savedb", description="Search community saves for a game")
    @app_commands.describe(game="Name of the game, or its title ID like PPSA12345", platform="Only PS4 or PS5 saves")
    @app_commands.choices(platform=[app_commands.Choice(name=name, value=name) for name in ("PS5", "PS4")])
    @app_commands.autocomplete(game=suggest)
    @app_commands.checks.cooldown(1, COOLDOWN, key=lambda interaction: interaction.user.id)
    @app_commands.guild_only()
    async def savedb_command(interaction: discord.Interaction, game: app_commands.Range[str, 2, 100],
                             platform: str | None = None):
        await run(interaction, game, platform)
