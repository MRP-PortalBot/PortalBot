"""Opt-in Discord delivery for versioned application decisions."""
import json
import logging
import os
import time
from uuid import uuid4

import discord
from discord.ext import tasks

from utils.database.core_beta import CoreDatabaseError, rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, CoreConfiguration
from .application_embeds import application_embeds, channel_embeds
from .applications import Applications, delivery_enabled, test_delivery_enabled

log = logging.getLogger(__name__)


def approved_review_channel(guild_id, channel_id):
    if channel_id is None or guild_id not in BETA_TEST_CHANNELS:
        return False
    if channel_id == BETA_TEST_CHANNELS[guild_id]:
        return True
    try:
        approved = json.loads(os.getenv("PORTALBOT_BETA_APPLICATION_REVIEW_CHANNELS", "{}"))
        return channel_id == approved.get(str(guild_id))
    except (ValueError, AttributeError):
        return False


async def application(repository, identifier):
    found = await repository.db.fetch("""SELECT a.*,f.definition FROM community_applications a
        JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
        WHERE a.guild_id=%s AND a.id=%s AND f.form_key IS NOT NULL""", (repository.guild_id, identifier))
    return found[0] if found else None


async def effect(repository, record, key, action, *, retry=False, reclaim=False):
    """Claim a side effect before Discord I/O. An ambiguous create is never replayed automatically."""
    identifier = record["id"]
    status = record["status"]
    claim = uuid4().hex
    async def set_state(state, **data):
        def update(conn):
            current = rows(conn, """SELECT status,JSON_QUERY(workflow,%s) AS entry
                FROM community_applications WHERE guild_id=%s AND id=%s FOR UPDATE""",
                (f"$.{key}", repository.guild_id, identifier))
            if not current:
                return False
            entry = json.loads(current[0]["entry"] or "{}")
            previous = entry.get("state")
            now = int(time.time())
            if state == "sending":
                aged_out = reclaim and previous == "sending" and entry.get("started", 0) < now - 300
                if current[0]["status"] != status or not (previous is None or retry and previous == "failed" or aged_out):
                    return False
            elif previous != "sending" or entry.get("claim") != claim:
                return False
            from .applications import document
            rows(conn, """UPDATE community_applications SET workflow=JSON_SET(COALESCE(workflow,'{}'),%s,JSON_EXTRACT(%s,'$'))
                WHERE guild_id=%s AND id=%s""", (f"$.{key}", document({"state": state, "claim": claim, "started": now, **data}),
                                                 repository.guild_id, identifier))
            return True
        return await repository.db.transaction(update)

    if not await set_state("sending"):
        return
    try:
        result = await action()
    except (discord.HTTPException, ValueError) as error:
        await set_state("failed", error=type(error).__name__)
        log.warning("Application %s delivery failed for %s (%s)", identifier, key, type(error).__name__)
        return
    await set_state("delivered", **(result or {}))


async def invitation_for(bot, repository, identifier, actor):
    record = await application(repository, identifier)
    if not record or record["discord_id"] != actor or record["status"] != "accepted":
        return None
    data = json.loads(record["workflow"] or "{}").get("invite", {})
    url = data.get("url")
    if not url:
        return None
    try:
        invite = await bot.fetch_invite(url)
    except discord.HTTPException:
        return None
    return url if invite.guild and invite.guild.id == repository.guild_id else None


async def onboard(bot, repository, record, form, member, *, manual=False):
    workflow = json.loads(record["workflow"] or "{}")
    authorized = (delivery_enabled(repository.guild_id) and workflow.get("delivery_requested")
                  or manual and test_delivery_enabled(repository.guild_id, record["id"]))
    if (not authorized or record["status"] != "accepted"
            or member.id != record["discord_id"] or member.guild.id != repository.guild_id
            or workflow.get("onboarding") != "pending"
            or not await bot.core_module_enabled(repository.guild_id, "applications")):
        return
    if required := form.get("onboarding_guides"):
        from .guides import Guides
        guides = Guides(repository.db, repository.guild_id)
        for key in required:
            if not await guides.eligible(member.id, key):
                return

    async def roles():
        guild = member.guild
        desired = set(form.get("award_roles", ())) - {role.id for role in member.roles}
        unwanted = set(form.get("remove_roles", ())) & {role.id for role in member.roles}
        changes = {identifier: guild.get_role(identifier) for identifier in desired | unwanted}
        if any(role is None or not role.is_assignable() for role in changes.values()):
            raise ValueError("An onboarding role cannot be managed.")
        if desired:
            await member.add_roles(*(changes[identifier] for identifier in desired), reason="Accepted PortalBot application")
        if unwanted:
            await member.remove_roles(*(changes[identifier] for identifier in unwanted), reason="Accepted PortalBot application")
    await effect(repository, record, "roles", roles, retry=True, reclaim=True)


