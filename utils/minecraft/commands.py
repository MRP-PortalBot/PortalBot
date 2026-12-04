"""Discord entry points for stored Minecraft activity."""

import asyncio
from collections import defaultdict
import io
import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft
from .activity_credit import ActivityRows, credited_totals
from .presence import prefer_presence
from .admin import MinecraftAdminView, configure_module
from .daily_timeline import UTC, aggregate, duration, fallback, render, window


def repository(interaction):
    database = getattr(interaction.client, "core_database", None)
    if interaction.guild_id in BETA_MINECRAFT_CHANNELS and database:
        return CoreMinecraft(database, interaction.guild_id)
    return None


async def configure(interaction):
    repo = repository(interaction)
    if repo is None or not interaction.permissions.administrator:
        await interaction.response.send_message(
            "Discord Administrator permission is required in the authorized Beta guild.", ephemeral=True,
        )
        return
    await interaction.response.defer(ephemeral=True)
    config = await CoreConfiguration(repo.database).guild(repo.guild_id)
    connections = await repo.connections()
    active = await repo.season()
    embed = discord.Embed(title="Minecraft configuration")
    embed.add_field(name="Module", value="Enabled" if config and config.module_enabled("minecraft")
                    else "Disabled. Enable it under /configure guild → Modules.")
    embed.add_field(name="Active season", value=active["name"][:1024] if active else "None")
    summary = "\n".join(f'{row["id"]} · {row["label"]} ({row["state"]})' for row in connections)
    embed.add_field(name="Realm connections", value=summary[:1000] or "No Realm connections", inline=False)
    view = MinecraftAdminView(interaction)
    if connections:
        default_view = DefaultConnectionView(interaction, connections)
        select = default_view.children[0]
        default_view.remove_item(select)
        select.row = 2
        view.add_item(select)
    await interaction.edit_original_response(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())


class DefaultConnectionView(discord.ui.View):
    def __init__(self, interaction, connections):
        super().__init__(timeout=300)
        self.owner_id = interaction.user.id
        self.guild_id = interaction.guild_id
        options = [
            discord.SelectOption(label=row["label"][:100], value=str(row["id"]), default=bool(int(row["is_default"])))
            for row in connections[:25]
        ]
        select = discord.ui.Select(placeholder="Choose the default Realm", options=options)
        select.callback = self.set_default
        self.add_item(select)

    async def interaction_check(self, interaction):
        if (interaction.user.id, interaction.guild_id) == (self.owner_id, self.guild_id):
            if interaction.permissions.administrator and repository(interaction):
                return True
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return False

    async def set_default(self, interaction):
        select = self.children[0]
        connection_id = select.values[0]
        await interaction.response.defer()
        try:
            await repository(interaction).set_default(interaction.user.id, connection_id)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        for option in select.options:
            option.default = option.value == connection_id
        await interaction.edit_original_response(view=self)


def reconcile_activity(records, presence):
    intervals = defaultdict(list)
    samples = defaultdict(list)
    live = []
    for record in records:
        if record.get("method") == "live_presence":
            live.append((str(record["xuid"]), record["started_at"], record["ended_at"]))
            continue
        intervals[record["connection_id"]].append(
            (str(record["xuid"]), record["started_at"], record["ended_at"])
        )
    for record in presence:
        xuids = [str(xuid) for xuid in json.loads(record["online_xuids"])]
        samples[record["connection_id"]].append((record["observed_at"], xuids))
    combined = ActivityRows()
    for connection in intervals.keys() | samples.keys():
        combined.extend(prefer_presence(intervals[connection], samples[connection]))
        combined.presence.extend(prefer_presence([], samples[connection]))
    combined.extend(live)
    combined.presence.extend(live)
    return combined


async def get_activity(repo, guild, zone, season, selected, start=None, end=None):
    if season:
        if season["starts_on"]:
            first = datetime.combine(season["starts_on"], time.min, zone)
            start = max(start, first) if start else first
        if season["ends_on"] and season["ends_on"] < date.max:
            last = datetime.combine(season["ends_on"] + timedelta(days=1), time.min, zone)
            end = min(end, last) if end else last
    args = dict(connection_id=selected["id"] if selected else None, season=season, start=start, end=end)
    if start and end and start >= end:
        return ActivityRows(), {}, start, end
    records, samples = await asyncio.gather(repo.sessions(**args, zone=zone), repo.presence(**args))
    activity = await asyncio.to_thread(reconcile_activity, records, samples)
    xuids = sorted({row[0] for row in activity})
    names = {}
    for offset in range(0, len(xuids), 500):
        linked = await repo.player_names(xuids[offset:offset + 500])
        for xuid, record in linked.items():
            member = guild.get_member(record["discord_id"])
            names[xuid] = member.display_name if member else record["gamertag"] or fallback(xuid)
    return activity, names, start, end


