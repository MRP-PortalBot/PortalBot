"""Interactive editor for an unpublished application form version."""
import json
from uuid import uuid4

import discord

from utils.minecraft.admin import PagedSelection, ScopedAdminView
from .application_commands import ApplicantView, repo
from .applications import advance_answers, validated_answers
from .forms import answer_value, validate_form
from .guide_admin import GuideInput, add_button

TYPES = {"short": "Short answer", "long": "Long answer", "single": "Single choice", "multiple": "Multiple choices",
         "yesno": "Yes or no", "numeric": "Number", "info": "Information page", "ack": "Acknowledgment"}


class FormBuilder:
    def __init__(self, row):
        self.row = row
        self.data = json.loads(row["definition"])
        self.pages = self.data["questions"]

    async def show(self, interaction):
        async def choose(clicked, question):
            await self.question(clicked, question)
        entries = [(f'{index + 1}. {"Section" if page.get("section_heading") else TYPES[page["type"]]} · {page["prompt"]}',
                    page) for index, page in enumerate(self.pages)]
        view = PagedSelection(interaction, entries, choose) if entries else ScopedAdminView(interaction)

        async def new(clicked, kind="short", section=False):
            async def create(submitted, prompt):
                if len(self.pages) >= 40:
                    raise ValueError("A form can contain up to 40 pages.")
                page = {"id": uuid4().hex, "prompt": prompt, "type": kind, "required": True}
                if section:
                    page["section_heading"] = True
                self.pages.append(page)
                await self.show(submitted)
            await clicked.response.send_modal(GuideInput(view, "Add form page", [
                ("Section title" if section else "Prompt or information", "", 1000, True)], create))

        for label, kind, section in (("Add question", "short", False), ("Add section", "info", True),
                                     ("Add information page", "info", False)):
            async def add(clicked, kind=kind, section=section):
                await new(clicked, kind, section)
            add_button(view, label, add, row=2)

        async def preview(clicked):
            try:
                form = validate_form(self.data)
            except ValueError as error:
                await clicked.response.send_message(str(error), ephemeral=True)
                return
            view = ApplicantPreview(clicked, self, form, {}, 0)
            await clicked.response.edit_message(content="Applicant preview · sample answers for this session",
                                                embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none())
        add_button(view, "Preview application", preview, row=2)

        async def autofill(clicked):
            self.data["autofill"] = not self.data.get("autofill", False)
            await clicked.response.defer()
            await self.show(clicked)
        add_button(view, "Turn verified gamertag autofill off" if self.data.get("autofill") else "Turn verified gamertag autofill on",
                   autofill, row=2)

        async def save(clicked):
            await clicked.response.defer()
            try:
                version = await repo(clicked).save_form(clicked.user.id, self.row["form_key"], self.data)
            except ValueError as error:
                await clicked.edit_original_response(content=str(error), view=view)
                return
            await clicked.edit_original_response(content=f"Saved draft v{version}. Review form versions to publish it.", view=None, embed=None)
        add_button(view, "Save unpublished draft", save, row=3, style=discord.ButtonStyle.success)
        await interaction.edit_original_response(content="Select a page to edit. Changes stay here until you save a new draft.",
                                                 view=view, embed=None)

    async def preview(self, interaction, index):
        if not self.pages:
            await interaction.response.send_message("Add a page before previewing.", ephemeral=True)
            return
        page = self.pages[index]
        view = ScopedAdminView(interaction)
        for label, move in (("Previous page", -1), ("Next page", 1)):
            async def step(clicked, move=move):
                await self.preview(clicked, index + move)
            add_button(view, label, step, disabled=not 0 <= index + move < len(self.pages))
        async def back(clicked):
            await clicked.response.defer()
            await self.show(clicked)
        add_button(view, "Back to builder", back)
        await interaction.response.edit_message(content=f"Application preview · page {index + 1} of {len(self.pages)}",
            embed=self.embed(page), view=view, allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    def embed(page):
        embed = discord.Embed(title="Section" if page.get("section_heading") else TYPES[page["type"]], description=page["prompt"])
        if page.get("options"):
            embed.add_field(name="Choices", value="\n".join(page["options"])[:1024])
        embed.add_field(name="Response", value="Required" if page.get("required") else "Optional")
        return embed

    async def question(self, interaction, page):
        view = ScopedAdminView(interaction)
        index = self.pages.index(page)
        async def back(clicked):
            await clicked.response.defer()
            await self.show(clicked)
        async def edit(clicked):
            async def save(submitted, prompt):
                page["prompt"] = prompt
                await self.show(submitted)
            await clicked.response.send_modal(GuideInput(view, "Edit question prompt",
                [("Prompt or information", page["prompt"], 1000, True)], save))
        add_button(view, "Edit prompt", edit)
        add_button(view, "Back to list", back)

        async def types(clicked):
            async def choose(selected, kind):
                if kind != page["type"]:
                    for field in ("min_length", "max_length", "options", "section_heading"):
                        page.pop(field, None)
                    page["type"] = kind
                await back(selected)
            await clicked.response.edit_message(content="Choose the type of response.",
                view=PagedSelection(clicked, [(label, kind) for kind, label in TYPES.items()], choose))
        add_button(view, "Question type", types)
        async def required(clicked):
            page["required"] = not page.get("required", True)
            await back(clicked)
        add_button(view, "Make optional" if page.get("required") else "Make required", required)

        async def validation(clicked):
            if page["type"] in ("single", "multiple"):
                async def choices(submitted, value):
                    options = [line.strip() for line in value.splitlines() if line.strip()]
                    if not 1 <= len(options) <= 25 or len(set(options)) != len(options) or any(len(item) > 80 for item in options):
                        raise ValueError("Enter 1–25 distinct choices, up to 80 characters each.")
                    page["options"] = options
                    await self.show(submitted)
                modal = GuideInput(view, "Edit answer choices", [("One choice per line", "\n".join(page.get("options", ())), 2024, True)], choices)
            else:
                maximum = 2000 if page["type"] == "long" else 200
                async def limits(submitted, lower, upper):
                    if not lower.isdecimal() or not upper.isdecimal() or not 1 <= int(lower) <= int(upper) <= maximum:
                        raise ValueError(f"Use whole-number lengths from 1 to {maximum}.")
                    page.update(min_length=int(lower), max_length=int(upper))
                    await self.show(submitted)
                modal = GuideInput(view, "Set answer length", [("Minimum characters", str(page.get("min_length", 1)), 4, True),
                    ("Maximum characters", str(page.get("max_length", maximum)), 4, True)], limits)
            await clicked.response.send_modal(modal)
        if page["type"] in ("short", "long", "single", "multiple"):
            add_button(view, "Choices" if page["type"] in ("single", "multiple") else "Answer length", validation)

        async def condition(clicked):
            async def choose(selected, target):
                if target is None:
                    page.pop("when", None)
                    await back(selected)
                    return
                async def save(submitted, answer):
                    kind = target["type"]
                    value = True if kind in ("info", "ack") else answer.splitlines() if kind == "multiple" else answer
                    page["when"] = {"id": target["id"], "equals": answer_value(target, value)}
                    await self.show(submitted)
                if target["type"] in ("single", "yesno"):
                    async def option(option_interaction, value):
                        page["when"] = {"id": target["id"], "equals": value}
                        await back(option_interaction)
                    await selected.response.edit_message(content="Choose the answer that shows this page.", view=PagedSelection(
                        selected, [(answer, answer) for answer in target.get("options", ["Yes", "No"])], option))
                else:
                    await selected.response.send_modal(GuideInput(view, "Show page when answer matches",
                        [("Matching answer (choices on separate lines)", "", 2000, True)], save))
            await clicked.response.edit_message(content="Choose an earlier question that controls when this page appears.",
                view=PagedSelection(clicked, [("Always show", None), *((item["prompt"], item) for item in self.pages[:index])], choose))
        add_button(view, "Conditional display", condition)

        for label, delta in (("Move up", -1), ("Move down", 1)):
            async def move(clicked, delta=delta):
                target = index + delta
                self.pages[index], self.pages[target] = self.pages[target], self.pages[index]
                positions = {item["id"]: position for position, item in enumerate(self.pages)}
                if any(positions.get(item["when"]["id"], position) >= position for position, item in enumerate(self.pages) if item.get("when")):
                    self.pages[index], self.pages[target] = self.pages[target], self.pages[index]
                    await clicked.response.send_message("Move the dependency before the question that uses it.", ephemeral=True)
                    return
                await back(clicked)
            add_button(view, label, move, disabled=not 0 <= index + delta < len(self.pages))

        async def duplicate(clicked):
            if len(self.pages) >= 40:
                await clicked.response.send_message("A form can contain up to 40 pages.", ephemeral=True)
                return
            self.pages.insert(index + 1, {**page, "id": uuid4().hex})
            await back(clicked)
        add_button(view, "Duplicate", duplicate)

        async def delete(clicked):
            if any(item.get("when", {}).get("id") == page["id"] for item in self.pages):
                await clicked.response.send_message("Clear conditions that reference this page before deleting it.", ephemeral=True)
                return
            confirm = ScopedAdminView(clicked)
            async def remove(selected):
                self.pages.remove(page)
                await back(selected)
            add_button(confirm, "Confirm deletion", remove, style=discord.ButtonStyle.danger)
            add_button(confirm, "Cancel", back)
            await clicked.response.edit_message(content="Delete this page from the draft?", view=confirm, embed=None)
        add_button(view, "Delete", delete, style=discord.ButtonStyle.danger)
        async def preview(clicked):
            await self.preview(clicked, index)
        add_button(view, "Preview page", preview)
        await interaction.response.edit_message(content=f"Editing page {index + 1}", embed=self.embed(page), view=view,
                                                allowed_mentions=discord.AllowedMentions.none())


class ApplicantPreview(ApplicantView):
    def __init__(self, interaction, builder, form, answers, index):
        super().__init__(interaction, {"definition": json.dumps(form), "answers": json.dumps(answers),
                                      "wizard_page": index}, interaction.guild_id)
        self.builder = builder
        self.scope = ScopedAdminView(interaction)
        self.exit.label = "Return to builder"
        self.exit.callback = self.return_to_builder
        self.submit.label = "Finish preview"

    async def interaction_check(self, interaction):
        return await self.scope.interaction_check(interaction)

    async def return_to_builder(self, interaction):
        await interaction.response.defer()
        await self.builder.show(interaction)

    async def change(self, interaction, direction, value=None):
        await interaction.response.defer()
        answers = self.answers.copy()
        try:
            if direction == "submit":
                validated_answers(self.form["questions"], answers, self.index)
                return await self.builder.show(interaction)
            index = advance_answers(self.form["questions"], answers, self.index, direction, value)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        preview = ApplicantPreview(interaction, self.builder, self.form, answers, index)
        await interaction.edit_original_response(embed=preview.embed(), view=preview,
                                                 allowed_mentions=discord.AllowedMentions.none())
