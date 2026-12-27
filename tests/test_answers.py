import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import bot_user, sent_view
from fakes import message as fake_message
from garlicbot import answers, chat, knowledge, support
from garlicbot.answers import answer_cards, message_chunks, tidy
from garlicbot.ui import view_links, view_text

LONG_ANSWER = """## Fix the firewall

1. Open **Windows Security**.
2. Click **Allow an app**.

---

### Check the network
```bash
ping 192.0.2.10
# --- not a divider
```
-# Never turn the firewall off.

[GarlicTransfer](https://github.com/earthonion/GarlicTransfer/releases/latest)"""


class TidyTests(unittest.TestCase):
    def test_discord_markdown_is_kept(self):
        text = "## Title\n**bold** *italic* `code` ||spoiler||\n- a\n  - b\n> quote\n-# note\n<@123456789012345678> <#5>"
        self.assertEqual(tidy(text), text)

    def test_unsupported_markup_is_rewritten(self):
        self.assertEqual(tidy("#### Deep"), "**Deep**")
        self.assertEqual(tidy("a<br>b"), "a\nb")
        self.assertEqual(tidy("![shot](https://garlicsaves.com/a.png)"), "[shot](https://garlicsaves.com/a.png)")
        table = "| Plan | Price | Jobs |\n|---|:---:|---|\n| Single | $1 | 20 |\n| Month | $5 | |"
        self.assertEqual(tidy(table), "- **Single** · Price: $1 · Jobs: 20\n- **Month** · Price: $5")

    def test_code_is_untouched_and_closed(self):
        code = "```txt\n#### x\n| a | b |\n|---|---|\n\n\n\ny\n```"
        self.assertEqual(tidy(code), code)
        self.assertEqual(tidy("```bash\nls"), "```bash\nls\n```")

    def test_everyone_is_defused(self):
        self.assertNotIn("@everyone", tidy("hi @everyone"))


class ChunkTests(unittest.TestCase):
    def test_words_are_kept(self):
        chunks = list(message_chunks("word " * 1000, limit=100))
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))
        self.assertEqual(" ".join(chunks).split(), ["word"] * 1000)

    def test_code_block_is_reopened(self):
        lines = [f"line {index}" for index in range(100)]
        chunks = list(message_chunks("```py\n" + "\n".join(lines) + "\n```", limit=200))
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 200)
            self.assertTrue(chunk.startswith("```py\n") and chunk.endswith("```"), chunk)
        inside = "\n".join(chunk[6:-3].strip("\n") for chunk in chunks)
        self.assertEqual(inside.split("\n"), lines)


