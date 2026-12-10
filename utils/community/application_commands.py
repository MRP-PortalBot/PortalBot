"""Discord workflow for Core community applications."""
from contextlib import closing
import io
import json
import logging

import discord
from discord import app_commands
from utils.database.core_beta import CoreDatabaseError

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD, CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, PagedSelection
from .applications import Applications
from .forms import visible

log = logging.getLogger(__name__)


def repo(interaction, guild=None):
    return Applications(interaction.client.core_database, interaction.guild_id if guild is None else guild)


async def available(interaction, destination=None):
    guild = interaction.guild_id if destination is None else destination
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and (interaction.guild_id != MRP_TEST_GUILD or interaction.channel_id == BETA_TEST_CHANNELS[MRP_TEST_GUILD])
            and await interaction.client.core_module_enabled(guild, "applications"))


async def membership(interaction, guild_id):
    if guild_id == interaction.guild_id and isinstance(interaction.user, discord.Member):
        member = interaction.user
    else:
        guild = interaction.client.get_guild(guild_id)
        if guild is None:
            raise ValueError("PortalBot is unavailable in that community.")
        try:
            member = await guild.fetch_member(interaction.user.id)
        except discord.NotFound:
            member = None
        except discord.HTTPException:
            raise ValueError("Community membership could not be verified. Try again shortly.") from None
    return {"is_member": member is not None, "role_ids": [role.id for role in member.roles] if member else []}


class PersonalChoice(PagedSelection):
    def __init__(self, interaction, entries, callback, destination=None, *, dashboard=False):
        super().__init__(interaction, entries, callback)
        self.destination, self.dashboard = destination, dashboard

    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and (self.dashboard or await available(interaction, self.destination))):
            return True
        await interaction.response.send_message("This application menu is unavailable.", ephemeral=True)
        return False


class ApplicantView(discord.ui.View):
    def __init__(self, interaction, state, destination):
        super().__init__(timeout=300)
        self.actor, self.guild = interaction.user.id, interaction.guild_id
        self.state = state
        self.destination = destination
        self.form = json.loads(state["definition"])
        self.answers = json.loads(state["answers"])
        self.index = state["wizard_page"]
        while self.index < len(self.form["questions"]) and not visible(self.form["questions"][self.index], self.answers):
            self.index += 1
        self.question = self.form["questions"][self.index] if self.index < len(self.form["questions"]) else None
        self.back.disabled = self.index == 0
        self.skip.disabled = self.question is None or self.question["required"]
        self.submit.disabled = self.question is not None
        if not self.question:
            self.remove_item(self.answer)
            return
        self.remove_item(self.submit)
        kind = self.question["type"]
        if kind in {"info", "ack"}:
            self.answer.label = "Acknowledge" if kind == "ack" else "Next"
        if kind in {"single", "multiple", "yesno"}:
            self.remove_item(self.answer)
            choices = self.question.get("options") or ["Yes", "No"]
            current = self.answers.get(self.question["id"])
            select = discord.ui.Select(row=0, placeholder="Choose an answer", max_values=len(choices) if kind == "multiple" else 1,
                options=[discord.SelectOption(label=value, value=str(i), default=(
                    value in current if isinstance(current, list) else value == current)) for i, value in enumerate(choices)])
            async def choose(clicked):
                answers = [choices[int(value)] for value in select.values]
                await self.change(clicked, "answer", answers if kind == "multiple" else answers[0])
            select.callback = choose
            self.add_item(select)

    def embed(self):
        if self.question:
            embed = discord.Embed(title=self.form["name"], description=self.question["prompt"], color=self.form.get("color"))
            embed.set_footer(text=f"Page {self.index + 1} of {len(self.form['questions'])}")
            return embed
        lines = []
        for question in self.form["questions"]:
            if visible(question, self.answers) and question["type"] != "info":
                value = self.answers.get(question["id"], "Skipped")
                lines.append(f"{question['prompt'][:90]} · {str(value)[:140]}")
        return discord.Embed(title=f"{self.form['name']} · Review"[:256], description="\n".join(lines)[:3999] or "Ready to submit.")

    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild, self.actor) and await available(interaction, self.destination):
            return True
        await interaction.response.send_message("This application is unavailable.", ephemeral=True)
        return False

    async def change(self, interaction, direction, value=None):
        await interaction.response.defer()
        repository = repo(interaction, self.destination)
        try:
            eligibility = await membership(interaction, self.destination) if direction == "submit" else {}
            await repository.progress(
                self.actor, self.state["id"], self.state["edit_revision"], direction, value,
                **eligibility,
            )
            if direction == "submit":
                from .application_delivery import deliver
                await interaction.edit_original_response(content="Application submitted. Check /applications for updates.", embed=None, view=None)
                try:
                    await deliver(interaction.client, repository, self.state["id"])
                except (CoreDatabaseError, discord.HTTPException):
                    log.exception("Delivery failed after application %s was submitted", self.state["id"])
            else:
                await show_draft(interaction, self.state["id"], self.destination)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except CoreDatabaseError:
            log.exception("Could not update application %s", self.state["id"])
            await interaction.followup.send(
                "PortalBot couldn’t confirm the update. Check /applications for your current status and retry if it is still a draft.",
                ephemeral=True,
            )

    @discord.ui.button(label="Answer", row=1, style=discord.ButtonStyle.primary)
    async def answer(self, interaction, button):
        if self.question["type"] in {"info", "ack"}:
            await self.change(interaction, "answer", True)
            return
        await interaction.response.send_modal(AnswerModal(self))

    @discord.ui.button(label="Back", row=1)
    async def back(self, interaction, button):
        await self.change(interaction, "back")

    @discord.ui.button(label="Skip", row=1)
    async def skip(self, interaction, button):
        await self.change(interaction, "skip")

    @discord.ui.button(label="Submit", row=1, style=discord.ButtonStyle.success)
    async def submit(self, interaction, button):
        await self.change(interaction, "submit")

    @discord.ui.button(label="Exit", row=1)
    async def exit(self, interaction, button):
        await interaction.response.edit_message(content="Draft saved. Use /applications to resume.", view=None, embed=None)


