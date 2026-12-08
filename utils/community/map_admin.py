"""Editable map categories, questionnaires and moderation tools."""
from io import BytesIO
import json
import logging
import os

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, PagedSelection, ScopedAdminView
from .guide_admin import GuideInput, add_button
from .guides import url
from .map_markers import DIMENSIONS, VISIBILITIES, categories, load, owners
from .map_views import MapPanel, MarkerMenu, available, begin, detail, identity, names, repository

log = logging.getLogger(__name__)

CATEGORY_SETTINGS = {
    "name": "Category name", "icon": "Category icon", "submit_roles": "Submission roles", "moderation": "Moderation policy",
    "visibility": "Category visibility", "visibility_roles": "Category visibility roles", "website": "Website publication",
    "archived": "Category archive status", "questions": "Category questionnaire",
}


class MapSettings(ScopedAdminView):
    @discord.ui.button(label="Map staff roles")
    async def staff_roles(self, interaction, button):
        config = CoreConfiguration(interaction.client.core_database)
        selected = await config.role_grants(interaction.guild_id, "map_markers")
        scope = ScopedAdminView(interaction)
        picker = discord.ui.RoleSelect(placeholder="Choose map staff roles", min_values=0, max_values=25,
            default_values=[role for identifier in selected[:25] if (role := interaction.guild.get_role(identifier)) is not None])
        async def save(clicked):
            await clicked.response.defer()
            await config.set_role_grants(clicked.guild_id, clicked.user.id, "map_markers",
                                         [role.id for role in picker.values if not role.is_default() and not role.managed])
            await clicked.edit_original_response(content="Map staff roles saved.", view=MapSettings(clicked))
        scope.add_item(picker)
        picker.callback = save
        await interaction.response.edit_message(content="Choose roles that can moderate markers.", view=scope)

    @discord.ui.button(label="Create category")
    async def create(self, interaction, button):
        async def save(clicked, key, name):
            await repository(clicked).update_config(clicked.user.id, key, "create", name)
            await clicked.edit_original_response(content="Category created.", view=MapSettings(clicked))
        await interaction.response.send_modal(GuideInput(self, "Create marker category",
            [("Lowercase category key", "", 64, True), ("Category name", "", 64, True)], save))

    @discord.ui.button(label="Edit categories")
    async def edit(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async def choose(clicked, key):
            await clicked.response.edit_message(content="Choose a category setting.",
                view=PagedSelection(clicked, [(label, field) for field, label in CATEGORY_SETTINGS.items()],
                                    lambda selected, field: edit_setting(selected, key, field)))
        await pick_category(interaction, choose)

    @discord.ui.button(label="Review channel")
    async def review(self, interaction, button):
        await review_setting(interaction)

    @discord.ui.button(label="Website map links")
    async def links(self, interaction, button):
        await map_settings(interaction)

    @discord.ui.button(label="Publish directory panel")
    async def panel(self, interaction, button):
        async def post(clicked):
            await clicked.response.defer()
            channel = clicked.guild.get_channel(BETA_TEST_CHANNELS[clicked.guild_id])
            if not isinstance(channel, discord.TextChannel) or not await available(clicked):
                await clicked.edit_original_response(content="Enable Map Markers and check the approved Beta channel.")
                return
            view = discord.ui.View(timeout=None)
            view.add_item(MapPanel(clicked.guild_id))
            await channel.send("Community map marker directory", view=view, allowed_mentions=discord.AllowedMentions.none())
            await clicked.edit_original_response(content="Marker directory panel published.", view=None)
        await interaction.response.edit_message(content="Publish a persistent marker directory in the approved Beta channel?",
                                                 view=ConfirmOperation(interaction, post))


async def pick_category(interaction, callback):
    config = categories(await repository(interaction).config())
    await interaction.edit_original_response(content="Choose a marker category.", embed=None,
        view=PagedSelection(interaction, [(f'{item.get("name", key)}{" · Archived" if item.get("archived") else ""}', key)
                                          for key, item in config.items()], callback))


async def setting_step(interaction, field):
    if field == "review":
        await review_setting(interaction)
    elif field == "maps":
        await map_settings(interaction)
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await pick_category(interaction, lambda clicked, key: edit_setting(clicked, key, field))


async def edit_setting(interaction, key, field):
    store = repository(interaction)
    config = categories(await store.config())[key]
    if field == "questions":
        await edit_questions(interaction, key)
        return
    label = CATEGORY_SETTINGS[field]
    current = config.get(field)
    view = ScopedAdminView(interaction)
    async def save(clicked, value):
        await store.update_config(clicked.user.id, key, field, value)
        await clicked.edit_original_response(content=f"{label} saved.", view=MapSettings(clicked), embed=None)

    if field in {"name", "icon"}:
        async def text(clicked, value):
            if field == "icon" and value:
                value = url(value) if "://" in value else value[:16]
            await save(clicked, value)
        await interaction.response.send_modal(GuideInput(view, label,
            [(label, current, 64 if field == "name" else 450, field == "name")], text))
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if field.endswith("_roles"):
        select = discord.ui.RoleSelect(placeholder=label, min_values=0, max_values=25,
            default_values=[role for item in current or [] if (role := interaction.guild.get_role(item)) is not None])
        async def choose(selected):
            await selected.response.defer()
            await save(selected, [role.id for role in select.values if not role.is_default() and not role.managed])
        select.callback = choose
        view.add_item(select)
    else:
        options = {"visibility": [(scope.replace("roles", "Selected roles").title(), scope) for scope in VISIBILITIES],
                   "moderation": [("Staff approval", "review"), ("Automatic approval", "automatic")],
                   "archived": [("Keep active", False), ("Archive", True)]}.get(field, [("Enabled", True), ("Disabled", False)])
        async def choose(selected, value):
            await selected.response.defer()
            await save(selected, value)
        view = PagedSelection(interaction, options, choose)
    await interaction.edit_original_response(content=f"{label} · {current if current is not None else 'Default'}", view=view, embed=None)


async def review_setting(interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    store = repository(interaction)
    config = await store.config()
    channel = interaction.guild.get_channel(config.get("review")) if config.get("review") else None
    view = ScopedAdminView(interaction)
    select = discord.ui.ChannelSelect(min_values=0, max_values=1, placeholder="Choose the approved review channel",
        channel_types=[discord.ChannelType.text], default_values=[channel] if channel else [])
    async def choose(clicked):
        await clicked.response.defer()
        value = select.values[0].id if select.values else None
        if value is not None and value != BETA_TEST_CHANNELS[clicked.guild_id]:
            await clicked.edit_original_response(content="Choose the approved Beta test channel.")
            return
        await store.update_config(clicked.user.id, None, "review", value)
        await clicked.edit_original_response(content="Review destination saved.", view=MapSettings(clicked))
    select.callback = choose
    view.add_item(select)
    await interaction.edit_original_response(content="Choose a review channel or clear it.", view=view)


async def map_settings(interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    store = repository(interaction)
    options = await store.bindings()
    async def choose(clicked, item):
        async def dimension(selected, name):
            key = f'{item["season_id"]}:{item["connection_id"]}:{name}'
            config = await store.config()
            async def save(submitted, value):
                await store.update_config(submitted.user.id, None, "map_link", (key, url(value)))
                await submitted.edit_original_response(content="Website map link saved.", view=MapSettings(submitted))
            await selected.response.send_modal(GuideInput(ScopedAdminView(selected), "Set website map link", [
                ("HTTPS map URL or blank to clear", config.get("maps", {}).get(key), 450, False)], save))
        await clicked.response.edit_message(content="Choose the map dimension.",
            view=PagedSelection(clicked, [(item.title(), item) for item in DIMENSIONS], dimension))
    await interaction.edit_original_response(content="Choose a season and Realm." if options else "No season Realm connections are configured.",
        view=PagedSelection(interaction, [(f'{item["season"]} · {item["realm"] or item["connection_id"]}', item) for item in options],
                            choose) if options else None)


async def edit_questions(interaction, category):
    store = repository(interaction)
    questions = await store.questions(category)
    async def choose(clicked, original):
        view = ScopedAdminView(clicked)
        async def save(selected, prompt, kind, choices, position):
            if kind not in ("text", "number", "yes_no", "choice"):
                raise ValueError("Choose text, number, yes_no or choice.")
            values = list(dict.fromkeys(choice.strip() for choice in choices.split("|") if choice.strip()))
            if kind == "choice" and (not values or len(values) > 10 or any(len(value) > 60 for value in values)):
                raise ValueError("Enter 1–10 choices separated by |, each up to 60 characters.")
            position = int(position)
            if not 1 <= position <= 99:
                raise ValueError("Use a position between 1 and 99.")
            definition = {field: (original or {}).get(field, default) for field, default in (
                ("required", False), ("directory", False), ("maximum", 500))}
            await store.save_question(selected.user.id, category, original, prompt,
                                      {**definition, "kind": kind, "choices": values if kind == "choice" else []}, position)
            await selected.edit_original_response(content="Question saved.", view=MapSettings(selected))
        question = original or {}
        async def editor(selected):
            async def select_type(clicked, kind):
                fields = [("Question prompt", question.get("prompt"), 150, True),
                          ("Position in the questionnaire (1–99)", str(question.get("position") or len(questions) + 1), 2, True)]
                if kind == "choice":
                    fields.append(("Choices separated by |", "|".join(question.get("choices", [])), 620, True))
                async def submit(target, prompt, position, choices=""):
                    await save(target, prompt, kind, choices, position)
                await clicked.response.send_modal(GuideInput(view, "Edit marker question", fields, submit))
            choices = [("Text", "text"), ("Number", "number"), ("Yes or no", "yes_no"), ("Choose one answer", "choice")]
            current = next((label for label, kind in choices if kind == question.get("kind", "text")), "Text")
            await selected.response.edit_message(content=f"Choose the response type. Current · {current}",
                                                 view=PagedSelection(selected, choices, select_type))
        async def flags(selected, field):
            await selected.response.defer()
            definition = {name: original[name] for name in ("kind", "required", "directory", "maximum", "choices") if name in original}
            await store.save_question(selected.user.id, category, original, original["prompt"],
                                      {**definition, field: not original.get(field, False)}, original["position"])
            await selected.edit_original_response(content="Question setting saved.", view=MapSettings(selected))
        add_button(view, "Edit prompt and validation", editor)
        if original:
            add_button(view, "Make optional" if original.get("required") else "Make required", lambda selected: flags(selected, "required"))
            add_button(view, "Hide answer from directory" if original.get("directory") else "Allow answer in directory",
                       lambda selected: flags(selected, "directory"))
            async def limit(selected):
                async def save_limit(submitted, maximum):
                    maximum = int(maximum)
                    if not 1 <= maximum <= 500:
                        raise ValueError("Enter a maximum between 1 and 500.")
                    definition = {name: original[name] for name in ("kind", "required", "directory", "choices") if name in original}
                    await store.save_question(submitted.user.id, category, original, original["prompt"],
                                              {**definition, "maximum": maximum}, original["position"])
                    await submitted.edit_original_response(content="Answer length saved.", view=MapSettings(submitted))
                await selected.response.send_modal(GuideInput(view, "Maximum answer length",
                    [("Maximum (1–500 characters)", str(original.get("maximum", 500)), 3, True)], save_limit))
            add_button(view, "Answer length limit", limit)
            async def archive(selected):
                await selected.response.defer()
                await store.save_question(selected.user.id, category, original, "", {}, original["position"], archive=True)
                await selected.edit_original_response(content="Question archived.", view=MapSettings(selected))
            add_button(view, "Archive question", archive)
        await clicked.response.edit_message(content="Choose a question setting.", view=view)
    await interaction.response.edit_message(content="Choose a question or add one.", embed=None, view=PagedSelection(
        interaction, [("Add question", None), *((item["prompt"], item) for item in questions)], choose))


async def management_list(interaction, *, mine):
    if not await available(interaction) or not mine and not (await identity(interaction))["staff"]:
        await interaction.edit_original_response(content="Marker management access is required.")
        return
    store = repository(interaction)
    found = [record for record in await store.records() if not mine or interaction.user.id in owners(record)]
    if not mine:
        found.sort(key=lambda item: item["state"] != "pending_review")
    async def choose(clicked, item):
        await clicked.response.defer()
        viewer = await identity(clicked)
        current = await store.records(item["id"])
        if not current or not (viewer["staff"] or clicked.user.id in owners(current[0])):
            await clicked.edit_original_response(content="This marker is unavailable.", view=None)
            return
        answers = load(current[0]["answers"])
        fields = [(value["prompt"], value["value"]) for value in answers.values() if isinstance(value, dict)] if isinstance(answers, dict) else []
        await detail(clicked, current[0], await store.config(), fields, manage=True)
    await interaction.edit_original_response(content="Choose a marker to manage." if found else "No markers are available.",
        view=MarkerMenu(interaction, [(f'{names(item)[0]} · {item["state"]}', item) for item in found], choose) if found else None)


def marker_actions(interaction, record, *, staff_access):
    view = MarkerMenu(interaction, [], None)
    view.clear_items()
    async def edit(clicked):
        await clicked.response.defer()
        await begin(clicked, record)
    if record["state"] not in ("archived", "removed"):
        add_button(view, "Edit marker and owners", edit)
    actions = {"pending_review": ("approve", "reject", "remove"), "active": ("archive", "remove"),
               "declined": ("remove",), "archived": ("remove",)}.get(record["state"], ())
    for action in actions if staff_access else ():
        async def confirm(clicked, action=action):
            if not (await identity(clicked))["staff"]:
                await clicked.response.send_message("Map staff access is required.", ephemeral=True)
                return
            class StaffConfirm(ConfirmOperation):
                async def interaction_check(self, selected):
                    return (selected.guild_id, selected.user.id) == (self.guild_id, self.actor) and await available(selected) and (
                        await identity(selected))["staff"]
            async def save(submitted):
                await submitted.response.defer()
                await repository(submitted).moderate(submitted.user.id, record["id"], action)
                await submitted.edit_original_response(content="Moderation action saved.", embed=None, view=None, attachments=[])
            await clicked.response.edit_message(content=f"Confirm {action} for this marker?",
                                                 view=StaffConfirm(clicked, save))
        add_button(view, action.title(), confirm)

    async def history(clicked):
        actor = await identity(clicked)
        store = repository(clicked)
        current = await store.records(record["id"])
        if not current or not (actor["staff"] or clicked.user.id in owners(current[0])):
            await clicked.response.send_message("This marker is unavailable.", ephemeral=True)
            return
        events = await store.db.fetch("""SELECT actor_id,action,occurred_at FROM audit_events WHERE guild_id=%s
            AND category='map_markers' AND target_key=%s ORDER BY id DESC""", (store.guild, record["marker_key"]))
        with discord.File(BytesIO(json.dumps(events, default=str, indent=2).encode()), "marker-history.json") as file:
            await clicked.response.send_message(file=file, ephemeral=True)
    add_button(view, "Moderation history", history)
    return view


async def notify_review(bot, guild, identifier):
    if str(guild.id) not in os.getenv("PORTALBOT_BETA_MARKER_REVIEW_GUILDS", "").split(","):
        return
    from .map_markers import Markers
    config = await Markers(bot.core_database, guild.id).config()
    if config.get("review") != BETA_TEST_CHANNELS.get(guild.id):
        return
    channel = guild.get_channel(config["review"])
    if isinstance(channel, discord.TextChannel):
        try:
            options = {"content": "A marker is awaiting review. Use /map manage.", "allowed_mentions": discord.AllowedMentions.none()}
            publications = getattr(getattr(bot, "minecraft_runtime", None), "publications", None)
            if publications:
                await publications.write_message(channel.id, channel.send, **options)
            else:
                await channel.send(**options)
        except discord.HTTPException:
            log.warning("Map marker review notice failed for entry %s", identifier)