class AnswerCardTests(unittest.TestCase):
    def test_long_answer(self):
        view, = answer_cards(LONG_ANSWER)
        items = view.children[0].children
        self.assertEqual(items[0].content, "## Fix the firewall")
        self.assertEqual(sum(isinstance(item, discord.ui.Separator) for item in items), 1)
        self.assertIn("# --- not a divider", view_text(view))
        self.assertEqual(view_links(view), ["https://github.com/earthonion/GarlicTransfer/releases/latest"])
        self.assertTrue(view_text(view).endswith(answers.FOOTER))

    def test_short_answer_has_no_title(self):
        view, = answer_cards("Yeah, it's free.")
        self.assertEqual(view_text(view), "Yeah, it's free.\n" + answers.FOOTER)

    def test_only_known_sites_become_buttons(self):
        for url in ("https://evil.example/x", "https://garlicsaves.com.evil.example/", "https://notgithub.com/a"):
            view, = answer_cards(f"Look:\n[Open]({url})")
            self.assertEqual(view_links(view), [])
            self.assertIn(url, view_text(view))
        view, = answer_cards("[Stats](https://garlicsaves.com/stats)")
        self.assertIn("garlicsaves.com/stats", view_text(view))

    def test_very_long_answer_is_split_within_discord_limits(self):
        cards = answer_cards("## Title\n" + "\n---\n".join(["word " * 60] * 60))
        self.assertGreater(len(cards), 3)
        for view in cards:
            self.assertLessEqual(view.content_length(), 4000)
            self.assertLess(view.total_children_count, 40)
        self.assertEqual(sum(answers.FOOTER in view_text(view) for view in cards), 1)


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for patcher in (patch.dict("os.environ", {"GARLICBOT_AI_CLAIMS_FILE": str(Path(directory.name) / "claims")}),
                        patch("garlicbot.knowledge.source_context", lambda: "SOURCE")):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def ask(self, text, answer="Hello", **options):
        message = fake_message(text, user=bot_user(), **options)
        with patch("garlicbot.ai.claude_call", AsyncMock(return_value=answer)) as provider:
            await chat.reply(message, text, bot_user())
        return message, provider

    async def test_language_rule_comes_after_the_question(self):
        _message, provider = await self.ask("comment je décrypte ma save ?")
        prompt = provider.await_args.args[0]
        self.assertGreater(prompt.index("Reply in the language of the message above"), prompt.index("comment je décrypte"))
        self.assertIn("French gets French", prompt)
        self.assertIn("Discord Markdown", prompt)
        # French help questions get the same context as English ones.
        self.assertIn("SOURCE", provider.await_args.kwargs["system_prompt"])

    async def test_live_queue_channel_is_given_to_the_ai(self):
        with patch.object(chat.queue_monitor, "status_location", lambda guild: ("<#123>", "url")):
            _message, provider = await self.ask("is it busy")
        self.assertIn("<#123>", provider.await_args.kwargs["system_prompt"])

    async def test_no_answer_uses_the_public_guide(self):
        message, _ = await self.ask("what is the sealed key .bin file for a PS4 save?", answer=None)
        text = view_text(sent_view(message.reply))
        self.assertIn("### Save file format", text)
        self.assertIn("Straight from the GarlicSaves guide", text)
        self.assertNotIn("SOURCE", text)
        self.assertIn("Mention me again", view_text(chat.no_answer_card("tell me a joke")))

    async def test_member_mentions_stay_readable_and_silent(self):
        message, _ = await self.ask("who fixed it", answer="<@333333333333333333> did.")
        self.assertIn("<@333333333333333333> did.", view_text(sent_view(message.reply)))
        self.assertEqual(message.reply.await_args.kwargs["allowed_mentions"].to_dict(), {"parse": []})

    async def test_only_staff_can_make_the_bot_ping_someone(self):
        other = discord.Object(333)
        for staff in (False, True):
            message = fake_message("tell <@333> hi", user=bot_user())
            message.id = 5000 + staff
            message.mentions.append(other)
            with patch("garlicbot.ai.claude_call", AsyncMock(return_value="<@333> hi")), \
                    patch.object(chat, "is_staff", lambda user, staff=staff: staff):
                await chat.reply(message, message.content, bot_user())
            if staff:
                self.assertEqual(message.channel.send.await_args.kwargs["allowed_mentions"].to_dict(),
                                 {"parse": [], "users": [333]})
            else:
                message.channel.send.assert_not_awaited()
                message.reply.assert_awaited_once()

    async def test_images_are_alone_in_their_folder_and_removed(self):
        seen = {}

        async def save(path):
            Path(path).write_bytes(b"png")

        async def provider(prompt, system_prompt=None, image_paths=None):
            seen["paths"] = image_paths
            seen["files"] = [str(path) for path in Path(image_paths[0]).parent.iterdir()]
            return "Nice screenshot"

        message = fake_message("look", user=bot_user())
        message.attachments = [SimpleNamespace(content_type="image/png", size=3, filename="a.png", save=save)]
        with patch("garlicbot.ai.claude_call", provider):
            await chat.reply(message, "look", bot_user())
        self.assertEqual(seen["files"], seen["paths"])
        self.assertFalse(Path(seen["paths"][0]).parent.exists())


class LanguageTests(unittest.TestCase):
    def test_every_language_counts_as_a_help_question(self):
        for text in ("comment je décrypte ma save", "wie entschlüssele ich meinen Spielstand", "no puedo subir mi partida",
                     "как расшифровать сохранение", "كيف أفك تشفير الحفظ", "セーブデータを復号するには", "怎么解密我的存档",
                     "kaydımı nasıl çözerim", "jak odszyfrować zapis gry", "<@222> meu save não envia"):
            self.assertTrue(support.help_wanted(text), text)
        for text in ("what is your favourite game", "lol nice", "you are funny", "<@222> hello"):
            self.assertFalse(support.help_wanted(text), text)


class KnowledgeSearchTests(unittest.TestCase):
    def test_search(self):
        section, lines = knowledge.search("how do I find my PSN account ID?")
        self.assertIn("Account ID", section)
        self.assertLessEqual(len(lines), 3)
        for question in ("", "hello there", "tell me a joke", "comment ça va"):
            self.assertIsNone(knowledge.search(question), question)


if __name__ == "__main__":
    unittest.main()
