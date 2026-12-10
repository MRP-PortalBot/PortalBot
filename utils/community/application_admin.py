"""Administration for the shared Beta application records."""
import asyncio
from contextlib import closing
import io
import json
from uuid import uuid4

import discord
from .application_embeds import application_embeds

from utils.database.core_configuration import CoreConfiguration
from utils.minecraft.admin import AdminForm, ConfirmOperation, PagedSelection, ScopedAdminView
from .application_commands import repo, available
from .application_delivery import deliver
from .application_review_controls import send_voter_breakdown, vote_tally


def reviewer(interaction):
    return {"roles": {role.id for role in getattr(interaction.user, "roles", ())},
            "administrator": interaction.permissions.administrator}


async def review_allowed(interaction, definition=None):
    if not await available(interaction):
        return False
    if interaction.permissions.administrator:
        return True
    configured = json.loads(definition or "{}").get("reviewer_roles", ())
    if configured:
        return bool(set(configured) & reviewer(interaction)["roles"])
    return await CoreConfiguration(interaction.client.core_database).delegated_role(
        interaction.guild_id, "applications", [role.id for role in interaction.user.roles if not role.managed])


class FormUpload(discord.ui.Modal, title="Import application form"):
    def __init__(self, parent):
        super().__init__()
        self.parent = parent
        self.key = discord.ui.TextInput(label="Form key", max_length=64)
        self.add_item(self.key)
        self.file = discord.ui.FileUpload(min_values=1, max_values=1)
        self.add_item(discord.ui.Label(text="Form JSON", component=self.file))

    async def on_submit(self, interaction):
        if not await self.parent.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            attachment = self.file.values[0]
            if not attachment.filename.lower().endswith(".json") or not 0 < attachment.size <= 65536:
                raise ValueError("Upload a JSON file up to 64 KB.")
            async with asyncio.timeout(8):
                data = json.loads(await attachment.read())
            version = await repo(interaction).save_form(interaction.user.id, self.key.value.strip(), data)
        except (discord.HTTPException, UnicodeError, ValueError, TimeoutError) as error:
            await interaction.edit_original_response(content=str(error)[:1000])
            return
        await interaction.edit_original_response(content=f"Form version {version} saved as a draft.")


