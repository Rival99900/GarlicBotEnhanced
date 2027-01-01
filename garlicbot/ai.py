"""AI providers: Claude CLI first, then Gemini, then local fallbacks.

Chat answers and background checks (moderation, reactions) wait in separate
lanes, so a busy channel being moderated never makes a question fail.

Every call returns the answer text or None. Failures are logged and never
raised, so a provider outage only means "no answer" for the caller.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from functools import cache
from pathlib import Path

import aiohttp

from . import config
from .config import (
    AI_DEADLINE,
    CLAUDE_BIN,
    CLAUDE_MODEL,
    GEMINI_FALLBACK_MODEL,
    GEMINI_MODEL,
    GEMINI_URL,
    KIMI_BIN,
    KIMI_MODEL,
    OLLAMA_CONTEXT_LIMIT,
    OLLAMA_MODEL,
    OLLAMA_URL,
    log,
)

NO_IMAGES_NOTE = ("\n\nThe attached images could not be inspected. Say so explicitly, and answer only from the text. "
                  "Ask for the exact error text if needed.")

# Gemini takes 20 MB per request, and base64 makes images a third larger.
GEMINI_IMAGE_BYTES = 13 * 1024 * 1024
GEMINI_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}  # no GIF


def _gemini_images(paths) -> list[dict]:
    parts, size = [], 0
    for path in map(Path, paths or ()):
        mime = GEMINI_IMAGE_TYPES.get(path.suffix.lower())
        if not mime or size + path.stat().st_size > GEMINI_IMAGE_BYTES:
            continue
        data = path.read_bytes()
        size += len(data)
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}})
    return parts


async def gemini_call(prompt, system_prompt=None, model=GEMINI_MODEL, image_paths=None):
    try:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            log.warning("GEMINI_API_KEY is not set")
            return None
        images = _gemini_images(image_paths)
        if image_paths and not images:
            prompt += NO_IMAGES_NOTE
        body = {
            "contents": [{"parts": [*images, {"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 8192,
                "topP": 0.95,
                "thinkingConfig": {"thinkingBudget": 1024},
            },
        }
        if system_prompt:
            body["system_instruction"] = {"parts": [{"text": system_prompt}]}
        async with aiohttp.ClientSession() as session:
            async with session.post(
                GEMINI_URL.format(model),
                headers={"X-goog-api-key": key, "Content-Type": "application/json"},
                json=body,
                timeout=aiohttp.ClientTimeout(total=90),
            ) as response:
                data = await response.json()
        if data.get("error"):
            log.warning("gemini err: %s", data["error"].get("message", "API error")[:300])
            return None
        candidates = data.get("candidates") or []
        if not candidates:
            log.warning("gemini empty response")
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in parts if not part.get("thought")).strip() or None
    except asyncio.TimeoutError:
        log.warning("gemini timeout")
        return None
    except Exception as e:
        log.warning("gemini err: %s", e)
        return None


def _ollama_context(prompt, context):
    if len(context) <= OLLAMA_CONTEXT_LIMIT:
        return context
    header, *sections = context.split("\n\n## ")
    terms = {
        term.lower() for term in re.findall(r"[a-zA-Z0-9_./-]{4,}", prompt)
        if len(term) >= 4 and term.lower() not in {"this", "that", "with", "from", "what", "when", "where", "which", "does", "have", "your", "save", "file", "error", "help", "please", "work", "working"}
    }
    candidates = []
    for section in sections:
        lowered = section.lower()
        score = sum(1 for term in terms if term in lowered)
        if score:
            candidates.append((score, section))
    candidates.sort(key=lambda item: item[0], reverse=True)
    selected = []
    size = 0
    for _, section in candidates:
        if size + len(section) > OLLAMA_CONTEXT_LIMIT:
            continue
        selected.append(section)
        size += len(section)
    if not selected:
        return context[:OLLAMA_CONTEXT_LIMIT]
    return header + "\n\n## " + "\n\n## ".join(selected)


async def ollama_call(prompt, system_prompt=None):
    context = _ollama_context(prompt, system_prompt or "")
    context += "\n\nLocal fallback: answer from the supplied source when possible. If the answer is not clearly supported, say you are unsure instead of guessing."
    body = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "messages": [
            {"role": "system", "content": context},
            {"role": "user", "content": prompt},
        ],
        "options": {"temperature": 0.1},
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(OLLAMA_URL, json=body, timeout=aiohttp.ClientTimeout(total=90)) as response:
                data = await response.json()
        return data.get("message", {}).get("content", "").strip() or None
    except asyncio.TimeoutError:
        log.warning("ollama timeout")
        return None
    except Exception as e:
        log.warning("ollama err: %s", e)
        return None


@cache
def _installed(program: str) -> bool:
    """Whether a CLI can be started. Checked once, because a failed start can take many seconds on Windows."""
    path = shutil.which(program)
    if path and not path.lower().endswith((".cmd", ".bat")):  # those can't be started without a shell
        return True
    log.info("%s is not installed, so it is skipped until the next restart", program)
    return False


def _utf8_truncate(text, limit):
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _shorten(text, limit):
    """Cut the middle: the start holds the instructions, the end holds the question."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    start = limit // 3
    return "\n[...]\n".join(part.decode("utf-8", errors="ignore")
                            for part in (data[:start], data[-(limit - start - 7):]))


