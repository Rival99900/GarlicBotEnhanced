"""AI providers: Claude CLI first, then Gemini, then local fallbacks.

Every call returns the answer text or None. Failures are logged and never
raised, so a provider outage only means "no answer" for the caller.
"""
from __future__ import annotations

import asyncio
import os
import re

import aiohttp

from .config import (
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


async def gemini_call(prompt, system_prompt=None, model=GEMINI_MODEL):
    try:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            log.warning("GEMINI_API_KEY is not set")
            return None
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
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
        return "".join(part.get("text", "") for part in parts).strip() or None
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


def _utf8_truncate(text, limit):
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


async def kimi_cli_call(prompt, system_prompt=None):
    proc = None
    try:
        context = _utf8_truncate(system_prompt, 90_000) if system_prompt else ""
        prompt = _utf8_truncate(prompt, 24_000)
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
            cwd="/tmp",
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


async def claude_cli_call(prompt, system_prompt=None, image_paths=None):
    proc = None
    try:
        cmd = [CLAUDE_BIN, "-p", "--model", CLAUDE_MODEL]
        if system_prompt:
            cmd.extend(["--system-prompt", system_prompt])
        if image_paths:
            cmd.extend(["--allowedTools", "Read", "--permission-mode", "bypassPermissions"])
            img_lines = "\n".join(f"Read the image at {p}" for p in image_paths)
            prompt = f"{img_lines}\n\n{prompt}"
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd="/tmp",
        )
        out, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=90)
        if proc.returncode != 0:
            log.warning("claude exit=%d", proc.returncode)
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


async def claude_call(prompt, system_prompt=None, image_paths=None, allow_ollama=True, allow_kimi=True):
    cli_context = system_prompt[:120_000] if system_prompt else None
    # Try providers sequentially. Never publish an intermediate failure.
    result = usable_answer(await claude_cli_call(prompt, cli_context, image_paths))
    if result:
        return result
    if image_paths:
        # Text-only providers cannot inspect the screenshot.
        prompt += "\n\nThe attached images could not be inspected. Say so explicitly, and answer only from the text. Ask for the exact error text if needed."
    for model in dict.fromkeys((GEMINI_MODEL, GEMINI_FALLBACK_MODEL)):
        result = usable_answer(await gemini_call(prompt, system_prompt, model))
        if result:
            return result
    if allow_kimi:
        result = usable_answer(await kimi_cli_call(prompt, system_prompt))
        if result:
            return result
    if allow_ollama:
        result = usable_answer(await ollama_call(prompt, system_prompt))
        if result:
            return result
    log.warning("All enabled AI providers returned no usable answer")
    return None
