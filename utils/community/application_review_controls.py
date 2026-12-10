"""Restart-safe review controls for recorded application channel posts."""
import asyncio
from collections import Counter
import json
import logging

import discord
from utils.database.core_beta import CoreDatabaseError
from .applications import REVIEW_VOTES

log = logging.getLogger(__name__)
OPEN = {"submitted", "information_requested"}
POST_LOCKS = tuple(asyncio.Lock() for _ in range(32))
ACTIONS = {
    "accepted": ("Accept", ("Decision reason", False, None)),
    "declined": ("Decline", ("Decision reason", False, None)),
    "information": ("Request information", ("Request", True, None)),
    "note": ("Private note", ("Note", True, None)),
    "claim": ("Claim", None), "release": ("Release", None),
    "assign": ("Assign reviewer", None), "deliver": ("Run delivery", ("Confirm by typing DELIVER", True, None)),
}
POST_ACTIONS = {**{key: f"Vote: {label}" for key, label in REVIEW_VOTES.items()}, "panel": "Admin Panel"}
ADMIN_ACTIONS = {"assign", "deliver"}


def votes_for(record):
    return json.loads(record["workflow"] or "{}").get("review_votes", {})


def vote_tally(votes):
    counts = Counter(votes.values())
    return " · ".join(f"{label}: {counts[key]}" for key, label in REVIEW_VOTES.items())


def voter_breakdown(votes):
    for key, label in REVIEW_VOTES.items():
        voters = [f"<@{actor}>" for actor, vote in votes.items() if actor.isdecimal() and vote == key]
        if not voters:
            yield f"**{label} (0)**\nNo votes"
        for offset in range(0, len(voters), 60):
            yield f"**{label} ({len(voters)})**\n" + ", ".join(voters[offset:offset + 60])


async def send_voter_breakdown(interaction, record, heading, *, view=None):
    pages = [f'Application #{record["id"]} · {heading}']
    for group in voter_breakdown(votes_for(record)):
        if len(pages[-1]) + len(group) + 2 > 2000:
            pages.append(group)
        else:
            pages[-1] += f"\n\n{group}"
    mentions = discord.AllowedMentions.none()
    await interaction.response.send_message(pages[0], view=view, ephemeral=True, allowed_mentions=mentions)
    for page in pages[1:]:
        await interaction.followup.send(page, ephemeral=True, allowed_mentions=mentions)


