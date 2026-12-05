"""Beta-only persistent Minecraft publication runner."""

import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
import io
import json
import logging
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft
from .bedrock.errors import RealmsError
from .daily_timeline import UTC, aggregate, duration, fallback, render, window
from .activity_credit import credited_totals
from .leaderboard_image import render_page
from .stories_feed import artwork_file, event_reference, render_feed


log = logging.getLogger(__name__)


def signature_for(*parts):
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class PanelControls(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Minecraft commands", custom_id="portalbot:minecraft:help:v1")
    async def help(self, interaction, button):
        if (BETA_MINECRAFT_CHANNELS.get(interaction.guild_id) != interaction.channel_id
                or not await interaction.client.core_module_enabled(interaction.guild_id, "minecraft")):
            await interaction.response.send_message("Minecraft is unavailable here.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Use /minecraft players, /minecraft timeline, or /minecraft leaderboard. Choose a Realm in the connection field.",
            ephemeral=True,
        )


class LeaderboardBrowse(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Browse", custom_id="portalbot:minecraft:leaderboard:browse:v1")
    async def browse(self, interaction, button):
        if (BETA_MINECRAFT_CHANNELS.get(interaction.guild_id) != interaction.channel_id
                or not await interaction.client.core_module_enabled(interaction.guild_id, "minecraft")):
            await interaction.response.send_message("Minecraft is unavailable here.", ephemeral=True)
            return
        repo = CoreMinecraft(interaction.client.core_database, interaction.guild_id)
        publication = await repo.leaderboard_for_message(interaction.message.id)
        if publication is None:
            await interaction.response.send_message("This leaderboard is no longer active.", ephemeral=True)
            return
        guild = discord.Object(id=interaction.guild_id)
        group = interaction.client.tree.get_command("minecraft", guild=guild)
        connection = str(publication["connection_id"]) if publication["connection_id"] else None
        await group.leaderboard.callback(group, interaction, publication["scope"], None, connection)


class MinecraftPublications:
    def __init__(self, runtime):
        self.runtime = runtime
        self.bot = runtime.bot
        self.lock = asyncio.Lock()
        self.last = {}

    async def run(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            began = time.monotonic()
            for guild_id in BETA_MINECRAFT_CHANNELS:
                try:
                    if not await self.bot.core_module_enabled(guild_id, "minecraft"):
                        continue
                    await self.update(guild_id)
                except Exception as error:
                    log.warning("Minecraft cycle skipped in authorized guild (%s)", type(error).__name__)
            await asyncio.sleep(max(1, min(300 - (time.monotonic() - began), 300 - time.time() % 300)))

    async def channel(self, guild_id):
        channel_id = BETA_MINECRAFT_CHANNELS[guild_id]
        channel = self.bot.get_channel(channel_id)
        if (not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id
                or not channel.guild.me):
            raise ValueError("Approved Beta channel is unavailable")
        permissions = channel.permissions_for(channel.guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
            raise ValueError("Bot cannot publish to the approved Beta channel")
        return channel

    async def deliver(self, repo, channel, kind, key, connection, *, embed=None, file=None, day=None, view=None, mention=None, signature=None):
        if channel.id != BETA_MINECRAFT_CHANNELS[repo.guild_id] or channel.guild.id != repo.guild_id:
            raise ValueError("Publication destination is outside the Beta policy")
        signature = signature or signature_for(embed.to_dict() if embed else None)
        if await repo.publication_signature(kind, key) == signature:
            return
        created, message_id = await repo.reserve_publication(kind, key, connection, day)
        if message_id:
            await channel.get_partial_message(message_id).edit(
                embed=embed, attachments=[file] if file else [], view=view, allowed_mentions=discord.AllowedMentions.none(),
            )
        elif created:
            options = {"file": file} if file else {}
            allowed = discord.AllowedMentions(everyone=False, roles=False, users=[mention] if mention else False,
                                              replied_user=False)
            message = await channel.send(content=mention.mention if mention else None, embed=embed, view=view,
                                         allowed_mentions=allowed, **options)
            await repo.finish_publication(kind, key, message.id)
        if created or message_id:
            await repo.record_publication_signature(kind, key, signature)

    async def update(self, guild_id, *, force=False):
        from .commands import get_activity

        async with self.lock:
            channel = await self.channel(guild_id)
            repo = CoreMinecraft(self.bot.core_database, guild_id)
            configuration = CoreConfiguration(repo.database)
            prefs = await configuration.preferences(guild_id)
            connections = {row["id"]: row for row in await repo.connections()}
            season = await repo.season()
            branding = await configuration.branding(guild_id, "minecraft")
            for row in await repo.publication_configs():
                settings, kind, identifier = row["details"], row["kind"], row["connection_id"]
                if not settings.get("enabled"):
                    continue
                selected = connections.get(identifier)
                try:
                    zone = ZoneInfo(settings.get("timezone") or prefs.get("timezone") or "America/Chicago")
                except (ValueError, ZoneInfoNotFoundError):
                    zone = UTC
                now = datetime.now(zone)
                today = now.date()
                key = f"{kind}:{identifier or 'community'}"
                after_daily_time = now.strftime("%H:%M") >= settings.get("time", "00:05")
                tick = (today, now.hour, after_daily_time) if kind in {"timeline", "story"} else None
                if tick and not force and self.last.get((guild_id, key)) == tick:
                    continue
                title = settings.get("title") or branding.get("author_name") or channel.guild.name
                try:
                    if kind == "story" and self.runtime.enabled and selected and selected["state"] == "authorized":
                        await self.stories(repo, channel, identifier, settings)
                    elif kind == "panel" and selected:
                        snapshot = await repo.status(identifier)
                        description = "No stored observation."
                        if snapshot and snapshot["observed_at"]:
                            when = snapshot["observed_at"].replace(tzinfo=UTC)
                            xuids = json.loads(snapshot["online_xuids"])
                            linked = await repo.player_names(xuids)
                            cached = await repo.cached_player_names(identifier)
                            estimates = await repo.current_online_estimates(identifier, snapshot)
                            names = []
                            for xuid in map(str, xuids):
                                player = linked.get(xuid, {})
                                member = channel.guild.get_member(player.get("discord_id"))
                                name = member.display_name if member else player.get("gamertag") or cached.get(xuid) or fallback(xuid)
                                name = discord.utils.escape_markdown(name)
                                if xuid in estimates:
                                    name += f" · observed online for {duration(estimates[xuid])}"
                                names.append(name)
                            roster = "\n".join(names)[:3000]
                            description = f"Last observed {discord.utils.format_dt(when, 'R')} · {len(xuids)} online"
                            if roster:
                                description += "\n\n" + roster
                        embed = discord.Embed(title=f"{title} · {selected['label']}"[:256], description=description,
                                              color=branding.get("color", 0x55AA55))
                        embed.set_footer(text=f"Realm state · {selected['state']}")
                        if branding.get("thumbnail"):
                            embed.set_thumbnail(url=branding["thumbnail"])
                        await self.deliver(repo, channel, kind, key, identifier, embed=embed, view=PanelControls())
                    elif kind == "timeline":
                        days = [today]
                        if after_daily_time:
                            days.insert(0, today - timedelta(days=1))
                        for day in days:
                            start, end = window(day, zone)
                            activity, names, _, _ = await get_activity(repo, channel.guild, zone, None, selected, start, end)
                            groups, _, _ = aggregate(activity, day, zone)
                            for xuid in list(groups):
                                if groups.credits[xuid] < settings.get("minimum", 0) * 60:
                                    del groups[xuid]
                                    del groups.credits[xuid]
                            if len(groups) > 100:
                                continue
                            report_key = f"{key}:{day}"
                            digest = signature_for(groups, groups.credits, names, title, settings, day, str(zone), season)
                            if not force and await repo.publication_signature(kind, report_key) == digest:
                                continue
                            image = await asyncio.to_thread(render, day, groups, names, zone=zone,
                                                            community_title=title, background=settings.get("background", "#101a25"),
                                                            accent=settings.get("accent", "#f6b46d"),
                                                            show_summary=settings.get("summary", True),
                                                            subtitle=season["name"] if season and settings.get("season_name", True) else "")
                            file = discord.File(io.BytesIO(image), "timeline.png")
                            try:
                                await self.deliver(repo, channel, kind, report_key, identifier, file=file, day=day,
                                                   signature=digest)
                            finally:
                                file.close()
                    elif kind == "leaderboard":
                        selected_season = season if settings.get("scope", "current") == "current" else None
                        start = None
                        if settings.get("scope") == "monthly":
                            start, _ = window(today.replace(day=1), zone)
                        elif settings.get("scope") == "weekly":
                            start, _ = window(today - timedelta(days=today.weekday()), zone)
                        activity, names, start, end = await get_activity(
                            repo, channel.guild, zone, selected_season, selected, start, now,
                        )
                        totals = credited_totals(activity, lo=start, hi=end)
                        ranking = sorted((xuid for xuid in totals if totals[xuid] >= settings.get("minimum", 0) * 60),
                                         key=lambda xuid: (-totals[xuid], xuid))[:10]
                        lines = [f"{i}. {discord.utils.escape_markdown(names.get(xuid, fallback(xuid)))} · {duration(totals[xuid])}"
                                 for i, xuid in enumerate(ranking, 1)]
                        subtitle = selected_season["name"] if selected_season else "Stored playtime"
                        embed = discord.Embed(title=f"{title} · {subtitle}"[:256],
                                              description="\n".join(lines) or "No qualifying stored activity.")
                        entries = [(xuid, totals[xuid]) for xuid in ranking]
                        digest = signature_for(entries, names, embed.to_dict())
                        if await repo.publication_signature(kind, key) == digest:
                            continue
                        image = await asyncio.to_thread(
                            render_page, (entries, names, None),
                            0, label=embed.title, zone=zone,
                        )
                        embed.set_image(url="attachment://leaderboard.png")
                        file = discord.File(io.BytesIO(image), "leaderboard.png")
                        try:
                            await self.deliver(repo, channel, kind, key, identifier, embed=embed,
                                               file=file, view=LeaderboardBrowse(), signature=digest)
                        finally:
                            file.close()
                except (discord.HTTPException, RealmsError, ValueError, TimeoutError) as error:
                    log.warning("Minecraft %s publication skipped (%s)", kind, type(error).__name__)
                if tick:
                    self.last[guild_id, key] = tick

    async def stories(self, repo, channel, identifier, settings, *, history=False, since=None, until=None):
        rows = await repo.authorized_connections(identifier)
        if not rows:
            raise ValueError("Choose an authorized Realm connection")
        connection = rows[0]
        async with asyncio.timeout(120):
            async with self.runtime.account(repo.guild_id, self.bot.application_id, connection["account_ref"],
                                            realm=str(connection["realm_id"])) as (service, principal, _):
                body = await service.client(principal).club_story_feed(all_pages=history)
        baseline = datetime.fromisoformat(settings["baseline"])
        entries, _, _ = render_feed(body, limit=None if history else 100, since=since, until=until)
        authors = {}
        if settings.get("mentions") and not history:
            for item in body["activityItems"]:
                if not isinstance(item, dict):
                    continue
                post = item.get("feedItemId")
                event = event_reference(item)
                owner = item.get("authorInfo") or {}
                xuid = owner.get("id") if isinstance(owner, dict) else None
                if isinstance(xuid, str) and xuid.isascii() and xuid.isdecimal() and 0 < int(xuid) < 2**64:
                    authors["event:" + event if event else post] = xuid
        linked = {}
        candidates = sorted(set(authors.values()))
        for offset in range(0, len(candidates), 500):
            linked.update(await repo.player_names(candidates[offset:offset+500]))

        for identity, embed in entries:
            categories = settings.get("categories", [])
            image = embed.image.url or ""
            screenshot = bool(image and not image.startswith("attachment://"))
            category = "screenshots" if screenshot else "events" if identity.startswith("event:") else "posts"
            if categories and category not in categories:
                continue
            if screenshot and not settings.get("screenshots", True):
                embed.remove_image()
                if not embed.description:
                    continue
            key = f"story:{identifier}:{sha256(identity.encode()).hexdigest()}"
            if history:
                await repo.reserve_publication("story", "import:" + key, identifier, archive=embed.to_dict())
            elif embed.timestamp and embed.timestamp > baseline:
                if screenshot and settings.get("gallery") and settings.get("screenshots", True):
                    await repo.reserve_publication("story", "gallery:" + key, identifier, archive=embed.to_dict())
                player = linked.get(authors.get(identity), {})
                mention = channel.guild.get_member(player.get("discord_id")) if player else None
                file = artwork_file(embed)
                try:
                    await self.deliver(repo, channel, "story", key, identifier, embed=embed, file=file, mention=mention)
                finally:
                    if file:
                        file.close()
        return len(entries)
