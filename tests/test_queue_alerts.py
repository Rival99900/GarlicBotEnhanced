import asyncio
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import sent_text
from garlicbot import queue_alerts, queue_monitor, ui
from garlicbot.status import StatusResult, status_card
from garlicbot.ui import view_text, with_footer


def result(closed=False, queued=0, workers=30, ok=True):
    return StatusResult(ok, 0.1, 200 if ok else 503,
                        {"free_queue_closed": closed, "free_queued": queued, "workers_online": workers})


def member(number=7, send=None):
    return SimpleNamespace(id=number, send=send or AsyncMock())


def custom_ids(view):
    return [getattr(item, "custom_id", None) for item in ui._walk_items(view.children)]


class QueueAlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        queue_alerts._last_click.clear()
        queue_alerts._confirmed.clear()
        with closing(queue_alerts._open()) as db, db:
            db.execute("DELETE FROM reopen_alerts")
        pause = patch.object(queue_alerts, "SEND_PAUSE", 0)
        pause.start()
        self.addCleanup(pause.stop)

    async def press(self, user, status):
        queue_alerts._last_click.clear()
        queue_alerts._status = None
        interaction = SimpleNamespace(user=user, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        with patch.object(queue_alerts, "fetch_status", AsyncMock(return_value=status)):
            await queue_alerts.button_pressed(interaction)
        return sent_text(interaction.followup.send)

    async def test_cancel_during_member_fetch(self):
        user = member()
        async def fetch(user_id):
            queue_alerts.remove(user_id)
            return user
        queue_alerts.add(user.id)
        bot = SimpleNamespace(get_user=lambda _: None, fetch_user=fetch)
        self.assertFalse(queue_alerts.is_open({"free_queue_closed": False}))
        await queue_alerts.check(bot, result())
        user.send.assert_not_awaited()

    async def test_reopening(self):
        user = member()
        bot = SimpleNamespace(get_user=lambda _id: user)
        self.assertIn("when the queue reopens", await self.press(user, result(closed=True)))
        user.send.assert_awaited_once()  # the confirmation
        self.assertEqual(await queue_alerts.check(bot, result(closed=True)), 0)
        self.assertEqual(await queue_alerts.check(bot, result(ok=False)), 0)
        self.assertEqual(await queue_alerts.check(bot, result(queued=80, workers=0)), 0)
        self.assertEqual(await queue_alerts.check(bot, result(queued=80)), 1)
        self.assertIn("**80** waiting", sent_text(user.send))
        view = user.send.await_args.kwargs["view"]
        self.assertIn("https://wiki.garlicsaves.com", ui.view_links(view))
        self.assertEqual(view.children[-1].children[-1].content, "-# 🧄 GarlicBot")  # the wiki has a button
        self.assertEqual(await queue_alerts.check(bot, result()), 0)  # only once
        self.assertEqual(user.send.await_count, 2)

    async def test_an_open_queue_never_sends_a_message(self):
        user = member()
        for queued, expected in ((0, "nobody waiting"), (3, "**3** waiting"), (400, "**400** waiting")):
            text = await self.press(user, result(queued=queued))
            self.assertIn("The free queue is open", text)
            self.assertIn(expected, text)
        self.assertIn("status unknown", await self.press(user, result(closed=None)))
        self.assertEqual(queue_alerts.waiting(), [])
        user.send.assert_not_awaited()

    async def test_no_alert_is_set_when_it_makes_no_sense(self):
        user = member()
        self.assertIn("No live numbers", await self.press(user, result(ok=False)))
        closed = member(send=AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason=""), "no")))
        self.assertIn("can't message you", await self.press(closed, result(closed=True)))
        self.assertEqual(queue_alerts.waiting(), [])

    async def test_second_press_turns_it_off_and_fast_clicks_wait(self):
        user = member()
        await self.press(user, result(closed=True))
        self.assertIn("turned off", await self.press(user, result(closed=True)))
        self.assertEqual(queue_alerts.waiting(), [])
        await self.press(user, result(closed=True))
        self.assertEqual(len(queue_alerts.waiting()), 1)
        user.send.assert_awaited_once()  # no second confirmation
        interaction = SimpleNamespace(user=user, response=SimpleNamespace(send_message=AsyncMock()))
        await queue_alerts.button_pressed(interaction)
        interaction.response.send_message.assert_awaited_once()

    async def test_no_request_without_members_and_old_alerts_end(self):
        fetch = AsyncMock()
        with patch.object(queue_alerts, "fetch_status", fetch):
            await queue_alerts.check(SimpleNamespace())
            with patch.object(queue_alerts.time, "time", return_value=1000.0):
                queue_alerts.add(5)
            await queue_alerts.check(SimpleNamespace())
        fetch.assert_not_awaited()

    async def test_test_mode_sends_both_messages(self):
        user = member()
        bot = SimpleNamespace(get_user=lambda _id: user)
        with patch.object(queue_alerts.config, "QUEUE_ALERT_TEST", True):
            self.assertIn("when the queue reopens", await self.press(user, result(queued=0)))
            self.assertEqual(await queue_alerts.check(bot, result(queued=0)), 1)
        self.assertEqual(user.send.await_count, 2)  # the confirmation, then the alert

    async def test_many_members_share_one_request(self):
        queue_alerts._status = None
        fetch = AsyncMock(return_value=result(closed=True))
        with patch.object(queue_alerts, "fetch_status", fetch):
            await asyncio.gather(*(queue_alerts._toggle(member(number)) for number in range(1, 21)))
        fetch.assert_awaited_once()
        self.assertEqual(len(queue_alerts.waiting()), 20)

    def test_button_is_on_the_queue_cards(self):
        for view in (status_card(result()), queue_monitor.pointer_card(("<#1>", "https://discord.com/x"), result()),
                     queue_monitor.monitor_card(result(), {})):
            self.assertEqual(custom_ids(view).count(ui.ALERT_ID), 1, view_text(view))
            in_card, = with_footer(view).children  # inside the card, nothing below it
            beside_queue = [item.accessory.custom_id for item in in_card.children
                            if isinstance(item, ui.ui.Section) and "Free queue" in item.children[0].content]
            self.assertEqual(beside_queue, [ui.ALERT_ID])
            self.assertEqual(in_card.children[-1].content, "-# 🧄 GarlicBot")
            self.assertIn("https://wiki.garlicsaves.com", ui.view_links(view))


if __name__ == "__main__":
    unittest.main()
