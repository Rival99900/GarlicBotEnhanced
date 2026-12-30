"""The card without an answer, and its "Try again" button."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from fakes import bot_user, sent_view
from fakes import message as fake_message
from garlicbot import bot as garlicbot
from garlicbot import chat, config
from garlicbot.ui import view_links, view_text


def buttons(view):
    return [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]


def press(question, user=None):
    """Somebody presses the button of the card that replies to this question."""
    card = SimpleNamespace(
        id=4000, edit=AsyncMock(), add_reaction=AsyncMock(), channel=question.channel if question else None,
        reference=SimpleNamespace(resolved=question, message_id=getattr(question, "id", 1)))
    if question is None:
        card.channel = SimpleNamespace(fetch_message=AsyncMock(
            side_effect=discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")))
    return SimpleNamespace(
        type=discord.InteractionType.component, data={"custom_id": chat.RETRY_ID}, message=card,
        user=user or question.author, guild=getattr(question, "guild", None),
        response=SimpleNamespace(defer=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock()))


class NoAnswerCardTests(unittest.TestCase):
    def test_every_part_is_inside_the_card(self):
        view = chat.no_answer_card("hi", retry=True)
        self.assertEqual(len(view.children), 1)
        self.assertEqual([button.label for button in buttons(view)], ["Try again", "Wiki", "Support"])
        self.assertIn(config.SUPPORT_URL, view_links(view))
        self.assertNotIn("Try again", [button.label for button in buttons(chat.no_answer_card("hi"))])


class RetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for patcher in (patch.object(garlicbot.bot._connection, "user", bot_user()),
                        patch("garlicbot.knowledge.source_context", lambda: "")):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def run_press(self, interaction, answer):
        with patch("garlicbot.ai.ask", AsyncMock(return_value=answer)) as provider:
            await garlicbot.on_interaction(interaction)
        return provider

    async def test_the_answer_replaces_the_card(self):
        interaction = press(fake_message("<@222> how do i resign a save"))
        provider = await self.run_press(interaction, "Use **Resign**.")
        self.assertIn("how do i resign a save", provider.await_args.args[0])
        self.assertIn("Trying again", view_text(sent_view(interaction.response.edit_message)))
        view = sent_view(interaction.message.edit)
        self.assertIn("Use **Resign**.", view_text(view))
        self.assertEqual(buttons(view), [])
        self.assertEqual(interaction.message.edit.await_args.kwargs["allowed_mentions"].to_dict(), {"parse": []})
        self.assertEqual(interaction.message.add_reaction.await_count, 2)
        self.assertEqual(garlicbot._retrying, set())

    async def test_the_button_stays_when_it_fails_again(self):
        interaction = press(fake_message("<@222> hi"))
        await self.run_press(interaction, None)
        self.assertIn("Try again", [button.label for button in buttons(sent_view(interaction.message.edit))])

    async def test_a_crash_never_leaves_trying_again_on_screen(self):
        interaction = press(fake_message("<@222> hi"))
        with patch.object(chat, "retry_answer", AsyncMock(side_effect=RuntimeError)), self.assertRaises(RuntimeError):
            await garlicbot.on_interaction(interaction)
        self.assertIn("Try again", [button.label for button in buttons(sent_view(interaction.message.edit))])
        self.assertEqual(garlicbot._retrying, set())

    async def test_only_the_member_who_asked(self):
        other = SimpleNamespace(id=5, roles=[], guild_permissions=discord.Permissions.none())
        interaction = press(fake_message("<@222> hi"), user=other)
        provider = await self.run_press(interaction, "hello")
        provider.assert_not_awaited()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

    async def test_two_presses_ask_once(self):
        interaction = press(fake_message("<@222> hi"))
        garlicbot._retrying.add(4000)
        self.addCleanup(garlicbot._retrying.discard, 4000)
        provider = await self.run_press(interaction, "hello")
        provider.assert_not_awaited()
        interaction.response.defer.assert_awaited_once()

    async def test_deleted_question(self):
        interaction = press(None, user=SimpleNamespace(id=111))
        provider = await self.run_press(interaction, "hello")
        provider.assert_not_awaited()
        self.assertIn("deleted", view_text(sent_view(interaction.response.edit_message)))


if __name__ == "__main__":
    unittest.main()