async def kimi_cli_call(prompt, system_prompt=None):
    if not _installed(KIMI_BIN):
        return None
    proc = None
    try:
        context = _utf8_truncate(system_prompt, 90_000) if system_prompt else ""
        prompt = _shorten(prompt, 24_000)
        full_prompt = (
            "Answer with text only. Do not use tools or read/write files. "
            "Use the supplied support context and say when something is unresolved.\n\n"
            + context + "\n\nUser request:\n" + prompt
        )
        proc = await asyncio.create_subprocess_exec(
            KIMI_BIN, "-m", KIMI_MODEL, "-p", full_prompt,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir(),
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        if proc.returncode != 0:
            log.warning("kimi exit=%d: %s", proc.returncode, err.decode(errors="replace")[-500:])
            return None
        lines = []
        for line in out.decode(errors="replace").splitlines():
            if line.startswith("kimi version ") or line.startswith("To resume this session:"):
                continue
            if line.startswith("• "):
                lines.append(line[2:].strip())
            elif line.strip():
                lines.append(line.strip())
        return "\n".join(lines).strip() or None
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        log.warning("kimi timeout")
        return None
    except Exception as e:
        log.warning("kimi err: %s", e)
        return None


# Linux refuses a single argument of 128 KiB or more, counted in bytes.
CLI_ARGUMENT_LIMIT = 120_000


async def claude_cli_call(prompt, system_prompt=None, image_paths=None):
    """Claude Code in print mode, with every tool off.

    The prompt holds text written by any member of the server, so the CLI must
    never be able to run a command. With images only Read is available, and it
    runs in the folder of those images: reading anything else needs a
    permission that print mode cannot give.
    """
    if not _installed(CLAUDE_BIN):
        return None
    proc = None
    try:
        cmd = [CLAUDE_BIN, "-p", "--model", CLAUDE_MODEL, "--strict-mcp-config",
               "--tools", "Read" if image_paths else ""]
        if system_prompt:
            cmd.extend(["--system-prompt", _utf8_truncate(system_prompt, CLI_ARGUMENT_LIMIT)])
        if image_paths:
            img_lines = "\n".join(f"Read the image at {p}" for p in image_paths)
            prompt = f"{img_lines}\n\n{prompt}"
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=os.path.dirname(image_paths[0]) if image_paths else tempfile.gettempdir(),
        )
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=90)
        if proc.returncode != 0:
            log.warning("claude exit=%d: %s", proc.returncode, (err or out).decode(errors="replace").strip()[-500:])
            return None
        return out.decode(errors="replace").strip() or None
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        log.warning("claude timeout")
        return None
    except Exception as e:
        log.warning("claude err: %s", e)
        return None


def usable_answer(result):
    if not isinstance(result, str):
        return None
    cleaned = re.sub(r"</?(?:result|antml:[a-z_]+|function_calls?|invoke)[^>]*>", "", result).strip()
    return cleaned or None


# Process-local aggregate health; no prompts, user IDs or credentials are retained.
provider_health = {}
ai_counts = Counter()
LANES = {"chat": 3, "background": 3}  # calls at the same time
MAX_WAITING = {"chat": 12, "background": 12}
SLOT_WAIT = {"chat": 75, "background": 20}  # an answer often takes longer than 20 seconds
RETRY_PAUSE = 2
QUICK_FAILURE = 15  # seconds: a provider that failed faster than this is worth a second try
_slots: dict[str, asyncio.Semaphore] = {}
_waiting: Counter = Counter()


async def _try_provider(name, call, timeout, ignore_pause=False):
    now = time.monotonic()
    state = provider_health.setdefault(name, {"success": 0, "failure": 0, "streak": 0, "retry_at": 0})
    if state["retry_at"] > now and not ignore_pause:
        ai_counts["provider_skips"] += 1
        return None
    started = time.monotonic()
    try:
        result = usable_answer(await asyncio.wait_for(call(), timeout=timeout))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("AI provider %s failed: %s", name, type(exc).__name__)
        result = None
    seconds = time.monotonic() - started
    if result or seconds >= 1:  # not for a provider that isn't installed
        log.info("  AI %s: %s after %.1fs", name, "answered" if result else "no answer", seconds)
    if result:
        state["success"] += 1
        state["streak"] = 0
        state["retry_at"] = 0
    else:
        state["failure"] += 1
        state["streak"] += 1
        if state["streak"] >= 3:
            state["retry_at"] = time.monotonic() + 60
    return result


