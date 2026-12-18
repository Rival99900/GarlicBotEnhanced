"""Private, owner-authorized card editing controls."""
from __future__ import annotations

import discord

from . import autoresponse as responses
from . import config
from .status import fetch_status, status_card
from .support import priority_card

NO_PINGS = discord.AllowedMentions.none()
GROUPS = {
    "Free access notice": ("title", "message", "color", "button", "url", "triggers",
                           "notice_stats_button", "notice_stats_url"),
    "Alternate notice": ("variant2_title", "variant2_message", "variant2_color",
                         "variant2_button", "variant2_url", "variant2_enabled"),
    "Free queue reopening": ("reopening_title", "reopening_message", "reopening_eta",
                            "reopening_color", "reopening_button", "reopening_url", "reopening_triggers"),
    "Payment limitations": ("payment_title", "payment_message", "payment_color", "payment_button",
                            "payment_url", "payment_triggers", "reopening_eta"),
    "Priority": ("priority_title", "priority_message", "priority_details", "priority_color",
                 "priority_button", "priority_url", "priority_triggers"),
    "Live queue": ("queue_title", "queue_message", "queue_color", "queue_button", "queue_url",
                   "queue_priority_button", "queue_priority_url", "queue_outage_title",
                   "queue_unreachable_title", "queue_outage_message", "queue_outage_color",
                   "queue_unreachable_color", "service_triggers"),
    "General settings": ("enabled", "cooldown", "context_matching", "channel_cooldown",
                         "duplicate_cooldown", "status_cache_seconds", "followup_seconds",
                         "allowed_channels", "excluded_channels"),
}
LABELS = {"triggers": "Trigger phrases", "service_triggers": "Service status triggers",
          "priority_details": "Benefits", "reopening_eta": "Reopening ETA",
          "notice_stats_button": "Live stats button", "notice_stats_url": "Live stats URL"}


def field_label(field):
    return LABELS.get(field, field.replace("_", " ").capitalize())


async def deny(interaction):
    await interaction.response.send_message("You no longer have access.", ephemeral=True)


class FieldModal(discord.ui.Modal):
    def __init__(self, actor, field):
        super().__init__(title=field_label(field)[:45], timeout=300)
        self.actor, self.field = actor, field
        current = responses.load()[field]
        if isinstance(current, list):
            current = ", ".join(map(str, current))
        elif isinstance(current, bool):
            current = str(current).lower()
        self.value_input = discord.ui.TextInput(
            label="New value (comma separated for triggers)" if field.endswith("triggers") else "New value",
            style=discord.TextStyle.paragraph, default=str(current)[:4000], required=False, max_length=4000)
        self.add_item(self.value_input)

    async def on_submit(self, interaction):
        if not responses.editor_authorized(interaction, self.actor):
            await deny(interaction)
            return
        try:
            responses.edit_setting(self.field, self.value_input.value)
        except (OSError, ValueError):
            await interaction.response.send_message("Invalid value or unable to save. No changes made.", ephemeral=True)
            return
        config.log.info("Card setting %s edited by %s", self.field, self.actor)
        await interaction.response.send_message("Saved. Changes take effect immediately.", ephemeral=True)


class AccessModal(discord.ui.Modal):
    def __init__(self, actor, add):
        super().__init__(title="Add editor" if add else "Remove editor", timeout=300)
        self.actor, self.add = actor, add
        self.user_id = discord.ui.TextInput(label="Discord user ID", min_length=17, max_length=20)
        self.add_item(self.user_id)

    async def on_submit(self, interaction):
        if not responses.editor_authorized(interaction, self.actor, owner_only=True):
            await deny(interaction)
            return
        try:
            responses.change_access(self.user_id.value, self.add)
        except (OSError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        config.log.info("Card editor access changed by %s", self.actor)
        await interaction.response.send_message("Access updated.", ephemeral=True)


class EditorView(discord.ui.View):
    def __init__(self, actor, category=None, field=None):
        super().__init__(timeout=600)
        self.actor, self.category, self.field = actor, category, field
        choices = [discord.SelectOption(label=name, value=name, default=name == category) for name in GROUPS]
        picker = discord.ui.Select(placeholder="Choose a card or settings", options=choices, row=0)
        picker.callback = self.choose_category
        self.add_item(picker)
        if category:
            fields = discord.ui.Select(
                placeholder="Choose what to edit",
                options=[discord.SelectOption(label=field_label(key), value=key, default=key == field)
                         for key in GROUPS[category]], row=1)
            fields.callback = self.choose_field
            self.add_item(fields)
            self.add_control("Edit", self.edit, 2, disabled=field is None)
            self.add_control("Reset field", self.reset, 2, disabled=field is None)
            self.add_control("Preview", self.preview, 2, disabled=category == "General settings")
        if actor == responses.primary_owner():
            self.add_control("Add editor", self.add_editor, 3)
            self.add_control("Remove editor", self.remove_editor, 3)
            self.add_control("View access", self.view_access, 3)

    def add_control(self, label, callback, row, disabled=False):
        button = discord.ui.Button(label=label, row=row, disabled=disabled)
        button.callback = callback
        self.add_item(button)

    async def interaction_check(self, interaction):
        if responses.editor_authorized(interaction, self.actor):
            return True
        await deny(interaction)
        return False

    async def choose_category(self, interaction):
        category = interaction.data["values"][0]
        await interaction.response.edit_message(content=f"Editing: {category}",
                                                view=EditorView(self.actor, category))

    async def choose_field(self, interaction):
        field = interaction.data["values"][0]
        await interaction.response.edit_message(content=f"Editing: {self.category} / {field_label(field)}",
                                                view=EditorView(self.actor, self.category, field))

    async def edit(self, interaction):
        await interaction.response.send_modal(FieldModal(self.actor, self.field))

    async def reset(self, interaction):
        try:
            responses.reset_setting(self.field)
        except (OSError, ValueError):
            await interaction.response.send_message("Unable to reset.", ephemeral=True)
            return
        await interaction.response.send_message("Default restored.", ephemeral=True)

    async def preview(self, interaction):
        settings = responses.load()
        await interaction.response.defer(ephemeral=True)
        if self.category == "Priority":
            view = priority_card()
        elif self.category == "Live queue":
            view = status_card(await fetch_status())
        elif self.category == "Payment limitations":
            view = responses.payment_card(settings)
        elif self.category == "Free queue reopening":
            view = responses.reopening_card(settings)
        else:
            result = await fetch_status()
            view = responses.response_card(settings, 2 if self.category == "Alternate notice" else 1,
                                           result.stats if result.ok else {})
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=NO_PINGS)

    async def add_editor(self, interaction):
        if not responses.editor_authorized(interaction, self.actor, owner_only=True):
            await deny(interaction)
            return
        await interaction.response.send_modal(AccessModal(self.actor, True))

    async def remove_editor(self, interaction):
        if not responses.editor_authorized(interaction, self.actor, owner_only=True):
            await deny(interaction)
            return
        await interaction.response.send_modal(AccessModal(self.actor, False))

    async def view_access(self, interaction):
        if not responses.editor_authorized(interaction, self.actor, owner_only=True):
            await deny(interaction)
            return
        ids = responses.load().get("editor_ids", [])
        text = "Primary owner: " + str(responses.primary_owner()) + "\nEditors: " + (", ".join(map(str, ids)) or "None")
        await interaction.response.send_message(text[:1900], ephemeral=True, allowed_mentions=NO_PINGS)
