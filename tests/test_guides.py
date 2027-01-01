"""/wiki: the parts of a wiki page as cards."""
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import sent_text, sent_view
from garlicbot import config, guides, wiki
from garlicbot.gt_diagnostics import DiagnosticStore
from garlicbot.ui import _walk_items, view_links, view_text, with_footer

PAGE = """<html><body><main><nav><a href="#locate-ps5">Pair</a><a href="#error-codes">Codes</a><a href="#terms">Terms</a></nav>
<article id="locate-ps5"><h2>Find and pair the PS5</h2><p>The app needs to <b>find</b> your console.</p>
<h3>What you need</h3><ul><li>A PC</li><li>The <code>sce_sys</code> folder</li></ul>
<h3>Step by step</h3><ol><li>Open <b>Settings</b>.</li><li><p>Select the PS5.</p><p>It is in <a href="#terms">the list</a>.</p></li>
<li>Enter the code. <a href="javascript:bad()">bad</a></li></ol>
<h3>By hand</h3><ol><li>Type the IP.</li><li>Press Connect.</li></ol>
<h3>Check the result</h3><ul><li>The PS5 is green.</li></ul>
<h3>If something goes wrong</h3><h4>The PS5 is not found</h4><ol><li>Use the same network.</li><li>Turn off the VPN.</li></ol>
<h4>"Discover and select a console first"</h4><p>Go back to step 2.</p>
<h3>Good to know</h3><p>Once is enough.</p><h3>Related guides</h3><a href="#terms">Terms</a></article>
<article id="error-codes"><h2>Error codes</h2><p>What they mean.</p><h3>Look up a code</h3><a href="error-codes/">Search all codes</a><h3>While transferring</h3>
<table><tr><th>Code</th><th>Meaning</th></tr><tr><td><span>PS5</span><code>CE-1-0</code><span>PS4</span><code>CE-2-5</code></td><td>In use</td></tr>
<tr><td><code>0x11</code><br><code>0x12</code></td>
<td><p>The PS5 is asleep</p></td></tr></table></article>
<article id="terms"><h2>Key terms</h2><p><a href="https://garlicsaves.com/decrypt">Open</a><span>Sign-in required</span></p></article></main></body></html>"""


def ids(view):
    return [item.custom_id for item in _walk_items(view.children) if getattr(item, "custom_id", None)]


MEMBER = SimpleNamespace(id=123456789012345678, bot=False)
MEMBERS = {member.id: member for member in (MEMBER, SimpleNamespace(id=1, bot=False), SimpleNamespace(id=5, bot=True))}


def event(*, helper=False, ephemeral=True, custom_id="", values=(), user_id=1):
    roles = [SimpleNamespace(id=5, name="Helper")] if helper else []
    return SimpleNamespace(
        type=discord.InteractionType.component, data={"custom_id": custom_id, "values": list(values)},
        user=SimpleNamespace(id=user_id, roles=roles), guild=SimpleNamespace(id=1, get_member=MEMBERS.get, fetch_member=AsyncMock(return_value=None)), channel=SimpleNamespace(send=AsyncMock()),
        message=SimpleNamespace(flags=SimpleNamespace(ephemeral=ephemeral)), followup=SimpleNamespace(send=AsyncMock()), delete_original_response=AsyncMock(),
        edit_original_response=AsyncMock(),
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()))


def said(mock):
    """The text beside the picture, for screen readers."""
    return "\n".join(media.description for item in _walk_items(sent_view(mock).children) for media in getattr(item, "items", ()))


class GuideTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target, name, value in ((wiki, "_topics", wiki.parse(PAGE)), (guides, "_shown", []), (guides, "_presses", {})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_reading_a_page(self):
        guide = guides.guides()["locate-ps5"]
        self.assertEqual(guide.intro, "The app needs to **find** your console.")
        self.assertEqual(guide.need, "- A PC\n- The `sce_sys` folder")
        self.assertEqual([(way.title, len(way.steps)) for way in guide.ways], [("Step by step", 3), ("By hand", 2)])
        self.assertEqual(guide.ways[0].steps[1], f"Select the PS5.\nIt is in [the list]({config.WIKI_URL}/terms/).")
        self.assertNotIn("javascript", guide.ways[0].steps[2])
        self.assertEqual([problem.title for problem in guide.problems], ["The PS5 is not found", '"Discover and select a console first"'])
        self.assertEqual(guide.problems[0].text, "1. Use the same network.\n2. Turn off the VPN.")
        self.assertIn("green", guide.check)
        self.assertEqual(guides.guides()["error-codes"].other[1].text,
                         "- **PS5 `CE-1-0` / PS4 `CE-2-5`** · In use\n- **`0x11` / `0x12`** · The PS5 is asleep")

    def test_every_button_leads_somewhere(self):
        seen, waiting = set(), ["m"]
        while waiting:
            target = waiting.pop()
            if target in seen:
                continue
            seen.add(target)
            for helper in (False, True):
                view = guides.build(target, helper=helper)
                self.assertIsNotNone(view, target)
                found = ids(view)
                self.assertEqual(len(found), len(set(found)), target)  # Discord refuses a card with the same ID twice
                self.assertTrue(all(len(item) <= 100 for item in found))
                self.assertLess(len(view_text(view)), 4000)
                for item in found:
                    if not item.startswith(guides.SELECT_ID) and not item.endswith((":q", ":f")):
                        waiting.append(item[len(guides.PREFIX):].partition(":")[2].removeprefix("x:").removeprefix("w:"))
            waiting += ["o:error-codes", "o:terms", "p:locate-ps5:0", "p:locate-ps5:1"]
        self.assertIn("s:locate-ps5:0:0", seen)
        self.assertIn("i:error-codes:1:0", seen)

    def test_steps(self):
        text = view_text(guides.build("s:locate-ps5:0:1"))
        self.assertIn("**1.** Open **Settings**.\n**2.** Select the PS5.", text)
        card = guides.build("s:locate-ps5:0:1")
        self.assertIn(f"🧄 GarlicBot · Powered by the [Wiki]({config.WIKI_URL}/locate-ps5/)", view_text(card))
        self.assertEqual(view_links(card), [])
        self.assertIn("**3.** Enter", view_text(guides.build("s:locate-ps5:0:99")))  # the page got shorter
        for gone in ("o:nothing", "s:locate-ps5:7:0", "p:locate-ps5:9", "x", "s:locate-ps5", "o", "", "l:terms"):
            self.assertIsNone(guides.build(gone), gone)

    def test_label_beside_a_link(self):
        self.assertEqual(guides.guides()["terms"].intro, "[Open](https://garlicsaves.com/decrypt) · Sign-in required")

    async def test_looking_up_a_code(self):
        button = next(item for item in ids(guides.build("o:error-codes")) if item.endswith(":q"))
        item = event(custom_id=button)
        item.response.send_modal = AsyncMock()
        await guides.pressed(item)
        item.response.send_modal.assert_awaited_once()
        form = item.response.send_modal.await_args.args[0]
        for typed, title in (("CE-107113-3", "Code"), ("0x11", None), ("nonsense", None)):
            form.text = SimpleNamespace(value=f" {typed} ")
            item = event()
            with patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([], "garlicsaves"))) as reply:
                await form.on_submit(item)
            self.assertEqual(reply.await_count, int(title is not None), typed)
        self.assertIn("I found nothing about", sent_text(item.response.send_message))

    async def test_searching_from_the_menu(self):
        button = next(item for item in ids(guides.build("m")) if item.endswith(":f"))
        item = event(custom_id=button)
        item.response.send_modal = AsyncMock()
        await guides.pressed(item)
        form = item.response.send_modal.await_args.args[0]
        form.text = SimpleNamespace(value="the ps5 is not found")
        item = event()
        await form.on_submit(item)
        self.assertIn("Turn off the VPN", said(item.response.send_message))

    async def test_codes_are_suggested(self):
        with patch.object(guides.playstation_errors, "suggestions", AsyncMock(return_value=[])), \
                patch.object(guides.app_commands, "Choice", lambda name, value: SimpleNamespace(name=name, value=value)):
            for typed, value in (("ce-107113-3", "CE-107113-3"), ("I get CE-107113-3 on upload", "CE-107113-3"), ("gt-auth-001", "GT-AUTH-001")):
                self.assertEqual((await guides.suggest(event(), typed))[0].value, value)
            self.assertEqual((await guides.suggest(event(), "0x11"))[0].value, "=e:0x11")

    async def test_gt_codes(self):
        store = DiagnosticStore(overrides_path=Path("/nowhere/overrides.json"))
        with patch.object(guides, "_gt_codes", store), \
                patch.object(guides.app_commands, "Choice", lambda name, value: SimpleNamespace(name=name, value=value)):
            options = await guides.suggest(event(), "gt-auth")
            self.assertEqual((options[0].value, options[0].name), ("GT-AUTH-001", "🔎 GT-AUTH-001 · Authorization revoked"))
            item = event()
            await guides.run(item, "gt-auth-001")
        self.assertIn("Authorization revoked", said(item.followup.send))

    async def test_code_card(self):
        result = {"code": "CE-1-0", "hex": "0x809F000F", "sce": "SCE_SAVE_DATA_ERROR_BROKEN", "desc": "", "platform": "ps5"}
        page = PAGE.replace("<td>In use</td>", "<td>In use *</td><td>Close the <b>game</b>.</td>").replace("CE-1-0", "CE-107101-0")
        search = AsyncMock(return_value=([result], "garlicsaves"))
        with patch.object(wiki, "_topics", wiki.parse(page)), patch.object(guides.playstation_errors, "search", search):
            for helper in (True, False):
                item = event(helper=helper)
                await guides.run(item, "ce-107101-0")
                text = said(item.followup.send)
                for part in ("CE-107101-0", "In use\n", "Close the game.", "SCE_SAVE_DATA_ERROR_BROKEN"):
                    self.assertIn(part, text)
                self.assertEqual(len(item.followup.send.await_args.kwargs["files"]), 1)
                self.assertEqual(":x:e:CE-107101-0" in str(ids(sent_view(item.followup.send))), helper)
            item = event(helper=True, custom_id=f"{guides.PREFIX}9:u:e:CE-107101-0", values=[str(MEMBER.id)])
            await guides.pressed(item)
            self.assertIn(f"<@{MEMBER.id}>", sent_text(item.channel.send))
            self.assertIn("In use", said(item.channel.send))
            self.assertEqual(ids(sent_view(item.channel.send)), [])
            with patch.object(guides.pictures, "draw", AsyncMock(return_value=None)):
                view, files = await guides.make("e:CE-107101-0")
            self.assertEqual(files, [])
            self.assertIn("**What to do**\nClose the **game**.", view_text(view))
            for code in ("NW-102254-4", "CE-120064-3", "GT-NOPE-999"):
                view, files = await guides.make(f"e:{code}", helper=True)
                self.assertEqual(len(files), 1, code)
            search.return_value = ([], "garlicsaves")
            view, _ = await guides.make("e:CE-999999-9", helper=True)
            self.assertEqual(ids(view), [])

    async def test_links_are_buttons(self):
        view, _ = await guides.make("s:locate-ps5:0:0")
        link = next(item for item in ids(view) if ":g:" in item)
        self.assertIn("g:terms|s:locate-ps5:0:0", link)
        item = event(custom_id=link)
        await guides.pressed(item)
        opened = sent_view(item.response.edit_message)
        self.assertIn("Key terms", said(item.response.edit_message))
        self.assertIn("https://garlicsaves.com/decrypt", view_links(opened))
        back = next(found for found in ids(opened) if found.endswith("8:s:locate-ps5:0:0"))
        item = event(custom_id=back)
        await guides.pressed(item)
        self.assertIn("1. Open Settings", said(item.response.edit_message))

    async def test_the_way_back_is_kept(self):
        async def press(view, label):
            button = next(item for item in _walk_items(view.children) if getattr(item, "label", "") == label)
            item = event(custom_id=button.custom_id)
            await guides.pressed(item)
            return sent_view(item.response.edit_message if item.response.edit_message.await_count else item.edit_original_response)
        page = PAGE.replace("<td>In use</td>", '<td>In use</td><td>See <a href="#locate-ps5">pairing</a>.</td>').replace("CE-1-0", "CE-107101-0")
        with patch.object(wiki, "_topics", wiki.parse(page)), patch.object(guides, "PRESSES", 99), \
                patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([], "offline"))):
            view, _ = await guides.make("e:CE-107101-0", helper=True)
            view = await press(view, "Find and pair the PS5")
            view = await press(view, "Start")
            view = await press(view, "Key terms")  # a second guide
            view = await press(view, "Go back")
            view = await press(view, "Something went wrong")
            values = [option.value for item in _walk_items(view.children) for option in getattr(item, "options", None) or ()]
            self.assertTrue(values and all(value.endswith("|e:CE-107101-0") for value in values))
            view = await press(view, "Go back")
            self.assertNotIn("CE-107101-0\n", str(ids(view)))
            view = await press(view, "Go back")
            view = await press(view, "Go back")
            self.assertIn("g:locate-ps5|e:CE-107101-0", str(ids(view)))  # the error again
        self.assertEqual(guides._with_way("s:a:0:0", "|".join(["p:some-long-page:10:0:10"] * 5)).count("|"), 2)

    async def test_a_code_has_a_button_for_its_solution(self):
        page = PAGE.replace("<td>In use</td>", '<td>In use</td><td>See <a href="#locate-ps5">pairing</a>.</td>').replace("CE-1-0", "CE-107101-0")
        with patch.object(wiki, "_topics", wiki.parse(page)), \
                patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([], "offline"))):
            view, _ = await guides.make("e:CE-107101-0")
            self.assertIn("g:locate-ps5|e:CE-107101-0", str(ids(view)))
            view, _ = await guides.make("e:NW-999999-1")  # no advice on the wiki: the steps for the network
            self.assertIn("g:locate-ps5|e:NW-999999-1", str(ids(view)))
            view, _ = await guides.make("e:CE-107101-0", shared=True, member=MEMBER)
            self.assertTrue(all(f"@{MEMBER.id}" in item for item in ids(view)))
            self.assertIn("get your own copy", view_text(view))

    async def test_every_wiki_card_has_the_footer(self):
        cards = [(await guides.make(target))[0] for target in ("m", "o:locate-ps5", "e:CE-120064-3")]
        for view in (*cards, guides._note("Title", "Text"), guides._member_card("o:terms"), guides.menu_card(missing="x")):
            self.assertEqual(view_text(view).count("GarlicBot · Powered by the [Wiki]("), 1)
            self.assertEqual(view_text(with_footer(view)).count("GarlicBot"), 1)

    def test_notes_and_columns(self):
        page = PAGE.replace("<li>Press Connect.</li></ol>", "<li>Press Connect.</li></ol><p>Use one of both.</p>").replace(
            "<th>Meaning</th></tr>", "<th>Meaning</th><th>Since</th></tr><tr><td>A</td><td>B</td><td>2026</td></tr>")
        with patch.object(wiki, "_topics", wiki.parse(page)):
            self.assertIn("Use one of both.", view_text(guides.build("s:locate-ps5:1:0")))
            self.assertIn("- **A** · B · Since: 2026", guides.guides()["error-codes"].other[1].text)

    async def test_the_error_command_has_the_same_card(self):
        from garlicbot import bot
        command = getattr(bot.error_command, "callback", bot.error_command)
        for code, known in (("ce-120064-3 ", True), ("hello", False), ("my CE-120064-3", False)):
            item = event()
            item.response.is_done = lambda: False
            await command(item, code)
            if known:
                self.assertIn("There is nothing to transfer", said(item.response.send_message))
                self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
                self.assertNotIn(":x:", str(ids(sent_view(item.response.send_message))))
                self.assertNotIn("Powered by", sent_text(item.response.send_message))  # only on the cards of /wiki
            else:
                item.response.defer.assert_not_awaited()
                self.assertIn("Not an error code", sent_text(item.response.send_message))

    async def test_the_error_command_suggests_codes(self):
        found = AsyncMock(return_value=[("CE-107113-3", "Save data: broken")])
        with patch.object(guides.playstation_errors, "suggestions", found), \
                patch.object(guides.app_commands, "Choice", lambda name, value: SimpleNamespace(name=name, value=value)):
            self.assertEqual([option.value for option in await guides.suggest_codes(event(), "ce-107")], ["CE-107113-3"])
            self.assertEqual([option.value for option in await guides.suggest_codes(event(), "")], ["CE-1-0", "CE-2-5", "0x11", "0x12"])
            self.assertEqual((await guides.suggest_codes(event(), "0x11"))[0].value, "0x11")
            self.assertEqual(await guides.suggest_codes(event(), "hello there"), [])
        for text, code in (("0X11", "0x11"), (" ce-107113-3", "CE-107113-3"), ("gt-auth-001", "GT-AUTH-001"), ("0x13", ""), ("a CE-107113-3", "")):
            self.assertEqual(guides.exact_code(text), code)

    async def test_helpers_can_send_the_answer_of_error(self):
        from garlicbot import bot
        command = getattr(bot.error_command, "callback", bot.error_command)
        item = event(helper=True)
        await command(item, "CE-120064-3")
        button = next(found for found in ids(sent_view(item.response.send_message)) if ":x:" in found)
        item = event(helper=True, custom_id=button)
        await guides.pressed(item)
        self.assertIn("There is nothing to transfer", said(item.channel.send))

    async def test_unknown_codes_stay_private(self):
        from garlicbot import bot
        command = getattr(bot.error_command, "callback", bot.error_command)
        item = event()
        with patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([], "garlicsaves"))):
            await command(item, "SCE_WHATEVER_I_WANT_TO_SAY")
        self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])

    async def test_hostile_input(self):
        for topic in ("=e:[click](https://evil.example)", "=e:" + "A" * 480, "=x:o:terms", "=w:o:terms", "=o:terms|" + "junk" * 100, "=" * 400,
                      "=s:locate-ps5:" + "9" * 300 + ":0", "=p:locate-ps5:\u0663", "[" * 490, "=m|m", "=u:", "=|", "=e:|", "@everyone <@1>"):
            item = event(helper=True)
            await guides.run(item, topic)
            view = sent_view(item.response.send_message)
            self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
            self.assertTrue(all(len(found) <= 100 for found in ids(view)), topic)
            self.assertNotIn("evil.example", str(view_links(view)))
        evil = {"code": "CE-1`", "hex": "`[a](https://evil.example)`", "sce": "S`[b](https://evil.example)",
                "desc": "[free](https://evil.example) @everyone `x`", "platform": "ps5[c](https://evil.example)"}
        with patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([evil], "garlicsaves"))):
            for picture in (b"", None):
                with patch.object(guides.pictures, "draw", AsyncMock(return_value=picture or None)):
                    view, _ = await guides.make("e:CE-555555-5", helper=True)
                self.assertEqual([link for link in view_links(view) if "evil" in link], [])
                self.assertEqual([label for label, _ in guides.LINK_RE.findall(view_text(view))], ["Wiki"])

    def test_strange_text_is_fast(self):
        started = time.perf_counter()
        for text in ("[" * 20000, "\\[" * 9000, "[a" * 9000, "[x](https://" * 3000, "**" * 9000):
            guides.plain(text)
            guides.LINK_RE.findall(text)
        self.assertLess(time.perf_counter() - started, 3)
        with self.assertRaises(ValueError):
            guides.pictures.paint([("text", "a" * 100000)])

    async def test_suggestions_when_the_site_has_problems(self):
        errors = guides.playstation_errors

        class Answer:
            status, body, asked = 200, None, 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def json(self, **_):
                if isinstance(Answer.body, Exception):
                    raise Answer.body
                return Answer.body

            def get(self, *_, **__):
                Answer.asked += 1
                return self
        with patch.object(errors.aiohttp, "ClientSession", Answer), patch.object(errors.log, "warning"):
            for status, body in ((500, {}), (429, {}), (200, ValueError("HTML")), (200, None), (200, []), (200, {"results": "x"}),
                                 (200, {"results": [None, 5, {"code": None}]})):
                Answer.status, Answer.body = status, body
                with patch.object(errors, "_suggested", {}), patch.object(errors, "_suggest_pause", 0.0), patch.object(errors, "_suggest_times", []):
                    self.assertEqual(await errors.suggestions("CE-1"), [], (status, body))
                    asked = Answer.asked
                    await errors.suggestions("CE-2")
                    if status != 200:
                        self.assertEqual(Answer.asked, asked)  # a pause after a refusal
            Answer.status, Answer.body = 200, {"results": []}
            with patch.object(errors, "_suggested", {}), patch.object(errors, "_suggest_times", []), patch.object(errors, "_suggest_pause", 0.0):
                asked = Answer.asked
                for number in range(100):
                    await errors.suggestions(f"CE-{number}")
                self.assertEqual(Answer.asked - asked, errors.SUGGEST_PER_MINUTE)

    async def test_codes_while_typing(self):
        found = AsyncMock(return_value=[("CE-1-0", "twice"), ("CE-100000-1", "From the site")])
        with patch.object(guides.playstation_errors, "suggestions", found), \
                patch.object(guides.app_commands, "Choice", lambda name, value: SimpleNamespace(name=name, value=value)):
            names = [option.name for option in await guides.suggest(event(), "ce")]
            self.assertEqual(names[:3], ["🔎 CE-1-0 · In use", "🔎 CE-2-5 · In use", "🔎 CE-100000-1 · From the site"])
            found.assert_awaited_with("CE-")
            self.assertEqual([option.name for option in await guides.suggest(event(), "0x1")][0], "🔎 0x11 · The PS5 is asleep")
            found.reset_mock()
            await guides.suggest(event(), "ps5")
            found.assert_not_awaited()
        for typed, start in (("ce", "CE-"), ("ce107", "CE-107"), ("CE-107113-", "CE-107113-"), ("107113", "107113"), ("sce_save", "SCE_SAVE"),
                             ("0x809f", "0x809F"), ("ps5", ""), ("pair", ""), ("resign", ""), ("2024 save", "")):
            self.assertEqual(guides.playstation_errors.code_start(typed), start, typed)

    async def test_codes_from_the_site(self):
        rows = [{"code": "CE-107113-3", "hex": "0x809F000F", "sce": "SCE_SAVE_DATA_ERROR_BROKEN", "desc": "", "platform": "ps5"},
                {"code": "NP-107110-1", "hex": "", "sce": "", "desc": "Other", "platform": "ps4"}, "bad"]

        class Answer:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def json(self, **_):
                return {"results": rows}

            def get(self, *_, **__):
                return self
        errors = guides.playstation_errors
        with patch.object(errors, "_suggested", {}), patch.object(errors.aiohttp, "ClientSession", Answer):
            self.assertEqual(await errors.suggestions("CE-1071"), [("CE-107113-3", "Save data: broken")])
            self.assertEqual(await errors.suggestions("0x809F"), [("0x809F000F", "Save data: broken")])
            self.assertEqual([code for code, _ in await errors.suggestions("10711")], ["CE-107113-3", "NP-107110-1"])

    def test_short_words(self):
        self.assertFalse(guides._has("The upload succeeded", "ce"))
        self.assertTrue(guides._has("No VPN please", "vpn"))

    def test_other_forms_open_the_page(self):
        with patch.object(wiki, "_topics", wiki.parse(PAGE.replace("error-codes", "account-id"))):
            self.assertEqual(view_links(guides.build("o:account-id")), [f"{config.WIKI_URL}/account-id/"])

    def test_go_back_goes_where_you_were(self):
        def back(target, label="Go back"):
            return next(item.custom_id[len(guides.PREFIX) + 2:]
                        for item in _walk_items(guides.build(target).children) if getattr(item, "label", "") == label)
        self.assertEqual(back("s:locate-ps5:0:1", "Something went wrong"), "l:locate-ps5:0:0")
        self.assertEqual(back("l:locate-ps5:0:1"), "s:locate-ps5:0:1")
        self.assertEqual(back("p:locate-ps5:1:0:1"), "l:locate-ps5:0:1")
        self.assertEqual(back("p:locate-ps5:1:0:1", "Back to the steps"), "s:locate-ps5:0:1")
        self.assertEqual(back("c:locate-ps5:0"), "s:locate-ps5:0:2")
        self.assertEqual(back("l:locate-ps5"), "o:locate-ps5")
        self.assertEqual(back("l:locate-ps5:9:9"), "o:locate-ps5")  # that way is gone
        self.assertEqual(back("c:locate-ps5"), "o:locate-ps5")

    def test_finding(self):
        for text, target in (("pair", "o:locate-ps5"), ("Find and pair the PS5", "o:locate-ps5"), ("the ps5 is not found", "p:locate-ps5:0"),
                             ("Discover and select a console first", "p:locate-ps5:1"), ("ps5 not found", "p:locate-ps5:0"),
                             ("the ps5 is asleep", "i:error-codes:1:0"), ("key terms", "o:terms"), ("0x11", "i:error-codes:1:0")):
            self.assertEqual(guides.find(text)[0][0], target, text)
        self.assertEqual(guides.find("zzz"), [])

    async def test_private_by_default(self):
        item = event()
        await guides.run(item, "pair")
        self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
        self.assertNotIn("x:", " ".join(ids(sent_view(item.response.send_message))))
        item = event()
        await guides.run(item, "zzz **x**")
        self.assertIn("I found nothing about", sent_text(item.response.send_message))

    async def test_suggestions_start_with_all_guides(self):
        with patch.object(guides.app_commands, "Choice", lambda name, value: SimpleNamespace(name=name, value=value)):
            options = await guides.suggest(event(), "")
        self.assertEqual([option.value for option in options[:2]], ["=m", "=o:locate-ps5"])
        item = event()
        await guides.run(item, "=m")
        self.assertIn("Pick a guide", sent_text(item.response.send_message))

    async def test_only_helpers_have_the_buttons(self):
        for helper in (True, False):
            item = event(helper=helper)
            await guides.run(item, "pair")
            self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
            self.assertEqual(":x:" in str(ids(sent_view(item.response.send_message))), helper)
        for kind in "xwu":  # an old card, after the role is gone
            item = event(custom_id=f"{guides.PREFIX}9:{kind}:o:locate-ps5", values=[str(MEMBER.id)])
            await guides.pressed(item)
            item.channel.send.assert_not_awaited()
            self.assertIn("Only helpers", sent_text(item.response.send_message))

    async def test_show_to_everyone(self):
        item = event(helper=True, custom_id=f"{guides.PREFIX}9:x:o:locate-ps5")
        await guides.pressed(item)
        self.assertIn("get your own copy", sent_text(item.channel.send))
        self.assertIn("Sent by <@1>", sent_text(item.channel.send))
        item = event(helper=True, custom_id=f"{guides.PREFIX}9:x:o:locate-ps5")
        await guides.pressed(item)
        item.channel.send.assert_not_awaited()
        self.assertIn("10 seconds", sent_text(item.followup.send))

    async def test_picking_a_member(self):
        item = event(helper=True, custom_id=f"{guides.PREFIX}9:w:o:locate-ps5")
        await guides.pressed(item)
        self.assertIn(f"{guides.PREFIX}9:u:o:locate-ps5", ids(sent_view(item.response.edit_message)))
        for member_id in (1, 5, 404):  # themselves, a bot, somebody who left
            item = event(helper=True, custom_id=f"{guides.PREFIX}9:u:o:locate-ps5", values=[str(member_id)])
            await guides.pressed(item)
            item.channel.send.assert_not_awaited()
            self.assertIn("another member", sent_text(item.followup.send))

    async def test_a_public_card_opens_a_private_copy(self):
        button = f"{guides.PREFIX}0:s:locate-ps5:0:0"
        item = event(ephemeral=False, custom_id=button)
        self.assertTrue(guides.is_wiki_button(item))
        await guides.pressed(item)
        item.response.edit_message.assert_not_awaited()
        self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
        item = event(custom_id=button)
        await guides.pressed(item)
        item.response.send_message.assert_not_awaited()
        self.assertIn("1. Open Settings", said(item.response.edit_message))
        self.assertEqual([file.filename for file in item.response.edit_message.await_args.kwargs["attachments"]], [guides.pictures.NAME])
        item = event(custom_id=f"{guides.SELECT_ID}:0", values=["p:locate-ps5:0"])
        await guides.pressed(item)
        self.assertIn("Turn off the VPN", said(item.response.edit_message))

    def test_long_guides_have_more_screens(self):
        steps = "".join(f"<li>{'Word ' * 30}{number}</li>" for number in range(1, 13))
        with patch.object(wiki, "_topics", wiki.parse(PAGE.replace("<li>Open <b>Settings</b>.</li>", steps))):
            guide = guides.guides()["locate-ps5"]
            starts = guides._groups(guide.ways[0].steps)
            self.assertGreater(len(starts), 2)
            self.assertIn(f"1-{starts[1]} of 14", view_text(guides.build("s:locate-ps5:0:0")))
            for start in starts:
                guides.pictures.paint(guides.build(f"s:locate-ps5:0:{start}").drawn)

    def test_every_card_can_be_drawn(self):
        for target in ("o:locate-ps5", "s:locate-ps5:0:0", "c:locate-ps5:0", "l:locate-ps5", "p:locate-ps5:0", "p:locate-ps5:1",
                       "i:error-codes:1:0", "o:terms"):
            self.assertTrue(guides.pictures.paint(guides.build(target).drawn).startswith(b"\x89PNG"), target)
        guides.pictures.paint([("text", "x" * 300 + " **open `code [link](https://a.b) 🧄"), ("text", ""), ("steps", 1, [""])])

    async def test_text_without_a_picture(self):
        with patch.object(guides.pictures, "paint", side_effect=OSError("no font")), patch.object(guides.pictures, "_kept", guides.pictures.OrderedDict()), \
                patch.object(guides.pictures.log, "warning"):
            view, files = await guides.make("s:locate-ps5:0:0")
        self.assertEqual(files, [])
        self.assertIn("**1.** Open", view_text(view))

    async def test_going_back_to_the_shared_card_closes_the_copy(self):
        view, _ = await guides.make("o:locate-ps5", shared=True)
        start = next(item for item in ids(view) if ":s:" in item)
        item = event(ephemeral=False, custom_id=start)
        await guides.pressed(item)
        self.assertTrue(item.response.send_message.await_args.kwargs["ephemeral"])
        back = next(found for found in ids(sent_view(item.response.send_message)) if ":o:" in found)
        item = event(custom_id=back)
        await guides.pressed(item)
        item.delete_original_response.assert_awaited_once()
        item.response.edit_message.assert_not_awaited()
        item = event(custom_id=f"{guides.PREFIX}4:o:locate-ps5")  # an ordinary private card stays
        await guides.pressed(item)
        item.delete_original_response.assert_not_awaited()
        item.response.edit_message.assert_awaited_once()

    def test_a_long_list_has_screens(self):
        rows = "".join(f"<tr><td><code>CE-{number}-1</code></td><td>{'Meaning ' * 12}</td></tr>" for number in range(10000, 10030))
        with patch.object(wiki, "_topics", wiki.parse(PAGE.replace("</table>", rows + "</table>"))):
            text, number = "", 0
            while f"{number + 1} of" in (page := view_text(guides.build(f"i:error-codes:1:{number}"))) and f"CE-{10029}-1" not in page:
                text, number = text + page, number + 1
            text += page
            self.assertTrue(all(f"CE-{code}-1" in text for code in range(10000, 10030)))
            self.assertGreater(number, 1)

    async def test_codes_have_the_error_card(self):
        for code in ("CE-107750-0", "I get NW-102264-4 when I pair"):
            item = event()
            with patch.object(guides.playstation_errors, "search", AsyncMock(return_value=([], "garlicsaves"))) as reply:
                await guides.run(item, code)
            reply.assert_awaited_once()
            self.assertTrue(item.followup.send.await_args.kwargs["ephemeral"])

    def test_who_is_a_helper(self):
        def member(*names, staff=False):
            return SimpleNamespace(roles=[SimpleNamespace(id=5, name=name) for name in names],
                                   guild_permissions=SimpleNamespace(administrator=staff, manage_messages=staff))
        for name in ("Helper", "Trial helpers", "🧄 HELPER", "𝐇𝐞𝐥𝐩𝐞𝐫", "Mod", "🛡️ Mod", "🛡️Mod", "Head Mod", "👑 Admin", "Admins", "Moderator", "🧪 Tester", "💻Developer", "🧄・Helper"):
            self.assertTrue(guides.may_show_guides(member("Member", name)), name)
        for other in (member(), member("Help", "Priority"), member("Modded Outfits", "Moderated")):
            self.assertFalse(guides.may_show_guides(other))
        self.assertTrue(guides.may_show_guides(member("Owner", staff=True)))

    def test_limits_for_showing(self):
        def refused(user_id, guide, member_id=0, channel=9, write=True):
            return guides._refused(SimpleNamespace(
                user=SimpleNamespace(id=user_id), channel=SimpleNamespace(id=channel),
                permissions=SimpleNamespace(send_messages=write, send_messages_in_threads=write)),
                guide, SimpleNamespace(id=member_id) if member_id else None)
        with patch.object(guides.time, "monotonic", return_value=1000.0) as clock:
            self.assertIn("can't write", refused(1, "o:a", write=False))
            self.assertEqual(refused(1, "o:a", 50), "")
            self.assertIn("10 seconds", refused(1, "o:b"))
            self.assertIn("This member", refused(2, "o:b", 50, channel=8))
            self.assertEqual(refused(2, "s:b:0:0"), "")
            self.assertEqual(refused(3, "o:b"), "")
            self.assertIn("few guides", refused(4, "o:c"))
            self.assertEqual(refused(4, "o:c", channel=8), "")
            clock.return_value = 1061.0
            self.assertIn("sent here", refused(5, "o:b"))
            self.assertEqual(refused(5, "o:d"), "")
            clock.return_value = 2000.0
            self.assertEqual(refused(1, "o:a", 50), "")

    async def test_a_card_for_one_member_is_only_for_them(self):
        member = MEMBER
        item = event(helper=True, custom_id=f"{guides.PREFIX}9:u:o:locate-ps5", values=[str(member.id)])
        await guides.pressed(item)
        self.assertIn(f"<@{member.id}>, this should", sent_text(item.channel.send))
        self.assertEqual(item.channel.send.await_args.kwargs["allowed_mentions"].users, [member])
        item.edit_original_response.assert_awaited_once()
        buttons = ids(sent_view(item.channel.send))
        self.assertTrue(buttons and all(len(button) <= 100 and f"@{member.id}" in button for button in buttons))
        start = next(button for button in buttons if ":s:" in button)
        item = event(ephemeral=False, custom_id=start, user_id=2, helper=True)
        await guides.pressed(item)
        self.assertIn("for someone else", sent_text(item.response.send_message))
        item = event(ephemeral=False, custom_id=start, user_id=member.id)
        await guides.pressed(item)
        self.assertIn("1. Open Settings", said(item.response.send_message))
        self.assertFalse(any("@" in button for button in ids(sent_view(item.response.send_message))))

    async def test_too_many_presses(self):
        for count in range(guides.PRESSES + 5):
            item = event(custom_id=f"{guides.PREFIX}0:s:locate-ps5:0:0")
            await guides.pressed(item)
            self.assertEqual(item.response.edit_message.await_count, int(count < guides.PRESSES))
            self.assertEqual(item.response.send_message.await_count, int(count == guides.PRESSES))

    async def test_wiki_not_loaded(self):
        with patch.object(wiki, "_topics", ()):
            item = event()
            await guides.run(item, "pair")
            self.assertIn("still loading", sent_text(item.response.send_message))


if __name__ == "__main__":
    unittest.main()
