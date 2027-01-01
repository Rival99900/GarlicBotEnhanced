"""No member can make the bot fill a channel with cards."""
import unittest
from unittest.mock import patch

from fakes import bot_user, message
from garlicbot import autoresponse, bot, support


class FloodTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name in ("_codes", "_card_last", "_last", "_channel_last", "_intent_last", "_context"):
            patcher = patch.object(autoresponse, name, {})
            patcher.start()
            self.addCleanup(patcher.stop)

    async def send(self, texts, handler):
        sent = [message(text, user=bot_user()) for text in texts]
        for item in sent:
            self.assertTrue(await handler(item))
        return [item.reply.await_count for item in sent], sent

    async def test_error_codes(self):
        async def gt(item):
            return await bot.handle_gt_mention(item, item.mentions[0], bot.gt_diagnostics)

        cards, sent = await self.send([f"<@222> GT-ZZZ-00{number}" for number in range(1, 7)], gt)
        self.assertEqual(cards, [1, 1, 1, 0, 0, 0])
        sent[-1].add_reaction.assert_awaited_once_with("⏳")
        cards, sent = await self.send(["<@222> GT-ZZZ-001"], gt)
        self.assertEqual(cards, [0])
        sent[0].add_reaction.assert_awaited_once_with("👆")

    async def test_priority_role_question(self):
        question = "how do i get the priority role"
        self.assertTrue(support.priority_role_question(question))
        cards, _ = await self.send([question] * 3, lambda item: bot._canned_answer(item, item.content))
        self.assertEqual(cards, [1, 0, 0])


if __name__ == "__main__":
    unittest.main()
