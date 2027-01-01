import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import fakes  # noqa: F401 - keeps the tests away from real files
from garlicbot import login

CODE = {"device_code": "d", "user_code": "ABCD-EFGH", "verification_uri": "https://garlicsaves.com/device?code=ABCD-EFGH",
        "expires_in": 600, "interval": 3}
DONE = {"status": "authorized", "worker_key": "secret", "installation_id": "i-1", "username": "yesch"}


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def run_login(self, *answers):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file, self.shown = Path(folder.name) / "key", []
        with patch.object(login, "_post", AsyncMock(side_effect=answers)), \
                patch.object(login.free_save, "KEY_FILE", self.file), patch.object(login.webbrowser, "open") as self.browser, \
                patch.object(login.asyncio, "sleep", AsyncMock()), \
                patch.object(login.aiohttp, "ClientSession", MagicMock()), \
                patch("builtins.print", lambda *text: self.shown.append(" ".join(map(str, text)))):
            return await login.login("GarlicBot")

    async def test_key_is_saved_and_never_shown(self):
        result = await self.run_login((201, CODE), (202, {}), (429, {}), (200, DONE))
        self.assertEqual(self.file.read_text().strip(), "secret")
        self.assertIn("yesch", result)
        self.assertIn("ABCD-EFGH", " ".join(self.shown))
        self.assertNotIn("secret", result + " ".join(self.shown))

    async def test_denied_and_strange_answers_save_nothing(self):
        self.assertIn("denied", await self.run_login((200, CODE), (403, {})))
        self.assertFalse(self.file.exists())
        for page in ("https://garlicsaves.com.evil.example/device", "http://garlicsaves.com/device", ""):
            self.assertIn("unexpected address", await self.run_login((200, {**CODE, "verification_uri": page})))
            self.browser.assert_not_called()
        self.assertTrue(login._trusted("https://supporter.garlicsaves.com/device?code=A"))


if __name__ == "__main__":
    unittest.main()
