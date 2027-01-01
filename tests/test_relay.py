from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from garlicbot import ai, relay


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_reaches_claude_without_file_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.png"
            Image.new("RGBA", (2400, 800), "green").save(path)
            reader = AsyncMock()
            reader.readline.return_value = b'{"answer":"ok"}\n'
            writer = Mock(drain=AsyncMock())
            with (
                patch.dict("os.environ", {"GARLICBOT_AI_RELAY": "1"}),
                patch.object(Path, "read_text", return_value="test"),
                patch("asyncio.open_connection", return_value=(reader, writer)),
                patch.object(ai, "provider_health", {}),
                patch.object(ai.config, "GUIDE_ONLY", False),
            ):
                self.assertEqual(await ai.ask("Read this", image_paths=[str(path)]), "ok")
            request = json.loads(writer.write.call_args.args[0])
            self.assertEqual(request["prompt"], "Read this")
            self.assertEqual(len(request["images"]), 1)
            with Image.open(io.BytesIO(base64.b64decode(request["images"][0]))) as image:
                self.assertEqual(image.size, (1920, 640))
                self.assertEqual(image.format, "JPEG")
            proc = Mock(returncode=0, communicate=AsyncMock(return_value=(
                b'{"type":"result","subtype":"success","result":"read"}\n', b""
            )))
            with patch("asyncio.create_subprocess_exec", return_value=proc) as launch:
                self.assertEqual(await relay.answer(request), "read")
            args = launch.call_args.args
            self.assertEqual(args[args.index("--tools") + 1], "")
            content = json.loads(proc.communicate.call_args.args[0])["message"]["content"]
            self.assertEqual(content[0]["source"]["data"], request["images"][0])
            self.assertEqual(content[1]["text"], "Read this")

    async def test_gemini_answers_when_the_worker_is_down(self):
        with (
            patch.dict("os.environ", {"GARLICBOT_AI_RELAY": "1", "GEMINI_API_KEY": "test"}),
            patch.object(ai, "relay_call", AsyncMock(return_value=None)) as worker,
            patch.object(ai, "gemini_call", AsyncMock(return_value="ok")) as gemini,
            patch.object(ai, "provider_health", {}),
            patch.object(ai.config, "GUIDE_ONLY", False),
        ):
            self.assertEqual(await ai.ask("read it", image_paths=["test.jpg"]), "ok")
        worker.assert_awaited_once()
        self.assertEqual(gemini.await_args.args[0], "read it")
        self.assertEqual(gemini.await_args.args[3], ["test.jpg"])

    async def test_kimi_gets_text_only_after_vision_failure(self):
        with (
            patch.dict("os.environ", {"GARLICBOT_AI_RELAY": "1", "GEMINI_API_KEY": ""}),
            patch.object(ai, "relay_call", side_effect=[None, "ok"]) as call,
            patch.object(ai, "provider_health", {}),
            patch.object(ai.config, "GUIDE_ONLY", False),
        ):
            self.assertEqual(await ai.ask("read it", image_paths=["test.jpg"]), "ok")
            self.assertEqual(call.call_args.args[0], "kimi")
            self.assertIn(ai.NO_IMAGES_NOTE, call.call_args.args[1])
            self.assertEqual(len(call.call_args.args), 3)

    async def test_invalid_images_rejected_before_launch(self):
        with patch("asyncio.create_subprocess_exec") as launch:
            for images in (["invalid"], ["AAAA"] * 5):
                with self.assertRaises(ValueError):
                    await relay.answer({"provider": "claude", "prompt": "", "system": "", "images": images})
            launch.assert_not_called()
