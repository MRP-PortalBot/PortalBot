"""Typed, guild-scoped editing of Minecraft publication drafts."""
from datetime import datetime, time, timezone
import re

import discord
from pytz import all_timezones_set

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS
from .admin import AdminForm, PagedSelection, ScopedAdminView


PUBLICATION_TYPES = {"panel": "Realm status panel", "timeline": "Activity timeline",
                     "leaderboard": "Playtime leaderboard", "story": "Realm Stories", "metrics": "Realms Pro metrics"}
FLAGS = {
    "timeline": {"realm_only": "Only the selected Realm", "season_name": "Show season name", "summary": "Include activity summary"},
    "story": {"screenshots": "Include screenshots", "mentions": "Allow linked author mentions",
              "gallery": "Stage gallery screenshots"},
    "leaderboard": {"realm_only": "Only the selected Realm", "profile": "Include playtime on profiles"},
}
SCOPES = {"current": "Current season", "historical": "Historical season", "weekly": "Weekly",
          "monthly": "Monthly", "lifetime": "Lifetime"}


class PublicationSettings(ScopedAdminView):
    def __init__(self, interaction, admin, kind, connection, label, existing, seasons):
        super().__init__(interaction)
        self.admin, self.kind, self.connection, self.label, self.seasons = admin, kind, connection, label, seasons
        self.original = existing
        self.values = {
            "enabled": True, "summary": True, "season_name": True, "screenshots": True, "profile": False,
            "gallery": False, "mentions": False, "realm_only": False, "time": "00:05", "scope": "current", "minimum": 0,
            "title": "", "timezone": "", "categories": [], "background": "#101a25", "accent": "#f6b46d",
        } | {key: value for key, value in existing.items() if key != "pending_configuration"} | existing.get("pending_configuration", {})
        if not existing:
            self.values["enabled"] = True
        self.toggle.label = "Desired state · enabled" if self.values["enabled"] else "Desired state · paused"
        kinds = FLAGS.get(kind, {})
        if kinds:
            flags = discord.ui.Select(placeholder="Publication options", min_values=0, max_values=len(kinds), row=1,
                                      options=[discord.SelectOption(label=label, value=key, default=self.values[key])
                                               for key, label in kinds.items()])
            async def set_flags(selected):
                self.values.update({key: key in flags.values for key in kinds})
                for option in flags.options:
                    option.default = self.values[option.value]
                await selected.response.edit_message(embed=self.embed(), view=self)
            flags.callback = set_flags
            self.add_item(flags)

        if kind == "leaderboard":
            scope = discord.ui.Select(placeholder="Ranking period", row=2,
                                      options=[discord.SelectOption(label=label, value=key, default=self.values["scope"]==key)
                                               for key, label in SCOPES.items()])
            async def select_scope(selected):
                value = scope.values[0]
                if value == "historical":
                    entries = [(row["name"], row["season_number"]) for row in self.seasons]
                    if not entries:
                        await selected.response.send_message("Create a season first.", ephemeral=True)
                        return
                    async def choose_season(chosen, season):
                        self.values["season"] = season
                        await set_scope(chosen, value)
                    await selected.response.edit_message(content="Choose a season.", embed=None,
                                                         view=PagedSelection(selected, entries, choose_season))
                else:
                    await set_scope(selected, value)

            async def set_scope(selected, value):
                self.values["scope"] = value
                for option in scope.options:
                    option.default = option.value == value
                await selected.response.edit_message(content=None, embed=self.embed(), view=self)
            scope.callback = select_scope
            self.add_item(scope)
        if kind == "story":
            categories = discord.ui.Select(placeholder="Story categories · empty means all", min_values=0, max_values=3,
                row=2, options=[discord.SelectOption(label=entry.title(), value=entry,
                                default=entry in self.values["categories"]) for entry in ("screenshots","events","posts")])
            async def set_categories(selected):
                self.values["categories"] = list(categories.values)
                for option in categories.options:
                    option.default = option.value in categories.values
                await selected.response.edit_message(embed=self.embed(), view=self)
            categories.callback = set_categories
            self.add_item(categories)
        self.appearance.disabled = kind not in {"timeline", "leaderboard"}
        self.schedule.disabled = kind != "timeline"

    def embed(self):
        settings = self.values
        title = f'{PUBLICATION_TYPES[self.kind]} · {self.label}'[:256]
        embed = discord.Embed(title=title, description=f"Destination <#{BETA_MINECRAFT_CHANNELS[self.guild_id]}>")
        embed.add_field(name="Desired state", value="Enabled" if settings["enabled"] else "Paused")
        if self.kind == "timeline":
            embed.add_field(name="Daily rollover", value=f'{settings["time"]} local time · {settings["timezone"] or "Guild timezone"}')
        if self.kind in {"timeline", "leaderboard"}:
            embed.add_field(name="Minimum", value=f'{settings["minimum"]} minutes')
        if self.kind == "leaderboard":
            scope = SCOPES[settings["scope"]]
            if settings["scope"] == "historical":
                scope += f' · Season {settings.get("season", "?")}'
            embed.add_field(name="Ranking period", value=scope)
        if self.kind == "story":
            embed.add_field(name="Categories", value=", ".join(settings["categories"]) or "All")
        return embed

    @discord.ui.button(label="Desired state", row=0)
    async def toggle(self, interaction, button):
        self.values["enabled"] = not self.values["enabled"]
        button.label = "Desired state · enabled" if self.values["enabled"] else "Desired state · paused"
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Title", row=0)
    async def title(self, interaction, button):
        async def save(submitted, title):
            self.values["title"] = title
            await submitted.edit_original_response(embed=self.embed(), view=self)
        await interaction.response.send_modal(AdminForm(self, "Publication title", [
            ("Title · blank uses guild name", False, self.values["title"]),
        ], save))

    @discord.ui.button(label="Style and minimum", row=0)
    async def appearance(self, interaction, button):
        async def save(submitted, minimum, background, accent):
            if not minimum.isascii() or not minimum.isdecimal():
                raise ValueError("Enter the minimum as whole minutes.")
            minutes = int(minimum)
            if not 0 <= minutes <= 525600 or any(not re.fullmatch(r"#[0-9a-fA-F]{6}", color)
                                                for color in (background, accent)):
                raise ValueError("Enter 0–525,600 minutes and six-digit colors such as #5865F2.")
            self.values.update(minimum=minutes, background=background, accent=accent)
            await submitted.edit_original_response(embed=self.embed(), view=self)
        await interaction.response.send_modal(AdminForm(self, "Style and qualification", [
            ("Minimum minutes", True, str(self.values["minimum"])),
            ("Background color", True, self.values["background"]),
            ("Accent color", True, self.values["accent"]),
        ], save))

    @discord.ui.button(label="Schedule", row=0)
    async def schedule(self, interaction, button):
        async def save(submitted, clock_time, zone):
            if len(clock_time) != 5 or zone and zone not in all_timezones_set:
                raise ValueError("Use HH:MM and a valid IANA timezone, or leave timezone blank.")
            self.values.update(time=time.fromisoformat(clock_time).strftime("%H:%M"), timezone=zone)
            await submitted.edit_original_response(embed=self.embed(), view=self)
        await interaction.response.send_modal(AdminForm(self, "Daily timeline schedule", [
            ("Local cutoff (HH:MM)", True, self.values["time"]),
            ("Timezone · blank uses guild timezone", False, self.values["timezone"]),
        ], save))

    @discord.ui.button(label="Save draft", style=discord.ButtonStyle.primary, row=0)
    async def save(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        self.values.setdefault("baseline", datetime.now(timezone.utc).isoformat())
        await self.admin.repo.publication_config(self.actor, self.kind, self.connection,
                                                 self.values, stage=True, expected=self.original)
        await self.admin.review_publication(interaction, self.kind, self.connection, self.values)
