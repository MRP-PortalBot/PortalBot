"""Individual form settings shared by Applications setup and Manage Settings."""
import json

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD
from utils.minecraft.admin import PagedSelection, ScopedAdminView
from .application_commands import open_forms, repo
from .application_delivery import approved_review_channel
from .guide_admin import add_button
from .guides import Guides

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


ROLES = {"required_roles", "excluded_roles", "reviewer_roles", "award_roles", "remove_roles"}
CHOICES = {
    "membership": [("Everyone", "any"), ("Current members", "member"), ("People outside the server", "nonmember")],
    "automation": [("Staff decide", "manual"), ("Automatically accept eligible applicants", "accept_eligible")],
    "invite_mode": [("No invitation", "none"), ("Use an existing invitation", "existing"), ("Generate on acceptance", "generated")],
    "verified": [("Require verification", True), ("Optional verification", False)],
    "autofill": [("Prefill verified gamertag", True), ("Leave empty", False)],
}
LIMITS = {"name": 100, "description": 1000, "invite_url": 100, "color": 7}
FORM_HELP = {
    "name": "Displayed to applicants. Enter 1–100 characters.",
    "description": "Introduces the form. Use up to 1,000 characters or leave it blank.",
    "questions": "Add, reorder and preview the pages applicants see. Save a new draft to keep your changes.",
    "membership": "Controls whether current members, nonmembers or both can apply.",
    "verified": "Requires a verified Minecraft account before applying when enabled.",
    "required_roles": "Applicants must have every role selected. Clear the selection for no required roles.",
    "excluded_roles": "Applicants with any selected role cannot apply. Clear it for no role exclusions.",
    "reviewer_roles": "Controls who can review this form. An empty selection uses the module’s default reviewer roles.",
    "review_channel": "Choose the approved text channel or forum for review posts. Clear it to use the staff queue only.",
    "automation": "Choose staff decisions or automatic acceptance of eligible submissions. Delivery remains separately controlled.",
    "invite_mode": "Choose no invitation, a configured link, or an invitation generated on acceptance.",
    "invite_channel": "Choose the approved test channel for generated invitations.",
    "invite_url": "Enter the existing HTTPS Discord invitation. Leave it blank when using another invitation mode.",
    "invite_seconds": "Controls how long a generated invitation lasts. Default is 24 hours.",
    "invite_uses": "Limits how many people can use a generated invitation. Default is one.",
    "award_roles": "Roles to grant to the accepted identity after eligibility and onboarding checks.",
    "remove_roles": "Roles to remove from the accepted identity after onboarding. Choose roles distinct from awards.",
    "color": "Enter a six-digit hex color such as #5865F2 or leave it blank for the default.",
    "autofill": "Prefills the Gamertag field from the applicant’s verified Minecraft account when possible.",
    "required_guides": "Applicants must complete these guides before applying. An empty selection adds no requirement.",
    "onboarding_guides": "Accepted applicants must complete these guides before onboarding role changes.",
    "cooldown_hours": "Sets the reapplication wait after a prior application, in hours. Zero disables the wait.",
    "draft_expiration_hours": "Expires an inactive draft after this many hours. Zero preserves drafts indefinitely.",
    "draft_reminder_hours": "Reminds an applicant after this many idle hours. Zero disables the reminder.",
    "review_reminder_hours": "Reminds staff after a submission waits this many hours. Zero disables the reminder.",
    "information_reminder_hours": "Reminds an applicant to reply after this many hours. Zero disables the reminder.",
}
for message_field, event in (("submitted_message", "submission"), ("accepted_message", "acceptance"),
                             ("declined_message", "a decline"), ("information_message", "a staff information request")):
    FORM_HELP[message_field] = f"Optional message after {event}. Use up to 1,000 characters. A blank value disables the custom message."


