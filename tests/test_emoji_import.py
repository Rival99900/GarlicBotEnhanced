import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestServer

from garlicbot import emoji_import
from garlicbot.ui import view_text

ID = 100000000000000000


def token(number, animated=False, name="emoji"):
    return f"<{'a' if animated else ''}:{name}{number}:{ID + number}>"


def fake_guild(limit=50, emojis=(), create=None):
    async def create_emoji(*, name, image, reason):
        return SimpleNamespace(name=name, animated=image == b"gif", __str__=lambda self: name)

    return SimpleNamespace(id=1, name="test", emoji_limit=limit, emojis=list(emojis),
                           create_custom_emoji=create or AsyncMock(side_effect=create_emoji))


def fake_interaction(guild, member=True, app=True):
    return SimpleNamespace(
        guild=guild, user=SimpleNamespace(id=7),
        permissions=discord.Permissions(create_expressions=member),
        app_permissions=discord.Permissions(create_expressions=app),
        edit_original_response=AsyncMock(),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock()))


class ParseTests(unittest.TestCase):
    def test_every_accepted_form(self):
        found = emoji_import.parse(
            f"<:pepe:{ID}><a:dance:{ID + 1}> "
            f"[catjam](https://cdn.discordapp.com/emojis/{ID + 2}.gif?size=48) "
            f"https://cdn.discordapp.com/emojis/{ID + 3}.webp?size=48&animated=true&name=wow\n"
            f"<https://media.discordapp.net/emojis/{ID + 4}.webp?size=48>")
        self.assertEqual([(emoji.name, emoji.animated) for emoji in found.emojis],
                         [("pepe", False), ("dance", True), ("catjam", True), ("wow", True), ("emoji_0004", False)])
        self.assertEqual(found.skipped, [])

    def test_other_sites_and_text_are_ignored(self):
        found = emoji_import.parse(
            f"hello 😀 https://evil.example/emojis/{ID}.png https://cdn.discordapp.com.evil.example/emojis/{ID}.png "
            f"https://cdn.discordapp.com/attachments/1/2/a.png [x](https://cdn.discordapp.com/emojis/12.png)")
        self.assertEqual(found.emojis, [])
        self.assertIn("**6** items", found.skipped[0])

    def test_duplicates_names_and_limit(self):
        found = emoji_import.parse(f"<:pepe:{ID}> <:pepe:{ID}> <:pepe:{ID + 1}>")
        self.assertEqual([emoji.name for emoji in found.emojis], ["pepe", "pepe_2"])
        found = emoji_import.parse(" ".join(token(number) for number in range(60)))
        self.assertEqual(len(found.emojis), 50)
        self.assertIn("**10** over the limit of 50", found.skipped[0])

    def test_fifty_long_emojis_fit_in_one_option(self):
        self.assertLess(len(" ".join(f"<a:{'n' * 32}:{10 ** 19 + n}>" for n in range(50))), 6000)

    def test_server_limits(self):
        present = [SimpleNamespace(id=1, name="Emoji0", animated=False), SimpleNamespace(id=2, name="x", animated=True)]
        found = emoji_import.parse(" ".join([*(token(n) for n in range(5)), *(token(n, True) for n in range(10, 13))]))
        emoji_import.fit_to_server(found, fake_guild(limit=3, emojis=present))
        self.assertEqual([emoji.name for emoji in found.emojis], ["emoji1", "emoji2", "emoji10", "emoji11"])
        self.assertEqual(len(found.skipped), 3)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_images_come_from_the_cdn_with_fallbacks(self):
        async def image(request):
            number, size = int(request.match_info["id"]) - ID, int(request.query["size"])
            gif = request.match_info["type"] == "gif"
            if number == 3 or (number == 2 and gif):
                return web.json_response({}, status=415 if gif else 404)
            body = b"x" * (300 * 1024) if number == 1 and size > 64 else b"gif" if gif else b"png"
            return web.Response(body=body, content_type="image/gif" if gif else "image/png")

        app = web.Application()
        app.router.add_get(r"/{id:\d+}.{type}", image)
        async with TestServer(app) as server:
            with patch.object(emoji_import, "CDN", str(server.make_url("")).rstrip("/")):
                found = emoji_import.parse(" ".join((token(0), token(1, True), token(2, True), token(3))))
                await emoji_import.download_all(found)
        self.assertEqual([(emoji.name, emoji.animated, emoji.image) for emoji in found.emojis],
                         [("emoji0", False, b"png"), ("emoji1", True, b"gif"), ("emoji2", False, b"png")])
        self.assertIn("`emoji3`", found.skipped[0])


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def selection(self, static=2, animated=1):
        found = emoji_import.parse(" ".join([*(token(n) for n in range(static)),
                                             *(token(100 + n, True) for n in range(animated))]))
        for emoji in found.emojis:
            emoji.image = b"gif" if emoji.animated else b"png"
        return found

    async def test_permissions(self):
        for member, app, expected in ((False, True, "You can't add"), (True, False, "I can't add")):
            interaction = fake_interaction(fake_guild(), member, app)
            await emoji_import.start(interaction, token(1))
            sent = interaction.response.send_message.await_args.kwargs
            self.assertIn(expected, view_text(sent["view"]))
            self.assertTrue(sent["ephemeral"])

    async def test_nothing_usable(self):
        interaction = fake_interaction(fake_guild())
        await emoji_import.start(interaction, "😀 hello")
        self.assertIn("Nothing to add", view_text(interaction.response.send_message.await_args.kwargs["view"]))

    async def test_preview_tabs_and_pages(self):
        view = emoji_import.Preview(self.selection(25, 25), fake_guild())
        self.assertIn("Add 50 emojis?", view_text(view))
        self.assertIn("`:emoji0:`", view_text(view))
        self.assertLess(view.total_children_count, 40)
        interaction = fake_interaction(fake_guild())
        await view._turn(1)(interaction)
        await view._turn(1)(interaction)
        self.assertIn("`:emoji24:`", view_text(view))
        await view._show(True)(interaction)
        self.assertIn("`:emoji100:`", view_text(view))
        self.assertNotIn("`:emoji24:`", view_text(view))

    async def test_import(self):
        guild = fake_guild()
        interaction = fake_interaction(guild)
        await emoji_import.Preview(self.selection(), guild).confirm(interaction)
        self.assertEqual(guild.create_custom_emoji.await_count, 3)
        text = view_text(interaction.edit_original_response.await_args.kwargs["view"])
        self.assertIn("✅ 3 emojis added", text)
        self.assertIn("🖼️ Static", text)
        self.assertIn("✨ Animated", text)
        self.assertEqual(emoji_import._running, set())

    async def test_permission_is_checked_again_on_confirm(self):
        guild = fake_guild()
        interaction = fake_interaction(guild, member=False)
        await emoji_import.Preview(self.selection(), guild).confirm(interaction)
        guild.create_custom_emoji.assert_not_awaited()

    async def test_rate_limit_leaves_a_list_to_paste_again(self):
        async def create(*, name, image, reason):
            if name == "emoji1":
                await asyncio.sleep(10)
            return SimpleNamespace(name=name, animated=False)

        guild = fake_guild(create=AsyncMock(side_effect=create))
        interaction = fake_interaction(guild)
        with patch.object(emoji_import, "CREATE_TIMEOUT", 0.05):
            await emoji_import.Preview(self.selection(3, 0), guild).confirm(interaction)
        text = view_text(interaction.edit_original_response.await_args.kwargs["view"])
        self.assertIn("2 emojis left", text)
        self.assertIn(f"{token(1)} {token(2)}", text)

    async def test_full_server(self):
        error = discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), {"code": 30008, "message": "max"})
        guild = fake_guild(create=AsyncMock(side_effect=error))
        interaction = fake_interaction(guild)
        await emoji_import.Preview(self.selection(3, 0), guild).confirm(interaction)
        self.assertEqual(guild.create_custom_emoji.await_count, 1)
        self.assertIn("No emoji added", view_text(interaction.edit_original_response.await_args.kwargs["view"]))


if __name__ == "__main__":
    unittest.main()
