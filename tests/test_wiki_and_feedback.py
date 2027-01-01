"""The wiki, screenshots for Gemini, replied-to messages and votes."""
import asyncio
import base64
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fakes import bot_user, sent_message, sent_view
from fakes import channel as fake_channel
from fakes import message as fake_message
from garlicbot import ai, chat, feedback, wiki
from garlicbot.ui import view_links, view_text

PAGE = """<html><body><main><nav><h2>Contents</h2><a href="#goal-a">Set up</a><a href="#goal-b">Set up</a>
<a href="#error-codes">Error codes</a><a href="#resign">Re-sign a save</a></nav>
<article id="goal-a"><h2>Set up</h2><p>Once.</p></article><article id="goal-b"><h2>Set up</h2><p>Once.</p></article>
<article id="error-codes"><h2>Error codes</h2><script>bad()</script><table><tr><td><code>CE-107113-3</code></td>
<td>Save is corrupted</td><td>Use the backup.</td></tr></table>
<h3>Related guides</h3><a href="#resign">Re-sign</a></article>
<article id="resign"><h2>Re-sign a save</h2><ul><li>Pick the <b>target</b> profile &amp; submit.</li></ul>
<a href="#contents">Back to contents</a></article></main></body></html>"""


class WikiTests(unittest.IsolatedAsyncioTestCase):
    def test_parse(self):
        topics = wiki.parse(PAGE)
        self.assertEqual([topic.anchor for topic in topics], ["goal-a", "error-codes", "resign"])
        self.assertEqual(topics[1].text, "| CE-107113-3 | Save is corrupted | Use the backup.")
        self.assertEqual(topics[2].text, "- Pick the target profile & submit.")
        self.assertEqual(topics[2].url, "https://wiki.garlicsaves.com/resign/")
        self.assertEqual(topics[0].url, "https://wiki.garlicsaves.com/")
        self.assertEqual(wiki.parse("<html>maintenance</html>"), ())

    def test_cloud_backup_help_takes_precedence_over_unrelated_wiki_hits(self):
        topic = wiki.Topic("error-codes", "Errors", "cloud backups")
        with patch.object(wiki, "_topics", (topic,)):
            for question in ("Cloud backups GarlicTransfer", "cloud storage", "upload to cloud"):
                links = view_links(chat.no_answer_card(question))
                self.assertIn("https://garlicsaves.com/cloud", links)
                self.assertFalse(any("error-codes" in link for link in links))

    def test_offline_links_stay_on_the_wiki(self):
        with patch.object(wiki, "_topics", wiki.parse(PAGE)):
            for question in ("target profile", "how do i resign", "re-sign"):
                self.assertIn("https://wiki.garlicsaves.com/resign/", view_text(chat.no_answer_card(question)), question)
            self.assertNotIn("/resign/", view_text(chat.no_answer_card("unrelated")))
        self.assertFalse(any(".." in t.anchor for t in wiki.parse(PAGE.replace("resign", "../other"))))

    def test_how_often_is_about_the_limits(self):
        pages = (wiki.Topic("queue", "Free queue and priority", "Limits of the free queue."),
                 wiki.Topic("programs", "Related programs", "Save Garage edits saves."))
        with patch.object(wiki, "_topics", pages):
            self.assertEqual(wiki.pick("how often can i use save garage")[0].anchor, "queue")
            self.assertEqual(wiki.pick("what is save garage")[0].anchor, "programs")

    def test_ids_can_be_missing(self):
        topics = wiki.parse(PAGE.replace('<article id="resign">', "<article>"))
        self.assertEqual(topics[-1].anchor, "resign")

    def test_context_has_the_right_topics_and_all_links(self):
        with patch.object(wiki, "_topics", wiki.parse(PAGE)):
            text = wiki.context("how do I resign to a target profile")
            self.assertIn("## Wiki: Re-sign a save", text)
            self.assertNotIn("## Wiki: Error codes", text)
            self.assertIn("https://wiki.garlicsaves.com/error-codes/", text)
            self.assertNotIn("handbook.html", text)
            self.assertIn("## Wiki: Error codes", wiki.context("hm", always=("error-codes",)))
            self.assertIn("## Wiki: Set up", wiki.context("comment faire", everything=True))
        with patch.object(wiki, "_topics", ()):
            self.assertEqual(wiki.context("resign"), "")

    async def test_failure_keeps_the_last_copy(self):
        old = wiki.parse(PAGE)
        for page in (AsyncMock(side_effect=ValueError("HTTP 503")), AsyncMock(return_value="<html></html>")):
            with patch.object(wiki, "_topics", old), patch.object(wiki, "_next_refresh", 0.0), \
                    patch.object(wiki, "_download", page), self.assertLogs("garlic-discord-mod", "WARNING"):
                await wiki.refresh()
                self.assertIs(wiki._topics, old)


