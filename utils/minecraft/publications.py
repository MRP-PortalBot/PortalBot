"""Beta-only persistent Minecraft publication runner."""

import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
import io
import json
import logging
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft
from .bedrock.errors import HTTPFailure, RealmsError
from .daily_timeline import UTC, aggregate, render, season_title, window
from .activity_credit import credited_totals
from .leaderboard_image import render_page
from .live_presentation import metrics_embed, stored_panel
from .stories_feed import artwork_file, event_reference, render_feed


log = logging.getLogger(__name__)


def signature_for(*parts):
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def live_embed_signature(embed):
    payload = embed.to_dict()
    for field in payload.get("fields", ()):
        if field["name"] in {"Last successful observations", "Last successful reading"}:
            field["value"] = re.sub(r"<t:(\d+):T>", lambda match: str(int(match[1]) // 60), field["value"])
    return signature_for("live-publication-minute-v1", payload)


class LeaderboardBrowse(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Browse leaderboard", custom_id="portalbot:minecraft:leaderboard:browse:v1")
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
        origin = publication["connection_id"]
        connection = (str(origin) if publication["connection_id"]
                      and (publication["realm_only"] or publication["scope"] not in {"current", "historical"}) else None)
        options = await repo.publication_options("leaderboard", origin)
        await group.show_leaderboard(interaction, publication["scope"],
                                     int(publication["season"]) if publication["season"] is not None else None,
                                     connection, options=options)


class MinecraftPublications:
    def __init__(self, runtime):
        self.runtime = runtime
        self.bot = runtime.bot
        self.lock = asyncio.Lock()
        self.report_lock = asyncio.Lock()
        self.last = {}
        self.checked = {}
        self.metrics = {}
        self.metrics_retry = {}
        self.channel_write_locks = {}
        self.channel_next_write = {}

    async def run(self):
        await self.bot.wait_until_ready()
        await asyncio.gather(self.run_lane("live", 15), self.run_lane("reports", 300))

    async def run_lane(self, lane, interval):
        while not self.bot.is_closed():
            began = time.monotonic()
            for guild_id in BETA_MINECRAFT_CHANNELS:
                try:
                    if await self.bot.core_module_enabled(guild_id, "minecraft"):
                        await self.update(guild_id, lane=lane)
                except Exception as error:
                    log.warning("Minecraft %s cycle skipped in authorized guild (%s)", lane, type(error).__name__)
            await asyncio.sleep(max(1, min(interval - (time.monotonic() - began), interval - time.time() % interval)))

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

    async def write_message(self, channel_id, operation, **options):
        """Space out publication writes from both lanes, including manual refreshes."""
        lock = self.channel_write_locks.setdefault(channel_id, asyncio.Lock())
        async with lock:
            delay = self.channel_next_write.get(channel_id, 0) - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            cooldown = 3
            try:
                return await operation(**options)
            except discord.HTTPException as error:
                if error.status == 429:
                    try:
                        cooldown = max(cooldown, float(error.response.headers.get("Retry-After", 5)))
                    except (AttributeError, TypeError, ValueError):
                        cooldown = 5
                raise
            finally:
                self.channel_next_write[channel_id] = time.monotonic() + cooldown

    async def needs_update(self, repo, channel, kind, key, signature, *, verify=False):
        record = await repo.published_message(kind, key)
        if not record or not record["message_id"]:
            return True
        identifier = (repo.guild_id, record["message_id"])
        now = time.monotonic()
        if verify or now - self.checked.get(identifier, float("-inf")) >= 1800:
            self.checked = {item: stamp for item, stamp in self.checked.items() if now - stamp < 1800}
            try:
                message = await channel.fetch_message(record["message_id"])
                if message.author.id != self.bot.user.id:
                    raise ValueError("The recorded publication does not belong to PortalBot Beta.")
            except discord.NotFound as error:
                if error.code != 10008:
                    raise
                self.checked.pop(identifier, None)
                await repo.mark_missing_publication(self.bot.user.id, record)
                return True
            self.checked[identifier] = now
        return record["signature"] != signature

    async def deliver(self, repo, channel, kind, key, connection, *, embed=None, file=None, day=None, view=None, mention=None, signature=None, verify=False):
        if channel.id != BETA_MINECRAFT_CHANNELS[repo.guild_id] or channel.guild.id != repo.guild_id:
            raise ValueError("Publication destination is outside the Beta policy")
        signature = signature or signature_for("captain-parity-v1", embed.to_dict() if embed else None)
        if not await self.needs_update(repo, channel, kind, key, signature, verify=verify):
            record = await repo.published_message(kind, key)
            return record["message_id"] if record else None
        identity = sha256(f"{repo.guild_id}:{kind}:{key}".encode()).hexdigest()
        legacy_nonce = identity[:24]
        marker = "PortalBot ref " + identity[:16]
        created, message_id = await repo.reserve_publication(kind, key, connection, day)
        pending = await repo.pending_publication(kind, key) if message_id is None else None
        nonce = sha256(f"{identity}:{pending.isoformat()}".encode()).hexdigest()[:24] if pending else legacy_nonce
        if not created and message_id is None:
            if pending is not None and datetime.now(UTC) - pending.replace(tzinfo=UTC) > timedelta(seconds=30):
                try:
                    matches = [message.id async for message in channel.history(limit=200, after=pending.replace(tzinfo=UTC))
                               if message.author.id == self.bot.application_id and
                               (str(message.nonce or "") in {nonce, legacy_nonce} or
                                any((part.footer.text or "").endswith(marker) for part in message.embeds))]
                except discord.HTTPException:
                    matches = []
                if len(matches) == 1:
                    message_id = matches[0]
                    await repo.finish_publication(kind, key, message_id)
        if message_id:
            options = {"content": None} if kind == "panel" and key.startswith("panel:") else {}
            try:
                await self.write_message(channel.id, channel.get_partial_message(message_id).edit,
                    embed=embed, attachments=[file] if file else [], view=view,
                    allowed_mentions=discord.AllowedMentions.none(), **options,
                )
            except discord.NotFound as error:
                if kind != "panel" or error.code != 10008:
                    raise
                record = {"kind": kind, "publication_key": key, "message_id": message_id}
                self.checked.pop((repo.guild_id, message_id), None)
                await repo.mark_missing_publication(self.bot.user.id, record)
                return await self.deliver(repo, channel, kind, key, connection, embed=embed, day=day,
                                          view=view, signature=signature)
        elif created:
            options = {"file": file} if file else {}
            allowed = discord.AllowedMentions(everyone=False, roles=False, users=[mention] if mention else False,
                                              replied_user=False)
            message = await self.write_message(channel.id, channel.send,
                                         content=mention.mention if mention else None, embed=embed, view=view,
                                         allowed_mentions=allowed, nonce=nonce, **options)
            message_id = message.id
            await repo.finish_publication(kind, key, message_id)
        if message_id:
            await repo.record_publication_signature(kind, key, signature)
        return message_id

    async def publish_status_panel(self, repo, channel, selected, title, *, verify=False):
        embed = await stored_panel(repo, channel.guild, selected, title)
        return await self.deliver(
            repo, channel, "panel", f'panel:{selected["id"]}', selected["id"], embed=embed,
            signature=live_embed_signature(embed), verify=verify,
        )

    async def enable_status_panel(self, repo, channel, selected):
        config = CoreConfiguration(repo.database)
        branding = await config.branding(repo.guild_id, "minecraft")
        prefs = await config.preferences(repo.guild_id)
        settings = await repo.publication_options("panel", selected["id"])
        title = settings.get("title") or branding.get("author_name") or prefs.get("display_name") or channel.guild.name
        return await self.publish_status_panel(repo, channel, selected, title, verify=True)

    async def update(self, guild_id, *, force=False, lane=None):
        if lane is None:
            await asyncio.gather(self.update(guild_id, force=force, lane="live"),
                                 self.update(guild_id, force=force, lane="reports"))
            return
        from .commands import get_activity

        async with self.lock if lane == "live" else self.report_lock:
            channel = await self.channel(guild_id)
            repo = CoreMinecraft(self.bot.core_database, guild_id)
            configuration = CoreConfiguration(repo.database)
            prefs = await configuration.preferences(guild_id)
            connections = {row["id"]: row for row in await repo.connections()}
            season = await repo.season()
            branding = await configuration.branding(guild_id, "minecraft")
            for row in await repo.publication_configs():
                settings, kind, identifier = row["details"], row["kind"], row["connection_id"]
                if not settings.get("enabled") or (lane == "live") != (kind in {"panel", "metrics"}):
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
                tick = (today, now.hour, now.minute // 5, after_daily_time) if kind in {"timeline", "leaderboard", "story"} else None
                if tick and not force and self.last.get((guild_id, key)) == tick:
                    continue
                title = settings.get("title") or branding.get("author_name") or prefs.get("display_name") or channel.guild.name
                try:
                    if kind == "story" and self.runtime.enabled and selected and selected["state"] == "authorized":
                        await self.stories(repo, channel, identifier, settings)
                    elif kind == "metrics" and selected and selected["state"] == "authorized":
                        embed = await self.render_metrics(repo, identifier, title)
                        await self.deliver(repo, channel, "panel", key, identifier, embed=embed,
                                           signature=live_embed_signature(embed))
                    elif kind == "panel" and selected:
                        await self.publish_status_panel(repo, channel, selected, title, verify=force)
                    elif kind == "timeline":
                        days = [today]
                        if after_daily_time:
                            days.insert(0, today - timedelta(days=1))
                        for day in days:
                            start, end = window(day, zone)
                            day_season = await repo.season_for_day(day)
                            scoped = selected if settings.get("realm_only") or not day_season else None
                            activity, names, _, _ = await get_activity(repo, channel.guild, zone, day_season,
                                                                        scoped, start, min(end, now), runtime=self.runtime)
                            observed = await repo.latest_observation(scoped["id"] if scoped else None, season=day_season)
                            groups, _, _ = aggregate(activity, day, zone)
                            from .daily_timeline import timeline_pages

                            pages = list(timeline_pages(groups, settings.get("minimum", 0)))
                            for index, page in enumerate(pages, 1):
                                report_key = f"{key}:{day}" if index == 1 else f"{key}:{day}:page:{index}"
                                subtitle = (await repo.season_display_name(day_season)
                                            if day_season and settings.get("season_name", True) else "")
                                digest = signature_for("captain-parity-v1", page, page.credits, names, title, settings,
                                                       day, str(zone), day_season, subtitle, bool(observed), index, len(pages))
                                if not await self.needs_update(repo, channel, kind, report_key, digest):
                                    continue
                                if len(pages) > 1:
                                    subtitle = f"{subtitle} · Page {index}/{len(pages)}".strip(" ·")
                                image = await asyncio.to_thread(
                                    render, day, page, names, observed, zone=zone,
                                    community_title=season_title(title, day_season if settings.get("season_name", True) else None),
                                    background=settings.get("background", "#101a25"),
                                    accent=settings.get("accent", "#f6b46d"),
                                    show_summary=settings.get("summary", True), subtitle=subtitle,
                                )
                                file = discord.File(io.BytesIO(image), "timeline.png")
                                try:
                                    await self.deliver(repo, channel, kind, report_key, identifier, file=file, day=day,
                                                       signature=digest)
                                finally:
                                    file.close()
                    elif kind == "leaderboard":
                        scope = settings.get("scope", "current")
                        selected_season = season if scope == "current" else (
                            await repo.season(settings["season"]) if scope == "historical" and settings.get("season") else None)
                        if scope == "historical" and selected_season is None:
                            continue
                        start = None
                        if settings.get("scope") == "monthly":
                            start, _ = window(today.replace(day=1), zone)
                        elif settings.get("scope") == "weekly":
                            start, _ = window(today - timedelta(days=today.weekday()), zone)
                        scoped = selected if settings.get("realm_only") or not selected_season else None
                        activity, names, start, end = await get_activity(
                            repo, channel.guild, zone, selected_season, scoped, start, now, runtime=self.runtime,
                        )
                        totals = credited_totals(activity, lo=start, hi=end)
                        ranking = sorted((xuid for xuid in totals if totals[xuid] >= settings.get("minimum", 0) * 60),
                                         key=lambda xuid: (-totals[xuid], xuid))
                        subtitle = (f'{await repo.season_display_name(selected_season)} · Season Credited Playtime' if selected_season else {
                            "monthly": "This Month · Credited Playtime", "weekly": "This Week · Credited Playtime",
                        }.get(scope, "Lifetime Credited Playtime"))
                        if scoped:
                            subtitle = f'{subtitle} · {scoped["label"]}'
                        observed = await repo.latest_observation(scoped["id"] if scoped else None, season=selected_season)
                        heading = season_title(title, selected_season)
                        entries = [(xuid, totals[xuid]) for xuid in ranking]
                        digest = signature_for("leaderboard-attachment-v1", entries, names, heading, subtitle,
                                               settings.get("background"), settings.get("accent"), bool(observed))
                        if not await self.needs_update(repo, channel, kind, key, digest):
                            continue
                        image = await asyncio.to_thread(
                            render_page, (entries, names, observed),
                            0, label=heading, subtitle=subtitle, zone=zone, background=settings.get('background', '#101a25'),
                            highlight=settings.get('accent', '#f6b46d'),
                        )
                        file = discord.File(io.BytesIO(image), "leaderboard.png")
                        try:
                            await self.deliver(repo, channel, kind, key, identifier,
                                               file=file, view=LeaderboardBrowse(), signature=digest)
                        finally:
                            file.close()
                except (discord.HTTPException, RealmsError, ValueError, TimeoutError) as error:
                    log.warning("Minecraft %s publication skipped (%s)", kind, type(error).__name__)
                else:
                    if tick:
                        self.last[guild_id, key] = tick

    async def render_metrics(self, repo, identifier, title):
        key = (repo.guild_id, identifier)
        now = time.monotonic()
        retry, failures = self.metrics_retry.get(key, (0, 0))
        available = False
        if key not in self.metrics:
            self.metrics[key] = await repo.last_metrics(identifier)
        if now >= retry:
            try:
                connections = await repo.authorized_connections(identifier)
                if not connections:
                    raise ValueError("The Realm is no longer authorized.")
                connection = connections[0]
                async with asyncio.timeout(9), self.runtime.account(repo.guild_id, self.bot.application_id, connection["account_ref"],
                                                realm=str(connection["realm_id"])) as (service, principal, _):
                    snapshot = await service.client(principal).metrics()
                if snapshot.data.online is None:
                    raise ValueError("No current metrics.")
                await repo.record_metrics(connection, snapshot)
                self.metrics[key] = snapshot
                self.metrics_retry.pop(key, None)
                available = True
            except (RealmsError, ValueError, TimeoutError) as error:
                failures += 1
                delay = min(900, 15 * 2 ** min(failures, 6))
                if isinstance(error, HTTPFailure) and error.retry_after is not None:
                    delay = max(delay, error.retry_after)
                self.metrics_retry[key] = (now + delay, failures)
        return metrics_embed(self.metrics.get(key), available, 15, community=title)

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
        from utils.community.gallery_delivery import activated, ingest_story
        from utils.database.core_beta import CoreDatabaseError

        gallery_import = not history and activated(repo.guild_id, "STORIES")
        authors = {}
        originals = {}
        if gallery_import or settings.get("mentions") and not history:
            for item in body["activityItems"]:
                if not isinstance(item, dict):
                    continue
                post = item.get("feedItemId")
                if isinstance(post, str):
                    originals[post] = item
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
                player = linked.get(authors.get(identity), {})
                if screenshot and settings.get("gallery") and settings.get("screenshots", True):
                    await repo.reserve_publication("story", "gallery:" + key, identifier, archive=embed.to_dict())
                if gallery_import and screenshot and settings.get("screenshots", True):
                    try:
                        await ingest_story(self.bot, repo.guild_id, identifier, identity, embed,
                                           realm_id=connection["realm_id"], author=player, original=originals.get(identity))
                    except (ValueError, TimeoutError, OSError, CoreDatabaseError) as error:
                        log.warning("Gallery skipped a Realm Stories image (%s)", type(error).__name__)
                mention = channel.guild.get_member(player.get("discord_id")) if player and settings.get("mentions") else None
                file = artwork_file(embed)
                try:
                    await self.deliver(repo, channel, "story", key, identifier, embed=embed, file=file, mention=mention)
                finally:
                    if file:
                        file.close()
        return len(entries)
