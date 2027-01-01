"""Components V2 cards and the canned answers."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import bot_user, sent_text, sent_view
from fakes import message as fake_message
from garlicbot import answers, autoresponse, chat, config, playstation_errors, support
from garlicbot import bot as garlicbot
from garlicbot.status import StatusResult, assessment, status_card
from garlicbot.ui import (
    SEP,
    TEXT_LIMIT,
    Colors,
    Link,
    card,
    message_text,
    view_color,
    view_links,
    view_text,
    with_footer,
)

ONLINE = {
    "free_queued": 42, "priority_queued": 3, "workers_online": 30, "online_now": 1200,
    "stats": {"save_submissions_per_min": 12, "ppr_submissions_per_min": 40, "spm": 11},
}


class CardTests(unittest.TestCase):
    def test_card_layout(self):
        view = card("Title", "First", SEP, SEP, "Second", None, "", color=Colors.OK,
                    links=[Link("Site", "https://garlicsaves.com", "🧄")])
        self.assertEqual(view_text(view), "### Title\nFirst\nSecond")
        self.assertEqual(view_color(view), Colors.OK)
        self.assertEqual(view_links(view), ["https://garlicsaves.com"])
        container = view.children[0]
        separators = [item for item in container.children if isinstance(item, discord.ui.Separator)]
        self.assertEqual(len(separators), 1)  # one doubled SEP collapsed
        self.assertIsNone(view.timeout)
        payload = view.to_components()
        self.assertEqual(payload[0]["type"], 17)  # container

    def test_long_cards_are_trimmed_to_discord_limit(self):
        view = card("Title", "a" * 3000, "b" * 3000)
        text = view_text(view)
        self.assertLessEqual(len(text.replace("\n", "")), TEXT_LIMIT)
        self.assertIn("…", text)

    def test_thumbnail_goes_in_a_section(self):
        view = card("Welcome", "Hi", thumbnail="https://cdn.discordapp.com/avatar.png")
        self.assertIsInstance(view.children[0].children[0], discord.ui.Section)

    def test_message_text_reads_embeds_and_v2(self):
        received = SimpleNamespace(
            content="", embeds=[discord.Embed(title="🗑️ Deleted").add_field(name="Reason", value="spam")],
            components=[SimpleNamespace(children=[SimpleNamespace(content="### 🔇 Muted 5m", children=[])])],
        )
        self.assertEqual(message_text(received), "🗑️ Deleted | spam\n### 🔇 Muted 5m")


class StatusTests(unittest.TestCase):
    def test_online(self):
        view = status_card(StatusResult(True, 0.31, 200, ONLINE))
        text = view_text(view)
        self.assertIn("[GarlicSaves](https://garlicsaves.com) is online", text)
        self.assertIn("🟢 Free queue\n**Open**\n**42** waiting\n▰▱▱▱▱▱▱▱▱▱ 42 / 500 jobs", text)
        self.assertIn("**30** workers", text)
        self.assertEqual(view_color(view), Colors.OK)
        self.assertIn("https://garlicsaves.com/plans/priority", view_links(view))

    def test_busy_and_closed_queue(self):
        stats = dict(ONLINE, free_queued=510, free_queue_closed=True)
        view = status_card(StatusResult(True, 0.5, 200, stats))
        self.assertIn("🔴 Free queue\n**Paused**\n**510** waiting", view_text(view))
        self.assertIn("free save queue is paused", view_text(view))
        self.assertEqual(view_color(view), Colors.ERROR)
        with patch.object(autoresponse, "load", lambda: {**autoresponse.DEFAULTS, "queue_color": "#123456"}):
            self.assertEqual(view_color(status_card(StatusResult(True, 0.5, 200, stats))), 0x123456)  # the owner's choice
        self.assertIn("very high", assessment(dict(ONLINE, free_queued=150)))
        self.assertIn("No volunteer workers", assessment(dict(ONLINE, workers_online=0)))

    def test_ppr_delay_explains_the_queue(self):
        text = view_text(status_card(StatusResult(True, 0.2, 200, ONLINE), ppr_delay=True))
        self.assertIn("PPR runs separately", text)
        self.assertIn("15 requests per rolling 12 hours", text)

    def test_http_error_and_unreachable(self):
        self.assertIn("HTTP 503", view_text(status_card(StatusResult(False, 1.0, 503))))
        view = status_card(StatusResult(False, 15.0))
        self.assertIn("unreachable", view_text(view))
        self.assertEqual(view_color(view), Colors.ERROR)

    def test_bad_numbers_do_not_crash(self):
        stats = {"free_queued": "lots", "workers_online": None, "stats": "nope"}
        text = view_text(status_card(StatusResult(True, 0.1, 200, stats)))
        self.assertIn("⚪ Free queue\n**Unknown**\n**—** waiting", text)
        self.assertNotIn("No volunteer workers", text)  # unknown is not zero
        self.assertNotIn("None", text)


class PlayStationErrorTests(unittest.TestCase):
    def test_queue_backed_up(self):
        view = playstation_errors.error_card("nw-102254-4")
        self.assertIn("GarlicSaves is backed up", view_text(view))
        self.assertIn("https://garlicsaves.com/plans/priority", view_links(view))

    def test_network_codes(self):
        view = playstation_errors.error_card("NW-102264-1")
        self.assertIn("Network connection issue", view_text(view))
        self.assertIn("**Private networks**", view_text(view))
        self.assertIn("q=NW-102264-1", view_links(view)[0])

    def test_no_match_and_offline(self):
        view = playstation_errors.error_card("CE-34878-0", [], "garlicsaves")
        self.assertIn("No match", view_text(view))
        self.assertEqual(view_links(view),
                         ["https://garlicsaves.com/tools/error-lookup?q=CE-34878-0&platform=all"])
        self.assertIn("Lookup unavailable", view_text(playstation_errors.error_card("CE-34878-0", [], "offline")))

    def test_data_transfer_result_from_garlicsaves(self):
        result = playstation_errors._clean({"code": "CE-112025-1", "desc": "", "hex": "0x81620100",
                                            "platform": "ps5", "sce": "SCE_DATA_TRANSFER_ERROR_SEARCH_TIMEOUT"})
        view = playstation_errors.error_card("ce-112025-1", [result])
        text = view_text(view)
        self.assertIn("### CE-112025-1 · Data transfer: search timeout", text)
        self.assertIn("**[PS5] CE-112025-1** · `0x81620100`", text)
        self.assertIn("`SCE_DATA_TRANSFER_ERROR_SEARCH_TIMEOUT`", text)
        self.assertIn("Can't find your other console", text)
        self.assertIn("**Private networks**", text)
        self.assertIn("From the GarlicSaves error lookup", text)
        self.assertEqual(view_color(view), Colors.INFO)

    def test_several_results_and_placeholders(self):
        rows = [playstation_errors._clean(row) for row in (
            {"code": "CE-30001-4", "desc": "Operation not permitted", "hex": "0x80020001", "platform": "ps4",
             "sce": "SCE_KERNEL_ERROR_EPERM"},
            {"code": "CE-100001-2", "desc": "", "hex": "0x80020001", "platform": "ps5",
             "sce": "Description not found in error description file."},
        )]
        text = view_text(playstation_errors.error_card("0X80020001", rows))
        self.assertIn("### 0x80020001 · 2 results", text)
        self.assertIn("Operation not permitted", text)
        self.assertNotIn("Description not found", text)

    def test_single_result_does_not_repeat_its_description(self):
        row = playstation_errors._clean({"code": "CE-34878-0", "desc": "Application has crashed",
                                         "hex": "0x80BA000C", "platform": "ps4",
                                         "sce": "SCE_SHELL_UTIL_ERROR_APPLICATION_CRASH"})
        text = view_text(playstation_errors.error_card("CE-34878-0", [row]))
        self.assertEqual(text.count("Application has crashed"), 1)

    def test_lookup_order(self):
        rows = (
            {"code": "CE-30001-4", "desc": "exact"},
            {"code": "CE-30001-40", "desc": "prefix"},
            {"code": "XX", "desc": "mentions ce-30001-4 inside"},
        )
        with patch.object(playstation_errors, "_database", lambda: rows):
            self.assertEqual([row["desc"] for row in playstation_errors.lookup("CE-30001-4")],
                             ["exact", "prefix", "mentions ce-30001-4 inside"])

    def test_find_code(self):
        self.assertEqual(playstation_errors.find_code("got CE-108255-1 again"), "CE-108255-1")
        self.assertEqual(playstation_errors.find_code("0x80020001!"), "0x80020001")
        self.assertIsNone(playstation_errors.find_code("open sce_sys please"))


class CannedAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = bot_user()
        self.message_id = 1000
        for target, name, value in (
            (garlicbot.tickets, "close_from_message", AsyncMock(return_value=False)),
            (garlicbot.tickets, "follow_ticket", AsyncMock(return_value=False)),
            (garlicbot.tickets, "open_ticket", AsyncMock(return_value=False)),
            (garlicbot, "_mention_cooldowns", {}),
            (garlicbot, "_answered_mentions", {}),
            (autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(True, 0.2, 200, dict(ONLINE, free_queue_closed=False)))),
            (autoresponse, "load", lambda: dict(autoresponse.DEFAULTS, channel_cooldown=0, status_cache_seconds=0)),
            (autoresponse, "_channel_last", {}),
            (autoresponse, "_card_last", {}),
            (autoresponse, "_intent_last", {}),
            (autoresponse, "_codes", {}),
            (autoresponse, "_context", {}),
            (autoresponse, "_cached_status", None),
            (autoresponse, "_last", {}),
            (autoresponse, "_next_variant", 1),
            (chat, "reply", AsyncMock()),
        ):
            replacement = patch.object(target, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        replacement = patch.object(garlicbot.bot._connection, "user", self.user)
        replacement.start()
        self.addCleanup(replacement.stop)

    async def ask(self, text, mention=False):
        message = fake_message(text, user=self.user, mention=mention)
        self.message_id += 1
        message.id = self.message_id
        with patch("garlicbot.moderation.check", AsyncMock(return_value={"flag": False})):
            await garlicbot.on_message(message)
        return message

    def test_ppr_delay_requires_ppr_context(self):
        for text in ('do i "start transfer" after SG says "PS5 connected. Keep this page open"? or wait longer',
                     "GarlicTransfer is not working", "transfer stuck at 50%"):
            with self.subTest(text=text):
                self.assertIsNone(support.PPR_DELAY_RE.search(text))
        self.assertIsNotNone(support.PPR_DELAY_RE.search("my ppr is stuck in the queue"))
        self.assertIsNotNone(support.PPR_DELAY_RE.search("ppr_derive taking forever"))

    async def test_save_garage_final_step_error_report_uses_lookup(self):
        text = "im getting the error code CE-112069-9 for me not being able to transfer data from save garage to my ps5 on the final step"
        view = playstation_errors.error_card("CE-112069-9", [], "garlicsaves")
        with patch.object(playstation_errors, "error_reply", AsyncMock(return_value=view)) as lookup:
            message = await self.ask(text)
            lookup.assert_awaited_once_with("CE-112069-9")
            self.assertIn("CE-112069-9", view_text(sent_view(message.reply)))
            chat.reply.assert_not_awaited()

    async def test_unmentioned_error_help_uses_lookup(self):
        view = playstation_errors.error_card("CE-112069-9", [], "garlicsaves")
        with patch.object(playstation_errors, "error_reply", AsyncMock(return_value=view)) as lookup:
            message = await self.ask("how i fix CE-112069-9")
            lookup.assert_awaited_once_with("CE-112069-9")
            self.assertIn("CE-112069-9", view_text(sent_view(message.reply)))
            chat.reply.assert_not_awaited()

    async def test_priority_role_question_gets_linking_help(self):
        for text in ("how do i get prio role ?", "how to get priority role", "priority role"):
            with self.subTest(text=text):
                autoresponse._card_last.clear()
                message = await self.ask(text)
                result = view_text(sent_view(message.reply))
                self.assertIn("Link Discord", result)
                self.assertNotIn("Get Priority", result)
        self.assertFalse(support.priority_role_question("i already have priority role"))
        chat.reply.assert_not_awaited()

    async def test_priority_member_does_not_get_automatic_purchase_card(self):
        message = fake_message("how do i get priority?", user=self.user)
        message.author.roles = [SimpleNamespace(id=1577883808445894696)]
        self.assertFalse(await autoresponse.respond(message, message.content))  # not handled: a mention gets help
        message.reply.assert_not_awaited()

    async def test_priority_member_gets_status_without_purchase_button(self):
        message = fake_message("is garlicsaves down?", user=self.user)
        message.author.roles = [SimpleNamespace(id=1577883808445894696)]
        self.assertTrue(await autoresponse.respond(message, message.content))
        view = sent_view(message.reply)
        self.assertIn("Free queue", view_text(view))
        self.assertNotIn("Priority is typically faster", view_text(view))
        self.assertEqual(len(view_links(view)), 2)  # stats and wiki

    async def test_queue_mention_and_duplicate_message(self):
        message = await self.ask("<@222> queue", mention=True)
        self.assertIn("Free queue", view_text(sent_view(message.reply)))
        garlicbot._mention_cooldowns.clear()
        await garlicbot._answer_mention(message, message.content)
        self.assertEqual(message.reply.await_count, 1)
        chat.reply.assert_not_awaited()

    async def test_cards_mention_the_member_who_needs_help(self):
        tyson = SimpleNamespace(id=77, bot=False, display_name="tyson", global_name=None, name="tyson")
        replied = SimpleNamespace(resolved=SimpleNamespace(author=tyson, content="look", attachments=[]), message_id=5)
        with patch.object(playstation_errors, "remote_search", AsyncMock(return_value=[])):
            for staff in (True, False):
                for text, reference in (("<@222> help <@77> with CE-120064-3", None), ("<@222> help tyson fix CE-120064-3", None),
                                        ("<@222> help him with CE-120064-3", replied), ("<@222> help <@77>, his ps5 not found", None)):
                    with self.subTest(text=text, staff=staff), patch.object(garlicbot, "is_staff", lambda user, value=staff: value):
                        for state in (autoresponse._last, autoresponse._card_last, autoresponse._codes, garlicbot._mention_cooldowns):
                            state.clear()
                        self.message_id += 1
                        message = fake_message(text, user=self.user, reference=reference,
                                               guild=SimpleNamespace(me=None, text_channels=[], members=[tyson]))
                        message.id = self.message_id
                        if "<@77>" in text:
                            message.mentions.append(tyson)
                        await garlicbot.on_message(message)
                        await asyncio.gather(*garlicbot._background)
                        message.reply.assert_not_awaited()  # nothing for the member who asked
                        self.assertEqual(sent_view(message.channel.send).children[0].content, "<@77>")
                        self.assertEqual(message.channel.send.await_args.kwargs["allowed_mentions"].to_dict(),
                                         {"parse": [], "users": [77] if staff else []})
            autoresponse._codes.clear()
            message = await self.ask("<@222> what is CE-120064-3", mention=True)  # the next question is for the asker again
            self.assertTrue(message.reply.await_args.kwargs["mention_author"])
            message.channel.send.assert_not_awaited()

    async def test_a_mention_right_after_another_card_is_answered(self):
        with patch.object(autoresponse, "load", lambda: dict(autoresponse.DEFAULTS)):
            await self.ask("free queue")
            message = await self.ask(f"<@{self.user.id}> how do i get priority", mention=True)
        message.reply.assert_awaited_once()

    async def test_one_member_repeating_a_question_gets_one_card(self):
        with patch.object(autoresponse, "load", lambda: dict(autoresponse.DEFAULTS)):  # the normal cooldowns
            sent = [await self.ask("is the free queue open") for _ in range(4)]
            other = await self.ask("how do i get priority")
        self.assertEqual([message.reply.await_count for message in sent], [1, 0, 0, 0])
        self.assertEqual([message.add_reaction.await_count for message in sent], [0, 1, 1, 1])
        sent[1].add_reaction.assert_awaited_once_with("👆")
        other.add_reaction.assert_not_awaited()  # the card above does not answer this one

    async def test_many_members_asking_get_one_queue_card(self):
        for texts, mention in ((("<@222> queue", "<@222> queue?", "<@222> what's the queue status"), True),
                               (("my ppr is stuck in the queue", "ppr taking forever", "ppr stuck again"), False)):
            sent, pointed = 0, 0
            for text in texts:
                garlicbot._mention_cooldowns.clear()  # each one is another member
                message = await self.ask(text, mention=mention)
                sent += message.reply.await_count
                pointed += message.add_reaction.await_count
            self.assertEqual((sent, pointed), (1, 2), texts)

    async def test_queue_mention_points_to_the_live_channel(self):
        live = ("<#123>", "https://discord.com/channels/1/123/456")
        with patch.object(garlicbot.queue_monitor, "status_location", lambda guild: live):
            for text in ("queue", "queue?", "how long is the queue right now", "what's the queue status", "server status"):
                with self.subTest(text=text):
                    garlicbot._mention_cooldowns.clear()
                    autoresponse._card_last.clear()
                    message = await self.ask(f"<@222> {text}", mention=True)
                    view = sent_view(message.reply)
                    self.assertIn("⭐ **3** waiting in the Priority queue\nFollow the queue live in <#123>.", view_text(view))
                    self.assertEqual(view_links(view), [live[1], config.WIKI_URL])
        chat.reply.assert_not_awaited()
        for text in ("my save is stuck in the queue", "queue error CE-112025-1", "why is the queue closed"):
            self.assertFalse(support.queue_question(text), text)

    async def test_informal_priority_link_requests_get_card(self):
        for text, mention in (("prio link plz", False), ("<@222> prio link plz", True),
                              ("priority link please", False), ("link for priority pls", False)):
            with self.subTest(text=text):
                garlicbot._mention_cooldowns.clear()
                autoresponse._last.clear()
                autoresponse._card_last.clear()
                message = await self.ask(text, mention=mention)
                self.assertIn("👑 GarlicSaves Priority", view_text(sent_view(message.reply)))
        chat.reply.assert_not_awaited()

    async def test_priority_questions_to_the_bot_get_the_priority_card(self):
        for text in ("<@222> priority", "<@222> priority queue", "<@222> what is priority",
                     "<@222> what's the priority queue?", "<@222> how do i get priority", "<@222> prio?"):
            with self.subTest(text=text):
                garlicbot._mention_cooldowns.clear()
                autoresponse._last.clear()
                autoresponse._card_last.clear()
                message = await self.ask(text, mention=True)
                self.assertIn("👑 GarlicSaves Priority", view_text(sent_view(message.reply)))
        chat.reply.assert_not_awaited()

    def test_footer_is_added_once_and_only_when_it_fits(self):
        view = with_footer(with_footer(support.latest_release_card()))
        self.assertEqual(view_text(view).count("[Wiki]"), 1)
        self.assertEqual(view_text(with_footer(answers.bot_card("Hi"))).count("[Wiki]"), 1)
        self.assertNotIn("[Wiki]", view_text(with_footer(answers.bot_card("x" * 3990, None))))

    async def test_mention_without_a_question_asks_what_they_need(self):
        for priority, texts in ((False, ("<@222>", "<@222> hey bot", "<@222> Hello!")), (True, ("<@222>", "<@222> priority", "<@222> prio?", "<@222> hey bot"))):
            for text in texts:
                with self.subTest(text=text, priority=priority), \
                        patch.object(garlicbot, "has_priority", lambda user, value=priority: value), \
                        patch.object(autoresponse, "has_priority", lambda user, value=priority: value):
                    garlicbot._asked_what.clear()
                    message = await self.ask(text, mention=True)
                    self.assertIn("What can I do for you?", sent_text(message.reply))
                    self.assertEqual("Priority" in sent_text(message.reply), priority)
        chat.reply.assert_not_awaited()
        self.assertEqual(garlicbot._mention_cooldowns, {})  # they can answer at once

    def test_the_role_of_the_bot_is_found_whatever_its_name(self):
        def role(number, name, bot_id=None, managed=True):
            return SimpleNamespace(id=number, name=name, managed=managed, tags=SimpleNamespace(bot_id=bot_id))

        for roles, expected in (([role(1, "Shell", 999), role(2, "Shell", 222)], 2), ([role(3, "GarlicBot")], 3),
                                ([role(4, "Shell", managed=False)], None), ([], None)):
            guild = SimpleNamespace(me=SimpleNamespace(roles=roles))
            self.assertEqual(garlicbot._bot_role_id(guild), expected)

    async def test_an_earlier_code_is_only_used_when_it_is_the_subject(self):
        async def history(*args, **kwargs):
            yield SimpleNamespace(author=SimpleNamespace(bot=False, id=555), content="I get CE-120064-3")

        picture = SimpleNamespace(content_type="image/png", size=1, filename="a.png")
        no_code = SimpleNamespace(resolved=SimpleNamespace(content="it stopped", author=SimpleNamespace(id=5)))
        for text, author, images, reference, expected in (
            ("i keep getting this error", 555, [picture], None, None),
            ("what is this error?", 555, [picture], None, None),
            ("i keep getting this error", 111, [], None, None),
            ("what is this error?", 111, [], no_code, None),
            ("i keep getting this error", 555, [], None, "CE-120064-3"),
            ("what is this error?", 111, [], None, "CE-120064-3"),
            ("i keep getting CE-107113-3", 555, [picture], None, "CE-107113-3"),
        ):
            with self.subTest(text=text, author=author, images=bool(images)):
                message = fake_message(text, reference=reference)
                message.author = SimpleNamespace(bot=False, id=author)
                message.attachments = images
                message.channel.history = history
                self.assertEqual(await garlicbot._find_error_code(message, text), expected)

    async def test_priority_members_get_help_instead_of_the_sales_card(self):
        with patch.object(garlicbot, "has_priority", lambda user: True), \
                patch.object(autoresponse, "has_priority", lambda user: True):
            message = await self.ask("<@222> how do i get priority to use my own key", mention=True)
        message.reply.assert_not_awaited()
        self.assertEqual(chat.reply.call_count, 1)

    async def test_detailed_priority_questions_go_to_the_ai(self):
        for text in ("<@222> how much is priority", "<@222> does single use priority include ppr",
                     "<@222> my priorities are weird"):
            with self.subTest(text=text):
                garlicbot._mention_cooldowns.clear()
                await self.ask(text, mention=True)
        self.assertEqual(chat.reply.call_count, 3)

    def test_priority_question_detection(self):
        self.assertTrue(support.priority_question("<@222> PRIORITY QUEUE"))
        self.assertTrue(support.priority_question("hey what is garlicsaves priority?"))
        self.assertFalse(support.priority_question("is priority worth it"))
        self.assertFalse(support.priority_question("priorities"))

    async def test_each_canned_answer_is_a_card(self):
        cases = {
            "how do i get priority?": "👑 GarlicSaves Priority",
            "is garlicsaves down?": "[GarlicSaves](https://garlicsaves.com) is online",
            "my ppr is stuck in the queue": "PPR runs separately",
            "it says invalid api": "GarlicTransfer authorization",
            "ps5 not found after update": "Windows network setup",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                message = await self.ask(text)
                self.assertIn(expected, view_text(sent_view(message.reply)))
                options = message.reply.await_args.kwargs
                # The normal reply ping, without a name above the card.
                self.assertNotIn("<@", view_text(sent_view(message.reply)))
                self.assertTrue(options["mention_author"])
                self.assertEqual(options["allowed_mentions"].to_dict(), {"parse": [], "replied_user": True})

    async def test_closed_queue_and_outage(self):
        with patch.object(autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(
                True, 0.2, 200, dict(ONLINE, free_queue_closed=True)))):
            message = await self.ask("when is the free queue coming back?")
        self.assertIn("No ETA yet", view_text(sent_view(message.reply)))
        autoresponse._last.clear()
        with patch.object(autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(False, 0.2, 503))):
            message = await self.ask("garlic is downed")
        view = sent_view(message.reply)
        self.assertIn("HTTP 503", view_text(view))
        self.assertNotIn("https://garlicsaves.com/plans/priority", view_links(view))

    async def test_separate_questions_and_duplicate_cooldown(self):
        with patch.object(autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(
                True, 0.2, 200, dict(ONLINE, free_queue_closed=True)))) as fetch:
            first = await self.ask("is garlic down")
            second = await self.ask("when is free going to be back up")
            duplicate = await self.ask("when is free coming back")
        view = sent_view(first.reply)
        self.assertEqual(view_text(view), view_text(status_card(StatusResult(
            True, 0.2, 200, dict(ONLINE, free_queue_closed=True)))) + "\n-# 🧄 GarlicBot")
        self.assertEqual(view_color(view), Colors.ERROR)
        view = sent_view(second.reply)
        self.assertIn("[GarlicSaves](https://garlicsaves.com/plans/priority) - Free Queue", view_text(view))
        self.assertIn("No ETA yet", view_text(view))
        self.assertEqual(view_color(view), 0x5865F2)
        for message in (first, second):
            self.assertTrue(message.reply.await_args.kwargs["mention_author"])
        duplicate.reply.assert_not_awaited()
        self.assertEqual(fetch.await_count, 2)

    async def test_free_access_keeps_compact_notice(self):
        with patch.object(autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(
                True, 0.2, 200, dict(ONLINE, free_queue_closed=True)))):
            message = await self.ask("is free up")
        view = sent_view(message.reply)
        self.assertIn("Queue Notice", view_text(view))
        self.assertIn("🔴 Free queue\n**Paused**\n**42** waiting", view_text(view))
        self.assertIn("Priority queue\n**Open** · **3** waiting", view_text(view))
        self.assertEqual(view_color(view), 0xE67E22)

    async def test_unknown_queue_does_not_promote_priority(self):
        with patch.object(autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(
                True, 0.2, 200, {}))):
            message = await self.ask("is garlic down")
        view = sent_view(message.reply)
        self.assertIn("Queue status unavailable", view_text(view))
        self.assertNotIn("https://garlicsaves.com/plans/priority", view_links(view))

    async def test_channel_cooldown_and_cache(self):
        settings = dict(autoresponse.DEFAULTS)
        with patch.object(autoresponse, "load", return_value=settings), patch.object(
                autoresponse, "fetch_status", AsyncMock(return_value=StatusResult(
                    True, 0.2, 200, dict(ONLINE, free_queue_closed=True)))) as fetch:
            first = await self.ask("is garlic down")
            second = await self.ask("when is free coming back")
            second.reply.assert_not_awaited()
            self.assertIsNotNone(first.reply.await_args)
            self.assertEqual(fetch.await_count, 1)
            autoresponse._channel_last.clear()
            third = await self.ask("when is free coming back")
            self.assertIn("No ETA yet", view_text(sent_view(third.reply)))
            self.assertEqual(fetch.await_count, 1)

    async def test_latest_release_needs_a_mention(self):
        message = await self.ask("<@222> where do i download the latest garlictransfer?", mention=True)
        self.assertIn("https://github.com/earthonion/GarlicTransfer/releases/latest",
                      view_links(sent_view(message.reply)))
        self.assertFalse(support.latest_release_requested("what firmware is the latest"))

    async def test_mention_cooldown_explains_the_wait(self):
        await self.ask("<@222> how do i start", mention=True)
        second = await self.ask("<@222> and after that", mention=True)
        self.assertRegex(sent_text(second.reply), r"Ask me again <t:\d+:R>")
        self.assertEqual(chat.reply.call_count, 1)


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        claims = patch.dict(os.environ, {
            "GARLICBOT_AI_CLAIMS_FILE": str(Path(directory.name) / "claims.sqlite3"),
        })
        claims.start()
        self.addCleanup(claims.stop)

    def test_duplicate_claims(self):
        self.assertTrue(chat.claim_ai_message(222, 999))
        self.assertFalse(chat.claim_ai_message(222, 999))
        self.assertTrue(chat.claim_ai_message(222, 1000))
        self.assertTrue(chat.claim_ai_message(223, 999))

    async def test_duplicate_reply_is_suppressed(self):
        message = fake_message("hi", user=bot_user())
        with patch("garlicbot.ai.ask", AsyncMock(return_value="Hello")) as provider, \
                patch("garlicbot.knowledge.knowledge", lambda: ""):
            await chat.reply(message, "hi", bot_user())
            await chat.reply(message, "hi", bot_user())
        provider.assert_awaited_once()
        self.assertEqual(message.reply.await_count, 1)
        self.assertIn("Hello", sent_text(message.reply))

    async def test_existing_reply_prevents_duplicate_publication(self):
        message = fake_message("hi", user=bot_user())
        with patch.object(chat, "already_replied", AsyncMock(side_effect=[False, True])), \
                patch("garlicbot.ai.ask", AsyncMock(return_value="Hello")), \
                patch("garlicbot.knowledge.knowledge", lambda: ""):
            await chat.reply(message, "hi", bot_user())
        message.reply.assert_not_awaited()

    async def test_existing_reply_prevents_failure_card(self):
        message = fake_message("hi", user=bot_user())
        with patch.object(chat, "already_replied", AsyncMock(side_effect=[False, True])), \
                patch("garlicbot.ai.ask", AsyncMock(return_value=None)), \
                patch("garlicbot.knowledge.knowledge", lambda: ""):
            await chat.reply(message, "hi", bot_user())
        message.reply.assert_not_awaited()

    async def test_no_ai_answer_says_so(self):
        message = fake_message("help me", user=bot_user())
        with patch("garlicbot.ai.ask", AsyncMock(return_value=None)), \
                patch("garlicbot.knowledge.knowledge", lambda: ""), \
                patch("garlicbot.knowledge.source_context", lambda: ""):
            await chat.reply(message, "help me", bot_user())
        text = sent_text(message.reply)
        self.assertIn("Press **Try again**", text)
        self.assertNotIn("issues-and-help", text)
        self.assertIn(config.SUPPORT_URL, view_links(sent_view(message.reply)))

    async def test_answer_has_no_leaked_markup(self):
        message = fake_message("hi", user=bot_user())
        with patch("garlicbot.ai.ask", AsyncMock(return_value="<result>Use the installer.</result>")), \
                patch("garlicbot.knowledge.knowledge", lambda: ""):
            await chat.reply(message, "hi", bot_user())
        self.assertEqual(message.reply.await_count, 1)
        self.assertIn("Use the installer.", sent_text(message.reply))
        self.assertNotIn("<result>", sent_text(message.reply))


if __name__ == "__main__":
    unittest.main()
