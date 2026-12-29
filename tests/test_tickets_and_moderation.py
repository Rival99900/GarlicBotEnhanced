import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from fakes import channel, sent_view
from fakes import message as fake_message
from garlicbot import config, moderation, tickets
from garlicbot.status import StatusResult
from garlicbot.ui import Colors, view_color, view_text


def member(member_id=111, staff=False, roles=1, name="tester"):
    fake = MagicMock(spec=discord.Member)
    fake.id = member_id
    fake.display_name = name
    fake.mention = f"<@{member_id}>"
    fake.roles = [object()] * roles
    fake.guild_permissions = discord.Permissions(manage_messages=staff)
    fake.send = AsyncMock()
    fake.timeout = AsyncMock()
    fake.ban = AsyncMock()
    fake.edit = AsyncMock()
    return fake


class TicketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        state = patch.object(config, "TICKET_STATE_FILE", Path(directory.name) / "tickets.json")
        state.start()
        self.addCleanup(state.stop)
        status = patch.object(tickets, "fetch_status", AsyncMock(return_value=StatusResult(False, 1.0)))
        status.start()
        self.addCleanup(status.stop)

    async def open(self, owner):
        thread = channel(name="triage-tester-9999", channel_id=500)
        thread.mention = "<#500>"
        help_channel = channel(name=config.HELP_CHANNEL)
        guild = SimpleNamespace(get_thread=lambda _id: None, text_channels=[])
        message = fake_message("my save won't decrypt", channel_obj=help_channel, author=owner, guild=guild,
                               mention=False)
        message.created_at = discord.utils.utcnow()
        message.create_thread = AsyncMock(return_value=thread)
        self.assertTrue(await tickets.open_ticket(message))
        return message, thread

    def test_controls_survive_restarts(self):
        controls = tickets.TicketControls()
        self.assertTrue(controls.is_persistent())
        ids = {item.custom_id for item in controls.walk_children() if hasattr(item, "custom_id")}
        self.assertEqual(ids, {tickets.CATEGORY_ID, tickets.CLOSE_ID})

    async def test_open_pick_category_by_text_then_details(self):
        owner = member()
        message, thread = await self.open(owner)
        view = sent_view(thread.send)
        self.assertIn("What do you need help with?", view_text(view))
        self.assertEqual(thread.send.await_args.kwargs["allowed_mentions"].users, [owner])
        self.assertIn("Ticket created", view_text(sent_view(message.reply)))

        reply = fake_message("decrypt", channel_obj=thread, author=owner, mention=False)
        self.assertTrue(await tickets.follow_ticket(reply))
        thread.edit.assert_awaited_with(name="ticket-save-error-tester-9999")
        self.assertIn("Please send the operation", view_text(sent_view(reply.reply)))

        details = fake_message("CE-34878-0 on resign", channel_obj=thread, author=owner, mention=False)
        self.assertTrue(await tickets.follow_ticket(details))
        triage = view_text(sent_view(thread.send))
        self.assertIn("Triage complete", triage)
        self.assertIn("CE-34878-0 on resign", triage)
        self.assertEqual(tickets.load_state()[str(owner.id)]["step"], "complete")

    async def test_unknown_reply_shows_the_menu_again(self):
        owner = member()
        _, thread = await self.open(owner)
        reply = fake_message("hmm", channel_obj=thread, author=owner, mention=False)
        await tickets.follow_ticket(reply)
        self.assertIsInstance(reply.reply.await_args.kwargs["view"], tickets.TicketControls)

    async def test_menu_choice_by_owner_and_refusal_for_others(self):
        owner = member()
        _, thread = await self.open(owner)
        stranger = SimpleNamespace(id=777, guild_permissions=discord.Permissions.none())
        interaction = SimpleNamespace(channel=thread, user=stranger,
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
        await tickets.choose_category_from_interaction(interaction, "2")
        self.assertIn("Only the ticket owner", view_text(sent_view(interaction.response.send_message)))

        interaction.user = owner
        await tickets.choose_category_from_interaction(interaction, "1")
        interaction.response.defer.assert_awaited_once()
        thread.edit.assert_awaited_with(name="queue-info-tester-9999")
        texts = [view_text(call.kwargs["view"]) for call in thread.send.await_args_list]
        self.assertTrue(any("unreachable" in text for text in texts))
        self.assertTrue(any("queue-info" in text for text in texts))

    async def test_close_owner_staff_and_stranger(self):
        owner = member()
        _, thread = await self.open(owner)
        with patch("garlicbot.tickets.discord.Thread", SimpleNamespace):
            stranger = fake_message("!close", channel_obj=thread, author=member(42), mention=False)
            self.assertTrue(await tickets.close_from_message(stranger))
            self.assertIn("Only the ticket owner", view_text(sent_view(stranger.reply)))
            staff = fake_message("!close", channel_obj=thread, author=member(43, staff=True), mention=False)
            self.assertTrue(await tickets.close_from_message(staff))
        thread.edit.assert_awaited_with(locked=True, archived=True, reason="Ticket closed by tester")
        self.assertEqual(tickets.load_state(), {})

    async def test_cleanup_skips_tickets_that_are_already_archived(self):
        def thread(number, done):
            return SimpleNamespace(id=number, name="ticket-x", archived=done, locked=done, edit=AsyncMock())

        done, stale = thread(1, True), thread(2, False)
        old = discord.utils.utcnow() - timedelta(days=5)
        guild = SimpleNamespace(name="x", text_channels=[SimpleNamespace(name=config.HELP_CHANNEL)])
        tickets.save_state({"8": {"thread_id": "1"}, "9": {"thread_id": "2"}})
        with patch.object(tickets, "_ticket_threads", AsyncMock(return_value=[done, stale])), \
                patch.object(tickets, "_activity", lambda _thread: old):
            self.assertEqual(await tickets.purge_stale_tickets([guild]), 1)
        done.edit.assert_not_awaited()
        stale.edit.assert_awaited_once()
        self.assertEqual(tickets.load_state(), {})

    async def test_broken_state_file_is_not_fatal(self):
        config.TICKET_STATE_FILE.write_text("{broken")
        with self.assertLogs("garlic-discord-mod", level="WARNING"):
            self.assertEqual(tickets.load_state(), {})


class ModerationTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_verdict(self):
        verdict = moderation.parse_verdict('Thinking first.\n```json\n{"flag": true, "reason": "slur", "action": "mute_1h"}\n```')
        self.assertEqual(verdict["action"], "mute_1h")
        self.assertEqual(verdict["_thinking"], "Thinking first.")
        self.assertFalse(moderation.parse_verdict(None)["flag"])
        self.assertEqual(moderation.parse_verdict("not json")["reason"], "parse err")
        self.assertFalse(moderation.parse_verdict("[1, 2]")["flag"])

    async def test_mute_with_missing_permission_is_reported(self):
        target = member()
        target.timeout.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Permissions")
        message = fake_message("bad words", author=target, mention=False)
        outcome = await moderation.apply(message, {"flag": True, "reason": "harassment", "action": "mute_30m"})
        message.delete.assert_awaited_once()
        self.assertEqual(outcome.problems, ["Couldn't time out the member: missing permission."])
        dm = view_text(target.send.await_args.kwargs["view"])
        self.assertIn("muted for **30 minutes**", dm)

        view = moderation.mod_log_card(outcome.action, target, "<#300>", "harassment", "bad words",
                                       "", outcome.problems)
        self.assertIn("🔇 Muted 30m", view_text(view))
        self.assertIn("⚠️ Couldn't time out", view_text(view))
        self.assertEqual(view_color(view), Colors.ERROR)

    async def test_ban_uses_seconds_and_dms_first(self):
        target = member()
        order = []
        target.send.side_effect = lambda **_: order.append("dm")
        target.ban.side_effect = lambda **_: order.append("ban")
        await moderation.apply(fake_message("scam", author=target, mention=False),
                               {"flag": True, "reason": "phishing", "action": "ban"})
        self.assertEqual(order, ["dm", "ban"])
        self.assertEqual(target.ban.await_args.kwargs["delete_message_seconds"], 86400)

    async def test_closed_dms_do_not_stop_the_action(self):
        target = member()
        target.send.side_effect = discord.Forbidden(MagicMock(status=403), "Cannot send messages to this user")
        outcome = await moderation.apply(fake_message("x", author=target, mention=False),
                                         {"flag": True, "reason": "nick", "action": "rename"})
        target.edit.assert_awaited_once_with(nick="reformed", reason="nick")
        self.assertEqual(outcome.problems, [])

    def test_mod_log_escapes_user_text(self):
        view = moderation.mod_log_card("delete", member(), "<#300>", "spam", "@everyone **free nitro**")
        text = view_text(view)
        self.assertNotIn("@everyone", text.replace("@\u200beveryone", ""))
        self.assertIn("\\*\\*free nitro\\*\\*", text)


if __name__ == "__main__":
    unittest.main()
