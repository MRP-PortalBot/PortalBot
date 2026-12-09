"""Ephemeral guild administration panel with stage-aware navigation."""
import asyncio
import json

import discord

from utils.core_features.__constants import DEFAULT_PREFIX
from utils.core_features.__branding import BRAND_FIELDS, brand_embed, resolve_branding
from utils.core_features.__guild import DELEGABLE_MODULES, MODULES, guild_administrator, guild_config, legacy_realm_guild, module_available, module_selected
from utils.database.__guild_models import GuildBranding, GuildRoleGrant
from utils.database.core_configuration import (
    BETA_TEST_CHANNELS, COMMUNITY_MODULES, DELEGATED_MODULES, EXTRA_FIELDS, LEVEL_FIELDS, MRP_MODULES, PREFERENCES, ROLE_ROUTES, ROUTES,
    approved_build_forum_id,
)
from utils.database.core_profiles import CoreProfiles
from utils.helpers.__logging_module import get_log
from utils.profile.__community_card import (
    ARTWORK, CARD_OPTIONS, DEFAULTS as CARD_DEFAULTS, FIELDS, card_settings, generate_community_card, normalize_setting, safe_role,
)
from utils.profile.__profile_service import refresh_member

from .__guild_settings import (
    CHANNELS, FUTURE, GENERAL, ROLES, channel_value, normalize_brand, normalize_general,
    notify_audit, preferences, readiness, reset_feature_branding, update_setting, valid_channel, valid_role,
)

_log = get_log(__name__)
SECTIONS = ("Overview", "General", "Branding", "Permissions", "Channels", "Roles", "Modules", "Community Profiles", "Integrations")
WIZARD = ("Overview", "Branding", "Permissions", "Modules", "Channels", "Overview")
MRP_CHANNEL_FIELDS = {"bannedlist_response_channel", "realm_channel_response", "monthly_checkin_channel"}
STAGES = ("Welcome and permissions", "Community identity and branding", "Staff roles", "Optional modules", "Channel assignments", "Review")


class PanelSelect(discord.ui.Select):
    def __init__(self, panel, choices, placeholder, callback, *, row=0, selected=None):
        super().__init__(row=row, placeholder=placeholder, options=[
            discord.SelectOption(label=label, value=value, default=value == selected) for value, label in choices
        ])
        self.action = callback

    async def callback(self, interaction):
        await self.action(interaction, self.values[0])


class PanelButton(discord.ui.Button):
    def __init__(self, label, action, *, row=4, style=discord.ButtonStyle.secondary):
        super().__init__(label=label, style=style, row=row)
        self.action = action

    async def callback(self, interaction):
        await self.action(interaction)


class SettingModal(discord.ui.Modal):
    def __init__(self, panel, label, current):
        super().__init__(title=label[:45])
        self.panel = panel
        self.value = discord.ui.TextInput(label=label[:45], default=str(current if current is not None else "")[:2048],
                                          max_length=2048, required=False)
        self.add_item(self.value)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        try:
            field = self.panel.field
            normalizer = normalize_general if field == "nickname" else {
                "Branding": normalize_brand, "Community Profiles": normalize_setting,
            }.get(self.panel.section, normalize_general)
            value = normalizer(field, self.value.value)
        except ValueError as exc:
            retry = discord.ui.View(timeout=180)
            async def edit(clicked):
                if await self.panel.interaction_check(clicked):
                    await clicked.response.send_modal(SettingModal(self.panel, str(self.title), self.value.value))
            retry.add_item(PanelButton("Correct value", edit))
            await interaction.response.send_message(str(exc), ephemeral=True, view=retry)
            return
        await self.panel.save(interaction, value)