class AnswerModal(discord.ui.Modal, title="Application answer"):
    def __init__(self, view):
        super().__init__()
        self.view = view
        long = view.question["type"] == "long"
        self.answer = discord.ui.TextInput(label="Answer", min_length=view.question.get("min_length", 1),
            max_length=view.question.get("max_length", 2000 if long else 200),
            default=str(view.answers.get(view.question["id"], "")), style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
        self.add_item(self.answer)

    async def on_submit(self, interaction):
        if await self.view.interaction_check(interaction):
            await self.view.change(interaction, "answer", self.answer.value)


async def show_draft(interaction, identifier, destination):
    state = await repo(interaction, destination).draft(interaction.user.id, identifier)
    if state is None:
        await interaction.edit_original_response(content="This draft is unavailable.", embed=None, view=None)
        return
    view = ApplicantView(interaction, state, destination)
    await interaction.edit_original_response(content=None, embed=view.embed(), view=view,
                                             allowed_mentions=discord.AllowedMentions.none())


@app_commands.guild_only()
async def apply(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await open_forms(interaction)


async def open_forms(interaction, form_key=None):
    from .application_realms import authorize_start, channel_route, realm_channel

    destination = interaction.guild_id
    authorization = None
    if destination == MRP_TEST_GUILD or await realm_channel(interaction):
        route = await channel_route(interaction) or {}
        mode = route.get("mode")
        if mode != "linked" or not route.get("approved"):
            message = route.get("message") if mode in {"instructions", "closed"} else None
            if message:
                title = "Realm application instructions" if mode == "instructions" else "Realm applications are closed"
                await interaction.edit_original_response(embed=discord.Embed(title=title, description=message),
                                                         allowed_mentions=discord.AllowedMentions.none())
            else:
                await interaction.edit_original_response(content="No community application is available in this channel.")
            return
        destination, form_key = route["guild"], route["form"]
        def authorization(conn):
            authorize_start(conn, interaction.channel_id, destination, form_key)
    if not await available(interaction, destination) or not interaction.client.get_guild(destination):
        await interaction.edit_original_response(content="No community application is available in this channel.")
        return
    repository = repo(interaction, destination)
    forms = [row for row in await repository.forms() if form_key is None or row["form_key"] == form_key]
    if not forms:
        await interaction.edit_original_response(content="There are no open application forms.")
        return

    async def select(clicked, version):
        await clicked.response.defer()
        try:
            identifier = await repository.start(clicked.user.id, clicked.user.display_name, version, authorize=authorization,
                                                **await membership(clicked, destination))
            await show_draft(clicked, identifier, destination)
        except ValueError as error:
            await clicked.edit_original_response(content=str(error), view=None)

    view = PersonalChoice(interaction, [(json.loads(row["definition"])["name"], row["version"]) for row in forms],
                          select, destination)
    await interaction.edit_original_response(content="Choose an application form.", view=view)


class ApplicantStatus(discord.ui.View):
    def __init__(self, interaction, row):
        super().__init__(timeout=300)
        self.guild, self.actor, self.row = interaction.guild_id, interaction.user.id, row
        self.destination = row["guild_id"]
        self.manage.disabled = row["status"] not in {"draft", "submitted", "information_requested"}
        self.manage.label = "Discard draft" if row["status"] == "draft" else "Withdraw"
        self.resume.disabled = row["status"] != "draft"
        self.reply.disabled = row["status"] != "information_requested"
        self.invite.disabled = row["status"] != "accepted"
        self.responses.disabled = row["status"] in {"draft", "discarded"}
        self.reapply.disabled = row["status"] not in {"declined", "withdrawn", "discarded", "expired"} or not row["form_key"]

    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild, self.actor) and await available(interaction, self.destination):
            return True
        await interaction.response.send_message("This application is unavailable.", ephemeral=True)
        return False

    @discord.ui.button(label="Resume")
    async def resume(self, interaction, button):
        await interaction.response.defer()
        await show_draft(interaction, self.row["id"], self.destination)

    @discord.ui.button(label="Retrieve invitation")
    async def invite(self, interaction, button):
        from .application_delivery import invitation_for
        await interaction.response.defer(ephemeral=True, thinking=True)
        url = await invitation_for(interaction.client, repo(interaction, self.destination), self.row["id"], self.actor)
        await interaction.edit_original_response(content=url or "No valid invitation is available.",
                                                 allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="View responses")
    async def responses(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        records = await interaction.client.core_database.fetch("""SELECT answers FROM community_applications
            WHERE guild_id=%s AND discord_id=%s AND id=%s AND status NOT IN ('draft','discarded')""",
            (self.destination, self.actor, self.row["id"]))
        if not records:
            await interaction.edit_original_response(content="These responses are unavailable.")
            return
        answers = json.loads(records[0]["answers"] or "{}")
        with closing(discord.File(io.BytesIO(json.dumps(answers, ensure_ascii=False, indent=2).encode()), "application-responses.json")) as file:
            await interaction.edit_original_response(attachments=[file])

    @discord.ui.button(label="Reapply")
    async def reapply(self, interaction, button):
        from .application_realms import channel_route
        await interaction.response.defer(ephemeral=True, thinking=True)
        key = self.row["form_key"]
        if interaction.guild_id == self.destination:
            await open_forms(interaction, key)
            return
        route = await channel_route(interaction) or {}
        if route.get("approved") and (route.get("guild"), route.get("form")) == (self.destination, key):
            await open_forms(interaction, key)
            return
        await interaction.edit_original_response(content="Return to the community or its approved Realm channel to reapply.")

    @discord.ui.button(label="Send requested information")
    async def reply(self, interaction, button):
        async def send(submitted, message):
            await repo(submitted, self.destination).information(self.actor, self.row["id"], message)
            await submitted.edit_original_response(content="Reply sent to the application review queue.", view=None)
        from utils.minecraft.admin import AdminForm

        await interaction.response.send_modal(AdminForm(self, "Application reply", [("Reply", True, None)], send))

    @discord.ui.button(label="Withdraw", style=discord.ButtonStyle.danger)
    async def manage(self, interaction, button):
        target = "discarded" if self.row["status"] == "draft" else "withdrawn"
        async def confirm(clicked):
            await clicked.response.defer()
            try:
                await repo(clicked, self.destination).change_status(self.actor, self.row["id"], self.row["status"], target)
            except ValueError as error:
                await clicked.edit_original_response(content=str(error), view=None)
                return
            await clicked.edit_original_response(content=f"Application {target}.", view=None)
        class ConfirmApplicant(ConfirmOperation):
            async def interaction_check(other, clicked):
                return await self.interaction_check(clicked)
        await interaction.response.edit_message(content=f"Confirm that this application should be {target}?",
                                                 view=ConfirmApplicant(interaction, confirm))


@app_commands.guild_only()
async def applications(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if interaction.guild_id not in BETA_TEST_CHANNELS:
        await interaction.edit_original_response(content="Applications are disabled here.")
        return
    rows = []
    for guild_id in BETA_TEST_CHANNELS:
        guild = interaction.client.get_guild(guild_id)
        if guild is not None:
            for row in await repo(interaction, guild_id).own(interaction.user.id):
                rows.append({**row, "community": guild.name})
    if not rows:
        await interaction.edit_original_response(content="You have no applications in the available communities.")
        return
    async def choose(clicked, row):
        content = f'Application #{row["id"]} · {row["status"].replace("_", " ").title()}'
        if row["status"] == "information_requested":
            records = await clicked.client.core_database.fetch("""SELECT answers FROM community_applications
                WHERE guild_id=%s AND discord_id=%s AND id=%s AND status='information_requested'""",
                (row["guild_id"], clicked.user.id, row["id"]))
            if records:
                data = json.loads(records[0]["answers"] or "{}")
                requests = data.get("!additional_information", ()) if isinstance(data, dict) else ()
                if requests:
                    content += "\n\nStaff request · " + requests[-1]["text"]
        await clicked.response.edit_message(content=content, view=ApplicantStatus(clicked, row),
                                             allowed_mentions=discord.AllowedMentions.none())
    view = PersonalChoice(interaction, [(f'{row["community"]} · #{row["id"]} · {row["status"]}', row) for row in rows],
                          choose, dashboard=True)
    await interaction.edit_original_response(content="Your applications across communities", view=view)
