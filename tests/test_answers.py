import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import bot_user, sent_text, sent_view
from fakes import message as fake_message
from garlicbot import chat, config, support
from garlicbot.answers import answer_cards, message_chunks, tidy
from garlicbot.ui import AI_FOOTER as FOOTER
from garlicbot.ui import view_color, view_text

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


    def test_lines_that_only_look_like_a_table(self):
        self.assertIn("text", tidy("--|--\n--|--\ntext"))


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
        text = view_text(view)
        self.assertEqual(view_color(view), config.AI_COLOR)
        self.assertTrue(text.startswith("## Fix the firewall"))
        self.assertNotIn("\n---\n", text)
        self.assertIn("# --- not a divider", text)
        self.assertTrue(text.endswith("-# Never turn the firewall off.\n" + FOOTER))
        self.assertEqual([item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)], ["GarlicTransfer"])
        self.assertEqual(sum(isinstance(item, discord.ui.Separator) for item in view.walk_children()), 1)  # above the second section

    def test_short_answer_is_shown_as_it_is(self):
        view, = answer_cards("Yeah, it's free.")
        self.assertEqual(view_text(view), "Yeah, it's free.\n" + FOOTER)

    def test_very_long_answer_is_split_within_discord_limits(self):
        cards = answer_cards("## Title\n" + "\n---\n".join(["word " * 60] * 60))
        self.assertGreater(len(cards), 3)
        for view in cards:
            self.assertLessEqual(view.content_length(), 3900)
        self.assertEqual([FOOTER in view_text(view) for view in cards], [False] * (len(cards) - 1) + [True])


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
        with patch("garlicbot.ai.ask", AsyncMock(return_value=answer)) as provider:
            await chat.reply(message, text, bot_user())
        return message, provider

    async def test_language_rule_comes_after_the_question(self):
        _message, provider = await self.ask("comment je décrypte ma save ?")
        prompt = provider.await_args.args[0]
        self.assertGreater(prompt.index("Reply in the language of the message above"), prompt.index("comment je décrypte"))
        self.assertIn("French gets French", prompt)
        self.assertIn("Discord Markdown", provider.await_args.kwargs["system_prompt"])
        # French help questions get the same context as English ones.
        self.assertIn("SOURCE", provider.await_args.kwargs["system_prompt"])

    async def test_ai_is_told_to_answer_only_the_new_message(self):
        _message, provider = await self.ask("I'm coming for your job")
        prompt = provider.await_args.args[0]
        self.assertGreater(prompt.index("Answer only the message above"), prompt.index("I'm coming for your job"))

    async def test_live_queue_channel_is_given_to_the_ai(self):
        with patch.object(chat.queue_monitor, "status_location", lambda guild: ("<#123>", "url")):
            _message, provider = await self.ask("is it busy")
        self.assertIn("<#123>", provider.await_args.kwargs["system_prompt"])

    async def test_votes_get_only_the_answer_message(self):
        original = fake_message("my transfer stops at 50%")
        original.author.id = 333
        message = fake_message("", user=bot_user(), reference=SimpleNamespace(resolved=original))
        with patch("garlicbot.ai.ask", AsyncMock(return_value="Restart it.")), \
                patch("garlicbot.feedback.ask", AsyncMock()) as votes:
            await chat.reply(message, chat.ANSWER_THAT_MESSAGE, bot_user())
        votes.assert_awaited_once_with(message.reply.return_value)

    async def test_no_answer_never_quotes_the_guide(self):
        message, _ = await self.ask("I already paid for VIP but why don't I have priority?", answer=None)
        text = sent_text(message.reply)
        self.assertIn("wiki", text)
        self.assertNotIn("Service", text)

    async def test_member_mentions_stay_readable_and_silent(self):
        message, _ = await self.ask("who fixed it", answer="<@333333333333333333> did.")
        self.assertIn("<@333333333333333333> did.", sent_text(message.reply))
        self.assertEqual(message.reply.await_args.kwargs["allowed_mentions"].to_dict(), {"parse": [], "replied_user": True})

    async def test_the_mention_is_above_the_card(self):
        def parts(mock):
            above, container = sent_view(mock).children
            return above.content, container.children[0].content, container.children[-1].content

        message, _ = await self.ask("my upload fails", answer="## Fix\n<@111> Do this.\nAsk <@111> again.")
        self.assertEqual(parts(message.reply), ("<@111>", "## Fix\nDo this.\nAsk <@111> again.", FOOTER))
        for staff in (True, False):
            message = fake_message("can you help out <@333> with this error?", user=bot_user())
            message.id = 5100 + staff
            message.mentions.append(discord.Object(333))
            with patch("garlicbot.ai.ask", AsyncMock(return_value="<@333>, do this:\n1. Do not delete it.")), \
                    patch.object(chat, "is_staff", lambda user, staff=staff: staff):
                await chat.reply(message, message.content, bot_user())
            sent = message.channel.send if staff else message.reply
            self.assertEqual(parts(sent), ("<@333>", "do this:\n1. Do not delete it.", FOOTER))

    def test_a_name_without_a_mention(self):
        members = [SimpleNamespace(id=number, bot=False, display_name=shown, global_name=None, name=name) for number, shown, name in (
            (7, "Tyson", "tys_1"), (8, "twin", "a"), (9, "Twin", "b"), (111, "myself", "c"), (12, "please", "d"))]
        for text, expected in (("help tyson with this", 7), ("can you help out TYSON?", 7), ("explain this to tyson", 7),
                               ("help tys_1", 7), ("help twin", None), ("help myself", None), ("help please", None),
                               ("how do i help", None), ("tyson has this error", None), ("help tysons friend", None)):
            message = fake_message(text, guild=SimpleNamespace(members=members))
            self.assertEqual(getattr(chat._named_member(message, text, bot_user()), "id", None), expected, text)

    def test_questions_with_these_words_are_not_requests_to_post(self):
        channels = [SimpleNamespace(name=name) for name in ("general", "saves")]
        for text, target, outbound in (
            ("what does this error message mean", None, False), ("tell me how to fix it", None, False),
            ("can I ask something", None, False), ("it fails in general", None, False),
            ("tell them the site is back", None, True), ("please let everyone know it works", None, True),
            ("in #general say hi", "general", False), ("post this in saves", "saves", False),
        ):
            message = fake_message(text, guild=SimpleNamespace(text_channels=channels))
            with patch.object(chat, "is_staff", lambda user: True):
                self.assertEqual(getattr(chat._target_channel(message, text), "name", None), target, text)
            self.assertEqual(bool(chat.OUTBOUND_WORDS_RE.search(text)), outbound, text)

    def test_who_the_answer_is_for(self):
        def helped(text, original=5, content=None, mentioned=()):
            message = fake_message(content or text, user=bot_user())
            message.mentions += [discord.Object(number) for number in mentioned]
            author = SimpleNamespace(id=original, bot=False)
            return [user.id for user in chat.helped_members(message, text, SimpleNamespace(author=author), bot_user())]

        for text in ("help him out with this", "elaborate to user", "can you explain this to them", "Please help her",
                     "answer this guy", chat.ANSWER_THAT_MESSAGE):
            self.assertEqual(helped(text), [5], text)
        for text in ("answer my question about user profiles", "what does he mean", "tell me what he means", "explain this", "elaborate", "help"):
            self.assertEqual(helped(text), [], text)
        with patch.object(chat, "_named_member", lambda *args: SimpleNamespace(id=9)):
            self.assertEqual(helped("help tyson"), [9])
        self.assertEqual(helped("help him", original=111), [])  # their own message
        self.assertEqual(helped("help him", original=222), [])  # the bot's message
        self.assertEqual(helped("help out <@333>", mentioned=[333]), [333])
        self.assertEqual(helped("what does he mean", mentioned=[5]), [])  # only the ping of the reply itself

    async def test_only_staff_can_make_the_bot_ping_someone(self):
        other = discord.Object(333)
        for staff in (False, True):
            message = fake_message("tell <@333> hi", user=bot_user())
            message.id = 5000 + staff
            message.mentions.append(other)
            with patch("garlicbot.ai.ask", AsyncMock(return_value="<@333> hi")), \
                    patch.object(chat, "is_staff", lambda user, staff=staff: staff):
                await chat.reply(message, message.content, bot_user())
            if staff:
                self.assertEqual(message.channel.send.await_args.kwargs["allowed_mentions"].to_dict(),
                                 {"parse": [], "users": [333]})
            else:
                message.channel.send.assert_not_awaited()
                message.reply.assert_awaited_once()
                self.assertEqual(message.reply.await_args.kwargs["allowed_mentions"].to_dict(), {"parse": [], "replied_user": True})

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
        with patch("garlicbot.ai.ask", provider):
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


if __name__ == "__main__":
    unittest.main()
