"""Support tickets in the help channel (config.HELP_CHANNEL).

A member without a role who writes in the help channel gets a private thread.
The ticket card has a category menu and a Close button; typing a number,
a category name or `!close` still works. Tickets with no activity are archived
(24 h for queue info, 48 h otherwise).

The menu and the button keep working after a restart: their custom IDs are
fixed and the view is registered once in setup_hook.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import discord
from discord import ui

from . import config
from .config import log
from .members import is_staff
from .status import fetch_status, status_card
from .ui import SEP, Colors, card, escape, reply_card, send_card, signed_card, subtext

TICKET_LOCK = asyncio.Lock()
CATEGORY_ID = "garlicbot:ticket:category"
CLOSE_ID = "garlicbot:ticket:close"


@dataclass(frozen=True)
class Category:
    number: str
    slug: str
    label: str
    emoji: str


CATEGORIES = [
    Category("1", "queue-info", "Waiting for PPR / the free queue", "⏳"),
    Category("2", "network", "GarlicTransfer or a network error", "🌐"),
    Category("3", "save-error", "Decrypt, encrypt or resign error", "💾"),
    Category("4", "account", "Account or Priority problem", "👤"),
    Category("5", "other", "Something else", "❓"),
]
BY_NUMBER = {category.number: category for category in CATEGORIES}
TICKET_CATEGORIES = {category.number: category.slug for category in CATEGORIES}
TICKET_CATEGORY_ALIASES = {
    "queue": "1", "ppr": "1", "ppr_derive": "1", "waiting": "1",
    "network": "2", "transfer": "2", "garlictransfer": "2",
    "save": "3", "decrypt": "3", "encrypt": "3", "resign": "3",
    "account": "4", "priority": "4",
    "other": "5",
}
DETAIL_PROMPTS = {
    "network": (
        "Please send the exact error code/text, GarlicTransfer version and PS5 firmware, "
        "what you were doing, and any log or screenshot. Also confirm whether Windows is set "
        "to a Private network and GarlicTransfer is allowed through the firewall."
    ),
    "save-error": (
        "Please send the operation (decrypt, encrypt or resign), exact error, job ID if available, "
        "and any log or screenshot. Include whether the job failed or is only waiting."
    ),
    "account": (
        "Please send your GarlicSaves username, what account or Priority issue you are seeing, "
        "and the relevant time or payment status if you have it. Do not send your password."
    ),
}
DEFAULT_DETAIL_PROMPT = "Please describe the issue in detail, including the exact error and any log or screenshot."


# State file ---------------------------------------------------------------

def load_state() -> dict:
    try:
        with open(config.TICKET_STATE_FILE, encoding="utf-8") as source:
            state = json.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("ticket state unreadable, starting empty: %s", exc)
        return {}
    return state if isinstance(state, dict) else {}


def save_state(state: dict) -> None:
    temporary = f"{config.TICKET_STATE_FILE}.tmp"
    with open(temporary, "w", encoding="utf-8") as out:
        json.dump(state, out, indent=2)
    os.replace(temporary, config.TICKET_STATE_FILE)


def _owner_of(state: dict, thread_id: int) -> tuple[str | None, dict | None]:
    return next(((uid, item) for uid, item in state.items()
                 if item.get("thread_id") == str(thread_id)), (None, None))


def ticket_category(text: str) -> str | None:
    normalized = re.sub(r"[^a-z0-9_]+", " ", text.lower()).strip()
    if normalized in TICKET_CATEGORIES:
        return normalized
    for alias, number in TICKET_CATEGORY_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", normalized):
            return number
    return None


def details_prompt(slug: str) -> str:
    return DETAIL_PROMPTS.get(slug, DEFAULT_DETAIL_PROMPT)


def is_ticket(thread) -> bool:
    return thread.name.startswith(("triage-", "ticket-", "queue-info-"))


# Cards --------------------------------------------------------------------

class TicketControls(ui.LayoutView):
    """Ticket card with its category menu and Close button.

    Built without an owner it holds only the two controls: that instance is
    registered in setup_hook so old ticket messages keep working.
    """

    def __init__(self, owner: discord.abc.User | None = None):
        super().__init__(timeout=None)
        self.category_menu = ui.Select(
            custom_id=CATEGORY_ID,
            placeholder="Choose what you need help with",
            options=[discord.SelectOption(label=c.label, value=c.number, emoji=c.emoji) for c in CATEGORIES],
        )
        self.category_menu.callback = self.on_category
        self.close_button = ui.Button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger,
                                      custom_id=CLOSE_ID)
        self.close_button.callback = self.on_close
        menu_row, close_row = ui.ActionRow(self.category_menu), ui.ActionRow(self.close_button)
        if owner is None:
            self.add_item(menu_row)
            self.add_item(close_row)
            return
        card(
            "Support ticket",
            f"Thanks for opening a ticket, {owner.mention}! What do you need help with?",
            "\n".join(f"{c.emoji} **{c.number}.** {c.label}" for c in CATEGORIES),
            menu_row,
            SEP,
            subtext("Pick a category above, or reply with its number or name."),
            close_row,
            color=Colors.BRAND,
            view=self,
        )

    async def on_category(self, interaction: discord.Interaction) -> None:
        number = self.category_menu.values[0] if self.category_menu.values else ""
        await choose_category_from_interaction(interaction, number)

    async def on_close(self, interaction: discord.Interaction) -> None:
        await close_from_interaction(interaction)


def details_card(category: Category):
    return card(
        f"{category.emoji} {category.label}",
        details_prompt(category.slug),
        color=Colors.INFO,
    )


def triage_card(category_slug: str, author_name: str, details: str):
    return card(
        "Triage complete",
        f"**Category:** {category_slug}\n**User:** {escape(author_name)}",
        SEP,
        f"**Details**\n{escape(details[:1500])}",
        color=Colors.OK,
    )


def queue_info_card():
    return card(
        "Marked as queue info",
        "This thread is marked **queue-info**, not a staff ticket. If you have an actual error code, "
        "post it for more help; otherwise close the ticket.",
        color=Colors.MUTED,
    )


def notice_card(text: str, color: int = Colors.MUTED):
    return signed_card("Ticket", text, color=color)


# Message flow -------------------------------------------------------------

async def open_ticket(message: discord.Message) -> bool:
    """A roleless member writes in the help channel: open (or point to) their ticket."""
    if message.channel.name != config.HELP_CHANNEL:
        return False
    member = message.author
    if isinstance(member, discord.Member) and len(member.roles) > 1:
        return False
    async with TICKET_LOCK:
        state = load_state()
        existing_id = state.get(str(member.id), {}).get("thread_id")
        if existing_id:
            existing = message.guild.get_thread(int(existing_id))
            if existing and not existing.archived and not existing.locked:
                await reply_card(message, notice_card(f"You already have an open ticket: {existing.mention}"))
                return True
            state.pop(str(member.id), None)
        username = re.sub(r"[^a-z0-9-]+", "-", member.display_name.lower()).strip("-") or "user"
        thread = await message.create_thread(
            name=f"triage-{username}-{str(message.id)[-4:]}",
            auto_archive_duration=1440,
            reason=f"Support ticket for {member.display_name}",
        )
        state[str(member.id)] = {
            "thread_id": str(thread.id),
            "created_at": message.created_at.isoformat(),
            "category": "awaiting",
            "step": "category",
        }
        save_state(state)
    await send_card(thread, TicketControls(member), allowed_mentions=discord.AllowedMentions(users=[member]))
    await reply_card(message, notice_card(f"Ticket created: {thread.mention}", Colors.OK))
    log.info("created ticket %s for %s", thread.name, member.display_name)
    return True


async def _apply_category(channel, number: str, send) -> bool:
    """Shared by the menu and typed replies. send(view) posts in the ticket."""
    async with TICKET_LOCK:
        state = load_state()
        _, item = _owner_of(state, channel.id)
        if not item:
            return False
        category = BY_NUMBER[number]
        item["category"] = category.slug
        item["step"] = "complete" if category.slug == "queue-info" else "details"
        save_state(state)
    username = re.sub(r"^triage-|^ticket-", "", channel.name)
    prefix = category.slug if category.slug == "queue-info" else f"ticket-{category.slug}"
    try:
        await channel.edit(name=f"{prefix}-{username}"[:100])
    except discord.HTTPException as exc:
        log.warning("could not rename ticket %s: %s", channel.id, exc)
    if category.slug == "queue-info":
        await send(status_card(await fetch_status(), ppr_delay=True))
        await send_card(channel, queue_info_card())
    else:
        await send(details_card(category))
    return True


async def follow_ticket(message: discord.Message) -> bool:
    """Typed replies inside a ticket that still waits for a category or details."""
    if not getattr(message.channel, "name", None):
        return False
    state = load_state()
    _, item = _owner_of(state, message.channel.id)
    if not item or item.get("step", "complete") == "complete":
        return False
    text = message.content.strip()
    if item.get("step") == "details":
        async with TICKET_LOCK:
            state = load_state()
            _, item = _owner_of(state, message.channel.id)
            if not item:
                return False
            item["step"] = "complete"
            save_state(state)
        await send_card(message.channel, triage_card(item["category"], message.author.display_name, text))
        return True

    number = ticket_category(text)
    if not number:
        await reply_card(message, TicketControls(message.author))
        return True
    await _apply_category(message.channel, number, lambda view: reply_card(message, view))
    return True


async def choose_category_from_interaction(interaction: discord.Interaction, number: str) -> None:
    channel = interaction.channel
    state = load_state()
    owner_id, item = _owner_of(state, getattr(channel, "id", 0))
    if not item or number not in BY_NUMBER:
        await interaction.response.send_message(view=notice_card("This ticket is already closed."), ephemeral=True)
        return
    if interaction.user.id != int(owner_id) and not is_staff(interaction.user):
        await interaction.response.send_message(
            view=notice_card("Only the ticket owner or staff can choose the category.", Colors.WARN), ephemeral=True)
        return
    if item.get("step") != "category":
        await interaction.response.send_message(
            view=notice_card(f"This ticket already has a category: **{item.get('category')}**."), ephemeral=True)
        return
    await interaction.response.defer()
    await _apply_category(channel, number, lambda view: send_card(channel, view))


async def close_ticket(channel: discord.Thread, closer: discord.abc.User) -> str:
    """'closed', 'not-ticket' or 'denied'."""
    async with TICKET_LOCK:
        state = load_state()
        owner_id, _ = _owner_of(state, channel.id)
        if not owner_id:
            return "not-ticket"
        if closer.id != int(owner_id) and not is_staff(closer):
            return "denied"
        state.pop(owner_id, None)
        save_state(state)
    await send_card(channel, card("Ticket closed", f"Closed by {escape(closer.display_name)}. Thanks!", color=Colors.MUTED))
    await channel.edit(locked=True, archived=True, reason=f"Ticket closed by {closer.display_name}")
    log.info("closed ticket %s by %s", channel.name, closer.display_name)
    return "closed"


async def close_from_message(message: discord.Message) -> bool:
    if not isinstance(message.channel, discord.Thread) or not message.content.lower().startswith("!close"):
        return False
    result = await close_ticket(message.channel, message.author)
    if result == "denied":
        await reply_card(message, notice_card("Only the ticket owner or staff can close this ticket.", Colors.WARN))
    return result != "not-ticket"


async def close_from_interaction(interaction: discord.Interaction) -> None:
    channel = interaction.channel
    if not isinstance(channel, discord.Thread):
        await interaction.response.send_message(view=notice_card("This is not a ticket thread."), ephemeral=True)
        return
    await interaction.response.defer()
    result = await close_ticket(channel, interaction.user)
    if result == "denied":
        await interaction.followup.send(
            view=notice_card("Only the ticket owner or staff can close this ticket.", Colors.WARN), ephemeral=True)
    elif result == "not-ticket":
        await interaction.followup.send(view=notice_card("This ticket is already closed."), ephemeral=True)


# Cleanup ------------------------------------------------------------------

def _activity(thread) -> datetime:
    return discord.utils.snowflake_time(thread.last_message_id or thread.id)


async def _ticket_threads(help_channel):
    threads = {thread.id: thread for thread in help_channel.threads if is_ticket(thread)}
    async for thread in help_channel.archived_threads(limit=None):
        if is_ticket(thread):
            threads[thread.id] = thread
    return threads.values()


async def purge_stale_tickets(guilds) -> int:
    archived_count = 0
    removed_ids = set()
    for guild in guilds:
        help_channel = discord.utils.get(guild.text_channels, name=config.HELP_CHANNEL)
        if help_channel is None:
            continue
        now = datetime.now(timezone.utc)
        stale = []
        for thread in await _ticket_threads(help_channel):
            if thread.archived and thread.locked:
                removed_ids.add(str(thread.id))  # done before, editing it every hour changes nothing
                continue
            hours = 24 if thread.name.startswith("queue-info-") else 48
            if _activity(thread) <= now - timedelta(hours=hours):
                stale.append((thread, hours))
        log.info("ticket cleanup found %d stale ticket(s) in %s", len(stale), guild.name)
        for thread, hours in stale:
            try:
                await thread.edit(locked=True, archived=True,
                                  reason=f"Ticket archived after inactivity ({hours} hours)")
                archived_count += 1
                removed_ids.add(str(thread.id))
                log.info("archived stale ticket %s (%s)", thread.name, thread.id)
            except discord.NotFound:
                removed_ids.add(str(thread.id))
            except discord.HTTPException as exc:
                log.warning("failed to archive stale ticket %s (%s): %s", thread.name, thread.id, exc)
            await asyncio.sleep(0.1)
    if removed_ids:
        async with TICKET_LOCK:
            state = load_state()
            kept = {uid: item for uid, item in state.items() if item.get("thread_id") not in removed_ids}
            if len(kept) != len(state):
                save_state(kept)
    return archived_count


async def purge_dead_forum_posts(guilds, dry_run: bool = False) -> list:
    """Archive inactive forum posts without deleting their content."""
    stale = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.FORUM_INACTIVE_DAYS)
    for guild in guilds:
        for channel in guild.channels:
            if not isinstance(channel, discord.ForumChannel) or (
                getattr(channel, "id", None) not in config.FORUM_CLEANUP_CHANNEL_IDS
                and channel.name not in config.FORUM_CLEANUP_CHANNELS
            ):
                continue
            for thread in channel.threads:
                if _activity(thread) > cutoff or getattr(thread.flags, "pinned", False):
                    continue
                stale.append(thread)
                if dry_run:
                    continue
                try:
                    await thread.edit(
                        locked=True,
                        archived=True,
                        reason=f"Forum post archived after {config.FORUM_INACTIVE_DAYS} days of inactivity",
                    )
                    log.info("archived inactive forum post %s (%s)", thread.name, thread.id)
                except discord.HTTPException as exc:
                    log.warning("failed to archive forum post %s (%s): %s", thread.name, thread.id, exc)
                await asyncio.sleep(0.1)
    log.info("forum cleanup found %d stale post(s)", len(stale))
    return stale