class ApplicationAdmin(ScopedAdminView):
    @discord.ui.button(label="Create form")
    async def create(self, interaction, button):
        from .application_builder import FormBuilder
        from .guide_admin import GuideInput

        async def start(submitted, name, prompt):
            key = uuid4().hex
            draft = {"name": name, "questions": [{"id": uuid4().hex, "prompt": prompt, "type": "short", "required": True}]}
            await FormBuilder({"form_key": key, "definition": json.dumps(draft)}).show(submitted)
        await interaction.response.send_modal(GuideInput(self, "Create an application form",
            [("Form name", "", 100, True), ("First question", "", 1000, True)], start))

    @discord.ui.button(label="Module availability")
    async def availability(self, interaction, button):
        repository = CoreConfiguration(interaction.client.core_database)
        current = await repository.guild(interaction.guild_id)
        if current is None:
            await interaction.response.send_message("Complete guild setup first.", ephemeral=True)
            return
        enabled = current.module_enabled("applications")
        async def apply_change(confirmed):
            await confirmed.response.defer()
            current = await repository.guild(confirmed.guild_id)
            if current is None or current.module_enabled("applications") != enabled:
                await confirmed.edit_original_response(content="The module state changed. Reopen Manage Settings.", view=None)
                return
            await repository.set_setting(confirmed.guild_id, confirmed.user.id, "modules", "applications", not enabled)
            await confirmed.edit_original_response(content="Applications paused." if enabled else "Applications enabled.", view=None)
        action = "Pause" if enabled else "Enable"
        await interaction.response.edit_message(content=f"{action} the Applications module?",
                                                 view=ConfirmOperation(interaction, apply_change))

    @discord.ui.button(label="Default reviewer roles")
    async def roles(self, interaction, button):
        repository = CoreConfiguration(interaction.client.core_database)
        current = await repository.role_grants(interaction.guild_id, "applications")
        view = ScopedAdminView(interaction)
        select = discord.ui.RoleSelect(placeholder="Choose application reviewers", min_values=0, max_values=25,
            default_values=[role for identifier in current[:25] if (role := interaction.guild.get_role(identifier)) is not None])
        async def save(selected):
            if any(role.managed or role.is_default() for role in select.values):
                await selected.response.send_message("Choose unmanaged reviewer roles.", ephemeral=True)
                return
            await selected.response.defer()
            await repository.set_role_grants(selected.guild_id, selected.user.id, "applications", [role.id for role in select.values])
            await selected.edit_original_response(content="Default reviewer roles saved.", view=ApplicationAdmin(selected))
        select.callback = save
        view.add_item(select)
        await interaction.response.edit_message(content="Set default reviewer roles for forms without reviewer overrides.", view=view)

    @discord.ui.button(label="Edit form settings")
    async def settings(self, interaction, button):
        from .application_settings import settings_menu
        await settings_menu(interaction)

    @discord.ui.button(label="Upload form draft")
    async def upload(self, interaction, button):
        await interaction.response.send_modal(FormUpload(self))

    @discord.ui.button(label="Download starter template")
    async def templates(self, interaction, button):
        from .forms import starter_templates
        import io

        async def choose(clicked, form):
            file = discord.File(io.BytesIO(json.dumps(form, indent=2).encode()), "application-template.json")
            try:
                await clicked.response.send_message(file=file, ephemeral=True)
            finally:
                file.close()
        await interaction.response.edit_message(content="Choose a starter template. Upload the edited JSON as a form draft.",
            view=PagedSelection(interaction, list(starter_templates()), choose))

    @discord.ui.button(label="Review form versions")
    async def publish(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        forms = await repo(interaction).forms(published=False)
        if not forms:
            await interaction.edit_original_response(content="There are no saved Phase 6 form drafts.")
            return

        async def choose(clicked, row):
            from .application_settings import ApplicationPanelButton
            from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD

            form = json.loads(row["definition"])
            description = "\n".join(f'{q["type"]} · {q["prompt"][:95]}' for q in form["questions"])[:3800]
            async def activate(confirmed):
                await confirmed.response.defer()
                try:
                    if row["published_key"]:
                        await repo(confirmed).pause(confirmed.user.id, row["version"])
                        notice = "Form paused. Existing drafts remain available."
                    else:
                        await repo(confirmed).publish(confirmed.user.id, row["version"])
                        notice = "Form published. Existing applications retain their original version."
                except ValueError as error:
                    notice = str(error)
                await confirmed.edit_original_response(content=notice, embed=None, view=None)

            view = ScopedAdminView(clicked)
            toggle = discord.ui.Button(label="Pause" if row["published_key"] else "Publish")
            async def confirm_toggle(selected):
                await selected.response.edit_message(content="Confirm the form availability change?",
                                                     view=ConfirmOperation(selected, activate))
            toggle.callback = confirm_toggle
            view.add_item(toggle)
            if row["published_key"] or row["availability"] == "paused":
                close = discord.ui.Button(label="Close form", style=discord.ButtonStyle.danger)
                async def confirm_close(selected):
                    async def finish(confirmed):
                        await confirmed.response.defer()
                        try:
                            await repo(confirmed).pause(confirmed.user.id, row["version"], close=True)
                            notice = "Form closed. Existing records are available in /applications."
                        except ValueError as error:
                            notice = str(error)
                        await confirmed.edit_original_response(content=notice, view=None, embed=None)
                    await selected.response.edit_message(content="Close this version to new and in-progress applications?",
                                                         view=ConfirmOperation(selected, finish))
                close.callback = confirm_close
                view.add_item(close)
            export = discord.ui.Button(label="Export JSON")
            async def download(selected):
                with closing(discord.File(io.BytesIO(json.dumps(form, indent=2, ensure_ascii=False).encode()), "application-form.json")) as file:
                    await selected.response.send_message(file=file, ephemeral=True)
            export.callback = download
            view.add_item(export)
            duplicate = discord.ui.Button(label="Duplicate as draft")
            async def duplicate_form(selected):
                async def save(submitted, key):
                    version = await repo(submitted).save_form(submitted.user.id, key, form)
                    await submitted.edit_original_response(content=f"Copied to draft v{version}.")
                await selected.response.send_modal(AdminForm(view, "Duplicate application form", [("New form key", True, None)], save))
            duplicate.callback = duplicate_form
            view.add_item(duplicate)
            if row["published_key"] and clicked.guild_id != MRP_TEST_GUILD:
                panel = discord.ui.Button(label="Publish panel")
                async def confirm_panel(selected):
                    async def post(confirmed):
                        await confirmed.response.defer()
                        channel = confirmed.guild.get_channel(BETA_TEST_CHANNELS[confirmed.guild_id])
                        active = await repo(confirmed).forms()
                        if not isinstance(channel, discord.TextChannel) or row["form_key"] not in {item["form_key"] for item in active}:
                            await confirmed.edit_original_response(content="The approved channel or open form is unavailable.")
                            return
                        persistent = discord.ui.View(timeout=None)
                        persistent.add_item(ApplicationPanelButton(confirmed.guild_id, row["form_key"]))
                        await channel.send(embed=discord.Embed(title=form["name"], description=form["description"],
                                                               color=form.get("color")), view=persistent,
                                           allowed_mentions=discord.AllowedMentions.none())
                        await confirmed.edit_original_response(content="Application panel published.", view=None, embed=None)
                    await selected.response.edit_message(content="Publish this panel in the approved Beta test channel?",
                                                         view=ConfirmOperation(selected, post))
                panel.callback = confirm_panel
                view.add_item(panel)
            await clicked.response.edit_message(content=f'Manage version {row["version"]}.',
                embed=discord.Embed(title=form["name"], description=description),
                view=view, allowed_mentions=discord.AllowedMentions.none())

        entries = [(f'{row["form_key"]} · v{row["version"]} · {row["availability"] or ("Open" if row["published_key"] else "Draft")}', row)
                   for row in forms]
        await interaction.edit_original_response(content="Choose a version to preview.", view=PagedSelection(interaction, entries, choose))


async def invoke_review(selected, row, action, label, field, view, *, channel_post=False):
    async def perform(submitted, value=""):
        repository = repo(submitted)
        actor = submitted.user.id
        try:
            if action == "deliver" and value != "DELIVER":
                raise ValueError("Type DELIVER to confirm.")
            if action in {"accepted", "declined", "submitted"}:
                await repository.change_status(actor, row["id"], row["status"], action,
                                               staff=True, reason=value, **reviewer(submitted))
                if action in {"accepted", "declined"}:
                    from .application_review_controls import retire_post
                    await retire_post(submitted.guild, row)
            elif action == "information":
                await repository.information(actor, row["id"], value, staff=True, **reviewer(submitted))
            else:
                if action == "assign":
                    member = await submitted.guild.fetch_member(value)
                    allowed = json.loads(row["definition"] or "{}").get("reviewer_roles", ())
                    if allowed and not member.guild_permissions.administrator and not (
                            set(allowed) & {role.id for role in member.roles}):
                        raise ValueError("That member is not eligible to review this form.")
                    if not allowed and not member.guild_permissions.administrator and not await CoreConfiguration(
                            submitted.client.core_database).delegated_role(submitted.guild_id, "applications",
                            [role.id for role in member.roles if not role.managed]):
                        raise ValueError("That member is not an application reviewer.")
                    value = member.id
                await repository.manage_review(actor, row["id"], action, value, **reviewer(submitted))
            if action in {"accepted", "declined", "information", "deliver"}:
                await deliver(submitted.client, repository, row["id"], manual=action == "deliver")
        except (ValueError, discord.HTTPException) as error:
            await submitted.edit_original_response(content=str(error)[:1000])
            return
        await submitted.edit_original_response(content=f'Application #{row["id"]} updated. Reopen the queue to refresh.',
                                                view=None, attachments=[])

    async def invoke(selected):
        if action == "assign":
            assignment = ScopedAdminView(selected)
            picker = discord.ui.UserSelect(placeholder="Choose an eligible reviewer")
            async def assign(confirmed):
                if channel_post and not await view.interaction_check(confirmed):
                    return
                await confirmed.response.defer()
                await perform(confirmed, picker.values[0].id)
            picker.callback = assign
            assignment.add_item(picker)
            if channel_post:
                await selected.response.send_message("Choose a community member with reviewer access.", view=assignment, ephemeral=True)
            else:
                await selected.response.edit_message(content="Choose a community member with reviewer access.", view=assignment)
        elif field:
            await selected.response.send_modal(AdminForm(view, label, [field], perform))
        else:
            await selected.response.defer(ephemeral=channel_post, thinking=channel_post)
            await perform(selected)
    await invoke(selected)


async def review(interaction: discord.Interaction, applicant: discord.User | None = None, status: str = ""):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if not await available(interaction):
        await interaction.edit_original_response(content="Application reviewer access is required.")
        return
    results = await interaction.client.core_database.fetch("""SELECT a.id,a.discord_name,a.discord_nickname,a.discord_id,a.submitted_at,
        a.answers,a.status,a.workflow,f.definition
        FROM community_applications a LEFT JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
        WHERE a.guild_id=%s AND a.status NOT IN ('draft','discarded')
          AND (%s='' OR a.status=%s) AND (%s IS NULL OR a.discord_id=%s)
        ORDER BY a.status IN ('submitted','information_requested') DESC,a.submitted_at DESC,a.id DESC LIMIT 100""",
        (interaction.guild_id, status, status, applicant.id if applicant else None, applicant.id if applicant else None))
    results = [row for row in results if await review_allowed(interaction, row["definition"])]
    if not results:
        await interaction.edit_original_response(content="No applications match your filters and reviewer access.")
        return

    class StaffSelection(PagedSelection):
        async def interaction_check(self, clicked):
            if (clicked.guild_id, clicked.user.id) == (self.guild_id, self.actor) and await available(clicked):
                return True
            await clicked.response.send_message("Application reviewer access is required.", ephemeral=True)
            return False

    async def choose(clicked, row):
        class Reviewer(discord.ui.View):
            async def interaction_check(self, submitted):
                if ((submitted.guild_id, submitted.user.id) == (interaction.guild_id, interaction.user.id)
                        and await review_allowed(submitted, row["definition"])):
                    return True
                await submitted.response.send_message("Application reviewer access is required.", ephemeral=True)
                return False

        view = Reviewer(timeout=180)
        if not await view.interaction_check(clicked):
            return

        def add_action(label, action, field=None):
            button = discord.ui.Button(label=label)
            async def invoke(selected):
                await invoke_review(selected, row, action, label, field, view)
            button.callback = invoke
            view.add_item(button)

        if row["status"] in {"submitted", "information_requested"}:
            add_action("Accept", "accepted", ("Decision reason", False, None))
            add_action("Decline", "declined", ("Decision reason", False, None))
            if row["status"] == "submitted":
                add_action("Request information", "information", ("Request", True, None))
        elif row["status"] == "declined":
            add_action("Reopen", "submitted", ("Reopen reason", True, None))
        add_action("Private note", "note", ("Note", True, None))
        add_action("Claim", "claim")
        add_action("Release", "release")
        voters = discord.ui.Button(label="View voters")

        async def show_voters(selected):
            from .application_delivery import application
            current = await application(repo(selected), row["id"])
            if not current or not await review_allowed(selected, current["definition"]):
                await selected.response.send_message("Application reviewer access is required.", ephemeral=True)
                return
            await send_voter_breakdown(selected, current, "Staff votes")

        voters.callback = show_voters
        view.add_item(voters)
        if clicked.permissions.administrator:
            add_action("Assign reviewer", "assign")
            add_action("Run delivery", "deliver", ("Confirm by typing DELIVER", True, None))
        pages = application_embeds(row, clicked.guild, staff=True)
        index = 0
        previous = discord.ui.Button(label="Previous page", row=4, disabled=True)
        following = discord.ui.Button(label="Next page", row=4)

        async def render(selected):
            previous.disabled = index == 0
            following.disabled = index == len(pages) - 1
            votes = json.loads(row["workflow"] or "{}").get("review_votes", {})
            content = f'Application #{row["id"]} · Page {index + 1} of {len(pages)}'
            if votes:
                content += f"\nStaff votes · {vote_tally(votes)}"
            await selected.response.edit_message(content=content,
                                                 embed=pages[index], attachments=[], view=view,
                                                 allowed_mentions=discord.AllowedMentions.none())

        if len(pages) > 1:
            async def move(selected, step):
                nonlocal index
                index = max(0, min(len(pages) - 1, index + step))
                await render(selected)
            previous.callback = lambda selected: move(selected, -1)
            following.callback = lambda selected: move(selected, 1)
            view.add_item(previous)
            view.add_item(following)
        await render(clicked)

    options = [(f'#{row["id"]} · {row["discord_name"] or "Applicant"} · {row["status"]}', row) for row in results]
    await interaction.edit_original_response(content="Select an application to review.", view=StaffSelection(interaction, options, choose))
