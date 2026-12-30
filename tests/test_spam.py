import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fakes import channel, sent_view
from fakes import message as fake_message
from garlicbot import config, moderation, spam
from garlicbot.ui import view_text


class SpamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        spam._recent.clear()
        spam._reported.clear()
        report = patch.object(config, "SPAM_ACTION", "report")
        report.start()
        self.addCleanup(report.stop)
        self.log = channel(name="mod-log")
        self.guild = SimpleNamespace(id=1, text_channels=[self.log])

    async def send(self, text, user=5, name="general"):
        author = SimpleNamespace(id=user, bot=False, display_name="x", mention=f"<@{user}>")
        message = fake_message(text, guild=self.guild, author=author, channel_obj=channel(name=name))
        return message, await spam.handle(message)

    async def test_copies_are_reported_once_and_ignored(self):
        results = [(await self.send(text, name=name))[1] for text, name in (
            ("Buy now!", "general"), ("buy NOW <@9>", "saves"), ("BUY now", "testing"), ("buy now", "general"),
            ("buy now", "general"))]
        self.assertEqual(results, [False, False, False, True, True])
        self.log.send.assert_awaited_once()
        self.assertIn("4 times", view_text(sent_view(self.log.send)))

    async def test_normal_chat_is_left_alone(self):
        for index in range(12):
            self.assertFalse((await self.send(f"message {index}"))[1])
        for user in range(20, 28):  # many members say the same
            self.assertFalse((await self.send("lol", user=user))[1])
        with patch.object(spam.time, "monotonic", side_effect=[1000.0 + 40 * index for index in range(6)]):
            for _ in range(6):  # slowly
                self.assertFalse((await self.send("anyone here?", user=50))[1])
        self.log.send.assert_not_awaited()

    async def test_members_with_a_role_staff_and_off_are_skipped(self):
        for target, value in (("has_roles", lambda user: True), ("is_staff", lambda user: True)):
            with patch.object(spam, target, value):
                self.assertFalse(any([(await self.send("hi"))[1] for _ in range(6)]))
        with patch.object(config, "SPAM_ACTION", "off"):
            self.assertFalse(any([(await self.send("hi"))[1] for _ in range(6)]))

    async def test_mute_deletes_every_copy(self):
        apply = AsyncMock(return_value=moderation.Outcome("mute_5m"))
        with patch.object(config, "SPAM_ACTION", "mute"), patch.object(moderation, "apply", apply):
            sent = [await self.send("buy now") for _ in range(4)]
        self.assertTrue(sent[-1][1])
        self.assertEqual(apply.await_args.args[1]["action"], "mute_5m")  # deletes the last copy itself
        for message, _ in sent[:-1]:
            message.delete.assert_awaited_once()
        self.log.send.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
