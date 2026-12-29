"""/addemoji: copy up to 50 custom emojis to the server.

Accepts emojis typed in the option (<:name:id>, <a:name:id>) and the image
links people paste when they cannot use an emoji, alone or as [name](link).
Only the emoji ID is kept: images always come from Discord's own CDN, so a
member can never make the bot open another address.
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import aiohttp
import discord
from discord import app_commands, ui

from .config import log
from .ui import NO_PINGS, SEP, Colors, bullet_list, subtext
from .ui import signed_card as card

MAX_EMOJIS = 50
MAX_BYTES = 256 * 1024
PAGE_SIZE = 9  # Discord shows nine images as a regular 3 x 3 grid
SIZES = (128, 96, 64, 48)
CREATE_TIMEOUT = 45  # a longer wait means Discord is limiting emoji creation
CDN = "https://cdn.discordapp.com/emojis"
HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}

TOKEN_RE = re.compile(
    r"<(?P<animated>a?):(?P<name>\w{2,32}):(?P<id>\d{15,21})>"
    r"|\[(?P<label>[^\]\n]{1,100})\]\(<?(?P<labelled>https?://[^\s)>]+)>?\)"
    r"|<?(?P<url>https?://[^\s<>]+)>?"
    r"|(?P<other>[^\s<]+|<)")
PATH_RE = re.compile(r"/emojis/(\d{15,21})(?:\.(png|webp|gif|jpe?g|avif))?/?")


@dataclass
class Candidate:
    id: int
    name: str
    animated: bool
    image: bytes = b""

    @property
    def url(self) -> str:
        return f"{CDN}/{self.id}.{'gif' if self.animated else 'png'}?size=128"

    @property
    def token(self) -> str:
        return f"<{'a' if self.animated else ''}:{self.name}:{self.id}>"


@dataclass
class Selection:
    emojis: list[Candidate] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def kind(self, animated: bool) -> list[Candidate]:
        return [emoji for emoji in self.emojis if emoji.animated is animated]


def clean_name(value: str, emoji_id: int) -> str:
    name = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")[:32]
    return name if len(name) >= 2 else f"emoji_{emoji_id % 10_000:04d}"


def _from_url(url: str, label: str | None) -> Candidate | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    match = PATH_RE.fullmatch(parts.path)
    if host not in HOSTS or not match:
        return None
    query = parse_qs(parts.query)
    emoji_id = int(match[1])
    animated = match[2] == "gif" or query.get("animated", [""])[0].lower() == "true"
    return Candidate(emoji_id, clean_name(label or query.get("name", [""])[0], emoji_id), animated)


def parse(text: str) -> Selection:
    """Every emoji of the text once, in order, plus what could not be used."""
    selection = Selection()
    seen: set[int] = set()
    names: set[str] = set()
    ignored = extra = 0
    for match in TOKEN_RE.finditer(text):
        if match["id"]:
            emoji = Candidate(int(match["id"]), match["name"], bool(match["animated"]))
        elif url := match["labelled"] or match["url"]:
            emoji = _from_url(url, match["label"])
        else:
            emoji = None
        if emoji is None:
            ignored += 1
            continue
        if emoji.id in seen:
            continue
        seen.add(emoji.id)
        if len(selection.emojis) >= MAX_EMOJIS:
            extra += 1
            continue
        base, number = emoji.name, 2
        while emoji.name.lower() in names:
            emoji.name = f"{base[:29]}_{number}"
            number += 1
        names.add(emoji.name.lower())
        selection.emojis.append(emoji)
    if ignored:
        selection.skipped.append(f"**{ignored}** item{'s' * (ignored > 1)} that {'are' if ignored > 1 else 'is'} "
                                 "not a custom emoji or a Discord emoji link")
    if extra:
        selection.skipped.append(f"**{extra}** over the limit of {MAX_EMOJIS} at a time")
    return selection


def free_slots(guild, animated: bool) -> int:
    used = sum(1 for emoji in guild.emojis if emoji.animated is animated)
    return max(0, guild.emoji_limit - used)


def _names(emojis: Iterable[Candidate], limit: int = 8) -> str:
    names = [f"`{emoji.name}`" for emoji in emojis]
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def fit_to_server(selection: Selection, guild) -> None:
    """Drop what the server already has and what does not fit in its slots."""
    ids = {emoji.id for emoji in guild.emojis}
    names = {emoji.name.lower() for emoji in guild.emojis}
    present = [emoji for emoji in selection.emojis if emoji.id in ids or emoji.name.lower() in names]
    if present:
        selection.skipped.append(f"Name already on this server: {_names(present)}")
    kept = [emoji for emoji in selection.emojis if emoji not in present]
    for animated, label in ((False, "static"), (True, "animated")):
        group = [emoji for emoji in kept if emoji.animated is animated]
        over = group[free_slots(guild, animated):]
        if over:
            selection.skipped.append(f"No free {label} slot left: {_names(over)}")
            kept = [emoji for emoji in kept if emoji not in over]
    selection.emojis = kept


async def _read(session: aiohttp.ClientSession, url: str) -> bytes | None:
    """The image, b"" when it is too big, None when it does not exist."""
    async with session.get(url, allow_redirects=False) as response:
        if response.status != 200 or not response.headers.get("Content-Type", "").startswith("image/"):
            return None
        data = await response.content.read(MAX_BYTES + 1)
        while len(data) <= MAX_BYTES and (more := await response.content.read(MAX_BYTES + 1 - len(data))):
            data += more
        return data if len(data) <= MAX_BYTES else b""


async def _download(session: aiohttp.ClientSession, emoji: Candidate) -> bool:
    for animated in dict.fromkeys((emoji.animated, False)):  # a ".gif" link may be a static emoji
        for size in SIZES:
            data = await _read(session, f"{CDN}/{emoji.id}.{'gif' if animated else 'png'}?size={size}")
            if data is None:
                break
            if data:
                emoji.image, emoji.animated = data, animated
                return True
    return False


async def download_all(selection: Selection) -> None:
    limit = asyncio.Semaphore(8)

    async def fetch(session, emoji):
        async with limit:
            try:
                return await _download(session, emoji)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                return False

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        found = await asyncio.gather(*(fetch(session, emoji) for emoji in selection.emojis))
    missing = [emoji for emoji, ok in zip(selection.emojis, found, strict=True) if not ok]
    if missing:
        selection.skipped.append(f"Image not found, too big or deleted: {_names(missing)}")
        selection.emojis = [emoji for emoji in selection.emojis if emoji not in missing]


# Cards --------------------------------------------------------------------

def _plural(count: int, word: str = "emoji") -> str:
    return f"{count} {word}{'s' * (count != 1)}"


def _skipped_block(skipped: list[str]) -> list:
    return [SEP, "**Left out**\n" + bullet_list(skipped)] if skipped else []


def empty_card(selection: Selection):
    return card("Nothing to add", "Put emojis or Discord emoji links in the option, separated by spaces.",
                *_skipped_block(selection.skipped), color=Colors.WARN)


def progress_card(done: int, total: int):
    filled = round(10 * done / total) if total else 10
    return card("Adding emojis…", f"{'🟩' * filled}{'⬛' * (10 - filled)}\n**{done}** of **{total}**",
                color=Colors.INFO)


def result_card(created: list, failed: list[str], left: list[Candidate]):
    static = " ".join(str(emoji) for emoji in created if not emoji.animated)
    animated = " ".join(str(emoji) for emoji in created if emoji.animated)
    blocks: list = []
    if static:
        blocks += [SEP, f"**🖼️ Static**\n{static}"]
    if animated:
        blocks += [SEP, f"**✨ Animated**\n{animated}"]
    if failed:
        blocks += [SEP, "**Not added**\n" + bullet_list(failed[:10])]
    if left:
        # Ready to paste in the command again.
        blocks += [SEP, f"**⏳ {_plural(len(left))} left**\nDiscord limits how many emojis a server can add in a "
                        "short time. Run `/addemoji` again later with:",
                   f"```\n{' '.join(emoji.token for emoji in left)}\n```"]
    title = f"✅ {_plural(len(created))} added" if created else "No emoji added"
    return card(title, *blocks, color=(Colors.WARN if failed or left else Colors.OK) if created else Colors.ERROR)


class Preview(ui.LayoutView):
    """Static and animated tabs, a 3 x 3 grid with pages, then Add or Cancel."""

    def __init__(self, selection: Selection, guild):
        super().__init__(timeout=300)
        self.selection, self.guild = selection, guild
        self.animated = not selection.kind(False)
        self.page = 0
        self.message: discord.InteractionMessage | None = None
        self.build()

    def _button(self, label, callback, style=discord.ButtonStyle.secondary, **options):
        button = ui.Button(label=label, style=style, **options)
        button.callback = callback
        return button

    def build(self) -> None:
        self.clear_items()
        emojis = self.selection.kind(self.animated)
        pages = max(1, -(-len(emojis) // PAGE_SIZE))
        self.page = min(self.page, pages - 1)
        shown = emojis[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]
        total = len(self.selection.emojis)

        tabs = []
        for animated, label, icon in ((False, "Static", "🖼️"), (True, "Animated", "✨")):
            count = len(self.selection.kind(animated))
            tabs.append(self._button(
                f"{label} · {count}", self._show(animated), emoji=icon, disabled=not count,
                style=discord.ButtonStyle.primary if animated is self.animated else discord.ButtonStyle.secondary))
        gallery = ui.MediaGallery(*(discord.MediaGalleryItem(emoji.url, description=emoji.name) for emoji in shown))
        slots = " · ".join(f"{free_slots(self.guild, animated)} {label}"
                           for animated, label in ((False, "static"), (True, "animated")))
        blocks: list = [subtext(f"Free slots on this server: {slots}"), ui.ActionRow(*tabs), gallery,
                        " ".join(f"`:{emoji.name}:`" for emoji in shown)]
        if pages > 1:
            blocks.append(ui.ActionRow(
                self._button("◀", self._turn(-1), disabled=self.page == 0),
                self._button(f"{self.page + 1} / {pages}", self._turn(0), disabled=True),
                self._button("▶", self._turn(1), disabled=self.page == pages - 1)))
        blocks += _skipped_block(self.selection.skipped)
        blocks += [SEP, ui.ActionRow(
            self._button(f"Add {_plural(total)}", self.confirm, discord.ButtonStyle.success),
            self._button("Cancel", self.cancel))]
        card(f"Add {_plural(total)}?", *blocks, color=Colors.BRAND, view=self)

    def _show(self, animated: bool):
        async def callback(interaction: discord.Interaction):
            self.animated, self.page = animated, 0
            self.build()
            await interaction.response.edit_message(view=self)
        return callback

    def _turn(self, step: int):
        async def callback(interaction: discord.Interaction):
            self.page += step
            self.build()
            await interaction.response.edit_message(view=self)
        return callback

    async def cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(view=card("Cancelled", "No emoji was added.", color=Colors.MUTED))

    async def confirm(self, interaction: discord.Interaction):
        problem = permission_problem(interaction)
        if problem or interaction.guild.id in _running:
            await interaction.response.send_message(
                view=problem or card("Already adding emojis", "Wait for the current import to finish.",
                                     color=Colors.WARN), ephemeral=True)
            return
        self.stop()
        emojis = self.selection.emojis
        _running.add(interaction.guild.id)
        try:
            await interaction.response.edit_message(view=progress_card(0, len(emojis)))
            await _import(interaction, emojis)
        finally:
            _running.discard(interaction.guild.id)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=card("Expired", "Run `/addemoji` again to add these emojis.",
                                                  color=Colors.MUTED))
            except discord.HTTPException:
                pass


# Command ------------------------------------------------------------------

_running: set[int] = set()


def permission_problem(interaction: discord.Interaction):
    """A card explaining the missing permission, or None."""
    member, app = interaction.permissions, interaction.app_permissions
    if not (member.create_expressions or member.manage_expressions):
        return card("You can't add emojis here", "You need the **Create Expressions** permission on this server.",
                    color=Colors.ERROR)
    if not app.create_expressions:
        return card("I can't add emojis here", "Give my role the **Create Expressions** permission, then try again.",
                    color=Colors.ERROR)
    return None


async def _edit(interaction: discord.Interaction, view) -> None:
    try:
        await interaction.edit_original_response(view=view)
    except discord.HTTPException as exc:  # the interaction expires after 15 minutes
        log.info("emoji import: could not update the card: %s", exc)


async def _import(interaction: discord.Interaction, emojis: list[Candidate]) -> None:
    guild, member = interaction.guild, interaction.user
    created, failed, left = [], [], []
    full: set[bool] = set()
    for index, emoji in enumerate(emojis):
        if emoji.animated in full:
            failed.append(f"`{emoji.name}`: no free slot left")
            continue
        try:
            created.append(await asyncio.wait_for(
                guild.create_custom_emoji(name=emoji.name, image=emoji.image,
                                          reason=f"/addemoji by {member} ({member.id})"), CREATE_TIMEOUT))
        except asyncio.TimeoutError:
            left = emojis[index:]
            break
        except discord.Forbidden:
            failed.append(f"{_plural(len(emojis) - index)}: I lost the **Create Expressions** permission")
            break
        except discord.HTTPException as exc:
            if exc.code in (30008, 30018):  # maximum number of (animated) emojis reached
                full.add(emoji.animated)
                failed.append(f"`{emoji.name}`: no free slot left")
            else:
                failed.append(f"`{emoji.name}`: Discord refused the image")
            log.warning("emoji import: %s refused in %s: %s", emoji.name, guild.name, exc)
        if (index + 1) % 5 == 0 and index + 1 < len(emojis):
            await _edit(interaction, progress_card(index + 1, len(emojis)))
    log.info("emoji import in %s by %s: %d added, %d failed, %d left", guild.name, member,
             len(created), len(failed), len(left))
    await _edit(interaction, result_card(created, failed, left))


async def start(interaction: discord.Interaction, emojis: str) -> None:
    problem = permission_problem(interaction)
    if problem:
        await interaction.response.send_message(view=problem, ephemeral=True)
        return
    selection = parse(emojis)
    if selection.emojis:
        fit_to_server(selection, interaction.guild)
    if not selection.emojis:
        await interaction.response.send_message(view=empty_card(selection), ephemeral=True, allowed_mentions=NO_PINGS)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    await download_all(selection)
    # A ".gif" link can turn out to be static, so slots are counted again.
    fit_to_server(selection, interaction.guild)
    if not selection.emojis:
        await interaction.edit_original_response(view=empty_card(selection))
        return
    view = Preview(selection, interaction.guild)
    view.message = await interaction.edit_original_response(view=view)


def register(bot) -> None:
    @bot.tree.command(name="addemoji", description="Add up to 50 emojis to this server")
    @app_commands.guild_only()
    @app_commands.default_permissions(create_expressions=True)
    @app_commands.checks.cooldown(2, 30)
    @app_commands.describe(emojis="Emojis or Discord emoji links, separated by spaces (static and animated)")
    async def addemoji(interaction: discord.Interaction, emojis: app_commands.Range[str, 1, 6000]):
        await start(interaction, emojis)