class GeminiImageTests(unittest.TestCase):
    def test_images_are_sent_and_limited(self):
        with tempfile.TemporaryDirectory() as folder:
            png, gif = Path(folder) / "a.png", Path(folder) / "b.gif"
            png.write_bytes(b"picture")
            gif.write_bytes(b"animation")
            part, = ai._gemini_images([str(png), str(gif)])
            self.assertEqual(part["inline_data"]["mime_type"], "image/png")
            self.assertEqual(base64.b64decode(part["inline_data"]["data"]), b"picture")
            with patch.object(ai, "GEMINI_IMAGE_BYTES", 3):
                self.assertEqual(ai._gemini_images([str(png)]), [])


class ReplyContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_replied_message_and_its_screenshot_reach_the_ai(self):
        async def save(path):
            Path(path).write_bytes(b"png")

        original = fake_message("stuck on step 1/3")
        original.author = SimpleNamespace(id=5, display_name="cletus")
        original.attachments = [SimpleNamespace(content_type="image/png", size=3, filename="a.png", save=save)]
        message = fake_message("elaborate", reference=SimpleNamespace(resolved=original, message_id=5))
        message.id = 7001
        with patch("garlicbot.ai.ask", AsyncMock(return_value="Sure")) as provider:
            await chat.reply(message, "elaborate", bot_user())
        self.assertIn('<replied_to from="cletus">\nstuck on step 1/3\n</replied_to>', provider.await_args.args[0])
        self.assertEqual(len(provider.await_args.kwargs["image_paths"]), 1)
        reactions = [call.args[0] for call in message.reply.return_value.add_reaction.await_args_list]
        self.assertEqual(reactions, [feedback.GOOD, feedback.BAD])


class VoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        feedback._last_update.clear()
        feedback._waiting.clear()

    async def test_a_missing_channel_is_logged(self):
        bot = SimpleNamespace(user=bot_user(), get_guild=lambda _id: SimpleNamespace(text_channels=[]))
        payload = SimpleNamespace(emoji=feedback.BAD, user_id=7, message_id=8003, channel_id=2, guild_id=1, member=None)
        await feedback.ask(sent_message(8003))
        with self.assertLogs("garlic-discord-mod", "WARNING") as logs:
            await feedback.reaction_added(payload, bot)
        self.assertIn("#ai-logs", logs.output[0])

    async def test_fast_clicks_share_one_update(self):
        report = SimpleNamespace(edit=AsyncMock())
        staff = fake_channel(name="ai-logs", get_partial_message=lambda _id: report)
        bot = SimpleNamespace(user=bot_user(), get_guild=lambda _id: SimpleNamespace(text_channels=[staff]),
                              get_channel=lambda _id: staff)
        payload = SimpleNamespace(emoji=feedback.BAD, user_id=7, message_id=8002, channel_id=2, guild_id=1, member=None)
        await feedback.ask(sent_message(8002))
        with patch.object(feedback, "UPDATE_SECONDS", 0.05):
            for _ in range(10):
                await feedback.reaction_added(payload, bot)
                await feedback.reaction_removed(payload, bot)
            staff.send.assert_awaited_once()
            report.edit.assert_not_awaited()
            await feedback._waiting[8002]
        report.edit.assert_awaited_once()
        self.assertIn("Negative votes: 0", view_text(sent_view(report.edit)))  # the last state

    @patch.object(feedback, "UPDATE_SECONDS", -1)
    async def test_one_report_counts_negative_votes(self):
        report = SimpleNamespace(edit=AsyncMock())
        staff = fake_channel(name="ai-logs", get_partial_message=lambda _id: report)
        guild = SimpleNamespace(text_channels=[staff])
        bot = SimpleNamespace(user=bot_user(), get_guild=lambda _id: guild, get_channel=lambda _id: staff)

        def payload(user, emoji, message=8001):
            return SimpleNamespace(emoji=emoji, user_id=user, message_id=message, channel_id=2, guild_id=1,
                                   member=MagicMock(bot=False))

        def edited():
            return view_text(sent_view(report.edit))

        good, bad = feedback.totals()
        await feedback.ask(sent_message(8001))
        await feedback.reaction_added(payload(222, feedback.BAD), bot)  # the bot's own reaction
        await feedback.reaction_added(payload(1, feedback.GOOD), bot)
        await feedback.reaction_added(payload(2, feedback.BAD, message=1), bot)  # not an AI answer
        staff.send.assert_not_awaited()
        await asyncio.gather(*(feedback.reaction_added(payload(user, feedback.BAD), bot) for user in (2, 3)))
        staff.send.assert_awaited_once()
        text = view_text(sent_view(staff.send))
        self.assertIn("Negative votes:", text)
        self.assertNotIn("<@", text)
        self.assertTrue(text.endswith("-# 🧄 GarlicBot AI"))  # no wiki link for staff
        self.assertIn("Negative votes: 2", edited())
        await feedback.reaction_added(payload(1, feedback.BAD), bot)  # changed their mind
        self.assertIn("Negative votes: 3", edited())
        await feedback.reaction_removed(payload(1, feedback.GOOD), bot)  # their old vote: nothing changes
        self.assertEqual(feedback.totals(), (good, bad + 3))
        for user in (1, 2, 3):
            await feedback.reaction_removed(payload(user, feedback.BAD), bot)
        self.assertIn("Negative votes: 0", edited())
        await feedback.reaction_added(payload(3, feedback.BAD), bot)
        self.assertIn("Negative votes: 1", edited())
        staff.send.assert_awaited_once()

    def test_refuse_public_ambiguous_or_nonstaff_destinations(self):
        staff = fake_channel(name="ai-logs")
        guild = SimpleNamespace(text_channels=[staff])
        self.assertIs(feedback.staff_channel(guild, "ai-logs"), staff)
        guild.text_channels.append(fake_channel(name="ai-logs"))
        self.assertIsNone(feedback.staff_channel(guild, "ai-logs"))
        guild.text_channels.pop()
        for access in (True, None):
            with patch.object(staff, "overwrites_for", return_value=SimpleNamespace(view_channel=access)):
                self.assertIsNone(feedback.staff_channel(guild, "ai-logs"))
        staff.overwrites[MagicMock(id=12)] = SimpleNamespace(view_channel=True)
        self.assertIsNone(feedback.staff_channel(guild, "ai-logs"))
        role = SimpleNamespace(permissions=SimpleNamespace(administrator=False, manage_messages=False))
        staff.guild.get_role = lambda _: role
        self.assertIsNone(feedback.staff_channel(guild, "ai-logs"))
        role.permissions.manage_messages = True
        self.assertIs(feedback.staff_channel(guild, "ai-logs"), staff)

    def test_database_of_the_first_version_is_upgraded(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {"GARLICBOT_FEEDBACK_FILE": str(Path(folder) / "old.sqlite3")}):
            with closing(sqlite3.connect(os.environ["GARLICBOT_FEEDBACK_FILE"])) as db, db:
                db.execute("CREATE TABLE answers (message TEXT PRIMARY KEY, question TEXT, answer TEXT, "
                           "reported INTEGER DEFAULT 0, created REAL)")
                db.execute("INSERT INTO answers VALUES ('5', 'q', 'a', 1, 0)")
            self.assertTrue(feedback.vote(5, 1, feedback.BAD))
            feedback.prune()
            self.assertIsNone(feedback._report_data(5))
            self.assertEqual(feedback.totals(), (0, 0))


if __name__ == "__main__":
    unittest.main()