async def profile_playtime(interaction, member_id):
    repo = repository(interaction)
    if not repo or not any(row["kind"] == "leaderboard" and row["details"].get("profile")
                           for row in await repo.publication_configs()):
        return None
    xuid = await repo.linked_xuid(member_id)
    if xuid is None:
        return None
    season = await repo.season()
    prefs = await CoreConfiguration(repo.database).preferences(repo.guild_id)
    try:
        zone = ZoneInfo(prefs.get("timezone") or "America/Chicago")
    except (ValueError, ZoneInfoNotFoundError):
        zone = UTC
    activity, _, start, end = await get_activity(
        repo, interaction.guild, zone, season, None, end=datetime.now(UTC),
    )
    totals = credited_totals(activity, lo=start, hi=end)
    rankings = sorted(totals, key=lambda xuid: (-totals[xuid], xuid))
    if xuid not in totals:
        return None
    return {"realm_playtime": duration(totals[xuid]), "realm_rank": f"#{rankings.index(xuid) + 1}"}


class LeaderboardPages(discord.ui.View):
    def __init__(self, interaction, rankings, names, title):
        super().__init__(timeout=300)
        self.owner_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.rankings = rankings
        self.names = names
        self.title = title
        self.page = 0
        self.last = max(0, (len(rankings) - 1) // 10)

    async def interaction_check(self, interaction):
        if (interaction.user.id, interaction.guild_id) == (self.owner_id, self.guild_id):
            if await interaction.client.core_module_enabled(self.guild_id, "minecraft"):
                return True
        await interaction.response.send_message("This leaderboard is unavailable to you.", ephemeral=True)
        return False

    def embed(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == self.last
        start = 10 * self.page
        lines = [
            f'{rank}. {discord.utils.escape_markdown(self.names.get(xuid, fallback(xuid)))} · {duration(seconds)}'
            for rank, (xuid, seconds) in enumerate(self.rankings[start:start + 10], start + 1)
        ]
        embed = discord.Embed(title=self.title, description="\n".join(lines) or "No stored activity for this scope.")
        embed.set_footer(text=f"Page {self.page + 1} of {self.last + 1} · Stored activity")
        return embed

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Next")
    async def next(self, interaction, button):
        self.page = min(self.last, self.page + 1)
        await interaction.response.edit_message(embed=self.embed(), view=self)


    @discord.ui.button(label="My statistics", row=1)
    async def my_statistics(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        identity = await repository(interaction).linked_xuid(interaction.user.id)
        personal = next(((rank, seconds) for rank, (xuid, seconds) in enumerate(self.rankings, 1)
                         if xuid == identity), None)
        if personal:
            rank, seconds = personal
            message = f"Your rank is **{rank}** with **{duration(seconds)}** in this scope."
        else:
            message = "No ranked playtime is available for your verified Minecraft account in this scope."
        await interaction.followup.send(message, ephemeral=True)

    @discord.ui.button(label="Change scope", row=1)
    async def change_scope(self, interaction, button):
        await interaction.response.send_modal(LeaderboardScope(self))


class LeaderboardScope(discord.ui.Modal, title="Select leaderboard scope"):
    scope = discord.ui.TextInput(label="current / historical / lifetime / month / week", max_length=12)
    season = discord.ui.TextInput(label="Season number (historical)", required=False, max_length=10)

    def __init__(self, leaderboard):
        super().__init__()
        self.leaderboard = leaderboard

    async def on_submit(self, interaction):
        if not await self.leaderboard.interaction_check(interaction):
            return
        scope = self.scope.value.strip().lower()
        scope = {"month":"monthly","week":"weekly"}.get(scope,scope)
        season = self.season.value.strip()
        if scope not in {"current", "historical", "lifetime", "monthly", "weekly"} or (
                scope == "historical" and not season.isdecimal()):
            await interaction.response.send_message("Choose a valid scope and season number.", ephemeral=True)
            return
        group = interaction.client.tree.get_command("minecraft", guild=discord.Object(id=interaction.guild_id))
        if season and not season.isdecimal():
            await interaction.response.send_message("Enter a numeric season.", ephemeral=True)
            return
        await group.leaderboard.callback(group, interaction, scope, int(season) if season else None)


@app_commands.guild_only()
class MinecraftCommands(app_commands.Group, name="minecraft", description="Minecraft Realm activity"):
    async def interaction_check(self, interaction):
        if repository(interaction) and await interaction.client.core_module_enabled(interaction.guild_id, "minecraft"):
            return True
        await interaction.response.send_message("Minecraft is disabled or unavailable here.", ephemeral=True)
        return False

    async def context(self, interaction, connection, season_number, *, active=False):
        repo = repository(interaction)
        prefs = await CoreConfiguration(repo.database).preferences(repo.guild_id)
        try:
            zone = ZoneInfo(prefs.get("timezone") or "America/Chicago")
        except (ValueError, ZoneInfoNotFoundError):
            zone = UTC
        season = await repo.season(season_number) if active or season_number is not None else None
        if season_number is not None and season is None:
            raise ValueError("This guild has no season with that number.")
        selected = None
        if connection is not None:
            selected = next((row for row in await repo.connections() if str(row["id"]) == connection), None)
            if selected is None:
                raise ValueError("Choose a connection from this guild.")
        return repo, zone, season, selected

    async def connection_choices(self, interaction, current: str):
        repo = repository(interaction)
        if repo is None or not await interaction.client.core_module_enabled(repo.guild_id, "minecraft"):
            return []
        needle = current.casefold()
        return [
            app_commands.Choice(name=f'{row["label"]} ({row["state"]})'[:100], value=str(row["id"]))
            for row in await repo.connections()
            if needle in row["label"].casefold() or needle in str(row["id"])
        ][:25]

    @app_commands.command(description="View a daily timeline from stored Minecraft activity.")
    async def timeline(self, interaction: discord.Interaction, day: str | None = None,
                       connection: str | None = None, season: int | None = None):
        await interaction.response.defer(ephemeral=True)
        try:
            repo, zone, selected_season, selected = await self.context(interaction, connection, season)
            local_day = date.fromisoformat(day) if day else datetime.now(zone).date()
            start, end = window(local_day, zone)
        except (ValueError, OverflowError) as error:
            await interaction.edit_original_response(content=str(error))
            return
        intervals, names, start, end = await get_activity(
            repo, interaction.guild, zone, selected_season, selected, start, end,
        )
        if start >= end:
            await interaction.edit_original_response(content="This date is outside the selected season.")
            return
        groups, _, _ = aggregate(intervals, local_day, zone)
        # Keep each image within Discord and Pillow limits even on unusually busy days.
        if len(groups) > 100:
            await interaction.edit_original_response(content="Choose a connection or season to narrow this timeline.")
            return
        image = await asyncio.to_thread(
            render, local_day, groups, names, zone=zone, community_title=interaction.guild.name,
            subtitle=selected_season["name"] if selected_season else (selected["label"] if selected else ""),
        )
        import io
        await interaction.edit_original_response(attachments=[discord.File(io.BytesIO(image), "timeline.png")])

    @app_commands.command(description="Rank playtime from stored Minecraft activity.")
    @app_commands.choices(scope=[
        app_commands.Choice(name="Current season", value="current"),
        app_commands.Choice(name="Historical season", value="historical"),
        app_commands.Choice(name="Lifetime", value="lifetime"),
        app_commands.Choice(name="This month", value="monthly"),
        app_commands.Choice(name="This week", value="weekly"),
    ])
    async def leaderboard(self, interaction: discord.Interaction, scope: str = "current",
                          season: int | None = None, connection: str | None = None):
        await interaction.response.defer(ephemeral=True)
        try:
            if scope == "historical" and season is None:
                raise ValueError("Enter a season number.")
            repo, zone, selected_season, selected = await self.context(
                interaction, connection, season, active=scope == "current" and connection is None,
            )
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        today = datetime.now(zone).date()
        start = None
        if scope in {"monthly", "weekly"}:
            first = today.replace(day=1) if scope == "monthly" else today - timedelta(days=today.weekday())
            start, _ = window(first, zone)
        intervals, names, start, end = await get_activity(
            repo, interaction.guild, zone, selected_season, selected, start, datetime.now(UTC),
        )
        totals = credited_totals(intervals, lo=start, hi=end)
        rankings = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
        label = selected_season["name"] if selected_season else {
            "monthly": "This month", "weekly": "This week",
        }.get(scope, "Lifetime")
        if selected:
            label = f'{selected["label"]} · {label}'
        view = LeaderboardPages(interaction, rankings, names, f"Minecraft playtime · {label}"[:256])
        await interaction.edit_original_response(embed=view.embed(), view=view,
                                                 allowed_mentions=discord.AllowedMentions.none())

    async def stored_status(self, interaction, connection, *, show_players):
        await interaction.response.defer(ephemeral=True)
        repo = repository(interaction)
        connections = await repo.connections()
        if connection is None:
            selected = next((row for row in connections if int(row["is_default"])), None)
            if selected is None and len(connections) == 1:
                selected = connections[0]
        else:
            selected = next((row for row in connections if str(row["id"]) == connection), None)
        if selected is None:
            await interaction.edit_original_response(content="Choose a Realm connection or set a default in /configure minecraft.")
            return
        snapshot = await repo.status(selected["id"])
        embed = discord.Embed(title=selected["label"][:256])
        if not snapshot or snapshot["observed_at"] is None:
            embed.description = "No stored player observation is available."
        else:
            last = snapshot["observed_at"].replace(tzinfo=UTC)
            xuids = tuple(dict.fromkeys(str(xuid) for xuid in json.loads(snapshot["online_xuids"])))
            embed.description = f"Last stored observation {discord.utils.format_dt(last, 'R')}. Players observed online **{len(xuids)}**."
            if show_players and xuids:
                linked = await repo.player_names(xuids)
                names = []
                for xuid in xuids:
                    row = linked.get(xuid, {})
                    member = interaction.guild.get_member(row.get("discord_id"))
                    name = member.display_name if member else row.get("gamertag") or fallback(xuid)
                    names.append(discord.utils.escape_markdown(name))
                embed.add_field(name="Observed players", value="\n".join(sorted(names, key=str.casefold))[:1024], inline=False)
        embed.set_footer(text=f'Realm connection state · {selected["state"]}')
        await interaction.edit_original_response(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(description="Show the last stored player observation for a Realm.")
    async def status(self, interaction: discord.Interaction, connection: str | None = None):
        await self.stored_status(interaction, connection, show_players=False)

    @app_commands.command(description="List players in the last stored observation for a Realm.")
    async def players(self, interaction: discord.Interaction, connection: str | None = None):
        await self.stored_status(interaction, connection, show_players=True)

    async def staff(self, interaction):
        if interaction.permissions.administrator:
            return True
        return await CoreConfiguration(interaction.client.core_database).delegated_role(
            interaction.guild_id, "minecraft",
            [role.id for role in interaction.user.roles if not role.managed and not role.is_default()],
        )

    async def live_connection(self, interaction, connection):
        repo = repository(interaction)
        connections = await repo.connections()
        if connection is None:
            return next((row for row in connections if int(row["is_default"])),
                        connections[0] if len(connections) == 1 else None)
        return next((row for row in connections if str(row["id"]) == connection), None)

    @app_commands.command(description="Refresh Realm data and its configured Beta publications.")
    async def refresh(self, interaction: discord.Interaction, connection: str | None = None):
        if not await self.staff(interaction):
            await interaction.response.send_message("Realm staff permission is required.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        runtime = interaction.client.minecraft_runtime
        selected = await self.live_connection(interaction, connection)
        if selected is None:
            await interaction.edit_original_response(content="Choose an authorized Realm connection.")
            return
        from .bedrock.errors import RealmsError

        try:
            count = await runtime.collect(interaction.guild_id, selected["id"])
            await runtime.publications.update(interaction.guild_id, force=True)
        except (RealmsError, ValueError) as error:
            await interaction.edit_original_response(content=f"Refresh could not complete ({error}).")
            return
        await repository(interaction).audit(interaction.user.id, "refresh", str(selected["id"]))
        await interaction.edit_original_response(content=f"Received {count} new Realm observations.")

    @app_commands.command(description="Enable or disable a Realm's persistent panel in the approved Beta channel.")
    async def panel(self, interaction: discord.Interaction, enabled: bool = True, connection: str | None = None):
        if not await self.staff(interaction):
            await interaction.response.send_message("Realm staff permission is required.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        selected = await self.live_connection(interaction, connection)
        if not selected:
            await interaction.edit_original_response(content="Choose a Realm connection.")
            return
        repo = repository(interaction)
        runtime = interaction.client.minecraft_runtime
        try:
            await runtime.publications.channel(interaction.guild_id)
            existing = next((row["details"] for row in await repo.publication_configs()
                             if row["kind"] == "panel" and row["connection_id"] == selected["id"]), {})
            await repo.publication_config(interaction.user.id, "panel", selected["id"], existing | {"enabled": enabled})
            if enabled:
                await runtime.publications.update(interaction.guild_id, force=True)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        await interaction.edit_original_response(content="Panel configuration saved.")

    panel.autocomplete("connection")(connection_choices)
    refresh.autocomplete("connection")(connection_choices)
    status.autocomplete("connection")(connection_choices)
    players.autocomplete("connection")(connection_choices)
    timeline.autocomplete("connection")(connection_choices)
    leaderboard.autocomplete("connection")(connection_choices)
