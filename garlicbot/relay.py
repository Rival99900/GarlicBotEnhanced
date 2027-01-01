"""Optional loopback-only AI relay for a separate worker host."""

import asyncio
import base64
import hmac
import json
import os
import signal
import tempfile
from pathlib import Path

BASE = Path.home() / ".config" / "garlicbot-ai"
SLOTS = asyncio.Semaphore(2)



def shorten(text: str, limit: int) -> str:
    """Cut the middle, in bytes: the start holds the background, the end holds the question."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    start = limit // 3
    return "\n[...]\n".join(part.decode("utf-8", errors="ignore")
                            for part in (data[:start], data[-(limit - start - 7):]))


async def answer(data):
    provider = data["provider"]
    prompt = data["prompt"]
    system = data["system"]
    if not isinstance(prompt, str) or not isinstance(system, str):
        raise ValueError
    images = data.get("images", [])
    if not isinstance(images, list) or len(images) > 4 or (images and provider != "claude"):
        raise ValueError
    stdin = prompt.encode()
    if provider == "claude":
        args = [os.getenv("CLAUDE_BIN", "claude"), "-p", "--model", "sonnet",
                "--strict-mcp-config", "--tools", "", "--no-session-persistence",
                "--system-prompt", system[:90000], "--"]
        if images:
            content = []
            for encoded in images:
                raw = base64.b64decode(encoded, validate=True)
                if len(raw) > 2 * 1024 * 1024 or not raw.startswith(bytes.fromhex("ffd8ff")):
                    raise ValueError
                content.append({"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg", "data": encoded}})
            content.append({"type": "text", "text": prompt})
            stdin = json.dumps({"type": "user", "message": {"role": "user", "content": content}}).encode() + b"\n"
            args[-1:-1] = ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    elif provider == "kimi":
        args = [os.getenv("KIMI_BIN", "kimi"), "--agent-file", str(BASE / "guide.md"),
                "-m", "kimi-code/kimi-for-coding-highspeed", "-p",
                (system[:55000] + "\n\nQuestion:\n" + shorten(prompt, 14000))]
    else:
        raise ValueError
    with tempfile.TemporaryDirectory() as work:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=work, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(stdin), 65)
        finally:
            if proc.returncode is None:
                os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
    if proc.returncode:
        return ""
    text = out.decode(errors="replace").strip()
    if images:
        for line in text.splitlines():
            event = json.loads(line)
            if event.get("type") == "result" and event.get("subtype") == "success" and not event.get("is_error"):
                return event["result"][:12000]
        return ""
    if provider == "kimi":
        text = text.split("To resume this session:")[0].strip().rsplit("• ",1)[-1]
    return text[:12000]

async def handle(reader, writer, token):
    try:
        data = json.loads(await asyncio.wait_for(reader.readline(), 15))
        if not hmac.compare_digest(data["token"], token):
            return
        if SLOTS.locked():
            return
        async with SLOTS:
            result = await answer(data)
        writer.write(json.dumps({"answer":result}).encode()+b"\n")
        await writer.drain()
    except Exception as exc:
        print(type(exc).__name__,flush=True)
    finally:
        writer.close()

async def main():
    token = Path(os.getenv("GARLICBOT_AI_RELAY_TOKEN_FILE", BASE / "token")).read_text().strip()
    if not token:
        raise ValueError("A relay token is required")
    server = await asyncio.start_server(
        lambda reader, writer: handle(reader, writer, token), "127.0.0.1", 18974, limit=12 * 1024 * 1024
    )
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    asyncio.run(main())
