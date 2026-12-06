"""Administration for the shared Beta application records."""
import asyncio
import json

import discord

from utils.database.core_configuration import CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, PagedSelection, ScopedAdminView
from .application_commands import repo, available


async def review_allowed(interaction):
    if not await available(interaction):
        return False
    if interaction.permissions.administrator:
        return True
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
            form = json.loads(row["definition"])
            description = "\n".join(f'{q["type"]} · {q["prompt"][:95]}' for q in form["questions"])[:3800]
            async def activate(confirmed):
                await confirmed.response.defer()
                if row["published_key"]:
                    await repo(confirmed).pause(confirmed.user.id, row["version"])
                    notice = "Form paused. Existing drafts remain available."
                else:
                    await repo(confirmed).publish(confirmed.user.id, row["version"])
                    notice = "Form published. Existing applications retain their original version."
                await confirmed.edit_original_response(content=notice, embed=None, view=None)

            verb = "pausing" if row["published_key"] else "publishing"
            await clicked.response.edit_message(content=f'Confirm {verb} version {row["version"]}?',
                embed=discord.Embed(title=form["name"], description=description),
                view=ConfirmOperation(clicked, activate), allowed_mentions=discord.AllowedMentions.none())

        entries = [(f'{row["form_key"]} · v{row["version"]} · {"Published" if row["published_key"] else "Draft"}', row) for row in forms]
        await interaction.edit_original_response(content="Choose a version to preview.", view=PagedSelection(interaction, entries, choose))


async def review(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if not await review_allowed(interaction):
        await interaction.edit_original_response(content="Application reviewer access is required.")
        return
    results = await interaction.client.core_database.fetch("""SELECT id,discord_name,answers,status
        FROM community_applications WHERE guild_id=%s AND status='submitted'
        ORDER BY submitted_at,id LIMIT 100""", (interaction.guild_id,))
    if not results:
        await interaction.edit_original_response(content="The submission queue is empty.")
        return

    class StaffSelection(PagedSelection):
        async def interaction_check(self, clicked):
            if (clicked.guild_id, clicked.user.id) == (self.guild_id, self.actor) and await review_allowed(clicked):
                return True
            await clicked.response.send_message("Application reviewer access is required.", ephemeral=True)
            return False

    async def choose(clicked, row):
        view = discord.ui.View(timeout=180)

        def add_decision(label, target):
            button = discord.ui.Button(label=label)
            async def decision(confirmed):
                if ((confirmed.guild_id, confirmed.user.id) != (interaction.guild_id, interaction.user.id)
                        or not await review_allowed(confirmed)):
                    await confirmed.response.send_message("Application reviewer access is required.", ephemeral=True)
                    return
                await confirmed.response.defer()
                try:
                    await repo(confirmed).change_status(confirmed.user.id, row["id"], "submitted", target, staff=True)
                except ValueError as error:
                    await confirmed.edit_original_response(content=str(error), view=None, embed=None)
                    return
                await confirmed.edit_original_response(content=f'Application #{row["id"]} {target}.', view=None, embed=None)
            button.callback = decision
            view.add_item(button)

        add_decision("Accept", "accepted")
        add_decision("Decline", "declined")
        request = discord.ui.Button(label="Request information")
        async def prompt(selected):
            if ((selected.guild_id, selected.user.id) != (interaction.guild_id, interaction.user.id)
                    or not await review_allowed(selected)):
                await selected.response.send_message("Application reviewer access is required.", ephemeral=True)
                return
            class Reviewer:
                async def interaction_check(self, submitted):
                    if ((submitted.guild_id, submitted.user.id) == (interaction.guild_id, interaction.user.id)
                            and await review_allowed(submitted)):
                        return True
                    await submitted.response.send_message("Application reviewer access is required.", ephemeral=True)
                    return False

            async def send(submitted, message):
                await repo(submitted).information(submitted.user.id, row["id"], message, staff=True)
                await submitted.edit_original_response(content="Information requested in the applicant’s dashboard.")
            from utils.minecraft.admin import AdminForm

            await selected.response.send_modal(AdminForm(Reviewer(), "Request information", [("Request", True, None)], send))
        request.callback = prompt
        view.add_item(request)
        payload = json.dumps(json.loads(row["answers"] or "{}"), indent=2, ensure_ascii=False)
        import io
        attachment = discord.File(io.BytesIO(payload.encode()), "application-responses.json")
        try:
            await clicked.response.edit_message(content=f'Application #{row["id"]} · Confirm a staff decision.',
                                                attachments=[attachment], view=view, allowed_mentions=discord.AllowedMentions.none())
        finally:
            attachment.close()

    options = [(f'#{row["id"]} · {row["discord_name"] or "Applicant"}', row) for row in results]
    await interaction.edit_original_response(content="Select a submitted application.", view=StaffSelection(interaction, options, choose))