def setting_value(guild, field, value):
    if field == "questions":
        return f"{len(value or ())} pages"
    if field in CHOICES:
        return next((name for name, option in CHOICES[field] if option == value), CHOICES[field][0][0])
    if field in ROLES:
        return ", ".join(role.name if (role := guild.get_role(key)) else "Unavailable role" for key in value or ()) or "No roles selected"
    if field in {"review_channel", "invite_channel"}:
        channel = guild.get_channel(value) if value else None
        return channel.name if channel else "Unavailable channel" if value else "No channel selected"
    if field.endswith("_hours"):
        return f"{value} hours" if value else "Off"
    if field == "invite_seconds":
        return f"{value or 86400} seconds"
    if field == "invite_uses":
        return f"{value or 1} uses"
    if field == "color":
        return f"#{value:06X}" if value is not None else "Default color"
    if field in {"required_guides", "onboarding_guides"}:
        return f"{len(value or ())} required guides"
    return str(value) if value else "Not set"


async def save_setting(interaction, row, field, value):
    data = json.loads(row["definition"])
    data[field] = value
    version = await repo(interaction).save_form(interaction.user.id, row["form_key"], data)
    await interaction.edit_original_response(content=f"Saved as draft v{version}. Publish it from Review form versions.",
                                             view=None, embed=None)


class EditFormSetting(discord.ui.Modal):
    def __init__(self, interaction, row, field, label):
        super().__init__(title=label)
        self.scope = ScopedAdminView(interaction)
        self.row, self.field = row, field
        limit = LIMITS.get(field, 20 if field.endswith("_hours") or field in {"invite_seconds", "invite_uses"} else 1000)
        self.value = discord.ui.TextInput(label=label[:45], style=discord.TextStyle.paragraph if limit > 200 else discord.TextStyle.short,
                                         max_length=limit, required=field == "name")
        default = json.loads(row["definition"]).get(field)
        if default is not None:
            self.value.default = f"#{default:06X}" if field == "color" and isinstance(default, int) else str(default)[:limit]
        self.add_item(discord.ui.Label(text=label[:45], component=self.value, description=FORM_HELP.get(field, "")[:100]))

    async def on_submit(self, interaction):
        if not await self.scope.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        value = self.value.value.strip()
        try:
            if self.field == "color":
                value = int(value.removeprefix("#"), 16) if value else None
            elif self.field.endswith("_hours") or self.field in {"invite_uses", "invite_seconds"}:
                if not value.isascii() or not value.isdecimal():
                    raise ValueError("Enter a whole number using digits.")
                value = int(value)
            await save_setting(interaction, self.row, self.field, value)
        except ValueError as error:
            retry = ScopedAdminView(interaction)
            async def edit(clicked):
                modal = EditFormSetting(clicked, self.row, self.field, self.title)
                modal.value.default = self.value.value
                await clicked.response.send_modal(modal)
            add_button(retry, "Correct value", edit)
            await interaction.edit_original_response(content=str(error)[:1000], view=retry)