async def resume_member_onboarding(bot, member, *, guide_key=None):
    if not delivery_enabled(member.guild.id) or not await bot.core_module_enabled(member.guild.id, "applications"):
        return
    repository = Applications(bot.core_database, member.guild.id)
    candidates = await repository.db.fetch("""SELECT id FROM community_applications
        WHERE guild_id=%s AND discord_id=%s AND status='accepted' AND JSON_VALUE(workflow,'$.onboarding')='pending'""",
        (member.guild.id, member.id))
    for row in candidates:
        if guide_key is None:
            await deliver(bot, repository, row["id"], member=member)
            continue
        record = await application(repository, row["id"])
        if record:
            form = json.loads(record["definition"])
            if guide_key in form.get("onboarding_guides", ()):
                await onboard(bot, repository, record, form, member)


async def on_join(bot, member):
    await resume_member_onboarding(bot, member)


async def resume_onboarding(bot):
    """Reconcile accepted members whose join may have happened while the bot was offline."""
    for guild_id in BETA_TEST_CHANNELS:
        guild = bot.get_guild(guild_id)
        if guild is None or not delivery_enabled(guild_id) or not await bot.core_module_enabled(guild_id, "applications"):
            continue
        repository = Applications(bot.core_database, guild_id)
        after = 0
        while batch := await repository.db.fetch("""SELECT id,discord_id FROM community_applications
            WHERE guild_id=%s AND id>%s AND status='accepted'
              AND JSON_VALUE(workflow,'$.onboarding')='pending' AND JSON_CONTAINS(workflow,'true','$.delivery_requested')=1
              AND COALESCE(JSON_VALUE(workflow,'$.roles.state'),'')<>'delivered'
            ORDER BY id LIMIT 50""", (guild_id, after)):
            for candidate in batch:
                after = candidate["id"]
                try:
                    member = await guild.fetch_member(candidate["discord_id"])
                except discord.HTTPException:
                    continue
                await deliver(bot, repository, after, member=member)


async def review_route(repository, form):
    from .applications import REVIEW_ROUTE
    guild = repository.guild_id
    return guild == COASTAL_BETA_GUILD and form.get("review_channel") == BETA_TEST_CHANNELS[guild] and bool(
        await repository.db.fetch(REVIEW_ROUTE, (guild, BETA_TEST_CHANNELS[guild])))


def review_post_worker(bot):
    @tasks.loop(seconds=30)
    async def run():
        guild = COASTAL_BETA_GUILD
        if not await bot.core_module_enabled(guild, "applications"):
            return
        repository = Applications(bot.core_database, guild)
        pending = await repository.db.fetch("""SELECT id FROM community_applications
            WHERE guild_id=%s AND status IN ('submitted','accepted')
              AND JSON_VALUE(workflow,'$.review_requested')=1
              AND JSON_VALUE(workflow,'$.review_post.state') IS NULL ORDER BY id LIMIT 25""", (guild,))
        for item in pending:
            await deliver(bot, repository, item["id"])

    run.add_exception_type(CoreDatabaseError)
    @run.before_loop
    async def wait():
        await bot.wait_until_ready()
    return run


async def post_review(repository, record, guild, form):
    identifier, status = record["id"], record["status"]
    guild_id = repository.guild_id
    review_channel = guild.get_channel(form.get("review_channel"))
    no_mentions = discord.AllowedMentions.none()
    if form.get("review_channel") and status in ("submitted", "accepted"):
        async def post():
            if review_channel is None or not approved_review_channel(guild_id, review_channel.id):
                raise ValueError("The review destination is outside the Beta delivery boundary.")
            content = f"Application #{identifier}. Use /application-review to view responses and audit history."
            embeds = []
            if await can_post_responses(repository, review_channel, form):
                from .application_review_controls import review_post_view, votes_for
                pages = application_embeds(record, guild)
                embeds = channel_embeds(pages)
                content = None if len(embeds) == len(pages) else "Open /application-review to read all pages."
                view = review_post_view(identifier, status, votes_for(record))
            else:
                view = None
            if isinstance(review_channel, discord.ForumChannel):
                thread = await review_channel.create_thread(name=f"Application {identifier}", content=content,
                                                            embeds=embeds, view=view,
                                                            allowed_mentions=no_mentions)
                return {"thread": thread.thread.id, "message": thread.message.id}
            if not isinstance(review_channel, discord.TextChannel):
                raise ValueError("Invalid review destination.")
            message = await review_channel.send(content, embeds=embeds, view=view, allowed_mentions=no_mentions)
            return {"message": message.id}
        await effect(repository, record, "review_post", post)


