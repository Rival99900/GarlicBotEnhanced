import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from fakes import bot_user, sent_view
from fakes import message as fake_message
from garlicbot import autoresponse, chat, playstation_errors, tickets
from garlicbot import bot as garlicbot
from garlicbot.gt_diagnostics import DiagnosticStore
from garlicbot.gt_discord import ErrorEditor, register_gt_diagnostics, response_text
from garlicbot.ui import view_color, view_links, view_text


class DiscordTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.overrides = Path(directory.name) / "overrides.json"
        env = patch.dict(os.environ, {
            "GT_DIAGNOSTICS_OWNER_IDS": "12345",
            "GT_DIAGNOSTICS_OVERRIDES": str(self.overrides),
        })
        env.start()
        self.addCleanup(env.stop)
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        self.store = register_gt_diagnostics(self.bot)

    def command(self, name):
        return self.bot.tree.get_command(name).callback

    def interaction(self, user_id=12345, administrator=False):
        return SimpleNamespace(
            user=SimpleNamespace(id=user_id, guild_permissions=discord.Permissions(
                administrator=administrator)),
            guild=SimpleNamespace(owner_id=user_id),
            response=SimpleNamespace(send_message=AsyncMock()),
        )

    def message(self, content, reference=None, mention=True):
        return fake_message(content, user=self.user, reference=reference, mention=mention)

    async def asyncSetUp(self):
        self.user = bot_user()
        for target, name, value in (
            (garlicbot, "gt_diagnostics", self.store),
            (tickets, "close_from_message", AsyncMock(return_value=False)),
            (tickets, "follow_ticket", AsyncMock(return_value=False)),
            (tickets, "open_ticket", AsyncMock(return_value=False)),
            (garlicbot, "_mention_cooldowns", {}),
            (autoresponse, "_codes", {}),
            (autoresponse, "CODES_AT_ONCE", 1000),  # these tests send every code; see test_flood
            (chat, "reply", AsyncMock()),
        ):
            replacement = patch.object(target, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        replacement = patch.object(garlicbot.bot._connection, "user", self.user)
        replacement.start()
        self.addCleanup(replacement.stop)

    async def test_every_code_routes_through_live_bot_handler(self):
        for code in self.store.list_codes():
            with self.subTest(code=code):
                message = self.message(f"<@222> What does {code.lower()} mean?")
                await garlicbot.on_message(message)
                view = message.reply.await_args.kwargs["view"]
                entry = self.store.get(code)
                container = view.children[0]
                self.assertEqual(container.children[0].content, f"**{code} - {discord.utils.escape_markdown(entry['title'])}**")
                self.assertEqual(view_color(view), 0xED4245 if entry["severity"] == "ERROR" else 0xFEE75C)
                self.assertEqual(container.children[1].content, discord.utils.escape_markdown(response_text(entry)))
                self.assertEqual(len(container.children), 3)  # and the footer
        chat.reply.assert_not_awaited()

    async def test_mention_only_reply_resolves_error(self):
        reference = SimpleNamespace(resolved=SimpleNamespace(content="GT-JB-003"))
        message = self.message("<@222>", reference)
        await garlicbot.on_message(message)
        self.assertIn("GT-JB-003", message.reply.await_args.kwargs["view"].children[0].children[0].content)
        tickets.follow_ticket.assert_not_awaited()

    async def test_code_for_somebody_else_mentions_them(self):
        other = SimpleNamespace(id=333, bot=False, display_name="tyson", mention="<@333>")
        message = fake_message("<@222> help <@333> with GT-AUTH-001", user=bot_user())
        message.mentions.append(other)
        await garlicbot.on_message(message)
        message.reply.assert_not_awaited()
        self.assertIn("<@333>", view_text(sent_view(message.channel.send)))

    async def test_unresolved_reply_fetches_original(self):
        reference = SimpleNamespace(resolved=None, message_id=11, channel_id=10)
        message = self.message("<@222>", reference)
        message.channel.fetch_message.return_value = SimpleNamespace(content="GT-JB-003")
        await garlicbot.on_message(message)
        message.channel.fetch_message.assert_awaited_once_with(11)
        self.assertIn("GT-JB-003", message.reply.await_args.kwargs["view"].children[0].children[0].content)

    async def test_unknown_code_does_not_use_ai(self):
        message = self.message("<@222> GT-JB-002")
        await garlicbot.on_message(message)
        self.assertIn("Unknown code", view_text(sent_view(message.reply)))
        chat.reply.assert_not_awaited()

    async def test_unmentioned_codes_do_not_trigger_lookup(self):
        message = self.message("GT-JB-003", mention=False)
        with (
            patch("garlicbot.moderation.check", AsyncMock(return_value={})),
            patch("garlicbot.config.REACT_CHANCE", 0),
        ):
            await garlicbot.on_message(message)
        message.reply.assert_not_awaited()

    async def test_playstation_error_uses_existing_lookup(self):
        sample = {"code": "CE-30001-4", "platform": "ps4", "desc": "Sample PlayStation error"}
        message = self.message("<@222> ce-30001-4")
        # GarlicSaves unreachable: the local list answers instead.
        with patch.object(playstation_errors, "_database", lambda: (sample,)), \
                patch.object(playstation_errors, "remote_search", AsyncMock(return_value=None)):
            await garlicbot.on_message(message)
            await asyncio.gather(*garlicbot._background)
        self.assertIn("Sample PlayStation error", view_text(sent_view(message.reply)))
        self.assertIn("From the local error list", view_text(sent_view(message.reply)))
        self.assertIn("https://garlicsaves.com/tools/error-lookup?q=CE-30001-4&platform=all", view_links(sent_view(message.reply)))

    async def test_dm_lookup_matches_public(self):
        dm = self.message("GT-AUTH-001", mention=False)
        dm.guild = None
        await garlicbot.on_message(dm)
        public = self.message("<@222> GT-AUTH-001")
        await garlicbot.on_message(public)
        self.assertEqual(dm.reply.await_args.kwargs["view"].to_components(),
                         public.reply.await_args.kwargs["view"].to_components())

    async def test_editor_authorization_and_atomic_save(self):
        interaction = self.interaction()
        interaction.guild = None
        interaction.response.edit_message = AsyncMock()
        interaction.followup = SimpleNamespace(send=AsyncMock())
        await self.command("gt_errors")(interaction)
        editor = interaction.response.send_message.await_args.kwargs["view"]
        self.assertIsInstance(editor, ErrorEditor)
        self.assertTrue(await editor.interaction_check(interaction))
        original = self.store.get(editor.code)
        self.store.edit(editor.code, "recovery", "Legacy recovery")
        self.assertIn("Legacy recovery", response_text(self.store.get(editor.code)))
        current = self.store.get(editor.code)
        draft = {**current, "title": "Edited", "description": "New response"}
        preview = ErrorEditor(self.store, 12345, editor.code, draft, current)
        await preview.test(interaction)
        self.assertEqual(self.store.get(editor.code), current)
        await preview.save(interaction)
        self.assertEqual(response_text(self.store.get(editor.code)), "New response")
        self.assertEqual(DiagnosticStore(overrides_path=self.overrides).get(editor.code),
                         self.store.get(editor.code))
        self.store.reset(editor.code)
        self.assertEqual(self.store.get(editor.code), original)

    async def test_editor_denies_unauthorized_and_guild_interactions(self):
        editor = ErrorEditor(self.store, 12345, "GT-AUTH-001")
        for actor, guild in ((999, None), (12345, object())):
            interaction = self.interaction(user_id=actor, administrator=True)
            interaction.guild = guild
            self.assertFalse(await editor.interaction_check(interaction))
            await self.command("gt_errors")(interaction)
            self.assertIn("not authorized", view_text(sent_view(interaction.response.send_message)))
        self.assertFalse(self.overrides.exists())

    async def test_custom_draft_and_public_lookup(self):
        interaction = self.interaction()
        interaction.guild = None
        interaction.response.edit_message = AsyncMock()
        interaction.followup = SimpleNamespace(send=AsyncMock())
        code = "GT-TEST-001"
        draft = {"code": code, "title": "Example", "description": "Guidance", "severity": "WARNING"}
        editor = ErrorEditor(self.store, 12345, code, draft)
        await editor.test(interaction)
        self.assertIsNone(self.store.get(code))
        await editor.save(interaction)
        message = self.message(f"<@222> {code}")
        await garlicbot.on_message(message)
        self.assertIn(code, message.reply.await_args.kwargs["view"].children[0].children[0].content)
        self.store.delete(code)
        self.assertIsNone(self.store.get(code))

    async def test_editor_paginates_custom_codes(self):
        for i in range(20):
            self.store.add(f"GT-TEST-{i:03}", "Example", "Guidance", "ERROR")
        editor = ErrorEditor(self.store, 12345, "GT-TEST-019")
        self.assertEqual(editor.page, 1)
        self.assertLessEqual(len(editor.children[0].children[1].children[0].options), 25)

    async def test_mention_suppression_in_edited_display(self):
        self.store.edit("GT-AUTH-001", "troubleshooting", "@everyone <@123456789012345678> <@&321098765432109876>")
        message = self.message("<@222> GT-AUTH-001")
        await garlicbot.on_message(message)
        options = message.reply.await_args.kwargs
        self.assertTrue(options["mention_author"])
        self.assertEqual(options["allowed_mentions"].to_dict(), {"parse": [], "replied_user": True})
        self.assertNotIn("@everyone", options["view"].children[0].children[1].content)
        self.assertNotIn("<@123456789012345678>", options["view"].children[0].children[1].content)
        self.assertNotIn("<@&321098765432109876>", options["view"].children[0].children[1].content)

    async def test_only_one_dm_command_and_disabled_by_default(self):
        registered = self.bot.tree.get_commands()
        self.assertEqual({command.name for command in registered}, {
            "gt_errors",
        })
        for command in registered:
            self.assertEqual(command.allowed_contexts.to_array(), [1])
        with patch.dict(os.environ, {"GT_DIAGNOSTICS_OWNER_IDS": "invalid"}):
            other = commands.Bot(command_prefix="!", intents=discord.Intents.none())
            self.addAsyncCleanup(other.close)
            register_gt_diagnostics(other)
            self.assertEqual(other.tree.get_commands(), [])
