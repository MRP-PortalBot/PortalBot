"""Core Beta question bank, suggestion review and approved publication tools."""
import discord

from utils.database.core_configuration import CoreConfiguration
from utils.database.core_questions import CoreQuestions
from utils.minecraft.admin import AdminForm, ConfirmOperation, PagedSelection


class QuestionForm(AdminForm):
    def __init__(self, view, title, fields, handler):
        super().__init__(view, title, fields, handler)
        body = self.children[0]
        body.max_length = 1000
        body.style = discord.TextStyle.paragraph


class QuestionTools(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=300)
        self.guild_id, self.actor = interaction.guild_id, interaction.user.id
        self.repository = CoreQuestions(interaction.client.core_database)

    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and await interaction.client.core_module_enabled(self.guild_id, "daily_questions")):
            config = CoreConfiguration(interaction.client.core_database)
            actor = interaction.user
            if (actor.guild_permissions.administrator or await config.permit_tier(self.actor) >= 2
                    or await config.delegated_role(self.guild_id, "daily_questions",
                        (role.id for role in actor.roles if not role.is_default() and not role.managed))):
                return True
        await interaction.response.send_message("Daily question staff access is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Suggest a question")
    async def suggest(self, interaction, button):
        async def save(submitted, body):
            await self.repository.suggest(self.guild_id, self.actor, submitted.user.display_name, body)
            await submitted.edit_original_response(content="Suggestion saved for review.")
        await interaction.response.send_modal(QuestionForm(self, "Suggest a question", [("Question", True, None)], save))

    @discord.ui.button(label="Preview manual question")
    async def preview(self, interaction, button):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        from utils.core_features.__branding import apply_branding
        from .__dq_views import QuestionVoteView, create_question_embed

        configuration = CoreConfiguration(interaction.client.core_database)
        await interaction.response.defer(ephemeral=True, thinking=True)
        route = await configuration.outbound_channel(self.guild_id, "daily_questions.post")
        channel = interaction.guild.get_channel(route) if route else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.edit_original_response(content="Set the approved question channel first.")
            return
        questions = [row for row in await self.repository.bank(self.guild_id) if row["enabled"]]
        if not questions:
            await interaction.edit_original_response(content="The question bank has no enabled questions.")
            return

        async def pick(selected, question):
            if not await self.interaction_check(selected):
                return

            async def publish(confirmed):
                if await configuration.outbound_channel(self.guild_id, "daily_questions.post") != channel.id:
                    await confirmed.response.edit_message(content="The destination changed. Preview again.", view=None)
                    return
                await confirmed.response.defer()
                cfg = await configuration.guild(self.guild_id)
                now = datetime.now(ZoneInfo(cfg.timezone))
                current = await self.repository.claim_post(self.guild_id, now.date(),
                    now.astimezone(timezone.utc).replace(tzinfo=None), question_id=question["id"])
                if not current:
                    await confirmed.edit_original_response(content="A question is already reserved today or no longer available.", view=None)
                    return
                embed = create_question_embed(SimpleNamespace(question=current["body"][:3900],
                    display_order=current["display_order"] or current["id"]))
                embed = apply_branding(embed, await configuration.branding(self.guild_id, "daily_questions"), keep_footer=True)
                message = await channel.send(embed=embed, view=QuestionVoteView(confirmed.client, include_suggest=False),
                                             allowed_mentions=discord.AllowedMentions.none())
                await self.repository.confirm_post(self.guild_id, now.date(), current["id"], message.id)
                await confirmed.edit_original_response(content="Question posted in the approved channel.", view=None)

            await selected.response.edit_message(
                content=f'Post this question in <#{channel.id}>?\n{question["body"][:1500]}',
                view=QuestionPublishConfirmation(selected, self, publish),
                allowed_mentions=discord.AllowedMentions.none(),
            )

        entries = [(f'{row["id"]} · {row["body"][:85]}', row) for row in questions]
        await interaction.edit_original_response(content="Choose a question to preview.",
                                                 view=QuestionStaffSelection(interaction, self, entries, pick))

    @discord.ui.button(label="Repost today's question")
    async def repost(self, interaction, button):
        async def publish(confirmed):
            await confirmed.response.defer()
            poster = confirmed.client.get_cog("DailyQuestionPoster")
            posted = poster and await poster.repost_core_question(self.guild_id, actor=self.actor)
            await confirmed.edit_original_response(content=(
                "Question reposted." if posted else "No question is eligible for reposting today."
            ), view=None)

        await interaction.response.edit_message(content="Repost today's question in the approved channel?",
                                                view=QuestionPublishConfirmation(interaction, self, publish))

    async def bank_permitted(self, interaction):
        if await CoreConfiguration(interaction.client.core_database).permit_tier(interaction.user.id) >= 2:
            return True
        await interaction.response.send_message("Platform permit level 2 is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Add bank question")
    async def add(self, interaction, button):
        if await self.bank_permitted(interaction):
            await self.editor(interaction)

    async def editor(self, interaction, question=None):
        async def save(submitted, body):
            async def confirm(confirmed):
                await confirmed.response.defer()
                try:
                    await self.repository.save_question(self.guild_id, self.actor, body,
                                                        question=question, enabled=enabled)
                except PermissionError as error:
                    await confirmed.edit_original_response(content=str(error), view=None)
                    return
                await confirmed.edit_original_response(content="Shared bank question saved.", view=None)
            enabled = not question or question["enabled"]
            view = QuestionBankConfirmation(submitted, confirm)
            button = discord.ui.Button(label="Available" if enabled else "Paused")
            async def toggle(clicked):
                nonlocal enabled
                enabled = not enabled
                button.label = "Available" if enabled else "Paused"
                await clicked.response.edit_message(view=view)
            button.callback = toggle
            view.add_item(button)
            await submitted.edit_original_response(content="Choose whether this question can be posted, then confirm the change.",
                                                   view=view)
        await interaction.response.send_modal(QuestionForm(self, "Shared question bank", [
            ("Question text", True, question["body"][:1000] if question else None),
        ], save))

    @discord.ui.button(label="Browse question bank")
    async def browse(self, interaction, button):
        if not await self.bank_permitted(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        entries = [(f'{row["id"]} · {row["body"][:85]}', row) for row in await self.repository.bank(self.guild_id)]
        view = QuestionBankSelection(interaction, entries, self.editor) if entries else None
        await interaction.edit_original_response(content="Choose a bank question." if entries else "The bank is empty.", view=view)


    @discord.ui.button(label="Review suggestions")
    async def suggestions(self, interaction, button):
        if not await self.bank_permitted(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        suggestions = await self.repository.suggestions(self.guild_id)

        async def choose(selected, entry):
            menu = discord.ui.Select(placeholder="Decide suggestion", options=[
                discord.SelectOption(label="Approve and add to question bank", value="approve"),
                discord.SelectOption(label="Reject suggestion", value="reject"),
            ])

            async def decide(clicked):
                if not await self.bank_permitted(clicked):
                    return
                approve = menu.values[0] == "approve"

                async def confirm(confirmed):
                    await confirmed.response.defer()
                    try:
                        await self.repository.decide_suggestion(self.guild_id, self.actor, entry["id"], approve=approve)
                    except (PermissionError, ValueError) as error:
                        await confirmed.edit_original_response(content=str(error), view=None)
                        return
                    await confirmed.edit_original_response(content="Suggestion reviewed.", view=None)

                await clicked.response.edit_message(content="Confirm this suggestion decision?",
                                                    view=QuestionBankConfirmation(clicked, confirm))

            menu.callback = decide
            from utils.minecraft.admin import ScopedAdminView

            class DecisionView(ScopedAdminView):
                interaction_check = QuestionBankSelection.interaction_check

            view = DecisionView(selected)
            view.add_item(menu)
            await selected.response.edit_message(content=entry["body"][:1800], view=view,
                                                 allowed_mentions=discord.AllowedMentions.none())

        entries = [(entry["body"], entry) for entry in suggestions]
        await interaction.edit_original_response(content="Choose a suggestion." if entries else "No suggestions await review.",
            view=QuestionBankSelection(interaction, entries, choose) if entries else None)


class QuestionStaffSelection(PagedSelection):
    def __init__(self, interaction, parent, entries, callback):
        super().__init__(interaction, entries, callback)
        self.parent = parent

    async def interaction_check(self, interaction):
        return await self.parent.interaction_check(interaction)


class QuestionBankSelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor):
            if await CoreConfiguration(interaction.client.core_database).permit_tier(self.actor) >= 2:
                return True
        await interaction.response.send_message("Platform permit level 2 is required.", ephemeral=True)
        return False


class QuestionBankConfirmation(ConfirmOperation):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor):
            if await CoreConfiguration(interaction.client.core_database).permit_tier(self.actor) >= 2:
                return True
        await interaction.response.send_message("Platform permit level 2 is required.", ephemeral=True)
        return False


class QuestionPublishConfirmation(ConfirmOperation):
    def __init__(self, interaction, parent, callback):
        super().__init__(interaction, callback)
        self.parent = parent

    async def interaction_check(self, interaction):
        return await self.parent.interaction_check(interaction)
