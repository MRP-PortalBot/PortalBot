"""Ephemeral guild administration panel with stage-aware navigation."""
import json

import discord

from utils.core_features.__branding import BRAND_FIELDS, brand_embed, resolve_branding
from utils.core_features.__guild import DELEGABLE_MODULES, MODULES, guild_administrator, guild_config, legacy_realm_guild, module_available, module_selected
from utils.database.__guild_models import GuildBranding, GuildRoleGrant
from utils.database.core_configuration import BETA_CHANNEL, BETA_GUILD, LEVEL_FIELDS, PREFERENCES, ROUTES, CoreConfiguration
from utils.helpers.__logging_module import get_log
from utils.profile.__community_card import (
    ARTWORK, CARD_OPTIONS, FIELDS, card_settings, generate_community_card, normalize_setting,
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
        super().__init__(title=label)
        self.panel = panel
        self.value = discord.ui.TextInput(label=label, default=str(current or "")[:2048],
                                          max_length=2048, required=False)
        self.add_item(self.value)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        try:
            field = self.panel.field
            normalizer = {
                "Branding": normalize_brand, "Community Profiles": normalize_setting,
            }.get(self.panel.section, normalize_general)
            value = normalizer(field, self.value.value)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.panel.save(interaction, value)


class CoreGuildConfigPanel(discord.ui.View):
    sections = ("Overview", "General", "Branding", "Modules", "Channels")

    def __init__(self, interaction, repository, config, preferences, section, wizard, *,
                 field=None, feature="", edit_message=None):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.repo = repository
        self.config = config
        self.prefs = preferences
        self.section = section
        self.wizard = wizard
        self.field = field
        self.feature = feature
        self.edit_message = edit_message or interaction.edit_original_response
        self.add_item(PanelSelect(self, [(s, s) for s in self.sections], "Configuration section",
                                  self.navigate, selected=section))
        options = {
            "General": {key: GENERAL[key] for key in PREFERENCES | LEVEL_FIELDS},
            "Branding": BRAND_FIELDS,
            "Modules": MODULES,
            "Channels": {key: CHANNELS[key] for key in ROUTES},
        }.get(section, {})
        self.field_label = options.get(field)
        if options:
            self.add_item(PanelSelect(self, options.items(), "Select a setting", self.select_field,
                                      row=1, selected=field))
        if section == "Branding":
            self.add_item(PanelSelect(self, {"guild": "Guild defaults", "utility": "Utility", **MODULES}.items(),
                                      "Branding scope", self.select_feature, row=2, selected=feature or "guild"))
        if section == "Modules" and field:
            self.add_item(PanelButton("Disable" if field in config.enabled_modules else "Enable", self.toggle, row=3))
        if section == "Channels" and field:
            self.add_item(PanelButton("Use authorized test channel", self.assign, row=3))
            self.add_item(PanelButton("Clear assignment", self.clear, row=3))
        if config.setup_step < 6:
            self.add_item(PanelButton("Finish setup" if config.setup_step == 5 else "Continue setup",
                                      self.advance, style=discord.ButtonStyle.primary))

    def embed(self):
        title = f"Guild configuration · {self.section}"
        description = self.prefs.get("display_name") or "PortalBot Beta"
        if self.wizard and self.config.setup_step < 6:
            description = f"Setup step {self.config.setup_step + 1}/6 · {STAGES[self.config.setup_step]}"
        embed = discord.Embed(title=title, description=description, color=discord.Color.blurple())
        if self.section in {"Overview", "Modules"}:
            selected = [label for key, label in MODULES.items() if key in self.config.enabled_modules]
            embed.add_field(name="Enabled modules", value=", ".join(selected) or "None", inline=False)
        if self.section == "Channels":
            embed.add_field(name="Beta channel", value=f"<#{BETA_CHANNEL}>", inline=False)
        if self.field_label:
            embed.add_field(name="Selected setting", value=self.field_label, inline=False)
        return embed

    async def interaction_check(self, interaction):
        if (interaction.guild_id == BETA_GUILD and interaction.user.id == self.actor_id
                and interaction.user.guild_permissions.administrator):
            return True
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return False

    async def redraw(self, interaction, section, *, field=None, feature=None, status=None):
        config = await self.repo.guild(BETA_GUILD)
        if not config:
            await interaction.response.send_message("Guild configuration is unavailable.", ephemeral=True)
            return
        panel = CoreGuildConfigPanel(interaction, self.repo, config, await self.repo.preferences(BETA_GUILD),
                                   section, self.wizard, field=field, feature=self.feature if feature is None else feature,
                                   edit_message=self.edit_message)
        await interaction.response.edit_message(content=status, embed=panel.embed(), view=panel)

    async def navigate(self, interaction, section):
        await self.redraw(interaction, section)

    async def select_feature(self, interaction, feature):
        await self.redraw(interaction, self.section, field=self.field, feature="" if feature == "guild" else feature)

    async def select_field(self, interaction, field):
        if self.section in {"Modules", "Channels"}:
            await self.redraw(interaction, self.section, field=field)
            return
        panel = CoreGuildConfigPanel(interaction, self.repo, self.config, self.prefs, self.section, self.wizard,
                                    field=field, feature=self.feature, edit_message=self.edit_message)
        if self.section == "Branding":
            current = (await self.repo.branding(BETA_GUILD, self.feature)).get(field)
            if field == "color" and current is not None:
                current = f"#{current:06X}"
            label = BRAND_FIELDS[field]
        else:
            current = self.prefs.get((PREFERENCES | LEVEL_FIELDS)[field])
            if field == "enable_weekly_audit":
                current = "true" if current else "false"
            label = GENERAL[field]
        await interaction.response.send_modal(SettingModal(panel, label, current))
        await self.edit_message(embed=panel.embed(), view=panel)

    async def save(self, interaction, value, *, category=None, field=None):
        field = field or self.field
        category = category or self.section.lower()
        try:
            changed = await self.repo.set_setting(
                BETA_GUILD, self.actor_id, category, field, value, feature=self.feature,
            )
        except (PermissionError, ValueError) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        section = self.section
        if category == "setup" and self.wizard and value < 6:
            section = WIZARD[value] if WIZARD[value] in self.sections else "Overview"
        await self.redraw(interaction, section, field=None if category == "setup" else field,
                          status="Saved." if changed else "No change.")

    async def toggle(self, interaction):
        await self.save(interaction, self.field not in self.config.enabled_modules)

    async def assign(self, interaction):
        if not valid_channel(interaction.guild, self.field, BETA_CHANNEL):
            await interaction.response.send_message("The bot lacks access to the approved channel.", ephemeral=True)
            return
        await self.save(interaction, BETA_CHANNEL)

    async def clear(self, interaction):
        await self.save(interaction, None)

    async def advance(self, interaction):
        await self.save(interaction, self.config.setup_step + 1, category="setup", field="setup_step")


class ChannelPicker(discord.ui.ChannelSelect):
    def __init__(self, panel):
        self.panel = panel
        super().__init__(
            row=2, placeholder="Select guild channels",
            channel_types=[discord.ChannelType.forum if panel.field == "submission_forum_id"
                           else discord.ChannelType.text],
            min_values=0, max_values=25 if panel.field == "blocked_channels" else 1,
        )

    async def callback(self, interaction):
        ids = [str(channel.id) for channel in self.values]
        value = json.dumps(sorted(ids)) if self.panel.field == "blocked_channels" else (ids[0] if ids else None)
        await self.panel.save(interaction, value)


class RolePicker(discord.ui.RoleSelect):
    def __init__(self, panel):
        self.panel = panel
        community = panel.section == "Community Profiles"
        defaults = []
        if community:
            defaults = [role for role_id in json.loads(panel.current())
                        if (role := panel.guild.get_role(int(role_id))) is not None]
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
            "General": GENERAL, "Branding": {**BRAND_FIELDS, "nickname": "Bot nickname (guild-wide)"},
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
