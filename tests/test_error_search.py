"""The GarlicSaves error search, against a local HTTP server."""
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from garlicbot import config, playstation_errors
from garlicbot.ui import view_text


class ErrorSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.reply = {"results": [{"code": "CE-112025-1", "desc": "", "hex": "0x81620100", "platform": "ps5",
                                   "sce": "SCE_DATA_TRANSFER_ERROR_SEARCH_TIMEOUT"}]}
        self.status = 200

        async def handler(request):
            self.requests.append(request.query.get("q"))
            if self.status != 200:
                return web.Response(status=self.status, text="<html>down</html>")
            if self.reply is None:
                return web.Response(text="not json")
            return web.json_response(self.reply)

        app = web.Application()
        app.router.add_get("/tools/api/error-search", handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        url = patch.object(config, "ERROR_SEARCH_API", f"http://127.0.0.1:{port}/tools/api/error-search")
        url.start()
        self.addCleanup(url.stop)
        playstation_errors._cache.clear()
        self.addCleanup(playstation_errors._cache.clear)

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_found_code_shows_the_real_result_and_is_cached(self):
        view = await playstation_errors.error_reply("ce-112025-1")
        self.assertIn("SCE_DATA_TRANSFER_ERROR_SEARCH_TIMEOUT", view_text(view))
        await playstation_errors.error_reply("CE-112025-1")
        self.assertEqual(self.requests, ["CE-112025-1"])

    async def test_no_result(self):
        self.reply = {"results": []}
        self.assertEqual(await playstation_errors.remote_search("CE-99999-9"), [])
        self.assertIn("No match", view_text(await playstation_errors.error_reply("CE-99999-9")))

    async def test_empty_remote_result_does_not_use_stale_local_entry(self):
        self.reply = {"results": []}
        stale = {"code": "CE-99999-9", "desc": "Stale local answer", "platform": "ps4"}
        with patch.object(playstation_errors, "_database", lambda: (stale,)):
            text = view_text(await playstation_errors.error_reply("CE-99999-9"))
        self.assertIn("No match", text)
        self.assertNotIn("Stale local answer", text)

    async def test_server_error_and_bad_answers_fall_back(self):
        with patch.object(playstation_errors, "_database", lambda: ()):
            for status, reply in ((503, {}), (200, None), (200, {"results": "nope"}), (200, [1, 2])):
                with self.subTest(status=status, reply=reply):
                    self.status, self.reply = status, reply
                    playstation_errors._cache.clear()
                    with self.assertLogs("garlic-discord-mod", level="WARNING"):
                        self.assertIsNone(await playstation_errors.remote_search("CE-1-1"))
                    self.assertIn("Lookup unavailable",
                                  view_text(await playstation_errors.error_reply("CE-11111-1")))

    async def test_failures_are_not_cached(self):
        self.status = 503
        with self.assertLogs("garlic-discord-mod", level="WARNING"):
            await playstation_errors.remote_search("CE-112025-1")
        self.status = 200
        self.assertTrue(await playstation_errors.remote_search("CE-112025-1"))

    async def test_known_fix_is_used_when_the_site_has_no_entry(self):
        self.reply = {"results": []}
        text = view_text(await playstation_errors.error_reply("ce-120064-3"))
        self.assertIn("already exists on the console", text)
        self.assertNotIn("No match", text)

    async def test_queue_code_needs_no_lookup(self):
        search = AsyncMock()
        with patch.object(playstation_errors, "search", search):
            await playstation_errors.error_reply("NW-102254-4")
        search.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
