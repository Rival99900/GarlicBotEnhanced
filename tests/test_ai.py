import asyncio
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from garlicbot import ai

FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
if os.environ.get("FAKE_CLI_FAIL"):
    print("unknown option", file=sys.stderr)
    sys.exit(1)
print(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "prompt": sys.stdin.read()}))
"""


@unittest.skipIf(os.name == "nt", "the fake CLI is a script that Windows can't start")
class ClaudeCliTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()
        cli = self.folder / "claude"
        cli.write_text(FAKE_CLI)
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        patcher = patch.object(ai, "CLAUDE_BIN", str(cli))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def call(self, *args):
        return json.loads(await ai.claude_cli_call(*args))

    async def test_no_tool_without_images(self):
        call = await self.call("hi", "system")
        self.assertEqual(call["args"][call["args"].index("--tools") + 1], "")
        self.assertEqual(call["prompt"], "hi")

    async def test_images_only_allow_read_in_their_own_folder(self):
        images = self.folder / "images"
        images.mkdir()
        call = await self.call("hi", None, [str(images / "a.png")])
        self.assertEqual(call["args"][call["args"].index("--tools") + 1], "Read")
        self.assertEqual(call["cwd"], str(images))
        self.assertNotIn("bypassPermissions", call["args"])

    async def test_long_context_with_accents_fits_in_one_argument(self):
        # 120,000 characters of "é" are 240,000 bytes: Linux refused to start the CLI.
        call = await self.call("hi", "é" * 120_000)
        self.assertLessEqual(len(call["args"][-1].encode()), 128 * 1024 - 1)

    async def test_a_missing_program_is_never_started(self):
        with patch.object(ai, "CLAUDE_BIN", "no-such-claude"), patch.object(ai, "KIMI_BIN", "no-such-kimi"), \
                patch.object(ai.asyncio, "create_subprocess_exec", AsyncMock()) as start:
            self.assertIsNone(await ai.claude_cli_call("hi"))
            self.assertIsNone(await ai.kimi_cli_call("hi"))
        start.assert_not_awaited()

    async def test_the_reason_of_a_failure_is_logged(self):
        with patch.dict(os.environ, {"FAKE_CLI_FAIL": "1"}), self.assertLogs("garlic-discord-mod", "WARNING") as logs:
            self.assertIsNone(await ai.claude_cli_call("hi"))
        self.assertIn("unknown option", logs.output[0])


class ShortenTests(unittest.TestCase):
    def test_a_long_history_never_hides_the_question(self):
        text = ai._shorten("RULES " + "é" * 50_000 + " my question", 24_000)
        self.assertLessEqual(len(text.encode()), 24_000)
        self.assertTrue(text.startswith("RULES") and text.endswith("my question"))


class ChainTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for patcher in (patch.object(ai, "_slots", {}), patch.object(ai, "provider_health", {})):
            patcher.start()
            self.addCleanup(patcher.stop)
        ai._waiting.clear()

    async def test_moderation_never_blocks_a_question(self):
        release = asyncio.Event()

        async def provider(prompt, *args):
            if prompt == "moderate":
                await release.wait()
            return "ok"

        with patch.object(ai, "claude_cli_call", provider):
            checks = [asyncio.create_task(ai.ask("moderate", lane="background")) for _ in range(12)]
            await asyncio.sleep(0)
            self.assertEqual(await asyncio.wait_for(ai.ask("question"), 1), "ok")
            release.set()
            self.assertEqual(await asyncio.gather(*checks), ["ok"] * 12)

    async def test_a_question_waits_for_a_free_slot(self):
        # Three answers of 25 seconds at the same time: the fourth question used to give up after 20.
        self.assertGreater(ai.SLOT_WAIT["chat"], 60)
        self.assertLess(ai.SLOT_WAIT["chat"], ai.AI_DEADLINE)

    async def test_quick_failures_get_a_second_try_for_questions_only(self):
        for lane, expected in (("chat", "ok"), ("background", None)):
            claude = AsyncMock(side_effect=[None, "ok"])
            with self.subTest(lane=lane), patch.object(ai, "RETRY_PAUSE", 0), patch.object(ai, "provider_health", {}), \
                    patch.object(ai, "claude_cli_call", claude), patch.object(ai, "gemini_call", AsyncMock(return_value=None)), \
                    patch.object(ai, "kimi_cli_call", AsyncMock(return_value=None)), \
                    patch.object(ai, "ollama_call", AsyncMock(return_value=None)):
                self.assertEqual(await ai.ask("hi", lane=lane), expected)

    async def test_failures_of_moderation_do_not_silence_questions(self):
        claude = AsyncMock(return_value=None)
        with patch.object(ai, "RETRY_PAUSE", 0), patch.object(ai, "claude_cli_call", claude), \
                patch.object(ai, "gemini_call", AsyncMock(return_value=None)), \
                patch.object(ai, "kimi_cli_call", AsyncMock(return_value=None)), \
                patch.object(ai, "ollama_call", AsyncMock(return_value=None)):
            for _ in range(3):
                await ai.ask("moderate", lane="background")
            self.assertGreater(ai.provider_health["Claude"]["retry_at"], time.monotonic())  # paused for a minute
            claude.return_value = "back"
            self.assertIsNone(await ai.ask("moderate", lane="background"))
            self.assertEqual(await ai.ask("question"), "back")

    async def test_all_providers_share_one_deadline(self):
        async def hang(*args, **kwargs):
            await asyncio.sleep(60)

        with patch.object(ai, "AI_DEADLINE", 5.2), patch.object(ai, "claude_cli_call", hang), \
                patch.object(ai, "gemini_call", hang) as gemini, patch.object(ai, "ollama_call", AsyncMock()) as ollama:
            started = time.monotonic()
            self.assertIsNone(await ai.ask("hi"))
            self.assertLess(time.monotonic() - started, 7)
            self.assertIs(ai.gemini_call, gemini)
            ollama.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
