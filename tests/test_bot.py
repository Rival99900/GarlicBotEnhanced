import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from fakes import bot_user, channel, sent_view
from fakes import message as fake_message
from garlicbot import bot as garlicbot
from garlicbot import moderation
from garlicbot.ui import view_text


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        replacement = patch.object(garlicbot.bot._connection, "user", bot_user())
        replacement.start()
        self.addCleanup(replacement.stop)

    async def test_welcome_card_links_real_channels(self):
        welcome = channel(name="welcome")
        announcements = SimpleNamespace(name="announcements", mention="<#1>")
        member = SimpleNamespace(
            id=5, mention="<@5>", display_name="new", display_avatar=SimpleNamespace(url="https://cdn/a.png"),
            guild=SimpleNamespace(member_count=18452, text_channels=[announcements]),
        )
        with patch.object(garlicbot.bot, "get_channel", lambda _id: welcome):
            await garlicbot.on_member_join(member)
        text = view_text(sent_view(welcome.send))
        self.assertIn("member **#18,452**", text)
        self.assertIn("<#1>", text)
        self.assertIn("Mention <@222> with your question", text)
        self.assertNotIn("issues-and-help", text)
        self.assertEqual(welcome.send.await_args.kwargs["allowed_mentions"].users, [member])

    async def test_outfit_post_without_image_is_removed_with_a_dm(self):
        forum_post = channel(name="my outfit", channel_id=999, parent_id=garlicbot.config.MODDED_OUTFITS_CHANNEL_ID,
                             delete=AsyncMock())
        author = SimpleNamespace(bot=False, id=1, display_name="a", send=AsyncMock())
        message = fake_message("look", channel_obj=forum_post, author=author, mention=False)
        await garlicbot.on_message(message)
        forum_post.delete.assert_awaited_once()
        self.assertIn("Screenshot required", view_text(author.send.await_args.kwargs["view"]))

    async def test_flagged_message_reaches_the_mod_log(self):
        log_channel = channel(name="mod-log")
        author = MagicMock(spec=discord.Member)
        author.id, author.display_name, author.mention, author.roles = 7, "x", "<@7>", [object()]
        author.guild_permissions = discord.Permissions.none()
        author.bot = False
        author.timeout, author.send = AsyncMock(), AsyncMock()
        general = channel(name="general", mention="<#300>")
        message = fake_message("you are trash, leave", channel_obj=general, author=author, mention=False,
                               guild=SimpleNamespace(me=None, text_channels=[log_channel]))
        verdict = {"flag": True, "reason": "harassment", "action": "mute_5m", "_thinking": ""}
        with patch.object(moderation, "check", AsyncMock(return_value=verdict)), \
                patch.object(garlicbot.tickets, "follow_ticket", AsyncMock(return_value=False)):
            await garlicbot.on_message(message)
        text = view_text(sent_view(log_channel.send))
        self.assertIn("Muted 5m", text)
        self.assertIn("**Channel:** <#300>", text)
        author.timeout.assert_awaited_once()

    def test_begging_detection_avoids_normal_questions(self):
        priority_matches = (
            "free priority please",
            "can I get free priority?",
            "could u have priority for free",
            "please give me priority",
            "can someone buy me priority",
            "could somebody gift us free prio",
            "free priority",
            "Please can free priority??",
            "I only need a prio key. Hook me up please",
        )
        for text in priority_matches:
            with self.subTest(priority=text):
                self.assertTrue(moderation.is_priority_begging(text))
        priority_misses = (
            "how do I buy priority?",
            "can I get a refund for priority?",
            "is priority free?",
            "what does the $1 plan include?",
            "priority is not working after payment",
            "free queue is slow can I use priority",
        )
        for text in priority_misses:
            with self.subTest(priority=text):
                self.assertFalse(moderation.is_priority_begging(text))
        queue_matches = (
            "please reopen the free queue",
            "reopen free queue pls",
            "reopen the free queue",
            "can you reopen the free queue?",
            "could you guys bring back free queue",
            "let us use the free queue again",
            "we want free queue back",
            "Please free queue",
            "Can I have free queue",
            "Please can free queue??",
            "give me free queue",
            "Slide free queue 🙏",
            "I NEED the free queue",
        )
        for text in queue_matches:
            with self.subTest(queue=text):
                self.assertTrue(moderation.is_free_queue_begging(text))
        queue_misses = (
            "when will the free queue reopen?",
            "is the free queue open?",
            "free queue is closed until further notice",
            "can I get a refund because free queue closed",
            "please reopen my ticket",
        )
        for text in queue_misses:
            with self.subTest(queue=text):
                self.assertFalse(moderation.is_free_queue_begging(text))

    async def test_begging_timeouts_do_not_delete_messages(self):
        cases = (
            ("free priority please", "mute_1h", "Begging for free Priority", "1 hour"),
            ("please reopen the free queue", "mute_30m", "Begging to reopen the free queue", "30 minutes"),
            ("Please free queue", "mute_30m", "Begging to reopen the free queue", "30 minutes"),
        )
        for text, action, reason, label in cases:
            with self.subTest(action=action):
                log_channel = channel(name="mod-log")
                author = MagicMock(spec=discord.Member)
                author.id, author.display_name, author.mention, author.roles = 9, "beggar", "<@9>", []
                author.guild_permissions = discord.Permissions.none()
                author.bot = False
                author.timeout, author.send = AsyncMock(), AsyncMock()
                message = fake_message(text, channel_obj=channel(name="general"), author=author, mention=False,
                                       guild=SimpleNamespace(me=None, text_channels=[log_channel]))
                with patch.object(garlicbot.tickets, "follow_ticket", AsyncMock(return_value=False)), \
                        patch.object(garlicbot.tickets, "open_ticket", AsyncMock(return_value=False)), \
                        patch.object(garlicbot, "_canned_answer", AsyncMock(return_value=False)) as canned:
                    await garlicbot.on_message(message)
                author.timeout.assert_awaited_once_with(garlicbot.config.MUTE_DURATIONS[action], reason=reason)
                message.delete.assert_not_awaited()
                canned.assert_not_awaited()
                self.assertIn("Muted", view_text(sent_view(log_channel.send)))
                notice = view_text(sent_view(author.send))
                self.assertIn(label, notice)
                self.assertNotIn("Your message was removed", notice)

    async def test_members_with_roles_are_not_moderated(self):
        author = MagicMock(spec=discord.Member)
        author.bot, author.id, author.display_name = False, 8, "trusted"
        author.roles = [object(), object()]
        author.timeout = AsyncMock()
        message = fake_message("free priority please", author=author, mention=False)
        check = AsyncMock()
        with patch.object(moderation, "check", check), \
                patch.object(garlicbot.tickets, "follow_ticket", AsyncMock(return_value=False)):
            await garlicbot.on_message(message)
        check.assert_not_awaited()
        author.timeout.assert_not_awaited()


class PromptTests(unittest.TestCase):
    def test_chat_prompt_answers_garlicsaves_questions_from_the_knowledge_base(self):
        from garlicbot.prompts import HISTORY_PROMPT
        self.assertIn("answered from the GarlicSaves knowledge base", HISTORY_PROMPT)
        self.assertIn("Never say you couldn't find it in the chat", HISTORY_PROMPT)
        self.assertNotIn("If you don't find anything relevant in the history, just say so honestly", HISTORY_PROMPT)


if __name__ == "__main__":
    unittest.main()