async def handle_vote(interaction, repository, record, action, *, refresh_queue=None):
    if not interaction.permissions.administrator:
        await interaction.response.send_message("Administrator access is required to vote.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=refresh_queue is None)
    try:
        votes = await repository.review_vote(
            interaction.user.id, record["id"], action, administrator=interaction.permissions.administrator)
    except ValueError as error:
        await interaction.followup.send(str(error), ephemeral=True)
        return
    except CoreDatabaseError:
        log.exception("Could not record vote on application %s.", record["id"])
        await interaction.followup.send("Could not record your vote. Please try again.", ephemeral=True)
        return
    if refresh_queue is None:
        await interaction.edit_original_response(
            content=f"Your vote: **{REVIEW_VOTES[action]}**. You can change it while review is open.\n{vote_tally(votes)}")
        await refresh_post(interaction.message, repository, record["id"])
    else:
        receipt = receipt_for(record)
        channel_id = receipt.get("thread") or json.loads(record["definition"] or "{}").get("review_channel")
        if receipt.get("message") and channel_id:
            try:
                channel = interaction.guild.get_channel_or_thread(channel_id) or await interaction.guild.fetch_channel(channel_id)
                await refresh_post(channel.get_partial_message(receipt["message"]), repository, record["id"])
            except (discord.HTTPException, AttributeError):
                log.warning("Could not find the review post for application %s.", record["id"])
        await refresh_queue(interaction)


async def refresh_post(message, repository, identifier):
    from .application_delivery import application

    try:
        async with POST_LOCKS[identifier % len(POST_LOCKS)]:
            current = await application(repository, identifier)
            if current:
                await message.edit(view=review_post_view(identifier, current["status"], votes_for(current)))
    except (discord.HTTPException, CoreDatabaseError):
        log.exception("Could not refresh vote totals on application %s.", identifier)


def receipt_for(record):
    return json.loads(record["workflow"] or "{}").get("review_post", {})


async def retire_post(guild, record):
    receipt = receipt_for(record)
    channel_id = receipt.get("thread") or json.loads(record["definition"] or "{}").get("review_channel")
    if not channel_id or not receipt.get("message"):
        return
    try:
        channel = guild.get_channel_or_thread(channel_id) or await guild.fetch_channel(channel_id)
        async with POST_LOCKS[record["id"] % len(POST_LOCKS)]:
            await channel.get_partial_message(receipt["message"]).edit(view=None)
    except (discord.HTTPException, AttributeError):
        log.warning("Could not clear buttons on the review post for application %s.", record["id"])


class ReviewPostButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"portalbot:app-review:(?P<id>[0-9]{1,20}):(?P<action>[a-z]+)"):
    def __init__(self, identifier, action, item=None):
        super().__init__(item or discord.ui.Button(label=POST_ACTIONS[action],
                                                   custom_id=f"portalbot:app-review:{identifier}:{action}"))
        self.identifier, self.action = identifier, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]), match["action"], item)

    async def callback(self, interaction):
        from .application_admin import review_allowed, repo
        from .application_commands import available
        from .application_delivery import application

        if not interaction.message or not await available(interaction):
            await interaction.response.send_message("Application reviewer access is required.", ephemeral=True)
            return
        repository = repo(interaction)
        record = await application(repository, self.identifier)
        if not record or not await review_allowed(interaction, record["definition"]):
            await interaction.response.send_message("Application reviewer access is required.", ephemeral=True)
            return
        receipt = receipt_for(record)
        destination = receipt.get("thread") or json.loads(record["definition"]).get("review_channel")
        if receipt.get("message") != interaction.message.id or destination != interaction.channel_id:
            await interaction.response.send_message("This is not the recorded application review post.", ephemeral=True)
            return
        if record["status"] not in OPEN:
            await interaction.response.send_message("This application review is closed.", ephemeral=True)
            await retire_post(interaction.guild, record)
            return
        if self.action in REVIEW_VOTES:
            await handle_vote(interaction, repository, record, self.action)
            return
        await open_admin_panel(interaction, repository, record)
        if len(interaction.message.components) != 1:
            await refresh_post(interaction.message, repository, record["id"])


async def open_admin_panel(interaction, repository, record):
    from .application_admin import invoke_review, review_allowed
    from .application_delivery import application

    actor = interaction.user.id
    destination = interaction.channel_id

    class ReviewActionScope(discord.ui.View):
        async def interaction_check(self, clicked):
            if (clicked.guild_id, clicked.channel_id, clicked.user.id) == (repository.guild_id, destination, actor):
                current = await application(repository, record["id"])
                if current and current["status"] == record["status"] and await review_allowed(clicked, current["definition"]):
                    return True
            await clicked.response.send_message("Your review access or the application status changed. Reopen the Admin Panel.", ephemeral=True)
            return False

    view = ReviewActionScope(timeout=300)

    def add_action(action, label, field):
        style = {"accepted": discord.ButtonStyle.success, "declined": discord.ButtonStyle.danger}.get(
            action, discord.ButtonStyle.secondary)
        button = discord.ui.Button(label=label, style=style)

        async def select(clicked):
            if action in ADMIN_ACTIONS and not clicked.permissions.administrator:
                await clicked.response.send_message("Administrator access is required for this action.", ephemeral=True)
                return
            await invoke_review(clicked, record, action, label, field, view, channel_post=True)

        button.callback = select
        view.add_item(button)

    actions = ACTIONS.copy()
    if record["status"] not in OPEN:
        for action in ("accepted", "declined", "information"):
            actions.pop(action)
        if record["status"] == "declined":
            actions["submitted"] = ("Reopen", ("Reopen reason", True, None))
    for action, (label, field) in actions.items():
        if action in ADMIN_ACTIONS and not interaction.permissions.administrator:
            continue
        if action == "information" and record["status"] != "submitted":
            continue
        add_action(action, label, field)
    await send_voter_breakdown(interaction, record, "Admin Panel", view=view)


def review_button_label(action, counts):
    return f"{POST_ACTIONS[action]} ({counts[action]})" if action in REVIEW_VOTES else POST_ACTIONS[action]


def review_post_view(identifier, status, votes=None):
    if status not in OPEN:
        return None
    view = discord.ui.View(timeout=None)
    counts = Counter((votes or {}).values())
    for action in POST_ACTIONS:
        button = ReviewPostButton(identifier, action)
        button.item.label = review_button_label(action, counts)
        view.add_item(button)
    return view