class BotAvatarModal(discord.ui.Modal, title="Upload a bot avatar"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.image = discord.ui.FileUpload(min_values=1, max_values=1)
        self.add_item(discord.ui.Label(text="Avatar image for this server", component=self.image,
                                       description="Upload a PNG, JPEG, GIF or WebP image up to 2 MB."))

    async def on_submit(self, interaction):
        if await self.panel.interaction_check(interaction):
            await self.panel.apply_avatar(interaction, self.image.values[0])


class CoreGuildConfigPanel(discord.ui.View):
    sections = tuple(section for section in SECTIONS if section != "Integrations")

    def __init__(self, interaction, repository, config, preferences, section, wizard, *,
                 field=None, feature="", edit_message=None, current=None, edit_guard=None, scope=None):
        super().__init__(timeout=300)
        self.guild = interaction.guild
        self.actor_id = interaction.user.id
        self.repo = repository
        self.config = config
        self.prefs = preferences
        self.section = section
        self.wizard = wizard
        self.field = field
        self.feature = feature
        self.value = current
        self.edit_guard = edit_guard
        self.scope = scope
        self.channel = BETA_TEST_CHANNELS[config.guild_id]
        self.edit_message = edit_message or interaction.edit_original_response
        available = {key: label for key, label in (MODULES | COMMUNITY_MODULES).items()
                     if (config.is_mrp or key not in MRP_MODULES) and key != "website"}
        channel_fields = {key: CHANNELS[key] for key in (*ROUTES, "blocked_channels")
                          if config.is_mrp or key not in MRP_CHANNEL_FIELDS}
        self.fields = {
            "General": {**{key: GENERAL[key] for key in PREFERENCES | LEVEL_FIELDS | EXTRA_FIELDS},
                        "bot_avatar": "Bot avatar in this server"},
            "Branding": BRAND_FIELDS,
            "Modules": available,
            "Permissions": {key: label for key, label in available.items() if key in DELEGATED_MODULES},
            "Channels": channel_fields,
            "Roles": ROLES,
            "Community Profiles": CARD_OPTIONS,
        }.get(section, {})
        if scope and section in scope and scope[section] is not None:
            self.fields = {key: label for key, label in self.fields.items() if key in scope[section]}
        sections = tuple(name for name in self.sections if not scope or name in scope)
        self.add_item(PanelSelect(self, [(s, s) for s in sections], "Configuration section",
                                  self.navigate, selected=section))
        if self.fields:
            self.add_item(PanelSelect(self, self.fields.items(), "Select a setting", self.select_field,
                                      row=1, selected=field))
        if section == "Branding":
            choices = {"guild": "Guild defaults", "utility": "Utility", **available}
            self.add_item(PanelSelect(self, choices.items(), "Branding scope", self.select_feature,
                                      row=2, selected=feature or "guild"))
            if field:
                self.add_item(PanelButton("Reset property", self.clear, row=3))
            if feature:
                self.add_item(PanelButton("Reset feature branding", self.confirm_reset, row=3))
        if section == "General" and field == "bot_avatar":
            self.add_item(PanelButton("Upload avatar", self.upload_avatar, row=3))
            self.add_item(PanelButton("Reset to default", self.reset_avatar, row=3))
        if section == "Modules" and field:
            self.add_item(PanelButton("Disable" if field in config.enabled_modules else "Enable", self.toggle, row=3))
        if field in {"enable_weekly_audit", "inherit_branding"}:
            async def change_boolean(clicked):
                await self.save(clicked, not bool(self.current()))
            self.add_item(PanelButton("Turn off" if self.current() else "Turn on", change_boolean, row=3))
        if section == "Channels" and field:
            self.add_item(ChannelPicker(self))
        if field and section in {"Roles", "Permissions"}:
            self.add_item(RolePicker(self))
        if section == "Community Profiles":
            self.add_item(PanelButton("Preview community card", self.preview, row=3))
            if field == "visible":
                self.add_item(CommunityFieldsPicker(self))
            elif field == "roles":
                self.add_item(RolePicker(self))
            elif field == "ordering":
                self.add_item(PanelButton("Reorder displayed fields", self.order_fields, row=3))
        if config.setup_step < 6:
            self.add_item(PanelButton("Open Guild Setup", self.resume, style=discord.ButtonStyle.primary))

    def current(self):
        if self.value is not None:
            return self.value
        return CARD_DEFAULTS.get(self.field) if self.section == "Community Profiles" else None

    def embed(self):
        description = self.prefs.get("display_name") or self.guild.name
        if self.wizard and self.config.setup_step < 6:
            description = f"Setup step {self.config.setup_step + 1}/6 · {STAGES[self.config.setup_step]}"
        embed = discord.Embed(title=f"Guild configuration · {self.section}", description=description,
                              color=discord.Color.blurple())
        if self.section in {"Overview", "Modules"}:
            selected = [label for key, label in MODULES.items() if key in self.config.enabled_modules]
            embed.add_field(name="Selected modules", value=", ".join(selected) or "None", inline=False)
        if self.section == "Channels":
            embed.add_field(name="Approved Beta publication channel", value=f"<#{self.channel}>", inline=False)
            if self.field == "submission_forum_id":
                embed.add_field(name="Build forum", value="Forum publication needs a separately approved Beta destination.")
        if self.section == "Integrations":
            embed.add_field(name="Minecraft", value="Manage connections and publications in `/configure minecraft`.", inline=False)
            embed.add_field(name="External destinations", value="Core Beta outbound restrictions apply.", inline=False)
        if self.field in self.fields:
            value = self.current()
            if self.field == "bot_avatar":
                display = "Server avatar" if value else "Default bot avatar"
                if value:
                    embed.set_thumbnail(url=value)
            else:
                display = str(value) if value is not None else "Not configured"
            if self.section == "Channels":
                ids = json.loads(value or "[]") if self.field == "blocked_channels" else [value] if value else []
                display = ", ".join(channel.name if (channel := self.guild.get_channel(int(key))) else "Unavailable channel"
                                    for key in ids) or "No channels selected"
            embed.add_field(name=self.fields[self.field], value=discord.utils.escape_mentions(display[:1000]), inline=False)
        return embed

    async def interaction_check(self, interaction):
        if (interaction.guild_id == self.config.guild_id and interaction.user.id == self.actor_id
                and interaction.user.guild_permissions.administrator):
            return True
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return False

    async def load_value(self, section, field, feature, prefs):
        guild_id = self.config.guild_id
        if not field:
            return None
        if section == "Modules":
            return field in self.config.enabled_modules
        if section == "Branding":
            return (await self.repo.branding(guild_id, feature, inherit=False)).get(field)
        if section == "General":
            if field == "nickname":
                return prefs.get("nickname") or (self.guild.me.nick if self.guild.me else None)
            if field == "bot_avatar":
                avatar = self.guild.me.guild_avatar if self.guild.me else None
                return avatar.url if avatar else None
            if field == "prefix":
                return prefs.get("prefix") or DEFAULT_PREFIX
            if field in EXTRA_FIELDS:
                index, key = EXTRA_FIELDS[field]
                sections = json.loads(prefs.get("extra_info") or "[]")
                return sections[index].get(key) if isinstance(sections, list) and len(sections) > index and isinstance(sections[index], dict) else None
            return prefs.get((PREFERENCES | LEVEL_FIELDS)[field])
        if section == "Channels":
            if field == "blocked_channels":
                return prefs.get(field) or "[]"
            return (await self.repo.route_settings(guild_id, ROUTES[field])).get("channel_id")
        if section == "Roles":
            return (await self.repo.route_settings(guild_id, ROLE_ROUTES[field])).get("role_id")
        if section == "Permissions":
            return json.dumps(await self.repo.role_grants(guild_id, field))
        if section == "Community Profiles":
            return (await CoreProfiles(self.repo.database).card_settings(guild_id)).get(field)
        return None

    async def redraw(self, interaction, section, *, field=None, feature=None, status=None, wizard=None,
                     current=discord.utils.MISSING):
        if not interaction.response.is_done():
            await interaction.response.defer()
        guild_id = self.config.guild_id
        config = await self.repo.guild(guild_id)
        prefs = await self.repo.preferences(guild_id)
        feature = self.feature if feature is None else feature
        if current is discord.utils.MISSING:
            current = field in config.enabled_modules if section == "Modules" and field else (
                await self.load_value(section, field, feature, prefs)
            )
        panel = CoreGuildConfigPanel(interaction, self.repo, config, prefs, section,
                                     self.wizard if wizard is None else wizard, field=field,
                                     feature=feature, edit_message=self.edit_message, current=current,
                                     edit_guard=self.edit_guard, scope=self.scope)
        await interaction.edit_original_response(content=status, embed=panel.embed(), view=panel)

    async def navigate(self, interaction, section):
        await self.redraw(interaction, section)

    async def select_feature(self, interaction, feature):
        await self.redraw(interaction, self.section, field=self.field, feature="" if feature == "guild" else feature)

    async def select_field(self, interaction, field):
        if field in {"bot_avatar", "enable_weekly_audit", "inherit_branding"} or self.section in {"Modules", "Channels", "Roles", "Permissions"} or (
                self.section == "Community Profiles" and field in {"visible", "roles", "ordering"}):
            await self.redraw(interaction, self.section, field=field)
            return
        current = await self.load_value(self.section, field, self.feature, self.prefs)
        panel = CoreGuildConfigPanel(interaction, self.repo, self.config, self.prefs, self.section, self.wizard,
                                    field=field, feature=self.feature, edit_message=self.edit_message, current=current,
                                    edit_guard=self.edit_guard, scope=self.scope)
        editable = panel.current()
        if self.section == "Branding" and field == "color" and self.feature == "welcome":
            await panel.choose_welcome_color(interaction)
            return
        if field in {"color", "accent"} and editable is not None:
            editable = f"#{editable:06X}"
        elif field == "ordering" and editable:
            editable = ", ".join(json.loads(editable))
        await interaction.response.send_modal(SettingModal(panel, panel.fields[field], editable))
        await self.edit_message(embed=panel.embed(), view=panel)

    async def choose_welcome_color(self, interaction):
        from utils.minecraft.admin import PagedSelection

        colors = [("Inherit server color", None), ("Blue", 0x5865F2), ("Green", 0x57F287),
                  ("Gold", 0xFEE75C), ("Red", 0xED4245), ("Custom hex color", "custom")]
        current = self.current()
        async def choose(clicked, value):
            if value == "custom":
                await clicked.response.send_modal(SettingModal(self, "Color (#RRGGBB)", f"#{current:06X}" if current is not None else ""))
            else:
                await self.save(clicked, value)
        view = PagedSelection(interaction, [(f'{"Current · " if value == current else ""}{label}', value)
                                            for label, value in colors], choose)
        view.interaction_check = self.interaction_check
        label = f"#{current:06X}" if current is not None else "Inherited"
        await interaction.response.edit_message(content=f"Welcome embed color · {label}. Choose a preset or enter a custom hex color.",
                                                 view=view)

    async def order_fields(self, interaction):
        from utils.minecraft.admin import PagedSelection

        order = list(json.loads(self.current() or CARD_DEFAULTS["ordering"]))
        async def show(clicked, initial=False):
            async def select(selected, index):
                view = PagedSelection(selected, [(FIELDS.get(order[index], "Field"), index)], lambda _, __: None)
                view.clear_items()
                view.interaction_check = self.interaction_check
                for delta, label in ((-1, "Move earlier"), (1, "Move later")):
                    async def move(target, delta=delta):
                        other = index + delta
                        order[other], order[index] = order[index], order[other]
                        await show(target)
                    if 0 <= index + delta < len(order):
                        view.add_item(PanelButton(label, move))
                async def back(target):
                    await show(target)
                view.add_item(PanelButton("Return to field order", back))
                await selected.response.edit_message(content=f"Move {FIELDS.get(order[index], 'this field')}.", view=view)
            view = PagedSelection(clicked, [(f"{index + 1}. {FIELDS.get(key, key)}", index) for index, key in enumerate(order)], select)
            view.interaction_check = self.interaction_check
            async def commit(target):
                await self.save(target, json.dumps(order))
            view.add_item(PanelButton("Save field order", commit))
            await clicked.response.edit_message(content="Choose which card field to move, then save the order.", view=view, embed=None)
        await show(interaction, initial=True)

    async def save(self, interaction, value, *, category=None, field=None):
        field = field or self.field
        category = category or self.section.lower()
        if field == "nickname":
            category = "general"
            await interaction.response.defer()
        try:
            if category == "permissions":
                roles = json.loads(value)
                self.validate_roles(roles, allow_administrator=True)
                changed = await self.repo.set_role_grants(self.config.guild_id, self.actor_id, field, roles, guard=self.edit_guard)
            else:
                if category == "roles" and value is not None:
                    self.validate_roles([value], allow_administrator=field == "admin_role")
                elif category == "community profiles" and field == "roles":
                    self.validate_roles(json.loads(value), community=True)
                elif field == "blocked_channels" and any(
                        not valid_channel(self.guild, field, channel) for channel in json.loads(value)):
                    raise ValueError("Choose text channels belonging to this guild.")
                changed = await self.repo.set_setting(
                    self.config.guild_id, self.actor_id, category, field, value, feature=self.feature, guard=self.edit_guard,
                )
        except (PermissionError, ValueError) as error:
            if interaction.response.is_done():
                await interaction.edit_original_response(content=str(error))
            else:
                await interaction.response.send_message(str(error), ephemeral=True)
            return
        status = "Saved." if changed else "No change."
        current = discord.utils.MISSING
        if field == "nickname":
            member = interaction.guild.me
            try:
                if member is None:
                    raise ValueError("PortalBot's server member is unavailable.")
                updated = await member.edit(nick=value, reason=f"PortalBot configuration by {self.actor_id}")
                current = updated.nick if updated is not None else value
                status = "Server nickname applied." if value else "Server nickname reset."
            except discord.Forbidden:
                status = "Nickname saved. Give PortalBot Change Nickname permission and save again."
            except discord.HTTPException:
                status = "Nickname saved. Discord could not apply it. Try saving again."
            except ValueError as error:
                status = str(error)
        section = WIZARD[value] if category == "setup" and self.wizard and value < 6 else self.section
        await self.redraw(interaction, section, field=None if category == "setup" else field,
                          status=status, current=current)

    async def upload_avatar(self, interaction):
        await interaction.response.send_modal(BotAvatarModal(self))

    async def reset_avatar(self, interaction):
        await self.apply_avatar(interaction, None)

    async def apply_avatar(self, interaction, attachment):
        await interaction.response.defer()
        member = interaction.guild.me
        try:
            if member is None:
                raise ValueError("PortalBot's server member is unavailable.")
            image = None
            if attachment is not None:
                if not 0 < attachment.size <= 2 * 1024 * 1024:
                    raise ValueError("Upload an image no larger than 2 MB.")
                async with asyncio.timeout(8):
                    image = await attachment.read()
                if not 0 < len(image) <= 2 * 1024 * 1024:
                    raise ValueError("Upload an image no larger than 2 MB.")
            try:
                updated = await member.edit(avatar=image, reason=f"PortalBot configuration by {self.actor_id}")
            except ValueError:
                raise ValueError("Upload a valid PNG, JPEG, GIF or WebP image.") from None
        except (OSError, TimeoutError, discord.HTTPException):
            await interaction.edit_original_response(content="Discord could not update the server avatar. Try again.")
            return
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        avatar = updated.guild_avatar if updated is not None else None
        await self.redraw(interaction, "General", field="bot_avatar",
                          status="Server avatar updated." if attachment else "Server avatar reset.",
                          current=avatar.url if avatar else None)

    def validate_roles(self, identifiers, *, community=False, allow_administrator=False):
        for identifier in identifiers:
            role = valid_role(self.guild, identifier)
            if (not role or role.permissions.administrator and not allow_administrator
                    or community and not safe_role(self.guild, role)):
                raise ValueError("Choose eligible, assignable roles from this guild.")

    async def toggle(self, interaction):
        from utils.minecraft.admin import ConfirmOperation

        enabled = self.field not in self.config.enabled_modules

        async def apply(confirmed):
            current = await self.repo.guild(self.config.guild_id)
            if (self.field in current.enabled_modules) == enabled:
                raise ValueError("Module availability changed. Reopen the settings.")
            await self.save(confirmed, enabled)

        action = "Enable" if enabled else "Disable"
        await interaction.response.send_message(
            f"{action} {MODULES.get(self.field, self.field)}? Existing settings and history are retained.",
            view=ConfirmOperation(interaction, apply), ephemeral=True,
        )

    async def assign(self, interaction, channel_id):
        from utils.minecraft.admin import ConfirmOperation

        approved = approved_build_forum_id(self.guild.id) if self.field == "submission_forum_id" else self.channel
        if channel_id != approved or not valid_channel(interaction.guild, self.field, channel_id):
            await interaction.response.send_message("Choose the approved Beta destination with the required bot permissions.", ephemeral=True)
            return

        async def apply(confirmed):
            if not valid_channel(confirmed.guild, self.field, channel_id):
                raise ValueError("The bot no longer has access to the approved channel.")
            await self.save(confirmed, channel_id)

        await interaction.response.send_message(
            f"Set the {CHANNELS[self.field].lower()} destination to <#{channel_id}>? Enabled jobs may use it.",
            view=ConfirmOperation(interaction, apply), ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    async def clear(self, interaction):
        await self.save(interaction, None)

    async def advance(self, interaction):
        await self.save(interaction, self.config.setup_step + 1, category="setup", field="setup_step")

    async def resume(self, interaction):
        from .configuration_wizard import open_wizard

        await open_wizard(interaction, "guild")

    async def preview(self, interaction):
        from utils.profile.__profile_commands import show_display_card

        if not self.config.module_enabled("profile"):
            await interaction.response.send_message("Enable Community Profiles and finish setup to preview a card.", ephemeral=True)
            return
        await show_display_card(interaction, interaction.user, "Community", new_message=True)

    async def confirm_reset(self, interaction):
        view = discord.ui.View(timeout=60)
        async def reset(confirm):
            if not await self.interaction_check(confirm):
                return
            changed = await self.repo.reset_branding(self.config.guild_id, self.actor_id, self.feature)
            await confirm.response.edit_message(content="Branding reset." if changed else "No override to reset.", view=None)

        view.add_item(PanelButton("Confirm reset", reset))
        await interaction.response.send_message("Reset this feature's branding overrides?", view=view, ephemeral=True)


class ChannelPicker(discord.ui.ChannelSelect):
    def __init__(self, panel):
        self.panel = panel
        core = isinstance(panel, CoreGuildConfigPanel)
        multiple = panel.field == "blocked_channels"
        current = panel.current() if core else None
        ids = json.loads(current or "[]") if multiple else [current] if current else []
        defaults = [channel for key in ids if (channel := panel.guild.get_channel(int(key))) is not None]
        super().__init__(
            row=2, placeholder="Choose excluded channels" if multiple else "Choose the approved destination or clear it",
            channel_types=[discord.ChannelType.forum if panel.field == "submission_forum_id"
                           else discord.ChannelType.text],
            min_values=0, max_values=25 if multiple else 1, default_values=defaults[:25],
        )

    async def callback(self, interaction):
        if isinstance(self.panel, CoreGuildConfigPanel) and self.panel.field != "blocked_channels" and self.values:
            await self.panel.assign(interaction, self.values[0].id)
            return
        ids = [str(channel.id) for channel in self.values]
        value = json.dumps(sorted(ids)) if self.panel.field == "blocked_channels" else (ids[0] if ids else None)
        await self.panel.save(interaction, value)


class RolePicker(discord.ui.RoleSelect):
    def __init__(self, panel):
        self.panel = panel
        community = panel.section == "Community Profiles"
        defaults = []
        if community or isinstance(panel, CoreGuildConfigPanel) and panel.section == "Permissions":
            defaults = [role for role_id in json.loads(panel.current() or "[]")
                        if (role := panel.guild.get_role(int(role_id))) is not None][:25]
        elif isinstance(panel, CoreGuildConfigPanel) and panel.current():
            role = panel.guild.get_role(int(panel.current()))
            defaults = [role] if role else []
        super().__init__(
            row=2, placeholder="Select guild roles", min_values=0,
            max_values=25 if community or panel.section == "Permissions" else 1,
            default_values=defaults,
        )

    async def callback(self, interaction):
        ids = [str(role.id) for role in self.values]
        value = json.dumps(sorted(ids)) if self.panel.section in {"Permissions", "Community Profiles"} else (ids[0] if ids else None)
        await self.panel.save(interaction, value)


class CommunityFieldsPicker(discord.ui.Select):
    def __init__(self, panel):
        self.panel = panel
        selected = set(json.loads(panel.current()))
        super().__init__(
            row=2, placeholder="Choose visible fields", min_values=0, max_values=len(FIELDS),
            options=[discord.SelectOption(label=label, value=key, default=key in selected)
                     for key, label in FIELDS.items()],
        )

    async def callback(self, interaction):
        await self.panel.save(interaction, normalize_setting("visible", self.values))


class GuildConfigPanel(discord.ui.View):
    def __init__(self, guild, actor_id, section="Overview", field=None, feature="", wizard=False):
        super().__init__(timeout=300)
        self.guild = guild
        self.actor_id = actor_id
        self.section = section
        self.field = field
        self.feature = feature
        self.wizard = wizard
        self.config = guild_config(guild.id)
        self.prefs = preferences(guild.id)
        self.step = self.prefs.setup_step if self.prefs else 6
        self.add_item(PanelSelect(self, [(s, s) for s in SECTIONS], section, self.navigate))
        available_modules = [(key, label) for key, label in MODULES.items() if module_available(guild.id, key)]
        channel_fields = {key: label for key, label in CHANNELS.items()
                          if legacy_realm_guild(guild.id) or key not in MRP_CHANNEL_FIELDS}
        fields = {
            "General": GENERAL, "Branding": BRAND_FIELDS,
            "Channels": channel_fields, "Roles": ROLES,
            "Permissions": {key: label for key, label in MODULES.items() if key in DELEGABLE_MODULES and module_available(guild.id, key)},
            "Modules": dict(available_modules), "Community Profiles": CARD_OPTIONS,
        }
        if section in fields:
            settings_row = 2 if section == "Branding" else 1
            self.add_item(PanelSelect(self, fields[section].items(), "Select a setting", self.select_field, row=settings_row))
        if section == "Branding":
            choices = [("guild", "Guild defaults"), ("utility", "Utility"), *available_modules]
            self.add_item(PanelSelect(
                self, choices, "Apply branding to", self.select_feature, row=1, selected=self.feature or "guild",
            ))
            if feature:
                self.add_item(PanelButton("Reset feature branding", self.confirm_feature_reset, row=3))
        if section == "Community Profiles":
            self.add_item(PanelButton("Preview community card", self.preview_community_card, row=3))
            if field == "visible":
                self.add_item(CommunityFieldsPicker(self))
            elif field == "roles":
                self.add_item(RolePicker(self))
        if field:
            if section == "Branding" and field != "nickname":
                self.add_item(PanelButton("Reset property", self.reset_property, row=3))
            elif section == "Channels":
                self.add_item(ChannelPicker(self))
            elif section in {"Roles", "Permissions"}:
                self.add_item(RolePicker(self))
            elif section == "Modules" and module_available(guild.id, field):
                self.add_item(PanelButton("Disable" if module_selected(guild.id, field) else "Enable", self.toggle))
        if self.step < 6:
            if wizard:
                self.add_item(PanelButton("Finish setup" if self.step == 5 else "Continue setup", self.next_step,
                                          style=discord.ButtonStyle.primary))
            else:
                self.add_item(PanelButton("Resume setup", self.resume, style=discord.ButtonStyle.primary))

    async def interaction_check(self, interaction):
        if (interaction.guild_id == self.guild.id and interaction.user.id == self.actor_id
                and guild_administrator(interaction.guild, interaction.user)):
            return True
        await interaction.response.send_message("Only the original guild administrator can use this panel.", ephemeral=True)
        return False

    async def on_error(self, interaction, error, item):
        _log.error("Guild configuration interaction failed", exc_info=error)
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send("The configuration action could not be completed.", ephemeral=True)

    def current(self):
        if not self.field:
            return None
        if self.field == "nickname":
            return self.prefs.nickname if self.prefs else None
        if self.field == "timezone":
            return self.prefs.timezone if self.prefs else "UTC"
        if self.section == "Branding":
            row = GuildBranding.get_or_none(
                (GuildBranding.guild_id == str(self.guild.id)) & (GuildBranding.feature == self.feature)
            )
            value = getattr(row, self.field, None)
            return f"#{value:06X}" if self.field == "color" and value is not None else value
        if self.section == "Community Profiles":
            value = getattr(card_settings(self.guild.id), self.field)
            if self.field == "inherit_branding":
                return "yes" if value else "no"
            if self.field == "accent" and value is not None:
                return f"#{value:06X}"
            if self.field == "ordering":
                return ", ".join(json.loads(value))
            return value
        if self.section in {"Channels", "Roles"}:
            return channel_value(self.guild, self.config, self.field)
        if self.section == "Permissions":
            grants = GuildRoleGrant.select().where(
                (GuildRoleGrant.guild_id == str(self.guild.id)) & (GuildRoleGrant.module == self.field)
            )
            return ", ".join(f"<@&{grant.role_id}>" if valid_role(self.guild, grant.role_id)
                             else f"Missing role ({grant.role_id})" for grant in grants)
        return getattr(self.config, self.field, None)

    def embed(self):
        description = ""
        if self.wizard and self.step < 6:
            description = f"Setup step {self.step + 1}/6 · {STAGES[self.step]}\nChanges save as you go. Optional settings can be skipped."
        embed = discord.Embed(title=f"Guild configuration · {self.section}", description=description or None,
                              color=discord.Color.blurple())
        if self.wizard and self.step == 0 and self.section == "Overview":
            bot_member = self.guild.me
            missing = []
            if bot_member is not None:
                permissions = bot_member.guild_permissions
                missing = [label for name, label in (
                    ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
                    ("manage_roles", "Manage Roles"),
                ) if not getattr(permissions, name)]
                if bot_member.top_role.is_default():
                    missing.append("A bot role above any roles it will manage")
            embed.add_field(name="PortalBot permissions", value=", ".join(missing) or "Review channel permissions when assigning optional modules.", inline=False)
        if self.wizard and self.section == "Branding":
            embed.add_field(name="Community information", value="Use General to set the community name, description, and invite.", inline=False)
        if self.wizard and self.section == "Permissions":
            embed.add_field(name="Administrator role", value="Use Roles to assign a server-wide administrator role. Use Permissions to assign staff roles for individual features.", inline=False)
        if self.section in {"Overview", "Modules"}:
            embed.add_field(name="Community", value=self.config.server_name or self.guild.name, inline=False)
            if self.section == "Overview":
                embed.add_field(name="Setup", value="Complete" if self.step >= 6 else STAGES[self.step])
            states = []
            for key, label in MODULES.items():
                if not module_available(self.guild.id, key):
                    continue
                state, missing = readiness(self.guild, self.config, key)
                states.append(f"**{label}** · {state}" + (f" ({', '.join(missing)})" if missing else ""))
            embed.add_field(name="Community modules", value="\n".join(states), inline=False)
        elif self.section == "Branding":
            resolved = resolve_branding(self.guild.id, self.feature)
            scope_label = "Utility" if self.feature == "utility" else MODULES.get(self.feature, "Guild defaults")
            embed.add_field(name="Preview scope", value=scope_label)
            embed.set_author(name="PortalBot")
            embed.set_footer(text="PortalBot · Branding preview")
            brand_embed(embed, self.guild.id, self.feature)
            # Keep the resolved result available even when a configured image fails to render.
            embed.add_field(name="Custom settings", value=", ".join(BRAND_FIELDS[k] for k in resolved) or "None", inline=False)
        elif self.section == "Integrations":
            embed.add_field(name="Unavailable", value="\n".join(FUTURE), inline=False)
        elif self.section == "Community Profiles":
            embed.description = (
                f"Artwork presets: {', '.join(ARTWORK)}. You can also use Discord CDN image links. "
                "Set field order with comma-separated keys. Unlisted fields follow in their default order."
            )
            embed.add_field(name="Field keys", value=", ".join(FIELDS), inline=False)
        elif self.section == "Channels":
            lines = []
            for field, label in CHANNELS.items():
                if field in MRP_CHANNEL_FIELDS and not legacy_realm_guild(self.guild.id):
                    continue
                value = channel_value(self.guild, self.config, field)
                if field == "blocked_channels":
                    lines.append(f"**{label}** · " + (str(value)[:150] if value else "Unassigned"))
                    continue
                channel = valid_channel(self.guild, field, value)
                lines.append(f"**{label}** · " + (channel.mention if channel else "Missing or invalid"))
            embed.add_field(name="Assignments", value="\n".join(lines), inline=False)
        elif self.section == "Roles":
            lines = []
            for key, label in ROLES.items():
                role = valid_role(self.guild, channel_value(self.guild, self.config, key))
                lines.append(f"**{label}** · " + (role.mention if role else "Missing or invalid"))
            embed.add_field(name="Assignments", value="\n".join(lines), inline=False)
        if self.field and self.section not in {"Modules"}:
            value = self.current()
            embed.add_field(name="Selected setting", value=f"{self.field.replace('_', ' ')}\n{str(value)[:850] if value is not None else 'Inherited or unassigned'}", inline=False)
        return embed

    async def redraw(self, interaction, section=None, field=None, feature=None, wizard=None):
        panel = GuildConfigPanel(
            interaction.guild, self.actor_id, section or self.section, field,
            self.feature if feature is None else feature, self.wizard if wizard is None else wizard,
        )
        await interaction.response.edit_message(embed=panel.embed(), view=panel)

    async def navigate(self, interaction, section):
        await self.redraw(interaction, section, wizard=False)

    async def select_field(self, interaction, field):
        if self.section in {"General", "Branding"} or (
            self.section == "Community Profiles" and field not in {"roles", "visible"}
        ):
            panel = GuildConfigPanel(
                interaction.guild, self.actor_id, self.section, field, self.feature, self.wizard,
            )
            labels = {"Branding": BRAND_FIELDS, "Community Profiles": CARD_OPTIONS}.get(self.section, GENERAL)
            if field == "nickname":
                labels = GENERAL
            await interaction.response.send_modal(SettingModal(panel, labels[field], panel.current()))
            return
        await self.redraw(interaction, field=field)

    async def select_feature(self, interaction, feature):
        await self.redraw(interaction, field=self.field, feature="" if feature == "guild" else feature)

    async def preview_community_card(self, interaction):
        if not module_selected(interaction.guild_id, "profile"):
            await interaction.response.send_message("Enable Player profiles to preview the card.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        _, profile = refresh_member(interaction.user)
        card = await generate_community_card(interaction.user, profile, own=True)
        await interaction.edit_original_response(attachments=[card])

    async def confirm_feature_reset(self, interaction):
        confirmation = discord.ui.View(timeout=60)

        async def reset(confirmed):
            if not await self.interaction_check(confirmed):
                return
            try:
                changed = reset_feature_branding(confirmed, self.feature)
            except PermissionError as exc:
                await confirmed.response.send_message(str(exc), ephemeral=True)
                return
            await confirmed.response.edit_message(
                content="Feature branding reset." if changed else "No overrides were set.", view=None,
            )
            if changed:
                await notify_audit(confirmed, "branding", self.feature)

        confirmation.add_item(PanelButton("Confirm reset", reset, style=discord.ButtonStyle.danger))
        await interaction.response.send_message(
            "Reset all overrides for this feature to their inherited values?", view=confirmation, ephemeral=True,
        )

    async def reset_property(self, interaction):
        await self.save(interaction, None)

    async def toggle(self, interaction):
        await self.save(interaction, not module_selected(interaction.guild_id, self.field))

    async def resume(self, interaction):
        if self.step < 6:
            await self.redraw(interaction, WIZARD[self.step], wizard=True)

    async def next_step(self, interaction):
        await self.save(interaction, self.step + 1, category="setup", field="setup_step")

    async def save(self, interaction, value, *, category=None, field=None):
        field = field or self.field
        category = category or ("general" if field == "nickname" else self.section.lower())
        if value is None and category in {"roles", "channels"} and field not in {
            "audit_channel", "submission_forum_id", "announce_role_id", "announce_channel_id", "discussion_channel_id", "rules_channel_id"
        }:
            value = "0"
        try:
            changed = update_setting(interaction, category, field, value,
                                     feature=self.feature if category == "branding" else "")
        except (ValueError, PermissionError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        nickname_failed = False
        if field == "nickname" and interaction.guild.me and interaction.guild.me.nick != value:
            await interaction.response.defer()
            try:
                await interaction.guild.me.edit(nick=value, reason="PortalBot guild branding")
            except discord.HTTPException:
                nickname_failed = True
        panel = GuildConfigPanel(interaction.guild, self.actor_id, self.section, self.field, self.feature, self.wizard)
        if category == "setup":
            panel = GuildConfigPanel(interaction.guild, self.actor_id,
                                     WIZARD[panel.step] if panel.step < 6 else "Overview", wizard=panel.step < 6)
        status = "Saved." if changed else "No change."
        if nickname_failed:
            status = "Nickname saved. Discord refused to apply it; check Change Nickname permission."
        if interaction.response.is_done():
            await interaction.edit_original_response(content=status, embed=panel.embed(), view=panel)
        else:
            await interaction.response.edit_message(content=status, embed=panel.embed(), view=panel)
        if changed:
            await notify_audit(interaction, category, field)
