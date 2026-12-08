"""Individual form settings shared by Applications setup and Manage Settings."""
import json

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD
from utils.minecraft.admin import PagedSelection, ScopedAdminView
from .application_commands import open_forms, repo

FORM_SETTINGS = (
    ("name", "Form name"), ("description", "Form description"), ("questions", "Question definitions"),
    ("membership", "Membership eligibility"), ("verified", "Verified Minecraft account"),
    ("required_roles", "Required roles"), ("excluded_roles", "Excluded roles"),
    ("cooldown_hours", "Reapplication cooldown"), ("review_channel", "Review destination"),
    ("reviewer_roles", "Form reviewer roles"), ("automation", "Approval automation"),
    ("invite_mode", "Invitation mode"), ("invite_channel", "Invitation channel"),
    ("invite_url", "Existing invitation"), ("invite_seconds", "Invitation expiration"),
    ("invite_uses", "Invitation uses"), ("award_roles", "Acceptance roles"), ("remove_roles", "Roles to remove"),
    ("submitted_message", "Submission notification"), ("accepted_message", "Acceptance notification"),
    ("declined_message", "Decline notification"), ("information_message", "Information request notification"),
    ("color", "Application accent color"), ("autofill", "Verified gamertag autofill"),
    ("required_guides", "Application guide requirements"), ("onboarding_guides", "Onboarding guide requirements"),
    ("draft_expiration_hours", "Draft expiration"), ("draft_reminder_hours", "Draft reminder"),
    ("review_reminder_hours", "Staff review reminder"), ("information_reminder_hours", "Information reply reminder"),
)


class EditFormSetting(discord.ui.Modal):
    def __init__(self, interaction, row, field, label):
        super().__init__(title=label)
        self.scope = ScopedAdminView(interaction)
        self.row, self.field = row, field
        self.value = discord.ui.TextInput(label=label, style=discord.TextStyle.paragraph, max_length=4000, required=False)
        default = json.loads(row["definition"]).get(field)
        if default is not None:
            text = default if isinstance(default, str) else json.dumps(default, ensure_ascii=False)
            if len(text) <= 4000:
                self.value.default = text
        self.add_item(self.value)

    async def on_submit(self, interaction):
        if not await self.scope.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = json.loads(self.row["definition"])
        value = self.value.value.strip()
        try:
            if not value:
                data.pop(self.field, None)
            elif self.field in {"questions", "verified", "autofill", "required_roles", "excluded_roles", "reviewer_roles",
                                "award_roles", "remove_roles", "cooldown_hours", "invite_seconds", "invite_uses",
                                "review_channel", "invite_channel", "color", "required_guides", "onboarding_guides",
                                "draft_expiration_hours", "draft_reminder_hours", "review_reminder_hours", "information_reminder_hours"}:
                data[self.field] = json.loads(value)
            else:
                data[self.field] = value
            version = await repo(interaction).save_form(interaction.user.id, self.row["form_key"], data)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error)[:1000])
            return
        await interaction.edit_original_response(content=f"Saved as draft v{version}. Publish it from Review form versions.")


async def choose_setting_form(interaction, field, label):
    await interaction.response.defer(ephemeral=True, thinking=True)
    forms = await repo(interaction).forms(published=False)
    latest = {}
    for row in forms:
        latest.setdefault(row["form_key"], row)
    if not latest:
        await interaction.edit_original_response(content="Create a starter form or import a draft first.")
        return

    async def choose(clicked, row):
        await clicked.response.send_modal(EditFormSetting(clicked, row, field, label))
    await interaction.edit_original_response(content=f"Choose a form to edit {label.lower()}. Boolean, numeric and list values use JSON.",
        view=PagedSelection(interaction, [(f'{key} · v{row["version"]}', row) for key, row in latest.items()], choose))


async def settings_menu(interaction):
    async def choose(clicked, setting):
        await choose_setting_form(clicked, *setting)
    await interaction.response.edit_message(content="Choose a form setting.", embed=None,
        view=PagedSelection(interaction, [(label, (field, label)) for field, label in FORM_SETTINGS], choose))


class ApplicationPanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"portalbot:apply:(?P<guild>[0-9]{1,20}):(?P<form>[a-z0-9][a-z0-9_-]{0,63})"):
    def __init__(self, guild, form, item=None):
        super().__init__(item or discord.ui.Button(label="Apply", style=discord.ButtonStyle.primary,
                                                  custom_id=f"portalbot:apply:{guild}:{form}"))
        self.guild, self.form = guild, form

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), match["form"], item)

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (interaction.guild_id != self.guild or self.guild == MRP_TEST_GUILD
                or interaction.channel_id != BETA_TEST_CHANNELS.get(self.guild)):
            await interaction.edit_original_response(content="This application panel is unavailable here.")
            return
        await open_forms(interaction, self.form)
