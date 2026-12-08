"""Explicitly activated Gallery imports and managed Discord publications."""
import asyncio
from datetime import timezone
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import tasks

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS
from .content import lock_module, prepare_image
from .galleries import Galleries, settings, submission_allowed

log = logging.getLogger(__name__)


def activated(guild, kind):
    return guild in BETA_TEST_CHANNELS and str(guild) in os.getenv(f"PORTALBOT_BETA_GALLERY_{kind}_GUILDS", "").split(",")


def destination_allowed(guild, channel):
    if guild not in BETA_TEST_CHANNELS or type(channel) is not int or channel <= 0:
        return False
    if BETA_TEST_CHANNELS[guild] == channel:
        return True
    try:
        return channel in json.loads(os.getenv("PORTALBOT_BETA_GALLERY_DESTINATIONS", "{}")).get(str(guild), [])
    except (ValueError, AttributeError, TypeError):
        return False


async def ingest_story(bot, guild, connection, identity, embed, *, realm_id=None, author=None, original=None):
    from utils.minecraft.stories_feed import image_url
    if not activated(guild, "STORIES") or not await bot.core_module_enabled(guild, "gallery"):
        return
    community = bot.get_guild(guild)
    member = community.get_member(author["discord_id"]) if community and author and author.get("discord_id") else None
    roles = [role.id for role in member.roles] if member else []
    store = Galleries(bot.core_database, guild)
    collections = await store.collections()
    selected = next((item for item in collections if submission_allowed(item, roles, story=True)
                     and (not settings(item).get("story_realm") or settings(item)["story_realm"] == connection)), None)
    if selected is None:
        return
    eligible = await store.db.fetch("""SELECT 1 FROM season_realms WHERE guild_id=%s AND season_id=%s AND connection_id=%s""",
                                    (guild, selected["community_season_id"], connection))
    if not eligible:
        return
    def cutoff(conn):
        lock_module(conn, guild, "gallery")
        rows(conn, """INSERT INTO gallery_story_imports(guild_id,connection_id,state,live_since)
            VALUES(%s,%s,'live',UTC_TIMESTAMP(6))
            ON DUPLICATE KEY UPDATE live_since=COALESCE(live_since,UTC_TIMESTAMP(6))""", (guild, connection))
        return rows(conn, """SELECT live_since FROM gallery_story_imports WHERE guild_id=%s AND connection_id=%s""",
                    (guild, connection))[0]["live_since"]
    if not embed.timestamp or embed.timestamp <= (await store.db.transaction(cutoff)).replace(tzinfo=timezone.utc):
        return
    locators = (original or {}).get("gameMediaContentLocators")
    urls = [image_url(item.get("Uri")) for item in locators[:20]
            if isinstance(item, dict) and item.get("LocatorType") == "Download"] if isinstance(locators, list) else []
    urls = tuple(dict.fromkeys(filter(None, urls))) or (image_url(embed.image.url),)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        for url in filter(None, urls):
            path = urlsplit(url)
            key = sha256(f"{identity}|{path.netloc}|{path.path}".encode()).hexdigest()
            source = f"realm:{realm_id or connection}:{key}"
            if await store.db.fetch("SELECT id FROM gallery_entries WHERE guild_id=%s AND source_key IN (%s,%s)",
                                    (guild, source, source + ":0")):
                continue
            try:
                async with session.get(url, allow_redirects=False) as response:
                    if response.status != 200:
                        continue
                    data = await response.content.readexactly(3 * 1024 * 1024 + 1)
            except asyncio.IncompleteReadError as end:
                data = end.partial
            except aiohttp.ClientError as error:
                log.warning("Realm Stories image could not be read (%s)", type(error).__name__)
                continue
            try:
                asset = await asyncio.to_thread(prepare_image, data)
            except ValueError:
                continue
            await store.submit(selected["id"], (author or {}).get("discord_id"), embed.author.name or "Unknown contributor", roles,
                               None, (embed.description or "")[:1000], [asset], source=source, story=True, website=True,
                               day=embed.timestamp.date(), connection=connection)


