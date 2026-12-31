"""AI answers to @mentions and replies, plus the occasional emoji reaction."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
from discord import ui

from . import ai, config, feedback, knowledge, outage, queue_monitor, wiki
from .answers import answer_cards, bot_card, without_opening_mentions
from .config import log
from .members import has_priority, is_staff
from .prompts import (
    DISCORD_STYLE,
    FOCUS_RULE,
    HISTORY_PROMPT,
    IMAGE_RULE,
    LANGUAGE_RULE,
    MODLOG_PROMPT,
    PROBLEM_RULE,
    REACT_PROMPT,
)
from .support import ENGLISH_WORDS, help_wanted, maybe_not_english
from .ui import (
    AI_FOOTER,
    FOOTER_RE,
    NO_PINGS,
    WIKI_LINK,
    Colors,
    Link,
    answer_for,
    bullet_list,
    card,
    link_button,
    message_text,
    reply_card,
    send_card,
    with_footer,
)

RETRY_ID = "garlicbot:ai:retry"
SUMMARY_RE = re.compile(r"\b(summar|recap|report|issues?\s+reported|what.+reported|digest)\b", re.I)
LEAKED_MARKUP_RE = re.compile(r"</?(?:result|antml:[a-z_]+|function_calls?|invoke)[^>]*>")
ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")
# "help him out", "elaborate to user", but not "tell me what he means".
HELP_THEM_RE = re.compile(
    r"\b(?:help|assist|tell|explain|elaborate|show|answer|reply|respond|guide)\b(?!\s+(?:me|my|us)\b).{0,25}"
    r"\b(?:him|her|them|user|member|guy|person|op|bro|dude)\b", re.I)
# "help tyson", "explain it to tyson": a name without a mention.
HELP_NAME_RE = re.compile(
    r"\b(?:help|assist|guide|tell|show|answer|(?:explain|elaborate|reply|respond)(?:\s+(?:this|that|it))?\s+to)"
    r"(?:\s+out)?\s+(?P<name>[^\s,.!?:]{3,32})", re.I)
NOT_A_NAME = ENGLISH_WORDS | frozenset("""
me him us our user users member members guy guys person people someone somebody everyone everybody anyone anybody
bro dude man this that with out please pls plz again more fixing getting setting finding using whoever the
""".split())
ANSWER_THAT_MESSAGE = ("[no text: they mentioned you on the message they replied to. Answer that message, for its author, "
                       "in its language]")
EXPLAIN_THAT_MESSAGE = ("[they selected that message and ask you privately about it: explain the problem in it and how to "
                        "fix it, in its language. If there is no problem in it, explain what it means]")
HELP_OUT_RE = re.compile(r"\b(help|assist|tell|explain|show|answer)\b", re.I)
# A request to pass something on, not any sentence with these words ("what does this error message mean").
OUTBOUND_WORDS_RE = re.compile(
    r"^\W*(?:(?:please|pls|hey|yo|can you|could you|now|and)\W+)*(?:(?:ask|tell|message)\b(?!\s+(?:me|us)\b)|say to\b|let .+ know\b)", re.I)
POST_WORDS_RE = re.compile(r"\b(?:ask|tell|say|post|send|write|announce|message|reply|answer|respond|let)\b", re.I)

_last_react = 0.0


def no_answer_card(question="", *, mention="", retry=False):
    """No AI provider answered. Says so with somewhere to go next, and never guesses an answer from keywords.

    retry: add "Try again". It needs the card to be a reply to the question, see retry_answer.
    """
    view = ui.LayoutView(timeout=None)
    if mention:
        view.add_item(ui.TextDisplay(mention))
    actions = [ui.Button(label="Try again", emoji="🔄", style=discord.ButtonStyle.primary, custom_id=RETRY_ID)] if retry else []
    terms = wiki.question_words(question)
    if "cloud" in terms and terms & {"backup", "storage", "upload", "restore", "quota"}:
        text = ("Open **My Backups** on GarlicSaves. In GarlicTransfer, check **Settings → Priority Queue** for your "
                "cloud access, then use **Library → Actions → Upload to cloud**.")
        return with_footer(card("☁️ GarlicSaves cloud backups", text, color=Colors.INFO, actions=actions, view=view, links=[
            Link("My Backups", f"{config.SITE_URL}/cloud", "☁️"), Link("Support", config.SUPPORT_URL, "💬")]), AI_FOOTER)
    guides = []
    for topic in wiki.pick(question, limit=5):
        if terms & knowledge.word_set(topic.title) or len(terms & knowledge.word_set(topic.text)) >= 2:
            guides.append(Link(topic.title, topic.url))
    # The page of the subject first, then pages that only talk about it.
    guides.sort(key=lambda guide: not terms & knowledge.word_set(guide.label))
    guides = guides[:2]
    text = "My AI didn't answer in time. "
    text += "Press **Try again**, or " if retry else "Ask me again in a minute, or "
    text += ("open a guide that may help:" if len(guides) == 1 else "open one of these guides:" if guides
             else "search the wiki.")
    # Titles of guides are too long for buttons on a phone.
    listed = bullet_list(f"[{guide.label}]({guide.url})" for guide in guides)
    buttons = ([] if guides else [WIKI_LINK]) + [Link("Support", config.SUPPORT_URL, "💬")]
    return with_footer(card("🧄 I need a second try", text, listed,
                            ui.ActionRow(*actions, *map(link_button, buttons)), color=Colors.WARN, view=view), AI_FOOTER)


@asynccontextmanager
async def _typing(channel):
    """Show "GarlicBot is typing" while the AI works. Never blocks an answer."""
    indicator = None
    try:
        indicator = channel.typing()
        await indicator.__aenter__()
    except (AttributeError, discord.HTTPException):
        indicator = None
    try:
        yield
    finally:
        if indicator is not None:
            await indicator.__aexit__(None, None, None)


async def download_images(message: discord.Message, folder: str) -> list[str]:
    """Image attachments saved in the folder for the vision model."""
    paths = []
    for attachment in message.attachments:
        content_type = (attachment.content_type or "").split(";")[0].strip()
        suffix = config.IMAGE_CONTENT_TYPES.get(content_type)
        if not suffix or attachment.size > config.MAX_IMAGE_SIZE:
            continue
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="discord_img_", dir=folder)
        os.close(fd)
        try:
            await attachment.save(path)
        except (discord.HTTPException, OSError) as exc:
            log.warning("  attachment download failed: %s", exc)
            continue
        paths.append(path)
        log.info("  saved attachment %s (%d bytes)", attachment.filename, attachment.size)
        if len(paths) >= config.MAX_IMAGES:
            break
    return paths


async def _channel_today(channel, cutoff) -> list[str]:
    lines = []
    try:
        async for msg in channel.history(limit=300, after=cutoff, oldest_first=True):
            if not msg.author.bot and msg.content:
                lines.append(f"{msg.author.display_name}: {msg.content[:250]}")
    except discord.HTTPException as exc:
        log.info("  could not read #%s for the summary: %s", channel.name, exc)
    return lines


async def _history(message: discord.Message, text: str, bot_user, is_modlog: bool) -> list[str]:
    lines = []
    try:
        async for msg in message.channel.history(limit=15 if is_modlog else 100, before=message):
            if is_modlog and (msg.embeds or msg.components):
                lines.append(message_text(msg).replace("\n", " | ")[:600])
            elif msg.content or (msg.author.id == bot_user.id and (msg.embeds or msg.components)):
                author = "garlicbot" if msg.author.id == bot_user.id else f"{msg.author.display_name} (<@{msg.author.id}>)"
                text_of = FOOTER_RE.sub("", message_text(msg)).strip()
                lines.append(f"{author}: {text_of[:600]}")
    except discord.HTTPException as exc:
        log.info("  could not read history of #%s: %s", message.channel.name, exc)

    if is_modlog and SUMMARY_RE.search(text) and message.guild:
        cutoff = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        sections = []
        for name in config.SUMMARY_CHANNELS:
            channel = discord.utils.get(message.guild.text_channels, name=name)
            if channel and (today := await _channel_today(channel, cutoff)):
                sections.append(f"--- #{name} (today, {len(today)} messages) ---\n" + "\n".join(today))
        if sections:
            lines.insert(0, "CROSS-CHANNEL MESSAGES FROM TODAY:\n" + "\n\n".join(sections) + "\n--- end cross-channel ---")
    return lines


def _target_channel(message: discord.Message, text: str):
    """Staff can say 'in #channel' to have the answer posted there."""
    if not is_staff(message.author) or not POST_WORDS_RE.search(text):
        return None  # "my saves in general are broken" is a question, not a request to post in #general
    if message.channel_mentions:
        return message.channel_mentions[0]
    if message.guild:
        match = re.search(r"\bin\s+#?(\w[\w-]*)", ZERO_WIDTH_RE.sub("", text), re.I)
        if match:
            return discord.utils.get(message.guild.text_channels, name=match.group(1).lower())
    return None


def claim_ai_message(bot_id: int, message_id: int) -> bool:
    """Atomic same-host deduplication across bot processes sharing this database."""
    path = Path(os.environ.get("GARLICBOT_AI_CLAIMS_FILE", "~/.garlicbot_ai_claims.sqlite3")).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS claims (bot TEXT, message TEXT, created REAL, PRIMARY KEY (bot, message))")
            db.execute("DELETE FROM claims WHERE created < ?", (time.time() - 86400,))
            result = db.execute("INSERT OR IGNORE INTO claims VALUES (?, ?, ?)",
                                (str(bot_id), str(message_id), time.time()))
            return result.rowcount == 1
    except (OSError, sqlite3.Error) as exc:
        log.error("AI message claim unavailable: %s", type(exc).__name__)
        return False


async def already_replied(message, bot_user) -> bool:
    """Best-effort protection against replies from an older deployment."""
    try:
        async for recent in message.channel.history(limit=100, after=message, oldest_first=False):
            ref = getattr(recent, "reference", None)
            if recent.author.id == bot_user.id and getattr(ref, "message_id", None) == message.id:
                return True
    except discord.HTTPException:
        pass
    return False


async def replied_to(message):
    """The message this one replies to, or None."""
    reference = message.reference
    if not reference:
        return None
    original = getattr(reference, "resolved", None)
    if original is None and getattr(reference, "message_id", None):
        try:
            original = await message.channel.fetch_message(reference.message_id)
        except discord.HTTPException:
            return None
        reference.resolved = original  # fetched once, used by every later step
    return original if getattr(original, "author", None) else None  # a deleted message has no author


def has_images(message) -> bool:
    return any((attachment.content_type or "").split(";")[0].strip() in config.IMAGE_CONTENT_TYPES
               for attachment in getattr(message, "attachments", None) or [])


async def _context(message, text, original, bot_user, is_modlog: bool = False) -> str:
    """The channel history, then the message this question is about."""
    context = ""
    if lines := await _history(message, text, bot_user, is_modlog):
        lines.reverse()
        context = "Channel history (oldest first):\n" + "\n".join(lines) + "\n\n"
    if original and (quoted := FOOTER_RE.sub("", message_text(original)).strip()):
        author = "garlicbot" if original.author.id == bot_user.id else original.author.display_name
        context += f"The next message is a reply to this one, from {author}:\n{quoted[:1500]}\n\n"
    return context


async def private_answer(selected: discord.Message, asker, bot_user) -> str:
    """The answer to "Ask GarlicBot" on a message. Only the member who asked sees it."""
    question = SimpleNamespace(author=asker, guild=selected.guild, channel=selected.channel)
    context = "Selected message:\n" + message_text(selected)[:1500] + "\n\n"
    with tempfile.TemporaryDirectory(prefix="garlicbot_images_") as folder:
        images = await download_images(selected, os.path.realpath(folder))
        await wiki.refresh()
        answer = await _ask(question, EXPLAIN_THAT_MESSAGE, context, images, bot_user, False, message_text(selected))
    answer, _ = outage.split_label(answer)
    return answer


@dataclass
class _Answer:
    text: str
    problem: str
    topic: str  # the question with the message it replies to, to find a guide
    helped: list
    about: object  # the message with the problem
    images: bool


async def _answer(message, text: str, bot_user, is_modlog: bool) -> _Answer:
    original = await replied_to(message)
    context = await _context(message, text, original, bot_user, is_modlog)
    helped = helped_members(message, text, original, bot_user)
    source = original if original and has_images(original) and not has_images(message) else message
    topic = text + " " + (message_text(original) if original else "")
    with tempfile.TemporaryDirectory(prefix="garlicbot_images_") as folder:
        # The AI may only read inside this folder, so it holds nothing else.
        images = await download_images(source, os.path.realpath(folder))
        await wiki.refresh()
        answer = await _ask(message, text, context, images, bot_user, is_modlog, topic, helped)
    answer, problem = outage.split_label(answer)
    about = original if original and original.author.id != bot_user.id and (helped or source is original) else message
    return _Answer(answer, problem, topic, helped, about, bool(images))


async def _note(message, result: _Answer) -> None:
    author = result.helped[0] if result.helped else result.about.author
    await outage.note_answer(message, author, result.text, result.problem, result.images)


async def reply(message: discord.Message, text: str, bot_user, is_modlog: bool = False) -> None:
    if not claim_ai_message(bot_user.id, message.id):
        log.info("Skipping duplicate or unclaimed AI message %s", message.id)
        return
    if await already_replied(message, bot_user):
        return
    if config.GUIDE_ONLY:
        await wiki.refresh()
        if not await already_replied(message, bot_user):
            await reply_card(message, no_answer_card(text))
        return
    async with _typing(message.channel):
        result = await _answer(message, text, bot_user, is_modlog)
    if await already_replied(message, bot_user):
        return
    try:
        if result.text:
            await _publish(message, text, result.text, bot_user, result.helped)
        else:
            log.warning("No usable AI answer for message %s", message.id)
            # A card for somebody else is not a reply, so it could not find the question again.
            retry = not answer_for.get()[0]
            await reply_card(message, no_answer_card(result.topic, mention=mentions([message.author]), retry=retry),
                             allowed_mentions=pings([message.author]))
    except discord.HTTPException as exc:
        log.warning("chat reply failed: %s", exc)
    if result.text and not is_modlog:
        await _note(message, result)


async def retry_answer(message: discord.Message, text: str, bot_user, sent) -> None:
    """"Try again" on a no_answer_card: the answer replaces that card. sent is the message with the card."""
    is_modlog = message.channel.name == config.LOG_CHANNEL_NAME
    result = await _answer(message, text, bot_user, is_modlog)
    mention = mentions([message.author])
    if not result.text:
        await sent.edit(view=no_answer_card(result.topic, mention=mention, retry=True), allowed_mentions=NO_PINGS)
        return
    first, *rest = answer_cards(without_opening_mentions(result.text, [message.author]), mention)
    await sent.edit(view=first, allowed_mentions=NO_PINGS)
    for view in rest:
        sent = await send_card(message.channel, view, footer=False)
    await feedback.ask(sent)
    if not is_modlog:
        await _note(message, result)


async def _ask(message, text, context, images, bot_user, is_modlog, topic="", helped=()) -> str:
    base_prompt = (MODLOG_PROMPT if is_modlog else HISTORY_PROMPT) + DISCORD_STYLE
    if images:
        base_prompt += IMAGE_RULE
    prompt = base_prompt + context + f"{message.author.display_name} (<@{message.author.id}>): {text}\n\n{FOCUS_RULE}\n\n{LANGUAGE_RULE}\n\n"
    prompt += "garlicbot:" if is_modlog else f"{PROBLEM_RULE}\n\ngarlicbot:"

    # Notes about this question come first: a very long context is cut at the end.
    system = []
    if not is_modlog:
        if helped:
            system.append("Write the answer to this member, not to the one who asked: " + mentions(helped))
        if has_priority(helped[0] if helped else message.author):
            system.append("The member already has the Priority queue role. Do not recommend purchasing "
                          "Priority or ask whether they have it. Help with whatever they need. If the message does not "
                          "say what that is, ask them.")
        if live := queue_monitor.status_location(message.guild):
            system.append(f"The live queue is posted in {live[0]}. Write that channel exactly like this when you "
                          "point to it. You do not have the current numbers yourself.")
        system.append(knowledge.knowledge())
        # Only English words can be matched with the wiki, so other languages get all of it.
        system.append(wiki.context(topic or text, everything=maybe_not_english(topic if text.startswith("[") else text),
                                   always=("error-codes",) if images else ()))
        if text != EXPLAIN_THAT_MESSAGE and (message.channel.name == config.HELP_CHANNEL or help_wanted(text)):
            system.append(knowledge.source_context())
    system_prompt = "\n\n".join(part for part in system if part)

    answer = await ai.ask(prompt, system_prompt=system_prompt or None, image_paths=images or None)
    return LEAKED_MARKUP_RE.sub("", answer or "").strip()


def pings(users) -> discord.AllowedMentions:
    """Only these members are notified, never a role or @everyone."""
    return discord.AllowedMentions(everyone=False, roles=False, users=list(users), replied_user=False)


def mentions(users) -> str:
    return " ".join(f"<@{user.id}>" for user in list(users)[:5])


def _named_member(message, text, bot_user):
    """The one member of the server with exactly this name, or None."""
    match = HELP_NAME_RE.search(text)
    name = match["name"].lstrip("@").casefold() if match else ""
    if len(name) < 3 or name in NOT_A_NAME:
        return None
    found = [member for member in getattr(message.guild, "members", None) or []
             if name in {str(getattr(member, key, None) or "").casefold() for key in ("display_name", "global_name", "name")}]
    if len(found) != 1 or getattr(found[0], "bot", False) or found[0].id in (bot_user.id, message.author.id):
        return None
    return found[0]


def helped_members(message, text, original, bot_user) -> list:
    """Who the answer is for, when it is not for the member who asked."""
    others = [user for user in message.mentions
              if user.id not in (bot_user.id, message.author.id) and re.search(rf"<@!?{user.id}>", message.content)]
    if others:
        return others if is_staff(message.author) or HELP_OUT_RE.search(text) else []
    if named := _named_member(message, text, bot_user):
        return [named]
    author = getattr(original, "author", None)
    if (author and not getattr(author, "bot", False) and author.id not in (bot_user.id, message.author.id)
            and (text == ANSWER_THAT_MESSAGE or HELP_THEM_RE.search(text))):
        return [author]
    return []


async def _publish(message, text, answer, bot_user, helped=()) -> None:
    """Reply to the member, or post for staff who asked to tell someone something."""
    target = _target_channel(message, text)
    others = list(helped)
    staff = is_staff(message.author)
    destination = target or message.channel
    if staff and (target or others or OUTBOUND_WORDS_RE.search(text)):
        for view in answer_cards(without_opening_mentions(answer, others), mentions(others)):
            sent = await send_card(destination, view, footer=False, allowed_mentions=pings(others))
        if target and target.id != message.channel.id:
            answer_for.set(((), False))  # this one is for the staff member
            await reply_card(message, bot_card(f"Posted in {target.mention}."))
        if others:
            await feedback.ask(sent)
    else:
        # "can you help @someone": show who the answer is for. Only staff can make the bot notify others.
        people = others or [message.author]
        first, *rest = answer_cards(without_opening_mentions(answer, people), mentions(people))
        sent = await reply_card(message, first, footer=not rest, allowed_mentions=pings([message.author]))
        for view in rest:
            sent = await send_card(message.channel, view, footer=False)  # answer_cards adds it to the last one
        await feedback.ask(sent)
    log.info("  chat reply in #%s to %s (dest=#%s)", message.channel.name,
             message.author.display_name, destination.name)


def react_ready(text: str, chance: float, roll: float) -> bool:
    return time.time() - _last_react > config.REACT_COOLDOWN and roll < chance and len(text) > 10


async def maybe_react(message: discord.Message, text: str) -> None:
    global _last_react
    raw = await ai.ask(REACT_PROMPT + text, lane="background")
    emoji = (raw or "").strip()
    if not emoji or "skip" in emoji.lower() or len(emoji) > 4:
        return
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException as exc:
        log.debug("react failed: %s", exc)
        return
    _last_react = time.time()
    log.info("  reacted %s to %s in #%s", emoji, message.author.display_name, message.channel.name)
