"""Private administrator controls for the Beta Minecraft integration."""

import discord

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft
from .bedrock.errors import RealmsError


def is_admin(interaction):
    return (
        interaction.guild_id in BETA_MINECRAFT_CHANNELS
        and getattr(interaction.client, "core_database", None) is not None
        and interaction.permissions.administrator
    )


class ScopedAdminView(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=300)
        self.guild_id = interaction.guild_id
        self.actor = interaction.user.id

    async def interaction_check(self, interaction):
        if is_admin(interaction) and (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor):
            return True
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return False


class CoastalModuleView(ScopedAdminView):
    @discord.ui.button(label="Toggle Minecraft")
    async def toggle(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        config = CoreConfiguration(interaction.client.core_database)
        guild = await config.guild(self.guild_id)
        enabled = guild is None or "minecraft" not in guild.enabled_modules
        await config.set_setting(self.guild_id, self.actor, "modules", "minecraft", enabled)
        button.label = "Disable Minecraft" if enabled else "Enable Minecraft"
        await interaction.edit_original_response(content=f'Minecraft is {"enabled" if enabled else "disabled"}.', view=self)


async def configure_module(interaction):
    if not is_admin(interaction):
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    config = await CoreConfiguration(interaction.client.core_database).guild(interaction.guild_id)
    enabled = bool(config and config.module_enabled("minecraft"))
    view = CoastalModuleView(interaction)
    view.toggle.label = "Disable Minecraft" if enabled else "Enable Minecraft"
    await interaction.edit_original_response(content=f'Minecraft is {"enabled" if enabled else "disabled"}.',
                                            view=view)


class AdminForm(discord.ui.Modal):
    def __init__(self, view, title, fields, handler):
        super().__init__(title=title)
        self.view = view
        self.handler = handler
        for label, required, default in fields:
            self.add_item(discord.ui.TextInput(label=label, required=required, default=default, max_length=200))

    async def on_submit(self, interaction):
        if not await self.view.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.handler(interaction, *(item.value.strip() for item in self.children))
        except (ValueError, RealmsError) as error:
            await interaction.followup.send(f"Minecraft update failed ({error}).", ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())


class MinecraftAdminView(ScopedAdminView):
    def __init__(self, interaction):
        super().__init__(interaction)
        self.runtime = interaction.client.minecraft_runtime
        self.repo = CoreMinecraft(interaction.client.core_database, self.guild_id)

    @discord.ui.button(label="Accounts")
    async def list_accounts(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            accounts = await self.runtime.accounts(self.guild_id)
        except RealmsError as error:
            await interaction.followup.send(f"Account storage is unavailable ({error}).", ephemeral=True)
            return
        lines = [f"`{ref}` · {discord.utils.escape_markdown(tag)}" for ref, tag, revoked in accounts if not revoked]
        await interaction.followup.send("\n".join(lines)[:1900] or "No authorized accounts.", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Authorize account")
    async def authorize(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Microsoft authorization", [
            ("Expected Xbox gamertag", True, None), ("Account reference for reauthorization", False, None),
        ], self.authorize_account))

    async def authorize_account(self, interaction, gamertag, ref):
        async def announce(challenge):
            await interaction.edit_original_response(content=(
                f"Open {challenge.verification_uri} yourself, sign in to the expected account, "
                f"and enter `{challenge.user_code.value}`. Keep this device code private."
            ))

        try:
            name, ref = await self.runtime.authorize(interaction, gamertag, ref, announce)
        except RealmsError:
            await interaction.edit_original_response(content="Authorization failed or expired. Open a new authorization form.")
            return
        await interaction.edit_original_response(content=f"Authorized {discord.utils.escape_markdown(name)}. Account reference `{ref}`.",
                                                 allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Discover Realms")
    async def discovery(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Discover Realms", [
            ("Account reference", True, None),
        ], self.discover))

    async def discover(self, interaction, ref):
        realms = await self.runtime.discover(self.guild_id, self.actor, ref)
        if not realms:
            await interaction.edit_original_response(content="No accessible Realms.")
            return
        view = RealmDiscoveryView(interaction, self.runtime, self.repo, ref, realms)
        await interaction.edit_original_response(content="Select an accessible Realm to connect.", view=view)

    @discord.ui.button(label="Disconnect / revoke")
    async def stop(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Disconnect or revoke", [
            ("Action (disconnect or revoke)", True, None), ("Connection ID or account reference", True, None),
            ("Type CONFIRM", True, None),
        ], self.stop_connection))

    async def stop_connection(self, interaction, action, identifier, confirmation):
        if confirmation != "CONFIRM":
            raise ValueError("Enter CONFIRM to continue")
        if action == "disconnect":
            await self.repo.disconnect(self.actor, identifier)
        elif action == "revoke":
            await self.runtime.revoke(self.guild_id, self.actor, identifier)
        else:
            raise ValueError("Enter disconnect or revoke")
        await interaction.edit_original_response(content="Stopped. Historical activity and season associations were retained.")

    @discord.ui.button(label="Season")
    async def season(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Create or edit community season", [
            ("Season number", True, None), ("Name", True, None), ("Start date (YYYY-MM-DD)", False, None),
            ("End date (YYYY-MM-DD)", False, None), ("Logo HTTPS URL", False, None),
        ], self.save_season))

    async def save_season(self, interaction, number, name, starts, ends, logo):
        from datetime import date

        await self.repo.save_season(self.actor, int(number), name, date.fromisoformat(starts) if starts else None,
                                    date.fromisoformat(ends) if ends else None, logo)
        await interaction.edit_original_response(content="Season saved.")

    @discord.ui.button(label="Activate season", row=1)
    async def activate(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Activate community season", [
            ("Season number", True, None), ("Connection IDs (comma separated)", False, None),
            ("Type ACTIVATE", True, None),
        ], self.activate_season))

    async def activate_season(self, interaction, number, connections, confirm):
        if confirm != "ACTIVATE":
            raise ValueError("Type ACTIVATE to confirm this change")
        identifiers = [value.strip() for value in connections.split(",") if value.strip()]
        await self.repo.activate_season(self.actor, int(number), identifiers)
        await interaction.edit_original_response(content="Active season updated. History was retained.")


    @discord.ui.button(label="Publications", row=1)
    async def publication(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Minecraft publication", [
            ("Feature: panel, timeline, leaderboard, story", True, None),
            ("Connection ID (blank for community)", False, None),
            ("Enabled (yes / no)", True, "yes"),
            ("Title override (optional)", False, None),
            ("Options JSON (optional)", False, None),
        ], self.save_publication))

    async def save_publication(self, interaction, kind, connection, enabled, title, options):
        from datetime import datetime, time, timezone
        import json

        if enabled not in {"yes", "no"}:
            raise ValueError("Use yes or no")
        defaults = {"time": "00:05", "scope": "current", "minimum": 0, "season_name": True,
                    "summary": True, "screenshots": True, "categories": [], "profile": False,
                    "background": "#101a25", "accent": "#f6b46d", "gallery": False, "mentions": False, "timezone": ""}
        config = json.loads(options) if options else {}
        if not isinstance(config, dict) or set(config) - set(defaults):
            raise ValueError("Unsupported publication option")
        settings = defaults | config | {"enabled": enabled == "yes", "title": title}
        if settings["scope"] not in {"current", "weekly", "monthly", "lifetime"}:
            raise ValueError("Choose current, weekly, monthly or lifetime")
        if type(settings["minimum"]) is not int or not 0 <= settings["minimum"] <= 525600:
            raise ValueError("Minimum is a nonnegative number of minutes")
        if any(type(settings[key]) is not bool for key in ("season_name", "summary", "screenshots", "profile", "gallery", "mentions")):
            raise ValueError("Use JSON booleans for publication switches")
        if not isinstance(settings["categories"], list) or any(
                category not in ("screenshots","events","posts") for category in settings["categories"]):
            raise ValueError("Stories categories are screenshots, events and posts")
        if not isinstance(settings["time"], str) or len(settings["time"]) != 5:
            raise ValueError("Use HH:MM for publication time")
        import re
        if any(not isinstance(settings[key], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", settings[key])
               for key in ("background", "accent")):
            raise ValueError("Use #RRGGBB background and accent colors")
        from pytz import all_timezones_set
        if not isinstance(settings["timezone"], str) or (
                settings["timezone"] and settings["timezone"] not in all_timezones_set):
            raise ValueError("Choose an IANA timezone, such as America/Chicago")
        settings["time"] = time.fromisoformat(settings["time"]).strftime("%H:%M")
        previous = await self.repo.publication_configs()
        identifier = int(connection) if connection else None
        existing = next((row["details"] for row in previous if row["kind"] == kind
                         and row["connection_id"] == identifier), {})
        settings["baseline"] = existing.get("baseline", datetime.now(timezone.utc).isoformat())
        await self.repo.publication_config(self.actor, kind, identifier, settings)
        destination = BETA_MINECRAFT_CHANNELS[self.guild_id]
        await interaction.edit_original_response(content=f"Saved. Beta publication destination is <#{destination}>.",
                                                 allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Import Story history", row=1)
    async def import_form(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Archive historical Stories", [
            ("Connection ID", True, None),
            ("Start date UTC (optional)", False, None),
            ("End date UTC (optional)", False, None),
            ("Type IMPORT or ALL", True, None),
        ], self.import_stories))

    async def import_stories(self, interaction, connection, start, end, confirmation):
        from datetime import date, datetime, time, timedelta, timezone

        if not (confirmation == "ALL" and not (start or end) or confirmation == "IMPORT" and start and end):
            raise ValueError("Enter both dates and IMPORT, or leave both blank and confirm ALL")
        since = datetime.combine(date.fromisoformat(start), time.min, timezone.utc) if start else None
        until = datetime.combine(date.fromisoformat(end) + timedelta(days=1), time.min, timezone.utc) if end else None
        if since and until <= since:
            raise ValueError("Check the selected date range")
        channel = await self.runtime.publications.channel(self.guild_id)
        settings = next((row["details"] for row in await self.repo.publication_configs()
                         if row["kind"] == "story" and row["connection_id"] == int(connection)), None)
        if settings is None:
            raise ValueError("Configure Stories for this connection first")
        count = await self.runtime.publications.stories(
            self.repo, channel, int(connection), settings, history=True, since=since, until=until,
        )
        await self.repo.audit(self.actor, "import_story_history", str(connection))
        await interaction.edit_original_response(content=f"Reviewed {count} Stories for archival. Discord history was left untouched.")


    @discord.ui.button(label="Realm staff", row=1)
    async def staff(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Delegate Realm operations", [
            ("Discord role ID", True, None), ("grant or revoke", True, None),
        ], self.set_staff))

    async def set_staff(self, interaction, role_id, action):
        if action not in {"grant", "revoke"}:
            raise ValueError("Enter grant or revoke")
        role = interaction.guild.get_role(int(role_id))
        if role is None or role.is_default() or role.managed or (action == "grant" and role.permissions.administrator):
            raise ValueError("Choose an assignable staff role in this guild")
        await self.repo.set_staff_role(self.actor, role.id, action == "grant")
        await interaction.edit_original_response(content="Realm staff assignment saved.")


class RealmDiscoveryView(ScopedAdminView):
    def __init__(self, interaction, runtime, repo, account, realms):
        super().__init__(interaction)
        self.runtime, self.repo, self.account, self.realms = runtime, repo, account, realms
        self.page = 0
        self.select = discord.ui.Select(placeholder="Realm", options=self.options())
        self.select.callback = self.choose
        self.add_item(self.select)
        self.controls()

    def options(self):
        return [discord.SelectOption(label=realm.name[:100], value=realm.id)
                for realm in self.realms[self.page * 25:(self.page + 1) * 25]]

    def controls(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * 25 >= len(self.realms)

    @discord.ui.button(label="Previous", row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.select.options = self.options()
        self.controls()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Next", row=1)
    async def next(self, interaction, button):
        self.page = min((len(self.realms) - 1) // 25, self.page + 1)
        self.select.options = self.options()
        self.controls()
        await interaction.response.edit_message(view=self)

    async def choose(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        selected = self.select.values[0]
        try:
            await self.runtime.connect(self.guild_id, self.actor, self.account, selected)
        except (ValueError, RealmsError) as error:
            await interaction.followup.send(f"Connection failed ({error}).", ephemeral=True)
            return
        await interaction.followup.send("Realm connected.", ephemeral=True)
