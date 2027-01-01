"""Fake Discord objects shared by the tests."""
import logging
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from garlicbot import config, wiki
from garlicbot.ui import view_text

BOT_ID = 222

# Tests never touch the real databases or the network.
_folder = tempfile.mkdtemp(prefix="garlicbot_tests_")
os.environ["GARLICBOT_FEEDBACK_FILE"] = os.path.join(_folder, "feedback.sqlite3")
os.environ["GARLICBOT_QUEUE_ALERTS_FILE"] = os.path.join(_folder, "alerts.sqlite3")
os.environ["GARLICBOT_AI_CLAIMS_FILE"] = os.path.join(_folder, "claims.sqlite3")
wiki._next_refresh = float("inf")
config.OUTAGE_MEMBERS = 0  # test_outage turns it on
config.SPAM_ACTION = "off"  # tests repeat messages; test_spam turns it on

# Expected warnings stay out of the test output (assertLogs still sees them).
logging.getLogger("garlic-discord-mod").addHandler(logging.NullHandler())


def bot_user():
    return SimpleNamespace(id=BOT_ID, mention=f"<@{BOT_ID}>")


def sent_message(message_id=4000):
    return SimpleNamespace(id=message_id, add_reaction=AsyncMock())


def channel(name="support", channel_id=10, **extra):
    async def empty_history(*args, **kwargs):
        return
        yield

    values = dict(id=channel_id, name=name, fetch_message=AsyncMock(), send=AsyncMock(return_value=sent_message()),
                  edit=AsyncMock(), history=empty_history, parent_id=None)
    values.update(extra)
    values.setdefault("guild", SimpleNamespace(default_role=object(), me=None, get_role=lambda _: None))
    values.setdefault("overwrites_for", lambda _: SimpleNamespace(view_channel=False))
    values.setdefault("overwrites", {})
    return SimpleNamespace(**values)


def message(content, *, user=None, reference=None, mention=True, channel_obj=None, author=None, guild=None):
    user = user or bot_user()
    return SimpleNamespace(
        id=999, content=content, reference=reference,
        author=author or SimpleNamespace(bot=False, id=111, display_name="test", mention="<@111>"),
        guild=guild or SimpleNamespace(me=None, text_channels=[]),
        mentions=[user] if mention else [],
        role_mentions=[], channel_mentions=[], attachments=[], embeds=[], components=[],
        channel=channel_obj or channel(),
        reply=AsyncMock(return_value=sent_message()), delete=AsyncMock(), add_reaction=AsyncMock(),
    )


def sent_view(mock):
    """The LayoutView passed to the last reply/send call."""
    view = mock.await_args.kwargs.get("view")
    assert isinstance(view, discord.ui.LayoutView), f"expected a Components V2 card, got {mock.await_args}"
    return view


def sent_text(mock):
    """The text passed to the last reply/send call: of a card, or of a normal message."""
    call = mock.await_args
    text = next((value for value in (*call.args, call.kwargs.get("content")) if isinstance(value, str)), None)
    if text is None:
        return view_text(sent_view(mock))
    assert "view" not in call.kwargs, "Discord refuses text beside a Components V2 card"
    assert len(text) <= 2000, "too long for a normal message"
    return text
