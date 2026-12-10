"""Restart-safe review controls for recorded application channel posts."""
import json
import logging

import discord
from utils.database.core_beta import CoreDatabaseError
from .applications import REVIEW_VOTES

log = logging.getLogger(__name__)
OPEN = {"submitted", "information_requested"}
ACTIONS = {
    "accepted": ("Accept", ("Decision reason", False, None)),
    "declined": ("Decline", ("Decision reason", False, None)),
    "information": ("Request information", ("Request", True, None)),
    "note": ("Private note", ("Note", True, None)),
    "claim": ("Claim", None), "release": ("Release", None),
    "assign": ("Assign reviewer", None), "deliver": ("Run delivery", ("Confirm by typing DELIVER", True, None)),
}
ACTIONS.update({key: (f"Vote: {label}", None) for key, label in REVIEW_VOTES.items()})
ACTIONS["tally"] = ("View vote tally", None)


def vote_tally(votes):
    return " · ".join(f"{label}: {sum(vote == key for vote in votes.values())}"
                      for key, label in REVIEW_VOTES.items())


async def handle_vote(interaction, repository, record, action):
    if action == "tally":
        votes = json.loads(record["workflow"] or "{}").get("review_votes", {})
        await interaction.response.send_message(vote_tally(votes), ephemeral=True)
        return
    if not interaction.permissions.administrator:
        await interaction.response.send_message("Administrator access is required to vote.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        votes = await repository.review_vote(
            interaction.user.id, record["id"], action, administrator=interaction.permissions.administrator)
    except ValueError as error:
        await interaction.edit_original_response(content=str(error))
        return
    except CoreDatabaseError:
        log.exception("Could not record vote on application %s.", record["id"])
        await interaction.edit_original_response(content="Could not record your vote. Please try again.")
        return
    await interaction.edit_original_response(
        content=f"Your vote: **{REVIEW_VOTES[action]}**. You can change it while review is open.\n{vote_tally(votes)}")


def receipt_for(record):
    return json.loads(record["workflow"] or "{}").get("review_post", {})


async def retire_post(guild, record):
    receipt = receipt_for(record)
    channel_id = receipt.get("thread") or json.loads(record["definition"] or "{}").get("review_channel")
    if not channel_id or not receipt.get("message"):
        return
    try:
        channel = guild.get_channel_or_thread(channel_id) or await guild.fetch_channel(channel_id)
        await channel.get_partial_message(receipt["message"]).edit(view=None)
    except (discord.HTTPException, AttributeError):
        log.warning("Could not clear buttons on the review post for application %s.", record["id"])


class ReviewPostButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"portalbot:app-review:(?P<id>[0-9]{1,20}):(?P<action>[a-z]+)"):
    def __init__(self, identifier, action, item=None):
        label, _ = ACTIONS[action]
        style = {"accepted": discord.ButtonStyle.success, "declined": discord.ButtonStyle.danger}.get(
            action, discord.ButtonStyle.secondary)
        super().__init__(item or discord.ui.Button(label=label, style=style,
                                                   custom_id=f"portalbot:app-review:{identifier}:{action}"))
        self.identifier, self.action = identifier, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]), match["action"], item)

    async def callback(self, interaction):
        from .application_admin import invoke_review, review_allowed, repo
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
        if self.action in REVIEW_VOTES or self.action == "tally":
            await handle_vote(interaction, repository, record, self.action)
            return
        if self.action == "information" and record["status"] != "submitted":
            await interaction.response.send_message("This application already has an outstanding request.", ephemeral=True)
            return
        if self.action in {"assign", "deliver"} and not interaction.permissions.administrator:
            await interaction.response.send_message("Administrator access is required for this action.", ephemeral=True)
            return
        actor = interaction.user.id

        class ReviewActionScope(discord.ui.View):
            async def interaction_check(self, clicked):
                if (clicked.guild_id, clicked.channel_id, clicked.user.id) == (repository.guild_id, destination, actor):
                    current = await application(repository, record["id"])
                    if current and current["status"] == record["status"] and await review_allowed(clicked, current["definition"]):
                        return True
                await clicked.response.send_message("Your review access or the application status changed. Reopen the post.", ephemeral=True)
                return False

        label, field = ACTIONS[self.action]
        await invoke_review(interaction, record, self.action, label, field, ReviewActionScope(timeout=300), channel_post=True)


def review_post_view(identifier, status):
    if status not in OPEN:
        return None
    view = discord.ui.View(timeout=None)
    for action in ACTIONS:
        button = ReviewPostButton(identifier, action)
        if action in REVIEW_VOTES or action == "tally":
            button.row = 2
        view.add_item(button)
    return view
