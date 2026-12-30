import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestServer

from garlicbot import free_save
from garlicbot.free_save import OPERATIONS, JobError
from garlicbot.ui import view_text


def attachment(name, data=b"data"):
    return SimpleNamespace(filename=name, size=len(data), read=AsyncMock(return_value=data))


class FreeSaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "key").write_text("test-key\n")
        patcher = patch.multiple(free_save, KEY_FILE=root / "key", USAGE_FILE=root / "usage.sqlite3",
                                 INSTALLATION_ID="test-installation", POLL_SECONDS=0, _active=set())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_checks_catch_mistakes_before_a_job(self):
        self.assertEqual(free_save.account_id(" 0x0123456789ABCDEF "), "0123456789abcdef")
        for value in ("", "123", "0123456789abcdeg", "0123456789abcdef0"):
            with self.assertRaises(JobError):
                free_save.account_id(value)
        for key, names in (("decrypt", ["SAVE", "SAVE.bin"]), ("decrypt", ["sdimg_SAVE0"]), ("resign", ["save.zip"]),
                           ("encrypt", ["save.ZIP"])):
            free_save.check_files(OPERATIONS[key], names)
        for key, names in (("decrypt", ["SAVE"]), ("decrypt", ["SAVE.bin"]), ("resign", ["A", "B.bin"]),
                           ("encrypt", ["SAVE", "SAVE.bin"])):
            with self.assertRaises(JobError):
                free_save.check_files(OPERATIONS[key], names)

    def test_daily_limit_and_single_job(self):
        self.assertIsNone(free_save.limit_card(1))
        with patch.object(free_save.time, "time", lambda: time.monotonic()):  # long ago: expired
            free_save.record_submission(1)
        for _ in range(5):
            free_save.record_submission(1)
        self.assertIn("Daily limit reached", view_text(free_save.limit_card(1)))
        self.assertIn("**0** of **5**", view_text(free_save.Hub(1)))
        self.assertIsNone(free_save.limit_card(2))
        free_save._active.add(2)
        self.assertIn("One job at a time", view_text(free_save.limit_card(2)))

    def test_form_only_asks_what_the_operation_needs(self):
        fields = {key: len(free_save.JobForm(operation).children) for key, operation in OPERATIONS.items()}
        self.assertEqual(fields, {"decrypt": 1, "encrypt": 2, "resign": 2, "reregion": 3})
        for operation in OPERATIONS.values():
            free_save.JobForm(operation).to_dict()

    async def run_job(self, operation, *, submit_status=201, final=None, result=b"zip", account="0123456789abcdef"):
        received = {}
        states = iter([{"status": "queued", "queue_position": 3}, {"status": "running"}, final or {"status": "done"}])

        async def create(request):
            received["headers"] = dict(request.headers)
            received["fields"] = [(part.name, part.filename, await part.read()) async for part in await request.multipart()]
            if submit_status != 201:
                return web.json_response({"error": "free queue is **closed**"}, status=submit_status)
            return web.json_response({"job_id": "abc", "status": "queued"}, status=201)

        async def status(request):
            return web.json_response(next(states))

        async def download(request):
            return web.Response(body=result, content_type="application/zip")

        app = web.Application()
        app.router.add_post("/api/v1/jobs", create)
        app.router.add_get("/api/v1/jobs/abc", status)
        app.router.add_get("/api/v1/jobs/abc/result", download)
        message = SimpleNamespace(edit=AsyncMock(), channel=SimpleNamespace(send=AsyncMock()))
        free_save._active.add(9)
        sample = [attachment("OTHER"), attachment("OTHER.bin")] if operation == "reregion" else []
        async with TestServer(app) as server:
            with patch.object(free_save.config, "SITE_URL", str(server.make_url("")).rstrip("/")):
                await free_save.run(SimpleNamespace(id=9), message, OPERATIONS[operation],
                                    [attachment("SAVE"), attachment("SAVE.bin")], sample, account)
        self.assertNotIn(9, free_save._active)
        return message, received

    async def test_job_from_upload_to_result(self):
        message, received = await self.run_job("reregion")
        self.assertEqual(received["headers"]["X-Worker-Key"], "test-key")
        self.assertEqual(received["headers"]["X-Installation-Id"], "test-installation")
        self.assertEqual([(name, filename) for name, filename, _ in received["fields"]], [
            ("operation", None), ("account_id", None), ("files", "SAVE"), ("files", "SAVE.bin"),
            ("sample", "OTHER"), ("sample", "OTHER.bin")])
        shown = [view_text(call.kwargs["view"]) for call in message.edit.await_args_list]
        self.assertIn("⏳ In the queue · **3** ahead of you", shown[0])
        self.assertIn("⏳ Processing", shown[1])
        self.assertIn("✅ Result", shown[-1])
        sent = message.channel.send.await_args.kwargs
        self.assertIsInstance(sent["file"], discord.File)
        self.assertEqual(sent["file"].filename, "reregion_result.zip")
        self.assertEqual(len(free_save.submissions(9)), 1)

    async def test_refused_job_is_free(self):
        message, _ = await self.run_job("decrypt", submit_status=429, account=None)
        text = view_text(message.edit.await_args.kwargs["view"])
        self.assertIn("free queue is \\*\\*closed", text)
        self.assertIn("didn't use one", text)
        self.assertEqual(free_save.submissions(9), [])

    async def test_failed_job(self):
        message, _ = await self.run_job("resign", final={"status": "failed", "error": "bad save"})
        text = view_text(message.edit.await_args.kwargs["view"])
        self.assertIn("bad save", text)
        self.assertIn("counted in your daily limit", text)
        message.channel.send.assert_not_awaited()

    async def test_result_too_big_for_discord(self):
        with patch.object(free_save, "MAX_RESULT", 10):
            message, _ = await self.run_job("decrypt", result=b"x" * 100, account=None)
        self.assertIn("website", view_text(message.edit.await_args.kwargs["view"]))

    async def test_lost_connection_after_submitting_counts(self):
        message = SimpleNamespace(edit=AsyncMock(), channel=SimpleNamespace(send=AsyncMock()))
        for step, note in (("submit", "didn't use one"), ("fetch_result", "counted in your daily limit")):
            with patch.object(free_save, "submit", AsyncMock(return_value="abc")), \
                    patch.object(free_save, "wait_for", AsyncMock()), \
                    patch.object(free_save, "fetch_result", AsyncMock()), \
                    patch.object(free_save, step, AsyncMock(side_effect=asyncio.TimeoutError)):
                await free_save.run(SimpleNamespace(id=9), message, OPERATIONS["decrypt"],
                                    [attachment("SAVE"), attachment("SAVE.bin")], [], None)
            self.assertIn(note, view_text(message.edit.await_args.kwargs["view"]))

    async def test_missing_key(self):
        free_save.KEY_FILE.unlink()
        message, _ = await self.run_job("decrypt", account=None)
        self.assertIn("not set up", view_text(message.edit.await_args.kwargs["view"]))

    async def test_form_starts_one_job(self):
        form = free_save.JobForm(OPERATIONS["resign"])
        form.files._values = [attachment("SAVE"), attachment("SAVE.bin")]
        form.account._value = "0123456789ABCDEF"
        message = SimpleNamespace(id=1)
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=9), response=SimpleNamespace(send_message=AsyncMock()),
            original_response=AsyncMock(return_value=message),
            channel=SimpleNamespace(fetch_message=AsyncMock(return_value=message)))
        with patch.object(free_save, "run", AsyncMock()) as run:
            await form.on_submit(interaction)
            await form.on_submit(interaction)
            for task in list(free_save._tasks):
                await task
        run.assert_awaited_once()
        self.assertEqual(run.await_args.args[-1], "0123456789abcdef")
        self.assertIn("One job at a time", view_text(interaction.response.send_message.await_args.kwargs["view"]))

    def test_command_is_off_by_default(self):
        tree = SimpleNamespace(command=None)
        with patch.object(free_save, "ENABLED", False):
            free_save.register(SimpleNamespace(tree=tree))


if __name__ == "__main__":
    unittest.main()
