"""Approved Beta guide reminders and completion actions."""
from datetime import datetime, timedelta, timezone
import logging
import os

import discord
from discord.ext import tasks

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from .content import audit, lock_module
from .guides import EVIDENCE, Guides, completion_state, decode, guide_versions, visible

log = logging.getLogger(__name__)


def delivery_enabled(guild):
    return guild in BETA_TEST_CHANNELS and str(guild) in os.getenv("PORTALBOT_BETA_GUIDE_DELIVERY_GUILDS", "").split(",")


async def claim(store, record, member, event, actor=None):
    key, version = record["guide_key"], record["version"]
    def operation(conn):
        lock_module(conn, store.guild, "guides")
        versions = guide_versions(conn, store.guild, key)
        active = next((item for item in versions if item["active_key"]), None)
        if not active or version != active["version"]:
            return False
        evidence = rows(conn, EVIDENCE, (store.guild, key, member.id))
        complete = completion_state(active, versions, evidence)[0]
        if event == "reminder":
            days = decode(active).get("reminder_days", 0)
            if complete or (not actor and not days):
                return False
            wait = days if not actor else 1
            cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=wait)
            if rows(conn, """SELECT id FROM guide_acknowledgements
                WHERE guild_id=%s AND guide_key=%s AND guide_version=%s AND discord_id=%s
                AND outcome='reminder' AND submitted_at>%s LIMIT 1""", (store.guild, key, version, member.id, cutoff)):
                return False
        else:
            completion = next((item for item in reversed(evidence)
                               if item["guide_version"] == version and item["outcome"] == "acknowledged"), None)
            if not complete or not completion or any(item["guide_version"] == version and item["id"] > completion["id"]
                                                      and item["outcome"] == event for item in evidence):
                return False
        store._evidence(conn, key, version, member.id, member.display_name, event, None)
        audit(conn, store.guild, actor, "guides", event, f"{key}:{version}:{member.id}")
        return True
    try:
        return await store.db.transaction(operation)
    except ValueError:
        return False


async def after_completion(bot, member, record):
    store = Guides(bot.core_database, member.guild.id)
    data = decode(record)
    guild = member.guild
    if delivery_enabled(guild.id) and await bot.core_module_enabled(guild.id, "guides"):
        if data.get("award_roles") or data.get("remove_roles"):
            current = {role.id for role in member.roles}
            award = [guild.get_role(identifier) for identifier in set(data.get("award_roles", ())) - current]
            remove = [guild.get_role(identifier) for identifier in set(data.get("remove_roles", ())) & current]
            if any(role is None or role.is_default() or not role.is_assignable() for role in award + remove):
                log.warning("Guide completion roles are not assignable for guild %s", guild.id)
            elif award or remove:
                if await claim(store, record, member, "completion_roles"):
                    try:
                        if award:
                            await member.add_roles(*award, reason="Completed PortalBot guide")
                        if remove:
                            await member.remove_roles(*remove, reason="Completed PortalBot guide")
                    except discord.HTTPException:
                        log.warning("Guide completion roles could not be applied for guild %s", guild.id)
        channel = guild.get_channel(BETA_TEST_CHANNELS[guild.id])
        if data.get("notify_staff") and isinstance(channel, discord.TextChannel) and await claim(
                store, record, member, "completion_notice"):
            try:
                content = "A guide was completed. Use /guide-completion for the staff report."
                if not channel.permissions_for(guild.default_role).view_channel:
                    content = f"{member.display_name} completed {record['title']}."
                await channel.send(content, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning("Guide completion notification failed in guild %s", guild.id)

    from .application_delivery import resume_member_onboarding
    await resume_member_onboarding(bot, member, guide_key=record["guide_key"])


async def remind_members(bot, guild, record, members, *, actor=None):
    if not delivery_enabled(guild.id) or not await bot.core_module_enabled(guild.id, "guides"):
        return 0
    data = decode(record)
    if data.get("completion", "reference") == "reference":
        return 0
    store = Guides(bot.core_database, guild.id)
    delegated = set(await CoreConfiguration(bot.core_database).role_grants(guild.id, "guides"))
    season = data.get("season")
    if season is not None and not any(item["id"] == season and item["status"] == "active" for item in await store.seasons()):
        return 0
    sent = 0
    audience = set(data.get("reminder_roles", ()))
    for candidate in members:
        member = guild.get_member(candidate.id)
        if member is None or member.bot:
            continue
        role_ids = {role.id for role in member.roles}
        if (audience and not audience & role_ids) or not visible(data, member=True, roles=role_ids,
                staff=member.guild_permissions.administrator or bool(delegated & role_ids)):
            continue
        if await claim(store, record, member, "reminder", actor):
            deadline = f' The deadline is {data["deadline"]} UTC.' if data.get("deadline") else ""
            try:
                await member.send(f'Reminder to complete {record["title"]} in {guild.name}.{deadline}\n'
                                  f'Use /guide key:{record["guide_key"]} in the community.',
                                  allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.info("A guide reminder DM could not be delivered for guild %s", guild.id)
            else:
                sent += 1
    return sent


def reminder_loop(bot):
    @tasks.loop(hours=1)
    async def run():
        for guild_id in BETA_TEST_CHANNELS:
            guild = bot.get_guild(guild_id)
            if guild is None or not delivery_enabled(guild_id) or not await bot.core_module_enabled(guild_id, "guides"):
                continue
            store = Guides(bot.core_database, guild_id)
            if not guild.chunked:
                await guild.chunk()
            for record in await store.active():
                data = decode(record)
                interval = data.get("reminder_days", 0)
                published = record["effective_at"]
                if interval and published and datetime.now(timezone.utc).date() >= published.date() + timedelta(days=interval):
                    await remind_members(bot, guild, record, guild.members)

    @run.before_loop
    async def wait_until_ready():
        await bot.wait_until_ready()
    return run