def _relay_images(paths):
    """Bound the wire size and remove image metadata before sending screenshots."""
    from PIL import Image, ImageOps

    images = []
    for path in paths[:config.MAX_IMAGES]:
        with Image.open(path, formats=("PNG", "JPEG", "WEBP", "GIF")) as source:
            if source.width * source.height > 24_000_000:
                raise ValueError("Image too large")
            source.thumbnail((1920, 1920))
            image = ImageOps.exif_transpose(source).convert("RGBA")
            rgb = Image.new("RGB", image.size, "white")
            rgb.paste(image, mask=image.getchannel("A"))
            output = io.BytesIO()
            rgb.save(output, format="JPEG", quality=90)
            if output.tell() > 2 * 1024 * 1024:
                raise ValueError("Image too large")
            images.append(base64.b64encode(output.getvalue()).decode("ascii"))
    return images


async def relay_call(provider, prompt, system_prompt, image_paths=None):
    """Use the private provider link. Fall back to the guide when disconnected."""
    writer = None
    try:
        token = Path(os.getenv("GARLICBOT_AI_RELAY_TOKEN_FILE", "/etc/garlicbot-ai/token")).read_text().strip()
        if not token:
            return None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", 18973, limit=128 * 1024), 3)
        request = dict(provider=provider, token=token, prompt=prompt[:24000],
                       system=(system_prompt or "")[:90000])
        if image_paths:
            request["images"] = await asyncio.to_thread(_relay_images, image_paths)
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        reply = await asyncio.wait_for(reader.readline(), 70)
        return json.loads(reply)["answer"] if reply else None
    except (ValueError, OSError, TimeoutError, KeyError):
        return None
    finally:
        if writer:
            writer.close()


async def _provider_chain(prompt, system_prompt, image_paths, allow_ollama, allow_kimi, lane):
    deadline = time.monotonic() + AI_DEADLINE
    no_images = prompt + NO_IMAGES_NOTE if image_paths else prompt
    gemini = [("Gemini " + model, lambda model=model: gemini_call(prompt, system_prompt, model, image_paths), 95)
              for model in dict.fromkeys((GEMINI_MODEL, GEMINI_FALLBACK_MODEL))]
    if os.environ.get("GARLICBOT_AI_RELAY") == "1":
        providers = [("Claude", lambda: relay_call("claude", prompt, system_prompt, image_paths), 75)]
        if os.environ.get("GEMINI_API_KEY", "").strip():  # does not need the worker, so it also covers an outage of it
            providers += gemini
        if allow_kimi:
            providers.append(("Kimi", lambda: relay_call("kimi", no_images, system_prompt), 75))
    else:
        providers = [("Claude", lambda: claude_cli_call(prompt, system_prompt, image_paths), 95), *gemini]
        if allow_kimi:
            providers.append(("Kimi", lambda: kimi_cli_call(no_images, system_prompt), 125))
        if allow_ollama:
            providers.append(("Ollama", lambda: ollama_call(no_images, system_prompt), 95))

    async def first_answer(chosen, ignore_pause=False):
        quick = []
        for provider in chosen:
            name, call, timeout = provider
            remaining = deadline - time.monotonic()
            if remaining < 5:
                break
            started = time.monotonic()
            result = await _try_provider(name, call, min(timeout, remaining), ignore_pause)
            if result:
                return result, []
            if time.monotonic() - started < QUICK_FAILURE:
                quick.append(provider)
        return None, quick

    result, quick = await first_answer(providers)
    if not result and quick and lane == "chat" and deadline - time.monotonic() > RETRY_PAUSE + 5:
        # Somebody is waiting: try once more what failed at once or was paused. The pause after
        # three failures is shared with moderation, so without this a short network problem
        # left every question unanswered for a minute.
        await asyncio.sleep(RETRY_PAUSE)
        ai_counts["second_tries"] += 1
        result, _ = await first_answer(quick, ignore_pause=True)
    return result


async def ask(prompt, system_prompt=None, image_paths=None, allow_ollama=True, allow_kimi=True, lane="chat"):
    if config.GUIDE_ONLY:
        return None
    slots = _slots.setdefault(lane, asyncio.Semaphore(LANES[lane]))
    ai_counts["requests"] += 1
    if _waiting[lane] >= MAX_WAITING[lane]:
        ai_counts["busy"] += 1
        return None
    _waiting[lane] += 1
    try:
        try:
            await asyncio.wait_for(slots.acquire(), timeout=SLOT_WAIT[lane])
        except asyncio.TimeoutError:
            ai_counts["busy"] += 1
            return None
        try:
            result = await _provider_chain(prompt, system_prompt, image_paths, allow_ollama, allow_kimi, lane)
            ai_counts["answered" if result else "failed"] += 1
            if not result:
                log.warning("All available AI providers returned no usable answer")
            return result
        finally:
            slots.release()
    finally:
        _waiting[lane] -= 1
