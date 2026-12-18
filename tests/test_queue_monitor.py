import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from garlicbot import queue_monitor, tickets
from garlicbot.status import StatusResult
from garlicbot.ui import view_text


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

    async def test_canary_rotates_operations_and_records_failures(self):
        (self.root / "canary.key").write_text("secret")
        (self.root / "save.zip").write_bytes(b"save")
        state = {}
        with patch.object(queue_monitor, "_submit_and_wait", AsyncMock(return_value=1.25)) as submit:
            await queue_monitor.run_next_canary(state)
            (self.root / "encrypted.zip").write_bytes(b"encrypted")
            await queue_monitor.run_next_canary(state)
            await queue_monitor.run_next_canary(state)
        self.assertEqual([call.args[1] for call in submit.await_args_list], ["encrypt", "decrypt", "resign"])
        self.assertEqual(state["canary"]["next"], 0)
        self.assertTrue(all(state["canary"]["results"][op]["ok"] for op in queue_monitor.OPERATIONS))
        with patch.object(queue_monitor, "_submit_and_wait", AsyncMock(side_effect=RuntimeError("test failure"))):
            await queue_monitor.run_next_canary(state)
        self.assertFalse(state["canary"]["results"]["encrypt"]["ok"])
        self.assertEqual(state["canary"]["results"]["encrypt"]["error"], "test failure")

    def test_monitor_card_shows_queues_and_operation_times(self):
        state = {"canary": {"results": {
            "encrypt": {"ok": True, "seconds": 1.25, "at": datetime.now(timezone.utc).isoformat()},
            "decrypt": {"ok": False, "at": datetime.now(timezone.utc).isoformat()},
        }}}
        result = StatusResult(True, 0.2, 200, {
            "free_queued": 12,
            "priority_queued": 2,
            "workers_online": 8,
            "stats": {"save_submissions_per_min": 10, "ppr_submissions_per_min": 20},
        })
        text = view_text(queue_monitor.monitor_card(result, state))
        self.assertIn("Free queue:** 12", text)
        self.assertIn("Priority queue:** 2", text)
        self.assertIn("Encrypt:** 1.25s", text)
        self.assertIn("Decrypt:** failed", text)
        self.assertIn("Resign:** waiting for first test", text)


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
