"""/free-save: private save jobs in the bot's DMs.

Decrypt, encrypt, resign and reregion through the GarlicSaves API. Files, the
account ID, the progress and the result stay in the member's DM and are never
written to disk or to the log. Off unless the deployment turns it on and gives
it a key (see the README).
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import aiohttp
import discord
from discord import app_commands, ui

from . import config
from .config import log
from .ui import NO_PINGS, SEP, Colors, Link, escape, numbered, subtext
from .ui import signed_card as card

ENABLED = os.environ.get("GARLICBOT_FREE_SAVE", "0") == "1"
KEY_FILE = Path(os.environ.get("GARLICBOT_FREE_SAVE_KEY_FILE", "~/.garlicbot_free_save.key")).expanduser()
INSTALLATION_ID = os.environ.get("GARLICBOT_FREE_SAVE_INSTALLATION_ID", "").strip()
USAGE_FILE = Path(os.environ.get("GARLICBOT_FREE_SAVE_USAGE_FILE", "~/.garlicbot_free_save.sqlite3")).expanduser()

DAILY_LIMIT = 5
WINDOW = 24 * 3600
MAX_UPLOAD = 100 * 1024 * 1024
MAX_RESULT = discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES  # what a bot may send in a DM
POLL_SECONDS = 4
JOB_TIMEOUT = 45 * 60
ACCOUNT_ID_RE = re.compile(r"(?:0x)?([0-9a-f]{16})", re.I)


@dataclass(frozen=True)
class Operation:
    key: str
    label: str
    emoji: str
    files_hint: str
    needs_account: bool = True
    needs_sample: bool = False


ENCRYPTED_HINT = "PS4: the save and its .bin. PS5: the sdimg_ file. A ZIP works too."
OPERATIONS = {operation.key: operation for operation in (
    Operation("decrypt", "Decrypt", "🔓", ENCRYPTED_HINT, needs_account=False),
    Operation("encrypt", "Encrypt", "🔒", "ZIP of the decrypted save, with its sce_sys folder."),
    Operation("resign", "Resign", "✍️", ENCRYPTED_HINT),
    Operation("reregion", "Reregion", "🌍", ENCRYPTED_HINT, needs_sample=True),
)}

_active: set[int] = set()
_tasks: set[asyncio.Task] = set()


class JobError(Exception):
    """A failure with a message the member can read. charged: it used a submission."""

    def __init__(self, message: str, charged: bool = False):
        super().__init__(message)
        self.charged = charged


# Limits -------------------------------------------------------------------

def _database():
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(USAGE_FILE, timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS submissions (user TEXT, created REAL)")
    return db


def submissions(user_id: int) -> list[float]:
    """When this member submitted a job in the last 24 hours, oldest first."""
    with closing(_database()) as db, db:
        db.execute("DELETE FROM submissions WHERE created < ?", (time.time() - WINDOW,))
        rows = db.execute("SELECT created FROM submissions WHERE user = ? ORDER BY created", (str(user_id),))
        return [row[0] for row in rows]


def record_submission(user_id: int) -> None:
    with closing(_database()) as db, db:
        db.execute("INSERT INTO submissions VALUES (?, ?)", (str(user_id), time.time()))


def limit_card(user_id: int):
    """Why this member cannot start a job now, or None."""
    if user_id in _active:
        return card("One job at a time", "Your current job is still running. Its result will arrive here.",
                    color=Colors.WARN)
    if len(_active) >= 4:
        return card("Free saves are busy", "Please try again when a job finishes.", color=Colors.WARN)
    used = submissions(user_id)
    if len(used) >= DAILY_LIMIT:
        return card("Daily limit reached", f"You used your **{DAILY_LIMIT}** jobs. "
                    f"The next one is available <t:{int(used[0] + WINDOW)}:R>.", color=Colors.WARN)
    return None


# Checks before anything is sent --------------------------------------------

def account_id(value: str) -> str:
    match = ACCOUNT_ID_RE.fullmatch(value.strip())
    if not match:
        raise JobError("The account ID must be 16 characters, only 0-9 and a-f, like `0123456789abcdef`.")
    return match[1].lower()


def check_files(operation: Operation, names: list[str]) -> None:
    """Catch the usual mistakes here, so they never cost a submission."""
    lowered = [name.lower() for name in names]
    if any(name.endswith(".zip") for name in lowered):
        return
    if operation.key == "encrypt":
        raise JobError("Encrypt needs a ZIP of the whole decrypted save, with its `sce_sys` folder inside.")
    if all(name.endswith(".bin") for name in lowered):
        raise JobError("Only the `.bin` key was sent. Add the save file that goes with it.")
    for name in lowered:
        if not name.endswith(".bin") and not name.startswith("sdimg_") and f"{name}.bin" not in lowered:
            name = name.replace("`", "")
            raise JobError(f"`{name[:80]}` needs its key, a file named `{name[:80]}.bin`. PS5 saves start with `sdimg_`.")


async def read_files(attachments) -> list[tuple[str, bytes]]:
    if sum(item.size for item in attachments) > MAX_UPLOAD:
        raise JobError(f"These files are over {MAX_UPLOAD // 1024 ** 2} MB. Use the website for big saves.")
    try:
        return [(item.filename, await item.read()) for item in attachments]
    except discord.HTTPException as exc:
        raise JobError("Discord didn't give me the files. Send them again.") from exc


# GarlicSaves API ------------------------------------------------------------

def _headers() -> dict[str, str]:
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if not key:
        key = os.environ.get("GARLICBOT_SAVE_WORKER_KEY", "").strip()
    if not key:
        log.error("free-save: no key in %s", KEY_FILE)
        raise JobError("Free saves are not set up on this bot yet.")
    headers = {"X-Worker-Key": key}
    if INSTALLATION_ID:
        headers["X-Installation-Id"] = INSTALLATION_ID
    return headers


async def _json(response) -> dict:
    try:
        body = await response.json(content_type=None)
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


def _reason(body: dict, default: str) -> str:
    """The API error as plain text, or our own sentence."""
    return escape(str(body["error"])[:300]) if body.get("error") else default


async def submit(session, operation: Operation, files, sample, account: str | None) -> str:
    form = aiohttp.FormData()
    form.add_field("operation", operation.key)
    if account:
        form.add_field("account_id", account)
    if operation.key == "decrypt":
        form.add_field("include_sce_sys", "true")
    for part, items in (("files", files), ("sample", sample)):
        for name, data in items:
            form.add_field(part, data, filename=name, content_type="application/octet-stream")
    async with session.post(f"{config.SITE_URL}/api/v1/jobs", data=form) as response:
        body = await _json(response)
        if response.status == 429:
            raise JobError(_reason(body, "The free queue is full or closed right now."))
        if response.status >= 400 or not body.get("job_id"):
            raise JobError(_reason(body, f"GarlicSaves answered HTTP {response.status}."))
        return str(body["job_id"])


async def wait_for(session, job_id: str, on_change) -> None:
    """Follow the job to its end. A few failed checks in a row are tolerated."""
    url = f"{config.SITE_URL}/api/v1/jobs/{job_id}"
    deadline = time.monotonic() + JOB_TIMEOUT
    shown, misses = None, 0
    while time.monotonic() < deadline:
        body = {}
        try:
            async with session.get(url) as response:
                if response.status == 200:
                    body = await _json(response)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        status = body.get("status")
        misses = 0 if status else misses + 1
        if misses >= 10:
            raise JobError("GarlicSaves stopped answering while your job was running.", charged=True)
        if status == "done":
            return
        if status == "failed":
            raise JobError(_reason(body, "GarlicSaves could not process this save."), charged=True)
        now = (status, body.get("queue_position"))
        if status and now != shown:
            shown = now
            await on_change(status, body.get("queue_position"))
        await asyncio.sleep(POLL_SECONDS)
    raise JobError("The job took too long, so I stopped waiting.", charged=True)


async def fetch_result(session, job_id: str) -> bytes:
    async with session.get(f"{config.SITE_URL}/api/v1/jobs/{job_id}/result") as response:
        if response.status != 200:
            raise JobError(f"The result could not be downloaded (HTTP {response.status}).", charged=True)
        data = bytearray()
        async for chunk in response.content.iter_chunked(256 * 1024):
            data += chunk
            if len(data) > MAX_RESULT:
                raise JobError(f"The result is over {MAX_RESULT // 1024 ** 2} MB, more than a bot can send on Discord. "
                               "Run this save on the website instead.", charged=True)
        return bytes(data)


# Cards ----------------------------------------------------------------------

STEPS = ("Files received", "In the queue", "Processing", "Result")


def progress_card(operation: Operation, step: int, position=None):
    lines = []
    for index, label in enumerate(STEPS):
        if index == 1 and step == 1 and isinstance(position, int) and position > 0:
            label += f" · **{position}** ahead of you" if position > 1 else " · you're next"
        lines.append(f"{'✅' if index < step else '⏳' if index == step else '▫️'} {label}")
    return card(f"{operation.emoji} {operation.label}", "\n".join(lines),
                subtext("You can close this DM, the result will arrive here."), color=Colors.INFO)


def failure_card(operation: Operation, error: JobError):
    note = "This job counted in your daily limit." if error.charged else "This didn't use one of your daily jobs."
    return card(f"{operation.emoji} {operation.label} didn't work", str(error),
                subtext(note), color=Colors.ERROR, links=[Link("GarlicSaves", config.SITE_URL, "🧄")])


def result_view(operation: Operation, filename: str):
    return card(f"{operation.emoji} {operation.label} finished", ui.File(f"attachment://{filename}"),
                subtext("Keep a backup of your original save."), color=Colors.OK)


class Hub(ui.LayoutView):
    """First card: what the command does, what is left today, one button per operation."""

    def __init__(self, user_id: int):
        super().__init__(timeout=600)
        self.user_id = user_id
        left = max(0, DAILY_LIMIT - len(submissions(user_id)))
        busy = user_id in _active
        buttons = []
        for operation in OPERATIONS.values():
            button = ui.Button(label=operation.label, emoji=operation.emoji, disabled=busy or not left,
                               style=discord.ButtonStyle.primary)
            button.callback = self._open(operation)
            buttons.append(button)
        state = "⏳ A job is running" if busy else f"**{left}** of **{DAILY_LIMIT}** jobs left today"
        card("🧄 Private free save jobs",
             numbered(["Pick an operation below.", "Add your save, and its `.bin` key for PS4.",
                       "Get the result here as a ZIP."]),
             ui.ActionRow(*buttons), SEP, state,
             subtext("Your files, account ID and results stay in this DM. One job at a time."),
             color=Colors.BRAND, links=[Link("GarlicSaves", config.SITE_URL, "🧄")], view=self)

    def _open(self, operation: Operation):
        async def callback(interaction: discord.Interaction):
            blocked = limit_card(interaction.user.id)
            if blocked:
                await interaction.response.send_message(view=blocked)
            else:
                await interaction.response.send_modal(JobForm(operation))
        return callback


class JobForm(ui.Modal):
    """Only the fields this operation needs."""

    def __init__(self, operation: Operation):
        super().__init__(title=f"{operation.label} a save", timeout=900)
        self.operation = operation
        self.files = ui.FileUpload(min_values=1, max_values=10)
        self.add_item(ui.Label(text="Your save", description=operation.files_hint, component=self.files))
        self.sample = self.account = None
        if operation.needs_sample:
            self.sample = ui.FileUpload(min_values=1, max_values=10)
            self.add_item(ui.Label(text="Sample save", component=self.sample,
                                   description="Any save of the same game from the region you want."))
        if operation.needs_account:
            self.account = ui.TextInput(placeholder="0123456789abcdef", min_length=16, max_length=18)
            self.add_item(ui.Label(text="PSN account ID", component=self.account,
                                   description="16 characters. The account that will use the save."))

    async def on_submit(self, interaction: discord.Interaction):
        user = interaction.user
        blocked = limit_card(user.id)
        if blocked:
            await interaction.response.send_message(view=blocked)
            return
        try:
            account = account_id(self.account.value) if self.account else None
            files = list(self.files.values)
            sample = list(self.sample.values) if self.sample else []
            if sum(item.size for item in files + sample) > MAX_UPLOAD:
                raise JobError("The save and sample together exceed 100 MB. Use the website for large saves.")
            check_files(self.operation, [item.filename for item in files])
            if sample:
                check_files(self.operation, [item.filename for item in sample])
        except JobError as error:
            await interaction.response.send_message(view=failure_card(self.operation, error))
            return
        _active.add(user.id)  # before the first await: two forms can be open at once
        try:
            await interaction.response.send_message(view=progress_card(self.operation, 0))
            # Edited as a normal message: the interaction expires before a long queue ends.
            sent = await interaction.original_response()
            message = await interaction.channel.fetch_message(sent.id) if interaction.channel else sent
        except BaseException:
            _active.discard(user.id)
            raise
        task = asyncio.create_task(run(user, message, self.operation, files, sample, account))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


async def run(user, message, operation: Operation, attachments, sample_attachments, account) -> None:
    """One job from upload to result. Always frees the member's slot."""

    async def show(view):
        try:
            await message.edit(view=view)
        except discord.HTTPException as exc:
            log.info("free-save: could not update a progress card: %s", exc.status)

    async def changed(status, position):
        await show(progress_card(operation, 2 if status == "running" else 1, position))

    submitted = False
    try:
        try:
            files = await read_files(attachments)
            sample = await read_files(sample_attachments)
            timeout = aiohttp.ClientTimeout(total=600, sock_connect=20)
            async with aiohttp.ClientSession(headers=_headers(), timeout=timeout) as session:
                job_id = await submit(session, operation, files, sample, account)
                submitted = True
                record_submission(user.id)
                files = sample = None  # the save does not need to stay in memory
                await wait_for(session, job_id, changed)
                await show(progress_card(operation, 3))
                data = await fetch_result(session, job_id)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise JobError("GarlicSaves can't be reached right now. Try again later.", charged=submitted) from exc
        filename = f"{operation.key}_result.zip"
        await message.channel.send(view=result_view(operation, filename),
                                   file=discord.File(BytesIO(data), filename), allowed_mentions=NO_PINGS)
        await show(progress_card(operation, len(STEPS)))
        log.info("free-save: %s finished", operation.key)
    except JobError as error:
        log.info("free-save: %s failed: %s", operation.key, error)
        await show(failure_card(operation, error))
    except Exception:  # noqa: BLE001 - the member must get an answer whatever happens
        log.exception("free-save: %s crashed", operation.key)
        await show(failure_card(operation, JobError("Something went wrong on my side. The error was logged.", charged=submitted)))
    finally:
        _active.discard(user.id)


def register(bot) -> None:
    if not ENABLED:
        return

    @bot.tree.command(name="free-save", description="Decrypt, encrypt, resign or reregion a save in private")
    @app_commands.dm_only()
    async def free_save(interaction: discord.Interaction):
        await interaction.response.send_message(view=Hub(interaction.user.id))
