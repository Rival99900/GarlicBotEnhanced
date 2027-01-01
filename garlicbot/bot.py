"""The Discord client and the message router.

on_message checks, in order: modded-outfits posts, ticket commands, repeated
messages, iOS diagnostic codes, ticket replies, new tickets, begging timeouts,
canned support answers, @mentions (error codes or AI chat), then silent
moderation. The first handler that answers ends the routing.
"""
from __future__ import annotations

import asyncio
import random
import re
import sys
import time
import traceback

import discord
from discord import app_commands
from discord.ext import commands, tasks

from . import (
    ai,
    autoresponse,
    chat,
    config,
    emoji_import,
    feedback,
    free_save,
    guides,
    moderation,
    outage,
    playstation_errors,
    queue_alerts,
    queue_monitor,
    savedb,
    spam,
    support,
    tickets,
)
from .answers import answer_messages, bot_card
from .config import log
from .gt_discord import GT_ERROR_RE, authorized, handle_gt_mention, register_gt_diagnostics, response_view
from .members import has_priority, has_roles, is_staff, may_show_guides
from .status import closed_message, save_closed_message, status_card
from .ui import Colors, Link, answer_for, card, message_text, reply_card, reply_text, send_card, with_footer

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
gt_diagnostics = register_gt_diagnostics(bot)
autoresponse.register(bot)
emoji_import.register(bot)
free_save.register(bot)
savedb.register(bot)
guides.register(bot, gt_diagnostics)
# The AI may only name commands that exist here and that every member can use.
chat.commands.update({
    "wiki": "opens a wiki guide with its steps as pictures, or finds an error message",
    "error": "explains a PlayStation or GarlicTransfer error code",
    "priority": "shows the Priority plans",
})
if bot.tree.get_command("savedb"):
    chat.commands["savedb"] = f"searches community saves for a game, only in the {config.SAVES_CHANNEL} channel"
if free_save.ENABLED:
    chat.commands["free-save"] = "decrypts, encrypts or re-signs a save in private, in my DMs"

_mention_cooldowns: dict[int, float] = {}
_cooldown_told: dict[int, float] = {}  # member -> the cooldown they were already told about
_answered_mentions: dict[int, float] = {}
_asked_what: dict[int, float] = {}
_background: set[asyncio.Task] = set()


def run_in_background(coroutine) -> asyncio.Task:
    """Start a task, keep a reference until it ends and log its failure."""
    task = asyncio.create_task(coroutine)
    _background.add(task)

    def done(finished: asyncio.Task) -> None:
        _background.discard(finished)
        if not finished.cancelled() and finished.exception():
            error = finished.exception()
            log.error("background task failed: %s", error,
                      exc_info=(type(error), error, error.__traceback__))

    task.add_done_callback(done)
    return task


# Support commands ----------------------------------------------------------

@bot.tree.command(name="priority", description="Get the GarlicSaves Priority link")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.checks.cooldown(2, 20)
async def priority_command(interaction: discord.Interaction):
    await interaction.response.send_message(view=with_footer(support.priority_card()), allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="queue_message", description="Edit the closed free queue message")
