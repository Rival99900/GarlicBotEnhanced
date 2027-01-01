"""python -m garlicbot.login: get the GarlicSaves key for /savedb and /free-save.

Opens the approval page of GarlicSaves, where you sign in and approve this
installation. The key goes straight to the key file and is never shown.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import webbrowser
from urllib.parse import urlsplit

import aiohttp

from . import config, free_save

CODE_URL = f"{config.SITE_URL}/api/v1/device/code"
TOKEN_URL = f"{config.SITE_URL}/api/v1/device/token"
ENDED = {403: "The request was denied.", 404: "The code is no longer valid.", 410: "The code expired or was already used."}


async def _post(session, url: str, body: dict) -> tuple[int, dict]:
    async with session.post(url, json=body, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)) as response:
        try:
            answer = await response.json(content_type=None)
        except ValueError:
            answer = None
        return response.status, answer if isinstance(answer, dict) else {}


def _trusted(url: str) -> bool:
    parts = urlsplit(url)
    site = urlsplit(config.SITE_URL).netloc
    return parts.scheme == "https" and (parts.netloc == site or parts.netloc.endswith("." + site))


def save_key(key: str) -> None:
    free_save.KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(free_save.KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(key + "\n")


async def login(name: str) -> str:
    """The text to show at the end."""
    async with aiohttp.ClientSession() as session:
        status, code = await _post(session, CODE_URL, {"name": name})
        page = str(code.get("verification_uri") or "")
        if status not in (200, 201) or not code.get("device_code"):
            return f"GarlicSaves didn't give a code (HTTP {status}). Try again later."
        if not _trusted(page):
            return f"GarlicSaves gave an unexpected address, so it was not opened: {page[:200]}"
        print(f"\nSign in on this page and approve the installation:\n\n  {page}\n\nThe code must be: {code.get('user_code')}\n")
        if os.name == "nt" or sys.platform == "darwin" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            webbrowser.open(page)  # on a server without a screen the link is enough
        print("Waiting for your approval...")
        pause = max(3, int(code.get("interval") or 3))
        end = time.monotonic() + int(code.get("expires_in") or 600)
        while time.monotonic() < end:
            await asyncio.sleep(pause)
            status, answer = await _post(session, TOKEN_URL, {"device_code": code["device_code"]})
            if status in (200, 201) and answer.get("worker_key"):
                save_key(str(answer["worker_key"]))
                return (f"Done, signed in as {answer.get('username')}. The key is in {free_save.KEY_FILE}\n"
                        f"Installation ID, only needed for /free-save: {answer.get('installation_id')}\nRestart the bot to use it.")
            if status in ENDED:
                return ENDED[status] + " Start this command again."
            if status not in (202, 429):
                return f"GarlicSaves answered HTTP {status}. Start this command again."
    return "Nobody approved it in time. Start this command again."


def main() -> None:
    if free_save.KEY_FILE.exists() and input(f"Replace the key in {free_save.KEY_FILE}? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return
    try:
        print(asyncio.run(login("GarlicBot")))
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        print(f"It didn't work: {exc or type(exc).__name__}")
    except KeyboardInterrupt:
        print("Stopped. Nothing changed.")


if __name__ == "__main__":
    main()