async def publish_entry(bot, guild, record):
    store = Galleries(bot.core_database, guild.id)
    workflow = json.loads(record["workflow"] or "{}")
    destination = workflow.get("destination")
    if not destination_allowed(guild.id, destination):
        return
    channel = guild.get_channel_or_thread(destination)
    if channel is None:
        try:
            channel = await guild.fetch_channel(destination)
        except discord.HTTPException:
            return
    if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.ForumChannel)):
        return
    identifier = record["id"]

    def reserve(conn):
        lock_module(conn, guild.id, "gallery")
        found = rows(conn, """SELECT forum_message_id,removed,forum_state,workflow FROM gallery_entries
            WHERE guild_id=%s AND id=%s FOR UPDATE""", (guild.id, identifier))
        if not found or found[0]["removed"] or found[0]["forum_message_id"] or found[0]["forum_state"] != "published":
            return False
        current = json.loads(found[0]["workflow"] or "{}")
        if current.get("discord_claimed") or current.get("destination") != destination:
            return False
        rows(conn, """UPDATE gallery_entries SET forum_attempts=forum_attempts+1,
            workflow=JSON_SET(workflow,'$.discord_claimed',1) WHERE guild_id=%s AND id=%s""", (guild.id, identifier))
        return True

    async def finish(message_id, actual_channel):
        def save(conn):
            rows(conn, """UPDATE gallery_entries SET forum_message_id=%s,remove_forum=removed,
                workflow=JSON_SET(workflow,'$.discord_channel',%s) WHERE guild_id=%s AND id=%s""",
                 (message_id, actual_channel, guild.id, identifier))
        await store.db.transaction(save)

    marker = "Gallery " + record["public_id"]
    if workflow.get("discord_claimed"):
        channels = channel.threads if isinstance(channel, discord.ForumChannel) else (channel,)
        for target in channels:
            async for message in target.history(limit=20):
                if message.author.id == bot.user.id and any((embed.footer.text or "").endswith(marker) for embed in message.embeds):
                    await finish(message.id, message.channel.id)
                    return
        return
    if not await store.db.transaction(reserve):
        return
    embed = discord.Embed(title=(record["title"] or "Community gallery")[:256], description=record["caption"] or "")
    embed.set_footer(text=f'{record["contributor"] or "Unknown contributor"} · {marker}')
    embed.set_image(url="attachment://screenshot.webp")
    publications = getattr(getattr(bot, "minecraft_runtime", None), "publications", None)
    async def write(operation, **options):
        if publications:
            return await publications.write_message(destination, operation, **options)
        return await operation(**options)
    with discord.File(BytesIO(record["thumbnail"]), "screenshot.webp") as file:
        options = dict(embed=embed, file=file, allowed_mentions=discord.AllowedMentions.none())
        if isinstance(channel, discord.ForumChannel):
            created = await write(channel.create_thread, name=(record["title"] or "Gallery screenshot")[:100], **options)
            await finish(created.message.id, created.thread.id)
        else:
            message = await write(channel.send, nonce=record["public_id"][:24], **options)
            await finish(message.id, channel.id)


async def remove_publication(bot, guild, record):
    workflow = json.loads(record["workflow"] or "{}")
    if not destination_allowed(guild.id, workflow.get("destination")) or not workflow.get("discord_channel"):
        return
    try:
        channel = guild.get_channel_or_thread(workflow["discord_channel"]) or await guild.fetch_channel(workflow["discord_channel"])
        message = await channel.fetch_message(record["forum_message_id"])
        if message.author.id != bot.user.id:
            return
        publications = getattr(getattr(bot, "minecraft_runtime", None), "publications", None)
        if publications:
            await publications.write_message(channel.id, message.delete)
        else:
            await message.delete()
    except discord.NotFound:
        pass
    def finish(conn):
        rows(conn, """UPDATE gallery_entries SET forum_message_id=NULL,remove_forum=0,
            workflow=JSON_REMOVE(workflow,'$.discord_claimed','$.discord_channel')
            WHERE guild_id=%s AND id=%s AND forum_message_id=%s""", (guild.id, record["id"], record["forum_message_id"]))
    await bot.core_database.transaction(finish)


def gallery_worker(bot):
    @tasks.loop(minutes=5)
    async def run():
        for guild_id in BETA_TEST_CHANNELS:
            guild = bot.get_guild(guild_id)
            if not guild or not await bot.core_module_enabled(guild_id, "gallery"):
                continue
            store = Galleries(bot.core_database, guild_id)
            await store.purge()
            if not activated(guild_id, "DISCORD"):
                continue
            records = await store.db.fetch("""SELECT id,public_id,workflow,removed,forum_message_id,title,caption,contributor,thumbnail
                FROM gallery_entries WHERE guild_id=%s AND
                ((removed=1 AND remove_forum=1) OR (removed=0 AND forum_state='published' AND forum_message_id IS NULL
                  AND thumbnail IS NOT NULL AND JSON_VALUE(workflow,'$.destination') IS NOT NULL))
                ORDER BY forum_attempts,id LIMIT 30""", (guild_id,))
            for record in records:
                try:
                    if record["removed"]:
                        await remove_publication(bot, guild, record)
                    else:
                        await publish_entry(bot, guild, record)
                except (discord.HTTPException, ValueError) as error:
                    log.warning("Gallery delivery held for entry %s (%s)", record["id"], type(error).__name__)

    @run.before_loop
    async def wait_until_ready():
        await bot.wait_until_ready()
    return run
