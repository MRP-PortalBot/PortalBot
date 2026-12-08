"""Expire inactive drafts and remind participants of outstanding application work."""
from datetime import datetime, timedelta, timezone
import json
import logging

import discord
from discord.ext import tasks

from utils.database.core_beta import CoreDatabaseError, rows
from utils.database.core_configuration import BETA_TEST_CHANNELS
from .application_delivery import approved_review_channel
from .applications import Applications, delivery_enabled

log = logging.getLogger(__name__)
INTERVALS = {"draft": "draft_reminder_hours", "submitted": "review_reminder_hours",
             "information_requested": "information_reminder_hours"}


async def maintain(repository, identifier, allow_reminders, now):
    guild = repository.guild_id
    def operation(conn):
        repository.lock(conn)
        records = rows(conn, """SELECT a.discord_id,a.status,a.activity_at,a.workflow,f.definition FROM community_applications a
            JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.id=%s AND a.activity_at IS NOT NULL AND f.form_key IS NOT NULL FOR UPDATE""", (guild, identifier))
        if not records:
            return None
        record = records[0]
        status = record["status"]
        if status not in INTERVALS:
            return None
        form = json.loads(record["definition"])
        elapsed = now - record["activity_at"]
        expiration = form.get("draft_expiration_hours", 0)
        if status == "draft" and expiration and elapsed >= timedelta(hours=expiration):
            rows(conn, """UPDATE community_applications SET status='expired',edit_revision=edit_revision+1
                WHERE guild_id=%s AND id=%s""", (guild, identifier))
            repository.audit(conn, None, "draft_expired", identifier)
            return None
        delay = form.get(INTERVALS[status], 0)
        workflow = json.loads(record["workflow"] or "{}")
        period = f"{status}:{record['activity_at'].isoformat()}"
        if not allow_reminders or not delay or elapsed < timedelta(hours=delay) or workflow.get("reminded") == period:
            return None
        if status == "submitted" and not approved_review_channel(guild, form.get("review_channel")):
            return None
        rows(conn, """UPDATE community_applications SET workflow=JSON_SET(COALESCE(workflow,'{}'),'$.reminded',%s)
            WHERE guild_id=%s AND id=%s""", (period, guild, identifier))
        repository.audit(conn, None, f"{status}_reminder_claimed", identifier)
        return status, record["discord_id"], form.get("review_channel")
    return await repository.db.transaction(operation)


def application_maintenance(bot):
    @tasks.loop(minutes=30)
    async def worker():
        for guild_id in BETA_TEST_CHANNELS:
            guild = bot.get_guild(guild_id)
            if guild is None or not await bot.core_module_enabled(guild_id, "applications"):
                continue
            repository = Applications(bot.core_database, guild_id)
            candidates = await repository.db.fetch("""SELECT a.id FROM community_applications a JOIN application_forms f
                ON f.guild_id=a.guild_id AND f.version=a.form_version
                WHERE a.guild_id=%s AND a.activity_at IS NOT NULL AND a.status IN ('draft','submitted','information_requested')
                AND (JSON_VALUE(f.definition,'$.draft_expiration_hours')>0 OR JSON_VALUE(f.definition,'$.draft_reminder_hours')>0
                     OR JSON_VALUE(f.definition,'$.review_reminder_hours')>0 OR JSON_VALUE(f.definition,'$.information_reminder_hours')>0)""",
                (guild_id,))
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            for candidate in candidates:
                result = await maintain(repository, candidate["id"], delivery_enabled(guild_id), now)
                if result is None or not delivery_enabled(guild_id):
                    continue
                status, member, channel = result
                try:
                    if status == "submitted":
                        destination = guild.get_channel(channel)
                        if isinstance(destination, discord.TextChannel):
                            await destination.send("An application is awaiting staff review. Use /application-review.",
                                                   allowed_mentions=discord.AllowedMentions.none())
                        elif isinstance(destination, discord.ForumChannel):
                            from .application_delivery import application
                            record = await application(repository, candidate["id"])
                            post = json.loads(record["workflow"] or "{}").get("review_post", {}).get("thread") if record else None
                            thread = guild.get_thread(post) if post else None
                            if thread and thread.parent_id == channel:
                                await thread.send("This application is awaiting staff review.", allowed_mentions=discord.AllowedMentions.none())
                    else:
                        user = await bot.fetch_user(member)
                        message = "You have an unfinished application draft." if status == "draft" else "An application needs your reply."
                        await user.send(f"{message} Use /applications to continue.", allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    log.warning("Application reminder could not be delivered for entry %s", candidate["id"])

    worker.add_exception_type(CoreDatabaseError)
    @worker.before_loop
    async def wait():
        await bot.wait_until_ready()
    return worker
