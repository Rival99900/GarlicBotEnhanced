import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from garlicbot import queue_monitor, status, tickets
from garlicbot.status import StatusResult
from garlicbot.ui import Colors, view_color, view_links, view_text


class QueueMonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.files = patch.multiple(
            queue_monitor,
            STATE_FILE=self.root / "state.json",
            CANARY_KEY_FILE=self.root / "canary.key",
            CANARY_SAVE_FILE=self.root / "save.zip",
            CANARY_ENCRYPTED_FILE=self.root / "encrypted.zip",
        )
        self.files.start()
        self.addCleanup(self.files.stop)
        self.addCleanup(self.temporary.cleanup)

    async def test_status_message_is_created_once_and_reused(self):
        message = SimpleNamespace(id=456, edit=AsyncMock())
        channel = SimpleNamespace(
            id=123,
            name="queue-status",
            send=AsyncMock(return_value=message),
            fetch_message=AsyncMock(return_value=message),
        )
        guild = SimpleNamespace(
            id=1,
            name="test",
            me=object(),
            default_role=object(),
            text_channels=[],
            create_text_channel=AsyncMock(return_value=channel),
        )
        first = await queue_monitor.ensure_status_message(guild)
        guild.text_channels.append(channel)
        second = await queue_monitor.ensure_status_message(guild)
        self.assertIs(first[0], channel)
        self.assertIs(second[0], channel)
        guild.create_text_channel.assert_awaited_once()
        channel.send.assert_awaited_once()
        self.assertEqual(json.loads((self.root / "state.json").read_text())["guilds"]["1"]["message_id"], "456")
        overwrites = guild.create_text_channel.await_args.kwargs["overwrites"]
        self.assertFalse(overwrites[guild.default_role].send_messages)
        self.assertTrue(overwrites[guild.me].send_messages)

    async def test_canary_runs_all_operations_and_records_failures(self):
        (self.root / "canary.key").write_text("secret")
        (self.root / "save.zip").write_bytes(b"save")
        state = {}
        with patch.object(queue_monitor, "_submit_and_wait", AsyncMock(return_value=1.25)) as submit:
            await queue_monitor.run_next_canary(state)
            (self.root / "encrypted.zip").write_bytes(b"encrypted")
            await queue_monitor.run_next_canary(state)
        self.assertEqual([call.args[1] for call in submit.await_args_list], ["encrypt", "encrypt", "decrypt", "resign"])
        self.assertTrue(all(state["canary"]["results"][op]["ok"] for op in queue_monitor.OPERATIONS))
        with patch.object(queue_monitor, "_submit_and_wait", AsyncMock(side_effect=RuntimeError("test failure"))):
            await queue_monitor.run_next_canary(state)
        self.assertFalse(state["canary"]["results"]["encrypt"]["ok"])
        self.assertEqual(state["canary"]["results"]["encrypt"]["error"], "test failure")

    STATS = {
        "free_queued": 1131, "free_running": 27, "free_queue_closed": False,
        "priority_queued": 2, "priority_running": 1, "workers_online": 8,
        "stats": {"save_submissions_per_min": 152.4, "ppr_submissions_per_min": 20},
    }

    def test_monitor_card_shows_queues_and_operation_times(self):
        now = datetime.now(timezone.utc).isoformat()
        state = {"canary": {
            "results": {"encrypt": {"ok": True, "seconds": 1.25, "at": now}, "decrypt": {"ok": False, "at": now}},
            "history": {"encrypt": [1.0, 1.0, 1.25]},
        }}
        view = queue_monitor.monitor_card(StatusResult(True, 0.2, 200, self.STATS), state, now=1000)
        text = view_text(view)
        self.assertIn("Updated <t:1000:R>", text)
        self.assertIn("🟡 Free queue\n**Busy**\n**1,131** waiting · **27** running", text)
        self.assertIn("Priority queue\n**Open** · **2** waiting · **1** running", text)
        self.assertIn("🟢 **Encrypt** · `1.25s` · avg `1.08s`", text)
        self.assertIn("🔴 **Decrypt** · failed", text)
        self.assertIn("⚪ **Resign** · not tested yet", text)
        self.assertIn("**152** saves/min", text)
        self.assertEqual(view_links(view), ["https://garlicsaves.com/stats", "https://garlicsaves.com/plans/priority",
                                            "https://wiki.garlicsaves.com"])
        self.assertLess(view.total_children_count, 40)

    def test_null_and_missing_numbers_never_show_none(self):
        for stats in ({"free_queued": None, "priority_queued": None, "stats": None}, {}):
            text = view_text(queue_monitor.monitor_card(StatusResult(True, 0.2, 200, stats), {}))
            self.assertNotIn("None", text)
            self.assertIn("⚪ Free queue\n**Unknown**\n**—** waiting", text)

    def test_closed_queue_is_red_and_shows_when_it_reopens(self):
        stats = dict(self.STATS, free_queue_closed=True, free_queue_reopen_in=600)
        view = queue_monitor.monitor_card(StatusResult(True, 0.2, 200, stats), {})
        self.assertIn("🔴 Free queue\n**Paused**", view_text(view))
        self.assertRegex(view_text(view), r"Reopens <t:\d+:R>")
        self.assertEqual(view_color(view), Colors.ERROR)

    def test_capacity_bar(self):
        def bar(queued, running=0):
            return status.capacity_bar({"free_queued": queued, "free_running": running})

        self.assertEqual(bar(0), "▱▱▱▱▱▱▱▱▱▱ 0 / 500 jobs")
        self.assertEqual(bar(3, 8), "▰▱▱▱▱▱▱▱▱▱ 11 / 500 jobs")
        self.assertEqual(bar(200, 50), "▰▰▰▰▰▱▱▱▱▱ 250 / 500 jobs")
        self.assertEqual(bar(600), "▰▰▰▰▰▰▰▰▰▰ 600 / 500 jobs")
        self.assertEqual(bar(None), "")
        with patch.object(status.config, "FREE_QUEUE_LIMIT", 0):
            self.assertEqual(bar(3), "")

    def test_buttons_are_inside_the_card(self):
        view = queue_monitor.monitor_card(StatusResult(True, 0.2, 200, self.STATS), {})
        container, = view.children
        sections = [item for item in container.children if isinstance(item, discord.ui.Section)]
        self.assertEqual([section.accessory.label for section in sections], ["Refresh", "Notify me"])
        # Long lines beside a button wrap on a phone.
        for section in sections:
            self.assertLess(max(map(len, section.children[0].content.split("\n"))), 30)

    def test_outage_card(self):
        self.assertIn("HTTP 502", view_text(queue_monitor.monitor_card(StatusResult(False, 1, 502), {})))
        self.assertIn("can't be reached", view_text(queue_monitor.monitor_card(StatusResult(False, 15), {})))

    def test_canary_lines_are_hidden_when_canaries_are_off(self):
        result = StatusResult(True, 0.2, 200, self.STATS)
        with patch.object(queue_monitor.config, "QUEUE_CANARY_ENABLED", False):
            self.assertNotIn("Test saves", view_text(queue_monitor.monitor_card(result, {})))
        with patch.object(queue_monitor.config, "QUEUE_CANARY_ENABLED", True):
            self.assertIn("Test saves", view_text(queue_monitor.monitor_card(result, {})))

    def test_slow_operation_is_marked(self):
        latest = {"ok": True, "seconds": 40.0}
        self.assertTrue(queue_monitor.operation_line("resign", latest, [1, 1, 1, 40]).endswith("slow"))
        self.assertNotIn("slow", queue_monitor.operation_line("resign", {"ok": True, "seconds": 1.0}, [1, 1, 1]))

    async def test_canaries_run_once_whatever_the_number_of_servers(self):
        messages = [SimpleNamespace(edit=AsyncMock()) for _ in range(3)]
        guilds = [SimpleNamespace(name=str(index)) for index in range(3)]
        with patch.object(queue_monitor.config, "QUEUE_CANARY_ENABLED", True), \
                patch.object(queue_monitor, "fetch_status", AsyncMock(return_value=StatusResult(True, 0.2, 200, self.STATS))), \
                patch.object(queue_monitor, "ensure_status_message",
                             AsyncMock(side_effect=[(None, message) for message in messages * 2])), \
                patch.object(queue_monitor, "run_next_canary", AsyncMock()) as canary:
            await queue_monitor.refresh(guilds)
        canary.assert_awaited_once()
        for message in messages:
            self.assertEqual(message.edit.await_count, 2)

    async def test_refresh_button_updates_then_waits(self):
        queue_monitor._manual_refresh.clear()
        interaction = SimpleNamespace(
            message=SimpleNamespace(id=5), edit_original_response=AsyncMock(),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()))
        with patch.object(queue_monitor, "fetch_status", AsyncMock(return_value=StatusResult(True, 0.2, 200, self.STATS))):
            await queue_monitor.refresh_from_button(interaction)
            await queue_monitor.refresh_from_button(interaction)
        interaction.edit_original_response.assert_awaited_once()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

    def test_refresh_button_survives_a_restart(self):
        view = queue_monitor.monitor_controls()
        self.assertTrue(view.is_persistent())

    def test_location_links_to_the_live_message(self):
        guild = SimpleNamespace(id=1, text_channels=[SimpleNamespace(id=123, name="queue-status")])
        queue_monitor.save_state({"guilds": {"1": {"channel_id": "123", "message_id": "456"}}})
        with patch.object(queue_monitor.config, "QUEUE_MONITOR_ENABLED", False):
            self.assertIsNone(queue_monitor.status_location(guild))
        with patch.object(queue_monitor.config, "QUEUE_MONITOR_ENABLED", True):
            self.assertEqual(queue_monitor.status_location(guild),
                             ("<#123>", "https://discord.com/channels/1/123/456"))
            self.assertIsNone(queue_monitor.status_location(SimpleNamespace(id=1, text_channels=[])))


class ForumCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_stale_unpinned_forum_posts_are_archived(self):
        old = datetime.now(timezone.utc) - timedelta(days=30)
        stale = SimpleNamespace(
            id=discord.utils.time_snowflake(old), last_message_id=None,
            name="old-save", flags=SimpleNamespace(pinned=False), edit=AsyncMock(),
        )
        recent = SimpleNamespace(
            id=discord.utils.time_snowflake(datetime.now(timezone.utc)), last_message_id=None,
            name="new-save", flags=SimpleNamespace(pinned=False), edit=AsyncMock(),
        )
        pinned = SimpleNamespace(
            id=discord.utils.time_snowflake(old), last_message_id=None,
            name="pinned-save", flags=SimpleNamespace(pinned=True), edit=AsyncMock(),
        )
        channel = SimpleNamespace(name="troublesome-saves", threads=[stale, recent, pinned])
        guild = SimpleNamespace(channels=[channel])
        with patch.object(tickets.discord, "ForumChannel", SimpleNamespace), \
             patch.object(tickets.config, "FORUM_CLEANUP_CHANNELS", ["troublesome-saves"]), \
             patch.object(tickets.config, "FORUM_INACTIVE_DAYS", 14):
            dry = await tickets.purge_dead_forum_posts([guild], dry_run=True)
            self.assertEqual(dry, [stale])
            stale.edit.assert_not_awaited()
            archived = await tickets.purge_dead_forum_posts([guild])
            self.assertEqual(archived, [stale])
            stale.edit.assert_awaited_once_with(locked=True, archived=True, reason=unittest.mock.ANY)
            recent.edit.assert_not_awaited()
            pinned.edit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