async def can_post_responses(repository, channel, form):
    """Only show answers in channels restricted to PortalBot and eligible reviewers."""
    guild = channel.guild
    if channel.permissions_for(guild.default_role).view_channel:
        return False
    allowed = set(form.get("reviewer_roles", ()))
    if not allowed:
        allowed.update(await CoreConfiguration(repository.db).role_grants(repository.guild_id, "applications"))
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is not True:
            continue
        if isinstance(target, discord.Role) and (target.permissions.administrator or target.id in allowed):
            continue
        if isinstance(target, discord.Member) and (
            target == guild.me or target.guild_permissions.administrator
            or allowed.intersection(role.id for role in target.roles if form.get("reviewer_roles") or not role.managed)
        ):
            continue
        return False
    return True

async def deliver(bot, repository, identifier, *, member=None, manual=False):
    guild_id = repository.guild_id
    if not await bot.core_module_enabled(guild_id, "applications"):
        return
    guild = bot.get_guild(guild_id)
    record = await application(repository, identifier)
    if guild is None or record is None:
        return
    workflow = json.loads(record["workflow"] or "{}")
    form = json.loads(record["definition"])
    full_delivery = (delivery_enabled(guild_id) and workflow.get("delivery_requested")
                     or manual and test_delivery_enabled(guild_id, identifier))
    if full_delivery or workflow.get("review_requested") and await review_route(repository, form):
        await post_review(repository, record, guild, form)
    if not full_delivery:
        return
    status = record["status"]
    no_mentions = discord.AllowedMentions.none()
    review_channel = guild.get_channel(form.get("review_channel"))
    approved_channel = BETA_TEST_CHANNELS[guild_id]
    if status == "accepted":
        mode = form.get("invite_mode", "none")
        if mode != "none":
            async def create_invite():
                if mode == "existing":
                    invite = await bot.fetch_invite(form["invite_url"])
                    if not invite.guild or invite.guild.id != guild_id:
                        raise ValueError("The invitation belongs to another community.")
                else:
                    channel = guild.get_channel(form["invite_channel"])
                    if not isinstance(channel, discord.TextChannel) or channel.id != approved_channel:
                        raise ValueError("The invitation channel is outside the Beta delivery boundary.")
                    invite = await channel.create_invite(max_age=form["invite_seconds"], max_uses=form["invite_uses"],
                                                         unique=True, reason=f"Accepted PortalBot application #{identifier}")
                return {"url": invite.url}
            await effect(repository, record, "invite", create_invite)
        if member is None:
            try:
                member = await guild.fetch_member(record["discord_id"])
            except discord.HTTPException:
                member = None
        if member:
            await onboard(bot, repository, record, form, member, manual=manual)
    template = form.get({"submitted": "submitted_message", "accepted": "accepted_message",
                         "declined": "declined_message", "information_requested": "information_message"}.get(status))
    if template or status == "accepted" and form.get("invite_mode", "none") != "none":
        async def notify():
            user = await bot.fetch_user(record["discord_id"])
            invite_url = await invitation_for(bot, repository, identifier, user.id) if status == "accepted" else None
            message = "\n".join(part for part in (template, invite_url, "Use /applications to view your application.") if part)
            await user.send(message, allowed_mentions=no_mentions)
        await effect(repository, record, f"notify_{status}", notify, retry=True)
    refreshed = await application(repository, identifier)
    workflow = json.loads(refreshed["workflow"] or "{}")
    failed = [key for key, item in workflow.items() if isinstance(item, dict) and item.get("state") == "failed"]
    if failed and review_channel and approved_review_channel(guild_id, review_channel.id):
        async def report():
            destination = review_channel
            if isinstance(destination, discord.ForumChannel):
                thread = workflow.get("review_post", {}).get("thread")
                destination = guild.get_thread(thread) if thread else None
                if destination is None:
                    raise ValueError("The review post is unavailable.")
            if not isinstance(destination, (discord.TextChannel, discord.Thread)):
                raise ValueError("The review destination is unavailable.")
            await destination.send(f"Application #{identifier}: delivery failed for {', '.join(failed)}. See /application-review.",
                                   allowed_mentions=no_mentions)
        await effect(repository, record, "failure_notice", report)
