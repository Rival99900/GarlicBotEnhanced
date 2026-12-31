import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fakes import bot_user, message, sent_view
from garlicbot import ai, bot, config, wiki
from garlicbot.ui import view_text


class GuideReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_mention_uses_guide_and_explains_cooldown(self):
        user = bot_user()
        first = message("<@222> how to pair my PS5", user=user)
        second = message("<@222> hello again", user=user)
        first.id, second.id = 101, 102
        tasks = []
        with tempfile.TemporaryDirectory() as tmp, \
            patch.dict("os.environ", {"GARLICBOT_AI_CLAIMS_FILE": str(Path(tmp) / "claims.sqlite3")}), \
            patch.object(bot.bot._connection, "user", user), \
            patch.object(bot, "_answered_mentions", {}), patch.object(bot, "_mention_cooldowns", {}), \
            patch.object(bot, "run_in_background", tasks.append), patch.object(config, "GUIDE_ONLY", True), \
            patch.object(wiki, "refresh", AsyncMock()), \
            patch.object(wiki, "_topics", (wiki.Topic("pair", "Pair my PS5", "Pair your console"),)), \
            patch.object(ai, "ask", AsyncMock()) as provider:
            await bot._answer_mention(first, first.content)
            await asyncio.gather(*tasks)
            await bot._answer_mention(second, second.content)
            await bot._answer_mention(first, first.content)
            provider.assert_not_awaited()
            first.reply.assert_awaited_once()
            second.reply.assert_awaited_once()
            self.assertIn("Pair my PS5", view_text(sent_view(first.reply)))
            self.assertIn("Try again in", view_text(sent_view(second.reply)))