@app_commands.dm_only()
async def queue_message_command(interaction: discord.Interaction, message: str | None = None):
    if not authorized(interaction):
        await interaction.response.send_message("You are not authorized to edit queue messages.", ephemeral=True)
        return
    if message is None:
        await interaction.response.send_message(
            closed_message(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return
    try:
        save_closed_message(message)
    except (OSError, ValueError):
        await interaction.response.send_message(
            "Could not save. Use a message between 1 and 500 characters.", ephemeral=True)
        return
    await interaction.response.send_message(
        "Queue message saved.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="help", description="Show GarlicBot support commands")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def help_command(interaction: discord.Interaction):
    await interaction.response.send_message(view=with_footer(card(
        "GarlicBot - Help",
        "`/wiki` guides and error messages of the wiki\n"
        "`/priority` Priority plans and link\n"
        "`/error` meaning of a PlayStation or GarlicTransfer code\n"
        + ("`/free-save` private save jobs, in my DMs\n" if free_save.ENABLED else "")
        + (f"`/savedb` search community saves, in the {config.SAVES_CHANNEL} channel\n" if bot.tree.get_command("savedb") else "")
        + "`/addemoji` add up to 50 emojis (needs Create Expressions)",
        "Mention me with a question for anything else, in your language. "
        "Mention me with `queue` for the live queue.\n"
        "Or right-click a message (hold it on a phone) > **Apps** > **Ask GarlicBot**: only you see the answer.",
        color=Colors.INFO, links=[Link("GarlicSaves", config.SITE_URL), Link("Wiki", config.WIKI_URL)])),
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="error", description="Look up a PlayStation or GarlicTransfer error code")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.checks.cooldown(3, 20)
@app_commands.describe(code="Start typing, for example CE-107, and pick the code from the list")
@app_commands.autocomplete(code=guides.suggest_codes)
async def error_command(interaction: discord.Interaction, code: app_commands.Range[str, 1, 100]):
    code = guides.exact_code(code)
    if not code:
        await _tell(interaction, card("Not an error code", "Enter the exact code, such as `CE-108255-1` or `GT-AUTH-001`.", color=Colors.WARN))
        return
    task = asyncio.create_task(guides.make(
        f"e:{code}", helper=interaction.guild is not None and may_show_guides(interaction.user), seconds=10, powered=False))
    await asyncio.wait({task}, timeout=1.5)
    # Only the member sees it. Helpers have buttons to send it to the chat.
    if task.done():
        view, files = task.result()
        await interaction.response.send_message(view=view, files=files, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    view, files = await task
    await interaction.followup.send(view=view, files=files, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def _private_answer(message: discord.Message, asker) -> list:
    """Cards, or the text of a normal message."""
    code = GT_ERROR_RE.search(message.content or "")
    if code and (entry := gt_diagnostics.get(code[0].upper())):
        return [with_footer(response_view(entry))]
    if code := playstation_errors.find_code(message.content or ""):
        return [with_footer(await playstation_errors.error_reply(code))]
    if not chat.has_images(message) and (
            support.queue_question(message.content or "") or autoresponse.about_queue(message.content or "")):
        # The AI does not have the live numbers.
        result = await autoresponse.cached_status(autoresponse.load())
        return [with_footer(status_card(result, show_priority=not has_priority(asker)))]
    if config.GUIDE_ONLY:
        await chat.wiki.refresh()
        return [chat.no_answer_card(message_text(message))]
    answer = await chat.private_answer(message, asker, bot.user)
    return answer_messages(answer) if answer else [chat.no_answer_card(message_text(message))]


@bot.tree.context_menu(name="Ask GarlicBot")
@app_commands.guild_only()
async def ask_garlicbot(interaction: discord.Interaction, message: discord.Message):
    """Right-click a message > Apps > Ask GarlicBot. Shares the cooldown of the mentions."""
    now = time.time()
    wait = config.MENTION_COOLDOWN - (now - _mention_cooldowns.get(interaction.user.id, 0))
    if wait > 0:
        await interaction.response.send_message(view=bot_card(f"Try again in {int(wait) + 1} seconds."), ephemeral=True)
        return
    if not message_text(message).strip() and not chat.has_images(message):
        await interaction.response.send_message(
            view=bot_card("There is no text or screenshot in that message that I can read."), ephemeral=True)
        return
    _mention_cooldowns[interaction.user.id] = now
    await interaction.response.defer(ephemeral=True, thinking=True)
    for part in await _private_answer(message, interaction.user):
        form = {"content": part, "suppress_embeds": True} if isinstance(part, str) else {"view": part}
        await interaction.followup.send(**form, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    log.info("  private answer for %s in #%s", interaction.user.display_name, message.channel)


def ai_status_card():
    lines = []
    now = time.monotonic()
    for name, state in sorted(ai.provider_health.items()):
        status = "Cooling down" if state["retry_at"] > now else "Last call failed" if state["streak"] else "Last call succeeded"
        lines.append(f"**{name}** - {status} | OK: {state['success']} | Failed: {state['failure']}")
    totals = "\n".join(f"{key.replace('_', ' ').capitalize()}: {value}" for key, value in sorted(ai.ai_counts.items()))
    good, bad = feedback.totals()
    return card("GarlicBot - AI status", "\n".join(lines) or "No provider attempts recorded yet.",
                f"**Votes in 90 days** - {feedback.GOOD} {good} | {feedback.BAD} {bad}",
                totals or "No requests recorded yet.", "Statistics are since the current process started.", color=Colors.INFO)


@bot.tree.command(name="ai_status", description="View private AI provider health")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=False, dms=True, private_channels=True)
async def ai_status_command(interaction: discord.Interaction):
    if not autoresponse.editor_authorized(interaction):
        await interaction.response.send_message("Not authorized.", ephemeral=True)
        return
    await interaction.response.send_message(view=with_footer(ai_status_card()), ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="manage", description="Open the private GarlicBot management panel")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=False, dms=True, private_channels=True)
async def manage_command(interaction: discord.Interaction):
    if not autoresponse.editor_authorized(interaction):
        await interaction.response.send_message("Not authorized.", ephemeral=True)
        return
    from .response_editor import EditorView

    await interaction.response.send_message("GarlicBot management - choose a card or setting.",
                                            view=EditorView(interaction.user.id), ephemeral=True)


# Lifecycle ----------------------------------------------------------------

@bot.event
async def setup_hook():
    bot.add_view(tickets.TicketControls())
    bot.add_view(queue_monitor.monitor_controls())
    if bot.tree.get_commands():
        try:
            synced = await bot.tree.sync()
            log.info("Synced slash commands: %s", ", ".join(command.name for command in synced))
            for command in synced:
                if command.name == "autoresponse":
                    log.info("Synced autoresponse options: %s",
                             ", ".join(option.name for option in command.options))
        except discord.HTTPException as exc:
            log.warning("Could not sync slash commands (HTTP %s)", exc.status)


@bot.event
async def on_ready():
    log.info("logged in as %s (id %s)", bot.user, bot.user.id)
    if not stale_ticket_cleanup.is_running():
        stale_ticket_cleanup.start()
    if config.FORUM_CLEANUP_ENABLED and not forum_cleanup.is_running():
        forum_cleanup.start()
    if config.QUEUE_MONITOR_ENABLED and not queue_status_refresh.is_running():
        queue_status_refresh.start()
    if not feedback_cleanup.is_running():
        feedback_cleanup.start()
    if not queue_alert_check.is_running():
        queue_alert_check.start()
    run_in_background(chat.wiki.refresh())  # so /wiki can answer at once


@bot.event
async def on_error(event: str, *args, **kwargs):
    log.error("unhandled error in %s:\n%s", event, "".join(traceback.format_exception(*sys.exc_info())))


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        await _tell(interaction, card("Slow down a little", f"Try again in {int(error.retry_after) + 1} seconds.",
                                      color=Colors.WARN))
        return
    if isinstance(error, app_commands.CheckFailure):
        await _tell(interaction, card("Not available here", "You can't use this command, or not in this channel.",
                                      color=Colors.WARN))
        return
    log.error("slash command %s failed: %s", getattr(interaction.command, "name", "?"), error,
              exc_info=(type(error), error, error.__traceback__))
    await _tell(interaction, card("Something went wrong", "The command failed. The error was logged for the bot owner.",
                                  color=Colors.ERROR))


async def _tell(interaction: discord.Interaction, view) -> None:
    with_footer(view)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    await feedback.reaction_added(payload, bot)


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    await feedback.reaction_removed(payload, bot)


@tasks.loop(hours=1)
async def stale_ticket_cleanup():
    try:
        await tickets.purge_stale_tickets(bot.guilds)
    except Exception:  # noqa: BLE001 - the loop must survive any failure
        log.exception("stale ticket cleanup failed")


@stale_ticket_cleanup.before_loop
async def before_stale_ticket_cleanup():
    await bot.wait_until_ready()


@tasks.loop(hours=1)
async def forum_cleanup():
    try:
        await tickets.purge_dead_forum_posts(bot.guilds)
    except Exception:  # noqa: BLE001 - the loop must survive any failure
        log.exception("forum cleanup failed")


@forum_cleanup.before_loop
async def before_forum_cleanup():
    await bot.wait_until_ready()


@tasks.loop(minutes=5)
async def queue_status_refresh():
    try:
        await queue_monitor.refresh(bot.guilds)
    except Exception:  # noqa: BLE001 - the loop must survive any failure
        log.exception("queue status refresh failed")


@queue_status_refresh.before_loop
async def before_queue_status_refresh():
    await bot.wait_until_ready()


@tasks.loop(hours=1)
async def feedback_cleanup():
    try:
        feedback.prune()
    except Exception:
        log.exception("feedback cleanup failed")


@tasks.loop(minutes=1)
async def queue_alert_check():
    try:
        await queue_alerts.check(bot)
    except Exception:  # noqa: BLE001 - the loop must survive any failure
        log.exception("queue alert check failed")


@queue_alert_check.before_loop
async def before_queue_alert_check():
    await bot.wait_until_ready()


@bot.event
async def on_interaction(interaction: discord.Interaction):
    # Slash commands and the other buttons are handled by discord.py itself.
    if queue_alerts.is_alert_button(interaction):
        await queue_alerts.button_pressed(interaction)
    elif guides.is_wiki_button(interaction):
        await guides.pressed(interaction)
    elif interaction.type == discord.InteractionType.component and (interaction.data or {}).get("custom_id") == chat.RETRY_ID:
        await _retry_pressed(interaction)


_retrying: set[int] = set()  # cards with a new try in progress


async def _retry_pressed(interaction: discord.Interaction) -> None:
    """"Try again" under a card without an answer: asks the same question once more."""
    sent = interaction.message
    if sent.id in _retrying:
        await interaction.response.defer()
        return
    _retrying.add(sent.id)
    try:
        question = await chat.replied_to(sent)
        if question is None:
            await interaction.response.edit_message(view=bot_card("That question was deleted, so I can't answer it any more."))
            return
        if interaction.user.id != question.author.id and not is_staff(interaction.user):
            await interaction.response.send_message(
                view=bot_card("Only the member who asked can try again. Mention me with your own question."), ephemeral=True)
            return
        await interaction.response.edit_message(
            view=bot_card("🔄 Trying again…", mention=chat.mentions([question.author])),
            allowed_mentions=discord.AllowedMentions.none())
        text = _without_bot_mention(question.content, _bot_role_id(interaction.guild)) or await _question_without_text(question)
        try:
            await chat.retry_answer(question, text, bot.user, sent)
        except Exception:
            # Never leave "Trying again" on screen.
            await sent.edit(view=chat.no_answer_card(text, retry=True), allowed_mentions=discord.AllowedMentions.none())
            raise
    finally:
        _retrying.discard(sent.id)


def _channel_ref(guild, name: str) -> str:
    channel = discord.utils.get(getattr(guild, "text_channels", []), name=name)
    return channel.mention if channel else f"#{name}"


@bot.event
async def on_member_join(member: discord.Member):
    try:
        channel = bot.get_channel(config.WELCOME_CHANNEL_ID) or await bot.fetch_channel(config.WELCOME_CHANNEL_ID)
        view = card(
            "Welcome to GarlicSaves!",
            f"Hey {member.mention}, you're member **#{member.guild.member_count:,}**.",
            f"Grab the latest tools and updates in {_channel_ref(member.guild, 'announcements')}. "
            f"Need help? Mention {bot.user.mention} with your question, in your language.",
            color=Colors.BRAND,
            thumbnail=member.display_avatar.url,
            links=[Link("garlicsaves.com", config.SITE_URL, "🧄")],
        )
        await send_card(channel, view, allowed_mentions=discord.AllowedMentions(users=[member]))
        log.info("welcomed %s (id %s) to the server", member.display_name, member.id)
    except discord.HTTPException as exc:
        log.warning("failed to welcome %s (id %s): %s", member.display_name, member.id, exc)


# Routing ------------------------------------------------------------------

async def _enforce_outfit_screenshot(message: discord.Message) -> bool:
    """Posts in #modded-outfits need an image; others are removed with a DM."""
    channel = message.channel
    if getattr(channel, "parent_id", None) != config.MODDED_OUTFITS_CHANNEL_ID or message.id != channel.id:
        return False
    if any((attachment.content_type or "").startswith("image/")
           or attachment.filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
           for attachment in message.attachments):
        return False
    try:
        await message.author.send(view=with_footer(card(
            "Screenshot required",
            "Your modded-outfits post was removed because a screenshot is required. "
            "Please create the post again with an image attached.",
            color=Colors.WARN,
        )))
    except discord.HTTPException:
        pass
    try:
        await channel.delete()
    except discord.HTTPException as exc:
        log.warning("could not remove modded-outfits post %s: %s", channel.id, exc)
    return True


async def _canned_answer(message: discord.Message, text: str) -> bool:
    # A mention in front ("@garlicbot how do i get priority") must not hide the question.
    text = support.without_mentions(text) or text
    # Explicit error-help requests work without a bot mention.
    code = playstation_errors.find_code(text)
    if code and re.search(r"\b(?:how|fix|help|what|why|getting|keeps? showing)\b", text, re.I):
        settings = autoresponse.load()
        if settings["enabled"] and autoresponse.channel_allowed(message, settings):
            if await autoresponse.may_explain_code(message, playstation_errors.normalize_code(code)):
                await reply_card(message, await playstation_errors.error_reply(code))
            return True
    if support.priority_role_question(text):
        await autoresponse.send_once(message, support.priority_role_card(has_priority(message.author)),
                                     f"priority_role:{message.author.id}", autoresponse.load(), time.monotonic())
        return True
    if await autoresponse.respond(message, text):
        return True
    settings = autoresponse.load()
    if support.PPR_DELAY_RE.search(text):
        kind = "ppr"
        view = status_card(await autoresponse.cached_status(settings), ppr_delay=True,
                           show_priority=not has_priority(message.author))
    elif support.INVALID_API_RE.search(text):
        kind, view = "invalid_api", support.invalid_api_card()
    elif support.NETWORK_SETUP_RE.search(text):
        kind, view = "network_setup", support.network_setup_card()
    else:
        return False
    await autoresponse.send_once(message, view, kind, settings, time.monotonic())
    return True


def _bot_role_id(guild) -> int | None:
    """The role Discord made for this bot. It has the bot's name, so people often mention it instead."""
    me = getattr(guild, "me", None)
    for role in getattr(me, "roles", None) or []:
        if not role.managed:
            continue
        if getattr(getattr(role, "tags", None), "bot_id", None) == bot.user.id or role.name.lower() == "garlicbot":
            return role.id
    return None


def _addressed_to_bot(message: discord.Message, role_id: int | None) -> bool:
    if bot.user in message.mentions:
        return True
    if role_id and role_id in [role.id for role in message.role_mentions]:
        return True
    reference = message.reference
    resolved = getattr(reference, "resolved", None) if reference else None
    return bool(resolved and getattr(getattr(resolved, "author", None), "id", None) == bot.user.id)


async def _find_error_code(message: discord.Message, text: str) -> str | None:
    """A code in the message, in the message it replies to, or just above it."""
    code = playstation_errors.find_code(text)
    if code:
        return code
    if chat.has_images(message):
        return None  # the question is about the screenshot, not about an earlier code
    # Only inherit an earlier code when the user is actually asking about it.
    short_question = re.fullmatch(r"(?i)\s*(?:what(?:\s+is|\x27s)(?:\s+(?:(?:this|that|the) (?:error(?: code)?|code)|this|that|it))?|(?:what does|does) (?:this|that|it) mean|(?:this|that) (?:error|code)|error(?: code)?|code|explain(?: this| that| it)?|help)[?!.\s]*", text)
    if not short_question and not re.search(r"(?i)\b(?:error|code)\b", text):
        return None
    resolved = getattr(message.reference, "resolved", None) if message.reference else None
    code = playstation_errors.find_code(getattr(resolved, "content", "") or "")
    if code:
        return code
    if resolved:
        return None  # they replied to a message without a code: that message is the subject
    if any(word in text.lower() for word in ("error", "code", "what is", "what's")):
        try:
            async for previous in message.channel.history(limit=5, before=message):
                # "what is this error?" can be about anyone's code, "i keep getting this error" only about their own.
                if not previous.author.bot and previous.content and (
                        short_question or previous.author.id == message.author.id):
                    code = playstation_errors.find_code(previous.content)
                    if code:
                        return code
        except discord.HTTPException:
            pass
    return None


async def _reply_error_code(message: discord.Message, code: str) -> None:
    await reply_card(message, await playstation_errors.error_reply(code))


async def _ask_what_they_need(message: discord.Message) -> None:
    """A hello, or a mention without a question. Does not start the cooldown, so they can ask at once."""
    now = time.monotonic()
    if now - _asked_what.get(message.author.id, float("-inf")) < config.MENTION_COOLDOWN:
        return
    _asked_what[message.author.id] = now
    await reply_text(message, support.what_do_you_need(has_priority(message.author)))


async def _question_without_text(message: discord.Message) -> str:
    """What an empty mention is about: its screenshot, or the message it replies to."""
    if chat.has_images(message):
        return "[no text, only the attached screenshot: explain it and help with it]"
    original = await chat.replied_to(message)
    if original and original.author.id != bot.user.id and (original.content or chat.has_images(original)):
        return chat.ANSWER_THAT_MESSAGE
    return ""


async def _set_who_it_is_for(message: discord.Message, text: str) -> None:
    """"@bot help tyson": every card of this answer mentions tyson, not the member who asked."""
    answer_for.set(((), False))
    if not _addressed_to_bot(message, _bot_role_id(message.guild)):
        return
    clean = support.without_mentions(text)
    original = await chat.replied_to(message)
    if not clean and not chat.has_images(message) and not [user for user in message.mentions if user.id != bot.user.id
                                                           and f"<@{user.id}>" in text]:
        clean = chat.ANSWER_THAT_MESSAGE
    helped = chat.helped_members(message, clean, original, bot.user)
    answer_for.set((tuple(helped), is_staff(message.author)))


def _without_bot_mention(text: str, role_id: int | None) -> str:
    text = text.replace(f"<@{bot.user.id}>", "").replace(f"<@!{bot.user.id}>", "")
    return (text.replace(f"<@&{role_id}>", "") if role_id else text).strip()


async def _answer_mention(message: discord.Message, text: str) -> bool:
    role_id = _bot_role_id(message.guild)
    if not _addressed_to_bot(message, role_id):
        return False
    clean = _without_bot_mention(text, role_id)
    # Reserve a message before any await/background reply, including in mod-log.
    now = time.monotonic()
    for key in list(_answered_mentions):
        if now - _answered_mentions[key] > 600:
            del _answered_mentions[key]
    if message.id in _answered_mentions:
        return True
    _answered_mentions[message.id] = now
    code = None
    if not clean:
        clean = await _question_without_text(message)
        if not clean:
            await _ask_what_they_need(message)
            return True
        original = await chat.replied_to(message)
        code = playstation_errors.find_code(getattr(original, "content", "") or "")
    elif (support.greeting(clean) and not message.reference and not chat.has_images(message)) or (has_priority(message.author) and support.priority_question(clean)):
        await _ask_what_they_need(message)
        return True
    is_modlog = message.channel.name == config.LOG_CHANNEL_NAME
    if not is_modlog and not is_staff(message.author):  # staff answer for others, often several at once
        now = time.time()
        started = _mention_cooldowns.get(message.author.id, 0)
        wait = config.MENTION_COOLDOWN - (now - started)
        if wait > 0:
            if _cooldown_told.get(message.author.id) != started:  # once, or one member could fill the chat
                if len(_cooldown_told) > 1000:
                    _cooldown_told.clear()
                _cooldown_told[message.author.id] = started
                answer_for.set(((), False))  # about the one who asked, also after "answer him"
                # Discord counts down by itself, and the message is gone when they can ask again.
                await reply_text(message, f"⏳ One question at a time. Ask me again <t:{int(now + wait) + 1}:R>.", delete_after=wait + 1)
            return True
        _mention_cooldowns[message.author.id] = now
    if support.latest_release_requested(clean):
        await reply_card(message, support.latest_release_card())
        return True
    if support.queue_question(clean):
        settings = autoresponse.load()
        result = await autoresponse.cached_status(settings)
        live = queue_monitor.status_location(message.guild)
        # The live channel has the full picture, so the answer only points to it.
        view = (queue_monitor.pointer_card(live, result) if live
                else status_card(result, show_priority=not has_priority(message.author)))
        await autoresponse.send_once(message, view, "status", settings, time.monotonic())
        return True
    if support.priority_role_question(clean):
        await reply_card(message, support.priority_role_card(has_priority(message.author)))
        return True
    if support.priority_question(clean):
        await reply_card(message, support.priority_card())
        return True
    code = code or await _find_error_code(message, clean)
    if code:
        run_in_background(_reply_error_code(message, code))
        log.info("  error lookup for %s in #%s", code, message.channel.name)
    else:
        run_in_background(chat.reply(message, clean, bot.user, is_modlog=is_modlog))
    return True


async def _moderate_begging(message: discord.Message, text: str) -> bool:
    member = message.author
    if has_roles(member) or is_staff(member):
        return False
    if moderation.is_priority_begging(text):
        action, reason = "mute_1h", "Begging for free Priority"
    elif moderation.is_free_queue_begging(text):
        action, reason = "mute_30m", "Begging to reopen the free queue"
    else:
        return False
    log.info("  BEGGING in #%s by %s: %s | action=%s", message.channel.name, member.display_name, text[:120], action)
    outcome = await moderation.apply(message, {"action": action, "reason": reason}, remove_message=False)
    await moderation.post_mod_log(
        moderation.find_log_channel(message.guild),
        moderation.mod_log_card(outcome.action, member, moderation.channel_label(message.channel), reason, text,
                                problems=outcome.problems),
    )
    return True


async def _moderate(message: discord.Message, text: str) -> None:
    member = message.author
    if has_roles(member) or is_staff(member) or len(text) < 3 or text.startswith("!"):
        return
    log.info("checking [#%s] %s: %s", message.channel.name, member.display_name, text[:100])
    verdict = await moderation.check(text)
    thinking = verdict.get("_thinking", "")
    log_channel = moderation.find_log_channel(message.guild)

    if not verdict.get("flag"):
        if thinking and moderation.is_near_miss(thinking):
            await moderation.post_mod_log(
                log_channel, moderation.near_miss_card(member, moderation.channel_label(message.channel), text, thinking))
        if chat.react_ready(text, config.REACT_CHANCE, random.random()):
            run_in_background(chat.maybe_react(message, text))
        return

    reason = str(verdict.get("reason") or "rule violation")
    log.info("  FLAG in #%s by %s: %s | action=%s | msg: %s", message.channel.name,
             member.display_name, reason, verdict.get("action", "delete"), text[:120])
    outcome = await moderation.apply(message, verdict)
    await moderation.post_mod_log(log_channel, moderation.mod_log_card(
        outcome.action, member, moderation.channel_label(message.channel), reason, text, thinking,
        outcome.problems))


async def _handle_mod_request(message: discord.Message) -> bool:
    """A moderation request from an allowlisted bot.

    The message is written to read as ordinary chat, so it is parsed loosely:
    garlicbot must be mentioned, one of the mute actions must appear as a word,
    and the first other mention is the target.

        @garlicbot mute_5m @someone asked the same question 4 times in 10 minutes
    """
    if not message.guild or bot.user is None or bot.user not in message.mentions:
        return False
    target = next((m for m in message.mentions if m.id != bot.user.id), None)
    if not isinstance(target, discord.Member):
        return False
    action = next((word for word in message.content.split() if word in config.MUTE_DURATIONS), None)
    if action is None:
        return False
    # Same exemptions as every other path: trusted members are not moderated.
    if has_roles(target) or is_staff(target):
        log.info("mod request for %s ignored: trusted member", target.display_name)
        return False

    reason = message.content.split(target.mention, 1)[-1].strip()[:500] or "requested by a bot"
    log.info("  REQUEST from %s in #%s: %s on %s | %s", message.author, message.channel.name,
             action, target.display_name, reason[:120])
    outcome = await moderation.apply_to_member(
        target, action, reason, moderation.channel_label(message.channel))
    await moderation.post_mod_log(
        moderation.find_log_channel(message.guild),
        moderation.mod_log_card(outcome.action, target, moderation.channel_label(message.channel),
                                reason, message.content, problems=outcome.problems),
    )
    return True


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        if message.author.id in config.MOD_REQUEST_BOTS:
            await _handle_mod_request(message)
        return
    if not message.guild:
        if message.content:
            await handle_gt_mention(message, bot.user, gt_diagnostics)
        return
    if await _enforce_outfit_screenshot(message):
        return
    if not message.content:
        # A screenshot sent as a reply to the bot, without any text.
        if chat.has_images(message) and _addressed_to_bot(message, None):
            await _answer_mention(message, "")
        return
    text = message.content

    if await tickets.close_from_message(message):
        return
    if await spam.handle(message):
        return
    await outage.note_message(message, text)
    await _set_who_it_is_for(message, text)
    if await handle_gt_mention(message, bot.user, gt_diagnostics):
        return
    recipients = answer_for.get()
    answer_for.set(((), False))  # ticket cards are always for the member who wrote
    if await tickets.follow_ticket(message):
        return
    if await tickets.open_ticket(message):
        return

    log.info("msg in #%s from %s: %s", message.channel.name, message.author.display_name, text[:80])
    if await _moderate_begging(message, text):
        return
    answer_for.set(recipients)
    if await _canned_answer(message, text):
        return
    if await _answer_mention(message, text):
        return
    await _moderate(message, text)
