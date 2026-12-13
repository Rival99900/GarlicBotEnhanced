import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import BOT_ID, bot_user, channel
from fakes import message as fake_message
from garlicbot import bot as garlicbot
from garlicbot import moderation


def requesting_bot(bot_id=777):
    return SimpleNamespace(bot=True, id=bot_id, display_name="faqbot", mention=f"<@{bot_id}>")


def target_member(roles=1, administrator=False, manage_messages=False, member_id=111):
    member = AsyncMock(spec=discord.Member)
    member.id = member_id
    member.mention = f"<@{member_id}>"
    member.display_name = "repeater"
    member.roles = [object()] * roles
    member.guild_permissions = SimpleNamespace(administrator=administrator,
                                               manage_messages=manage_messages)
    return member


def request_message(target, content=None, author=None, channel_obj=None):
    author = author or requesting_bot()
    content = content if content is not None else (
        f"<@{BOT_ID}> mute_5m {target.mention} asked the same question 4 times in 10 minutes")
    msg = fake_message(content, author=author, channel_obj=channel_obj or channel())
    msg.mentions = [bot_user(), target]
    return msg


class ModRequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        replacement = patch.object(garlicbot.bot._connection, "user", bot_user())
        replacement.start()
        self.addCleanup(replacement.stop)
        for name in ("post_mod_log",):
            p = patch.object(moderation, name, AsyncMock())
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(moderation, "find_log_channel", lambda _guild: None)
        p.start()
        self.addCleanup(p.stop)

    async def test_allowlisted_bot_can_request_a_mute(self):
        target = target_member(roles=1)
        message = request_message(target)
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_awaited_once()
        self.assertEqual(target.timeout.await_args.args[0], timedelta(minutes=5))

    async def test_a_bot_not_on_the_allowlist_is_ignored(self):
        target = target_member()
        message = request_message(target, author=requesting_bot(999))
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()

    async def test_bans_cannot_be_requested(self):
        target = target_member()
        message = request_message(target, content=f"<@{BOT_ID}> ban {target.mention} spam")
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()
        target.ban.assert_not_awaited()

    async def test_apply_to_member_refuses_a_non_mute(self):
        target = target_member()
        outcome = await moderation.apply_to_member(target, "ban", "nope", "support")
        target.ban.assert_not_awaited()
        self.assertTrue(outcome.problems)

    async def test_members_with_a_role_are_not_moderated(self):
        target = target_member(roles=2)
        message = request_message(target)
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()

    async def test_staff_are_not_moderated(self):
        target = target_member(roles=1, administrator=True)
        message = request_message(target)
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()

    async def test_a_request_naming_no_action_does_nothing(self):
        target = target_member()
        message = request_message(target, content=f"<@{BOT_ID}> do something about {target.mention}")
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()

    async def test_a_request_that_does_not_mention_garlicbot_is_ignored(self):
        target = target_member()
        message = request_message(target, content=f"mute_5m {target.mention} spam")
        message.mentions = [target]
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()

    async def test_the_reason_reaches_the_timeout(self):
        target = target_member()
        message = request_message(target)
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        self.assertIn("asked the same question", target.timeout.await_args.kwargs["reason"])

    async def test_ordinary_bot_messages_still_do_nothing(self):
        target = target_member()
        message = request_message(target, content="just a normal bot message")
        message.mentions = []
        with patch.object(garlicbot.config, "MOD_REQUEST_BOTS", frozenset({777})):
            await garlicbot.on_message(message)
        target.timeout.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
