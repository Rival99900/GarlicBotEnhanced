"""/savedb with the answers of the GarlicSaves API documentation."""
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from fakes import channel, sent_text, sent_view
from garlicbot import config, savedb
from garlicbot.ui import view_links, view_text


def title(title_id, name, platform="ps5", region="US"):
    return {"title_id": title_id, "name": name, "platform": platform, "region": region, "concept_id": 1}


def entry(number, title_id, description="Story completed", score=0, platform="ps5"):
    return {"id": number, "title": "From the site", "title_id": title_id, "description": description,
            "platform": platform, "score": score}


class Response:
    def __init__(self, status, body):
        self.status, self.body, self.headers = status, body, {}

    async def json(self, **_):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class Session:
    """GarlicSaves: titles by name, saves by title ID."""

    def __init__(self, titles=(), saves=None, status=200):
        self.titles, self.saves, self.status, self.calls = list(titles), saves or {}, status, []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def get(self, url, params, headers=None, **options):
        assert options["allow_redirects"] is False
        self.calls.append((url, params, headers))
        if url == config.TITLE_SEARCH_API:
            wanted = re.compile(".*".join(map(re.escape, params["q"].split("%"))), re.I)
            found = [row for row in self.titles if wanted.search(row["name"]) or wanted.search(row["title_id"])]
            return Response(200, {"results": sorted(found, key=lambda row: row["platform"])[:20]})  # like the site
        return Response(self.status, {"entries": self.saves.get(params["title_id"], []), "has_next": False})


def labels(view):
    return [item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)]


def interaction(name="💾・saves", user_id=111, **extra):
    saves = channel("💾・saves", mention="<#10>")
    extra.setdefault("get_partial_message", lambda number: SimpleNamespace(id=number, edit=AsyncMock()))
    return SimpleNamespace(
        channel=channel(name, **extra), delete_original_response=AsyncMock(),
        original_response=AsyncMock(return_value=SimpleNamespace(id=77, edit=AsyncMock())), guild=SimpleNamespace(text_channels=[channel("general"), saves]),
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=77, edit=AsyncMock()))))


def answer(event):
    """Where the result was sent: at once, or after "thinking"."""
    return event.followup.send if event.followup.send.await_count else event.response.send_message


class SaveDbTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site = Session(
            [title("PPSA00002", "Grand Theft Auto V Premium Edition"), title("PPSA00001", "Grand Theft Auto V"),
             title("CUSA00001", "Grand Theft Auto V", "ps4", "EU")],
            {"PPSA00001": [entry(1, "PPSA00001", score=2)], "CUSA00001": [entry(2, "CUSA00001", "Max money", 9, "ps4")]})
        for target, name, value in ((savedb, "_titles", {}), (savedb, "_saves", {}), (savedb, "_typing", {}), (savedb, "_public", []), (savedb, "_running", set()), (savedb, "_pause", None),
                                    (savedb, "SUGGEST_PAUSE", 0), (savedb, "_headers", lambda: {"X-Worker-Key": "k"})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(savedb.aiohttp, "ClientSession", lambda: self.site)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_command(self, game, platform=None, **where):
        event = interaction(**where)
        await savedb.run(event, game, platform)
        return event

    def test_only_the_saves_channel(self):
        for name, expected in (("saves", True), ("💾・saves", True), ("💾┃𝐬𝐚𝐯𝐞𝐬", True), ("troublesome-saves", False),
                               ("general", False), ("saves-chat", False)):
            self.assertEqual(savedb.is_saves_channel(channel(name)), expected, name)
        self.assertTrue(savedb.is_saves_channel(channel("my question", parent=channel("💾・saves"))))

    async def test_other_channels_are_sent_to_the_saves_channel(self):
        event = await self.run_command("gta 5", name="general")
        self.assertIn("<#10>", sent_text(event.response.send_message))
        self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])
        event.followup.send.assert_not_awaited()
        self.assertEqual(self.site.calls, [])

    async def test_a_name_finds_the_saves_of_every_region(self):
        event = await self.run_command("GTA 5")
        text = sent_text(answer(event))
        self.assertIn("2 community saves", text)
        self.assertLess(text.index("Max money"), text.index("Story completed"))  # best score first
        self.assertIn(f"{config.SAVEDB_URL}/2", view_links(sent_view(answer(event))))
        self.assertIn("PS4 · EU · `CUSA00001` · 👍\u00a09", text)
        self.assertEqual([call[2] for call in self.site.calls][0], None)  # no key for the public title search

    async def test_platform_and_title_id(self):
        event = await self.run_command("grand theft auto v", "PS4")
        self.assertNotIn("PPSA", sent_text(answer(event)))
        self.site.calls.clear()
        savedb._saves.clear()
        event = await self.run_command("ppsa-00001")
        self.assertIn("From the site", sent_text(answer(event)))
        self.assertEqual([call[0] for call in self.site.calls], [config.SAVEDB_API])

    async def test_short_names_and_numbers(self):
        self.site.titles = [title(f"CUSA{number:05}", "Grand Theft Auto: San Andreas", "ps4") for number in range(100, 130)] + [
            title("PPSA01547", "Grand Theft Auto VI"), title("PPSA03016", "Marvel's Spider-Man 2"),
            title("CUSA02290", "Call of Duty®: Black Ops III", "ps4"), title("PPSA00077", "Call of Duty®: Modern Warfare® III")]
        self.site.saves = {row["title_id"]: [entry(number, row["title_id"])] for number, row in enumerate(self.site.titles, 1)}
        for text, expected in (("gta 6", "Grand Theft Auto VI"), ("gta6", "Grand Theft Auto VI"), ("GTA VI", "Grand Theft Auto VI"),
                               ("spiderman 2", "Marvel's Spider-Man 2"), ("bo3", "Call of Duty®: Black Ops III"),
                               ("cod bo3", "Call of Duty®: Black Ops III"), ("mw3", "Call of Duty®: Modern Warfare® III")):
            found = await savedb.search(text)
            self.assertEqual({save.game for save in found.saves}, {expected}, text)
        found = await savedb.search("gta")  # the site only lists 20 titles, without the newest one
        self.assertIn("Grand Theft Auto VI", {save.game for save in found.saves})
        self.assertFalse((await savedb.search("gta 9")).known)

    async def test_there_is_a_plan_b(self):
        self.site.titles = [title("PPSA00001", "ELDEN RING"), title("PPSA00002", "Grand Theft Auto V"), title("PPSA00004", "Grand Theft Auto IV"),
                            title("PPSA00003", "Marvel's Spider-Man 2"), title("PPSA00005", "Battle Garden")]
        self.site.saves = {row["title_id"]: [entry(number, row["title_id"])] for number, row in enumerate(self.site.titles, 1)
                           if row["title_id"] != "PPSA00004"}
        for text, game, words in (("elden rign", "ELDEN RING", "Did you mean"), ("eldenring", "ELDEN RING", "Did you mean"),
                                  ("spidermn 2", "Marvel's Spider-Man 2", "Did you mean"), ("grand theif auto 5", "Grand Theft Auto V", "Did you mean"),
                                  ("gta 4", "Grand Theft Auto V", "Nobody has shared"), ("gta 9", "Grand Theft Auto V", "Did you mean")):
            savedb._public.clear()
            event = await self.run_command(text)
            self.assertIn(words, sent_text(answer(event)), text)
            self.assertIn(game, sent_text(answer(event)), text)
            self.assertNotIn("Battle", sent_text(answer(event)), text)
            self.assertTrue(answer(event).await_args.kwargs["ephemeral"])
        self.assertEqual(savedb._public, [])
        self.assertIn("other console", sent_text(answer(await self.run_command("elden ring", "PS4"))))

    async def test_nonsense_stays_cheap(self):
        await self.run_command("asdfgh qwerty")
        self.assertLess(len(self.site.calls), 8)

    async def test_a_slow_answer(self):
        with patch.object(savedb, "FAST_SECONDS", 0):
            event = await self.run_command("gta 5")
            self.assertFalse(event.response.defer.await_args.kwargs["ephemeral"])
            self.assertIn("2 community saves", sent_text(event.followup.send))
            event = await self.run_command("zzzz")
        event.delete_original_response.assert_awaited_once()
        self.assertTrue(event.followup.send.await_args.kwargs["ephemeral"])

    async def test_answers_are_remembered(self):
        await self.run_command("gta 5")
        count = len(self.site.calls)
        await self.run_command("gta 5")
        self.assertEqual(len(self.site.calls), count)

    async def test_text_from_the_site_is_harmless(self):
        self.site.saves = {"PPSA00001": [entry(1, "PPSA00001", "**free** https://bad.example/x @everyone " + "a" * 400)]}
        event = await self.run_command("gta 5")
        text = sent_text(answer(event))
        self.assertNotIn("bad.example", text)
        self.assertNotIn("a" * 151, text)
        allowed = answer(event).await_args.kwargs["allowed_mentions"]
        self.assertFalse(allowed.everyone)

    async def test_nothing_found(self):
        self.site.saves = {}
        self.assertIn("yet", sent_text(answer(await self.run_command("gta 5"))))
        self.assertIn("I don't know", sent_text(answer(await self.run_command("zzzz"))))

    async def test_a_refused_key_and_an_outage_are_explained(self):
        for status, words in ((403, "not set up correctly"), (429, "busy"), (502, "didn't answer")):
            self.site.status, savedb._pause = status, None
            event = await self.run_command("gta 5")
            self.assertIn(words, sent_text(answer(event)))
            asked = [call for call in self.site.calls if call[0] == config.SAVEDB_API]
            self.assertEqual(len(asked), 3 if status == 502 else 1)  # a refused key is not tried for every region
            self.assertTrue(answer(event).await_args.kwargs["ephemeral"])
            self.site.calls.clear()

    async def test_a_refused_key_is_not_asked_again_by_everyone(self):
        self.site.status = 401
        await self.run_command("gta 5")
        self.site.calls.clear()
        self.assertIn("not set up correctly", sent_text(answer(await self.run_command("ppsa00002", user_id=5))))
        self.assertNotIn(config.SAVEDB_API, [call[0] for call in self.site.calls])

    async def test_the_channel_never_fills_up(self):
        def private(event):
            return answer(event).await_args.kwargs["ephemeral"]

        self.assertFalse(private(await self.run_command("gta 5")))
        again = await self.run_command("GTA V", user_id=2)  # the same search is already above
        self.assertTrue(private(again))
        self.assertIn("2 community saves", sent_text(answer(again)))  # they still get the answer
        self.assertFalse(private(await self.run_command("ppsa00001")))
        self.assertTrue(private(await self.run_command("cusa00001")))  # the third one of this member
        for user in range(10, 20):
            self.site.saves[f"PPSA100{user}"] = [entry(user, f"PPSA100{user}")]
            last = await self.run_command(f"ppsa100{user}", user_id=user)
        self.assertEqual(len(savedb._public), savedb.PUBLIC_PER_CHANNEL)
        self.assertTrue(private(last))

    async def test_one_search_at_a_time(self):
        savedb._running.add(111)
        event = await self.run_command("gta 5")
        self.assertIn("still running", sent_text(event.response.send_message))
        self.assertTrue(event.response.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual(savedb._running, {111})

    async def test_a_crash_is_answered_and_never_blocks_the_member(self):
        with patch.object(savedb, "search", AsyncMock(side_effect=RuntimeError("bug"))):
            event = await self.run_command("gta 5")
        self.assertIn("Something went wrong", sent_text(answer(event)))
        self.assertEqual((savedb._running, savedb._public), (set(), []))

    def test_unreadable_key_file_never_stops_the_bot(self):
        file = SimpleNamespace(read_text=lambda **_: b"\xff\xfe".decode("utf-8"))
        with patch.object(savedb.free_save, "KEY_FILE", file), patch.dict("os.environ", {"GARLICBOT_SAVE_WORKER_KEY": ""}):
            self.assertEqual(savedb._key(), "")

    async def test_pages(self):
        self.site.saves = {"PPSA00001": [entry(number, "PPSA00001", f"Save {number}.") for number in range(1, 13)]}
        event = await self.run_command("gta 5")
        view = sent_view(answer(event))
        self.assertIn("Page 1 of 3", labels(view))
        self.assertLessEqual(view.total_children_count, 40)
        self.assertIn("Save 12.", view_text(view))
        other = interaction(user_id=5)
        await view._turn(1)(other)
        self.assertIn("not your search", sent_text(other.response.send_message))
        self.assertEqual(view.page, 0)
        for _ in range(4):
            await view._turn(1)(event)
        self.assertIn("Page 3 of 3", labels(view))
        self.assertLess(len(view_text(view)), 4000)
        self.assertEqual(view_text(view).count("GarlicBot"), 1)
        self.assertIn(config.SAVEDB_URL, view_links(view))
        await view.on_timeout()
        view.message.edit.assert_awaited_once()

    async def test_the_command_needs_a_key(self):
        for key, exists in (("", False), ("k", True)):
            bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
            with patch.object(savedb, "_key", lambda key=key: key):
                savedb.register(bot)
            self.assertEqual(bot.tree.get_command("savedb") is not None, exists)

    async def test_suggestions(self):
        with patch.object(savedb.app_commands, "Choice", SimpleNamespace):
            names = [choice.value for choice in await savedb.suggest(interaction(), "gta 5")]
            self.assertEqual(names, ["Grand Theft Auto V", "Grand Theft Auto V Premium Edition"])
            self.assertEqual(await savedb.suggest(interaction(), "gr"), [])
            self.assertEqual(len(await savedb.suggest(interaction(), "gta")), 2)
            self.assertEqual(await savedb.suggest(interaction("general"), "gta 5"), [])


if __name__ == "__main__":
    unittest.main()
