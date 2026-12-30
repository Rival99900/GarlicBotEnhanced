"""Many members with the same problem, and "Ask GarlicBot" on a message."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fakes import bot_user, channel, sent_view
from fakes import message as fake_message
from garlicbot import bot as garlicbot
from garlicbot import chat, config, outage, playstation_errors
from garlicbot.status import StatusResult
from garlicbot.ui import view_text


class OutageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        outage._seen.clear()
        outage._reports.clear()
        self.card = SimpleNamespace(edit=AsyncMock())
        self.log = channel(name="mod-log", send=AsyncMock(return_value=self.card))
        self.card.channel = self.log
        self.guild = SimpleNamespace(id=1, text_channels=[self.log])
        for name, value in (("OUTAGE_MEMBERS", 3), ("OUTAGE_MINUTES", 15)):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def say(self, text, user):
        author = SimpleNamespace(id=user, bot=False, display_name="x")
        message = fake_message(text, guild=self.guild, author=author)
        message.jump_url = f"https://discord.com/{user}"
        await outage.note_message(message, text)

    async def test_the_same_code_from_enough_members_is_reported_once(self):
        for _ in range(5):
            await self.say("I get nw-102264-5", 1)  # one member counts once
        await self.say("NW-102264-5 again?", 2)
        await self.say("CE-107113-3", 3)
        self.log.send.assert_not_awaited()
        await self.say("same NW-102264-5", 3)
        self.log.send.assert_awaited_once()
        text = view_text(sent_view(self.log.send))
        self.assertIn("NW-102264-5", text)
        self.assertIn("<@1>, <@2>, <@3>", text)
        self.assertIn("https://discord.com/3", text)
        with patch.object(outage, "UPDATE_SECONDS", 0):
            await self.say("NW-102264-5", 4)
        self.log.send.assert_awaited_once()
        self.assertIn("**4 people** hit the same wall: `NW-102264-5`", view_text(sent_view(self.card.edit)))

    async def test_words_screenshots_and_codes_read_by_the_ai(self):
        for text in ("is garlicsaves down?", "garlic isn't working", "garlicsaves is offline"):
            self.assertEqual(outage.problem_in_chat(text), "site-down", text)
        for text in ("hello", "how do i get priority", "is the free queue open", "thanks it works"):
            self.assertEqual(outage.problem_in_chat(text), "", text)
        message = fake_message("this error", guild=self.guild)
        for user in (1, 2, 3):
            author = SimpleNamespace(id=user, bot=False)
            await outage.note_answer(message, author, "Your screenshot shows CE-107113-3.", "transfer-failed", True)
        self.assertIn("CE-107113-3", view_text(sent_view(self.log.send)))
        for user in (1, 2, 3):
            author = SimpleNamespace(id=user, bot=False)
            await outage.note_answer(message, author, "Not CE-107113-3.", "keys-timeout", False)
        self.assertIn("keys don't arrive in time", view_text(sent_view(self.log.send)))
        self.assertEqual(self.log.send.await_count, 2)

    async def test_old_staff_and_off_do_not_count(self):
        with patch.object(outage.time, "monotonic", side_effect=[10_000.0 + 600 * index for index in range(5)]):
            for user in range(5):  # one every ten minutes
                await self.say("NW-102264-5", user)
        with patch.object(outage, "is_staff", lambda user: True):
            for user in range(20, 25):
                await self.say("CE-107113-3", user)
        with patch.object(config, "OUTAGE_MEMBERS", 0):
            for user in range(30, 35):
                await self.say("CE-107106-5", user)
        self.log.send.assert_not_awaited()

    async def test_one_is_a_test_mode_where_staff_count(self):
        with patch.object(config, "OUTAGE_MEMBERS", 1), patch.object(outage, "is_staff", lambda user: True):
            await self.say("I keep getting NW-102264-5", 1)
        text = view_text(sent_view(self.log.send))
        self.assertIn("(test)", text)
        self.assertIn("**1 person** hit", text)
        self.assertTrue(text.endswith("-# 🧄 GarlicBot"))

    def test_label_never_reaches_the_member(self):
        self.assertEqual(outage.split_label("Try again.\n\n[[problem: keys-timeout]]"), ("Try again.", "keys-timeout"))
        self.assertEqual(outage.split_label("Hi! [[Problem: none]]"), ("Hi!", ""))
        self.assertEqual(outage.split_label("Hi! [[problem: made-up thing]"), ("Hi!", ""))
        self.assertEqual(outage.split_label("No label"), ("No label", ""))


class PrivateAnswerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        garlicbot._mention_cooldowns.clear()
        user = patch.object(garlicbot.bot._connection, "user", bot_user())
        user.start()
        self.addCleanup(user.stop)

    async def ask(self, message, answer="Restart it.\n[[problem: transfer-failed]]"):
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=50, display_name="asker", roles=[]),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        with patch("garlicbot.ai.ask", AsyncMock(return_value=answer)) as provider:
            await garlicbot.ask_garlicbot.callback(interaction, message)
        return interaction, provider

    async def test_only_the_member_sees_the_answer(self):
        message = fake_message("my transfer stops at 50%")
        with patch("garlicbot.chat._history", AsyncMock()) as history, patch("garlicbot.outage.note_answer", AsyncMock()) as note:
            interaction, provider = await self.ask(message)
        history.assert_not_awaited()
        note.assert_not_awaited()
        sent = interaction.followup.send
        self.assertTrue(sent.await_args.kwargs["ephemeral"])
        self.assertIn("Restart it.", view_text(sent_view(sent)))
        self.assertNotIn("[[", view_text(sent_view(sent)))
        self.assertIn("my transfer stops at 50%", provider.await_args.args[0])
        message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()
        interaction, provider = await self.ask(message)  # too fast
        self.assertIn("Try again in", view_text(sent_view(interaction.response.send_message)))
        provider.assert_not_awaited()

    async def test_code_empty_message_and_no_answer(self):
        with patch.object(playstation_errors, "remote_search", AsyncMock(return_value=[])):
            interaction, provider = await self.ask(fake_message("CE-120064-3"))
        self.assertIn("nothing to transfer", view_text(sent_view(interaction.followup.send)))
        provider.assert_not_awaited()
        garlicbot._mention_cooldowns.clear()
        interaction, _ = await self.ask(fake_message(""))
        self.assertIn("no text or screenshot", view_text(sent_view(interaction.response.send_message)))
        interaction, _ = await self.ask(fake_message("help"), answer=None)
        self.assertIn("Ask me again in a minute", view_text(sent_view(interaction.followup.send)))

    async def test_a_queue_question_gets_the_live_numbers(self):
        result = StatusResult(True, 0.1, 200, {"free_queued": 3, "free_queue_closed": False, "workers_online": 34})
        with patch("garlicbot.autoresponse.cached_status", AsyncMock(return_value=result)):
            interaction, provider = await self.ask(fake_message("free queue"))
        provider.assert_not_awaited()
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("Free queue\n**Open**\n**3** waiting", view_text(sent_view(interaction.followup.send)))

    async def test_normal_answers_hide_the_label(self):
        message = fake_message("help")
        message.id = 9100
        with patch("garlicbot.ai.ask", AsyncMock(return_value="Do this.\n[[problem: none]]")):
            await chat.reply(message, "help", bot_user())
        self.assertNotIn("[[", view_text(sent_view(message.reply)))


if __name__ == "__main__":
    unittest.main()