async def edit_setting(interaction, row, field, label):
    if field == "questions":
        from .application_builder import FormBuilder
        await interaction.response.defer(ephemeral=True, thinking=True)
        await FormBuilder(row).show(interaction)
        return
    current = json.loads(row["definition"]).get(field)
    view = ScopedAdminView(interaction)
    async def save(clicked, value):
        await clicked.response.defer(ephemeral=True, thinking=True)
        try:
            await save_setting(clicked, row, field, value)
        except ValueError as error:
            await clicked.edit_original_response(content=str(error), view=view)

    if field in ROLES:
        picker = discord.ui.RoleSelect(min_values=0, max_values=25, placeholder="Choose roles or clear the selection",
            default_values=[role for identifier in current or [] if (role := interaction.guild.get_role(identifier))])
        async def select(clicked):
            if any(role.is_default() or role.managed for role in picker.values):
                await clicked.response.send_message("Choose unmanaged roles other than @everyone.", ephemeral=True)
                return
            await save(clicked, [role.id for role in picker.values])
        picker.callback = select
        view.add_item(picker)
        detail = "Select the roles to use. An empty selection clears this setting."
    elif field in {"review_channel", "invite_channel"}:
        existing = interaction.guild.get_channel(current) if current else None
        picker = discord.ui.ChannelSelect(min_values=0, max_values=1, placeholder="Choose a channel or clear the selection",
            channel_types=[discord.ChannelType.text, discord.ChannelType.forum] if field == "review_channel" else [discord.ChannelType.text],
            default_values=[existing] if existing else [])
        async def select(clicked):
            channel = picker.values[0].id if picker.values else None
            approved = approved_review_channel(clicked.guild_id, channel) if field == "review_channel" else channel == BETA_TEST_CHANNELS[clicked.guild_id]
            if channel is not None and not approved:
                await clicked.response.send_message("Choose an approved Beta destination.", ephemeral=True)
                return
            await save(clicked, channel)
        picker.callback = select
        view.add_item(picker)
        detail = ("Choose the approved text channel or forum where staff receive review posts. Clear it to use the review queue only."
                  if field == "review_channel" else "Choose the approved test channel for generated invitations.")
    elif field in CHOICES:
        options = CHOICES[field]
        select = discord.ui.Select(placeholder="Choose an option", options=[
            discord.SelectOption(label=name, value=str(i), default=value == (current if current is not None else options[0][1]))
            for i, (name, value) in enumerate(options)])
        async def choose(clicked):
            await save(clicked, options[int(select.values[0])][1])
        select.callback = choose
        view.add_item(select)
        detail = "The selected option takes effect when the draft is published. Beta delivery holds still apply."
    elif field in {"required_guides", "onboarding_guides"}:
        records = await Guides(interaction.client.core_database, interaction.guild_id).active()
        selected = set(current or ())
        options = [(f'{"Included" if item["guide_key"] in selected else "Available"} · {item["title"]}', item["guide_key"]) for item in records]
        options += [(f"Remove unavailable guide · {key}", key) for key in selected - {key for _, key in options}]
        async def toggle(clicked, key):
            await save(clicked, sorted(selected ^ {key}))
        view = PagedSelection(interaction, options, toggle) if options else view
        detail = "Choose a guide to add or remove. Selected guides require recorded completion. Open the setting again to make another change."
    elif field.endswith("_hours") or field in {"invite_seconds", "invite_uses"}:
        presets = [("Off", 0), ("24 hours", 24), ("7 days", 168)]
        if field == "invite_seconds":
            presets = [("1 hour", 3600), ("24 hours", 86400), ("7 days", 604800)]
        if field == "invite_uses":
            presets = [("Single use", 1), ("5 uses", 5), ("10 uses", 10)]
        for name, value in presets:
            async def choose(clicked, value=value):
                await save(clicked, value)
            add_button(view, name, choose)
        async def custom(clicked):
            unit = "Seconds (60–604800)" if field == "invite_seconds" else "Uses (1–100)" if field == "invite_uses" else "Hours (0–8760)"
            await clicked.response.send_modal(EditFormSetting(clicked, row, field, unit))
        add_button(view, "Enter a custom value", custom)
        detail = f"Current value · {current if current is not None else 'Default'}. Choose a preset or enter a whole number."
    else:
        await interaction.response.send_modal(EditFormSetting(interaction, row, field, label))
        return
    await interaction.response.edit_message(content=f"{label}\nCurrent · {setting_value(interaction.guild, field, current)}\n"
                                             f"{detail}\nChanges create a new unpublished draft.", embed=None, view=view)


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
        await edit_setting(clicked, row, field, label)
    await interaction.edit_original_response(content=f"Choose a form to edit {label.lower()}.",
        view=PagedSelection(interaction, [(f'{json.loads(row["definition"])["name"]} · v{row["version"]}', row) for row in latest.values()], choose))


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
