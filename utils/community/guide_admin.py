"""Discord editors for seasonal guides, pages and publication settings."""
import asyncio
from io import BytesIO
import json

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, PagedSelection, ScopedAdminView
from .guide_views import GuidePanelButton, page_embed, repository
from .guides import decode

GUIDE_SETTINGS = {
    "title": "Guide title", "season": "Guide season", "visibility": "Visibility",
    "visibility_roles": "Visibility roles", "completion": "Acknowledgment mode",
    "deadline": "Completion deadline", "award_roles": "Completion award roles",
    "remove_roles": "Completion removal roles", "notify_staff": "Staff completion notification",
    "reminder_roles": "Reminder audience roles", "reminder_days": "Reminder frequency",
}
CHOICES = {
    "visibility": {"Public": "public", "Members": "members", "Selected roles": "roles", "Staff": "staff"},
    "completion": {"Reference only": "reference", "Entire guide": "guide", "Sections": "section", "Required pages": "page"},
    "notify_staff": {"Send staff notification": True, "No staff notification": False},
}


class GuideInput(discord.ui.Modal):
    def __init__(self, parent, title, fields, handler):
        super().__init__(title=title)
        self.parent, self.handler = parent, handler
        self.fields = fields
        for label, default, limit, required in fields:
            self.add_item(discord.ui.TextInput(label=label, default=default or None, max_length=limit, required=required,
                                              style=discord.TextStyle.paragraph if limit > 200 else discord.TextStyle.short))

    async def on_submit(self, interaction):
        if not await self.parent.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.handler(interaction, *(item.value.strip() for item in self.children))
        except (ValueError, discord.HTTPException) as error:
            retry = ScopedAdminView(interaction)
            async def correct(clicked):
                if not await self.parent.interaction_check(clicked):
                    return
                fields = [(label, item.value, limit, required)
                          for (label, _, limit, required), item in zip(self.fields, self.children)]
                await clicked.response.send_modal(GuideInput(self.parent, str(self.title), fields, self.handler))
            add_button(retry, "Correct input", correct)
            await interaction.edit_original_response(content=str(error)[:1000], view=retry)


def latest_guides(records, season="all"):
    latest = {}
    for record in records:
        if season == "all" or decode(record).get("season") == season:
            latest.setdefault(record["guide_key"], record)
    return list(latest.values())


async def show_editor(interaction, record, *, message=None):
    guide = decode(record)
    state = "Published" if record["active_key"] else "Historical version" if record["effective_at"] else "Draft"
    embed = discord.Embed(title=record["title"], description=f'{record["guide_key"]} · v{record["version"]} · {state}')
    embed.add_field(name="Pages", value=str(len(guide.get("pages", ()))), inline=True)
    embed.add_field(name="Acknowledgment", value=guide.get("completion", "reference").title(), inline=True)
    season = next((item["name"] for item in await repository(interaction).seasons() if item["id"] == guide.get("season")), "Permanent")
    embed.add_field(name="Season", value=season, inline=True)
    await interaction.edit_original_response(content=message, embed=embed, view=GuideEditor(interaction, record),
                                             allowed_mentions=discord.AllowedMentions.none())


async def save_edit(interaction, record, data, *, title=None):
    store = repository(interaction)
    key = record["guide_key"]
    version = await store.save(interaction.user.id, key, title or record["title"], data, original=record)
    await show_editor(interaction, await store.get(key, version), message=f"Draft v{version} saved.")


async def edit_setting(interaction, record, field):
    await interaction.response.defer(ephemeral=True, thinking=True)
    data = decode(record)
    scope = ScopedAdminView(interaction)
    label = GUIDE_SETTINGS[field]

    async def store(clicked, value):
        await save_edit(clicked, record, {**data, field: value}, title=value if field == "title" else None)

    async def choose(clicked, value):
        await clicked.response.defer()
        try:
            await store(clicked, value)
        except ValueError as error:
            await clicked.edit_original_response(content=str(error))

    if field == "season":
        choices = [("Permanent", None)] + [(f'{item["name"]} · {item["status"]}', item["id"])
                                            for item in await repository(interaction).seasons()]
    else:
        choices = list(CHOICES.get(field, {}).items())
    if choices:
        await interaction.edit_original_response(content=f"Choose {label.lower()}. Current value · {str(data.get(field))}",
                                                 view=PagedSelection(interaction, choices, choose))
        return
    if field.endswith("_roles"):
        roles = [role for identifier in data.get(field, ()) if (role := interaction.guild.get_role(identifier)) is not None]
        select = discord.ui.RoleSelect(placeholder=label, min_values=0, max_values=25, default_values=roles)
        async def select_roles(clicked):
            if any(role.is_default() or role.managed for role in select.values):
                await clicked.response.send_message("Choose unmanaged roles other than @everyone.", ephemeral=True)
                return
            await choose(clicked, [role.id for role in select.values])
        select.callback = select_roles
        scope.add_item(select)
        await interaction.edit_original_response(content=f"Edit {label.lower()}.", view=scope)
        return
    current = record["title"] if field == "title" else str(data[field]) if data.get(field) is not None else ""
    async def input_value(clicked):
        async def save(submitted, value):
            if field == "reminder_days":
                value = int(value or "0")
            await store(submitted, value)
        hint = {"deadline": "Deadline (YYYY-MM-DD UTC)", "reminder_days": "Days between reminders (0 disables)"}.get(field, label)
        await clicked.response.send_modal(GuideInput(scope, label, [(hint, current, 200, field == "title")], save))
    add_button(scope, "Edit setting", input_value)
    await interaction.edit_original_response(content=f"{label} · {current or 'Not set'}", view=scope)


def add_button(view, label, callback, **kwargs):
    button = discord.ui.Button(label=label, **kwargs)
    button.callback = callback
    view.add_item(button)


async def pick_guide(interaction, callback, *, scope="all"):
    records = latest_guides(await repository(interaction).versions(), scope)
    if not records:
        await interaction.edit_original_response(content="No guides match this season.", embed=None)
        return
    await interaction.edit_original_response(content="Choose a guide.", embed=None, view=PagedSelection(interaction,
        [(f'{item["title"] or item["guide_key"]} · v{item["version"]}', item) for item in records], callback))


async def setup_setting(interaction, field):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await pick_guide(interaction, lambda clicked, record: edit_setting(clicked, record, field))


class GuideUpload(discord.ui.Modal, title="Import guide template"):
    def __init__(self, parent):
        super().__init__()
        self.parent = parent
        self.upload = discord.ui.FileUpload(min_values=1, max_values=1)
        self.add_item(discord.ui.Label(text="Guide JSON", component=self.upload))
        self.key = discord.ui.TextInput(label="New guide key (optional)", required=False, max_length=64)
        self.add_item(self.key)

    async def on_submit(self, interaction):
        if not await self.parent.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            attachment = self.upload.values[0]
            if not 0 < attachment.size <= 240_000 or not attachment.filename.lower().endswith(".json"):
                raise ValueError("Upload a guide JSON template up to 240 KB.")
            async with asyncio.timeout(8):
                data = json.loads(await attachment.read())
            if not isinstance(data, dict):
                raise ValueError("A template must be a JSON object.")
            key = self.key.value.strip() or data.get("key")
            store = repository(interaction)
            version = await store.save(interaction.user.id, key, data.get("title"), data)
            await show_editor(interaction, await store.get(key, version), message="Template imported as a draft.")
        except (ValueError, UnicodeError, TimeoutError, discord.HTTPException) as error:
            await interaction.edit_original_response(content=str(error)[:1000])


class GuideAdmin(ScopedAdminView):
    @discord.ui.button(label="Guide staff roles")
    async def reviewers(self, interaction, button):
        configuration = CoreConfiguration(interaction.client.core_database)
        selected = await configuration.role_grants(interaction.guild_id, "guides")
        view = ScopedAdminView(interaction)
        roles = discord.ui.RoleSelect(placeholder="Choose guide staff roles", min_values=0, max_values=25,
            default_values=[role for role_id in selected[:25] if (role := interaction.guild.get_role(role_id)) is not None])
        async def save(clicked):
            if any(role.managed or role.is_default() for role in roles.values):
                await clicked.response.send_message("Choose unmanaged roles other than @everyone.", ephemeral=True)
                return
            await clicked.response.defer()
            await configuration.set_role_grants(clicked.guild_id, clicked.user.id, "guides", [role.id for role in roles.values])
            await clicked.edit_original_response(content="Guide staff roles saved.", view=GuideAdmin(clicked))
        roles.callback = save
        view.add_item(roles)
        await interaction.response.edit_message(content="Choose roles that can manage guide completion.", view=view)

    @discord.ui.button(label="Create guide")
    async def create(self, interaction, button):
        async def save(submitted, key, title):
            store = repository(submitted)
            version = await store.save(submitted.user.id, key, title, {})
            await show_editor(submitted, await store.get(key, version))
        await interaction.response.send_modal(GuideInput(self, "Create guide",
            [("Guide key", "", 64, True), ("Guide title", "", 200, True)], save))

    @discord.ui.button(label="Manage or edit guides")
    async def manage(self, interaction, button):
        async def season(clicked, identifier):
            await clicked.response.defer()
            async def edit(selected, record):
                await selected.response.defer()
                await show_editor(selected, record)
            await pick_guide(clicked, edit, scope=identifier)
        seasons = await repository(interaction).seasons()
        options = [("All guides", "all"), ("Permanent", None)]
        options.extend((f'{item["name"]} · {item["status"]}', item["id"]) for item in seasons)
        await interaction.response.edit_message(content="Choose a season or permanent guides.", embed=None,
                                                 view=PagedSelection(interaction, options, season))

    @discord.ui.button(label="Import template")
    async def upload(self, interaction, button):
        await interaction.response.send_modal(GuideUpload(self))

    @discord.ui.button(label="Completion dashboard")
    async def dashboard(self, interaction, button):
        from .guide_staff import dashboard
        await interaction.response.defer(ephemeral=True, thinking=True)
        await dashboard(interaction)

    @discord.ui.button(label="Export completion CSV")
    async def csv(self, interaction, button):
        from .guide_staff import export_csv
        await interaction.response.defer(ephemeral=True, thinking=True)
        await export_csv(interaction)

    @discord.ui.button(label="Publish guide panel")
    async def publish_panel(self, interaction, button):
        async def post(confirmed):
            await confirmed.response.defer()
            channel = confirmed.guild.get_channel(BETA_TEST_CHANNELS[confirmed.guild_id])
            if not isinstance(channel, discord.TextChannel) or not await confirmed.client.core_module_enabled(confirmed.guild_id, "guides"):
                await confirmed.edit_original_response(content="Enable Guides and check the approved Beta channel.", view=None)
                return
            persistent = discord.ui.View(timeout=None)
            persistent.add_item(GuidePanelButton(confirmed.guild_id))
            await channel.send(embed=discord.Embed(title="Community guides"), view=persistent,
                               allowed_mentions=discord.AllowedMentions.none())
            await confirmed.edit_original_response(content="Guide panel published in the approved Beta channel.", view=None)
        await interaction.response.edit_message(content="Publish a persistent guide panel in the approved Beta channel?",
                                                 embed=None, view=ConfirmOperation(interaction, post))


class GuideEditor(ScopedAdminView):
    def __init__(self, interaction, record):
        super().__init__(interaction)
        self.record = record
        self.data = decode(record)
        self.publish.disabled = bool(record["active_key"] or record["effective_at"])

    @discord.ui.button(label="Edit settings")
    async def settings(self, interaction, button):
        await interaction.response.edit_message(content="Choose a guide setting.", embed=None,
            view=PagedSelection(interaction, [(label, field) for field, label in GUIDE_SETTINGS.items()],
                                lambda clicked, field: edit_setting(clicked, self.record, field)))

    @discord.ui.button(label="Edit or reorder pages")
    async def pages(self, interaction, button):
        async def choose(clicked, index):
            await clicked.response.defer()
            await show_page_editor(clicked, self.record, index)
        entries = [(" / ".join([*page.get("section", ()), page["title"]]), index)
                   for index, page in enumerate(self.data.get("pages", ())) ]
        if not entries:
            await interaction.response.send_message("Add a page first.", ephemeral=True)
            return
        await interaction.response.edit_message(content="Choose a page.", embed=None, view=PagedSelection(interaction, entries, choose))

    @discord.ui.button(label="Add page")
    async def add_page(self, interaction, button):
        await interaction.response.send_modal(page_input(self, self.record, None))

    @discord.ui.button(label="Preview")
    async def preview(self, interaction, button):
        async def choose(clicked, page):
            await clicked.response.defer()
            await clicked.edit_original_response(content="Staff draft preview", embed=await page_embed(clicked, self.record, page),
                                                 allowed_mentions=discord.AllowedMentions.none())
        if not self.data.get("pages"):
            await interaction.response.send_message("Add a page before previewing.", ephemeral=True)
            return
        await interaction.response.edit_message(content="Choose a page to preview.", embed=None, view=PagedSelection(
            interaction, [(page["title"], page) for page in self.data["pages"]], choose))

    @discord.ui.button(label="Duplicate or copy forward")
    async def duplicate(self, interaction, button):
        seasons = await repository(interaction).seasons()
        async def choose(clicked, season):
            async def save(submitted, key, title):
                store = repository(submitted)
                version = await store.save(submitted.user.id, key, title, {**self.data, "season": season})
                await show_editor(submitted, await store.get(key, version), message="Copied as a new draft.")
            await clicked.response.send_modal(GuideInput(self, "Copy guide",
                [("New guide key", "", 64, True), ("Guide title", self.record["title"], 200, True)], save))
        options = [("Permanent", None)] + [(f'{item["name"]} · {item["status"]}', item["id"]) for item in seasons]
        await interaction.response.edit_message(content="Choose a destination season for the new guide.", embed=None,
                                                 view=PagedSelection(interaction, options, choose))

    @discord.ui.button(label="Export template")
    async def export(self, interaction, button):
        data = {**self.data, "title": self.record["title"], "key": self.record["guide_key"]}
        for field in ("season", "preserve_from", "draft"):
            data.pop(field, None)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode()
        with discord.File(BytesIO(payload), "guide-template.json") as file:
            await interaction.response.send_message(file=file, ephemeral=True)

    @discord.ui.button(label="Publish", style=discord.ButtonStyle.success)
    async def publish(self, interaction, button):
        view = ScopedAdminView(interaction)
        for preserve in (False, True):
            async def choose(clicked, preserve=preserve):
                async def confirm(confirmed):
                    await confirmed.response.defer()
                    store = repository(confirmed)
                    await store.publish(confirmed.user.id, self.record, preserve=preserve)
                    await show_editor(confirmed, await store.get(self.record["guide_key"], self.record["version"]),
                                      message="Guide version published.")
                await clicked.response.edit_message(content="Confirm publication of this guide version?",
                                                     view=ConfirmOperation(clicked, confirm))
            add_button(view, "Preserve completion" if preserve else "Require acknowledgment", choose)
        await interaction.response.edit_message(content="Choose how to handle completion from the previous version.",
                                                 embed=None, view=view)

    @discord.ui.button(label="Back to Guides")
    async def back(self, interaction, button):
        await interaction.response.edit_message(content=None, embed=discord.Embed(title="Manage Guides"),
                                                 view=GuideAdmin(interaction))


def page_input(parent, record, index):
    data = decode(record)
    pages = data.get("pages", [])
    previous = pages[index] if index is not None else {}
    async def save(interaction, title, section, body):
        updated = list(pages)
        page = {**previous, "title": title, "section": [part.strip() for part in section.split("/") if part.strip()],
                "text": body}
        if index is None:
            updated.append(page)
        else:
            updated[index] = page
        await save_edit(interaction, record, {**data, "pages": updated})
    return GuideInput(parent, "Edit guide page" if previous else "Add guide page",
        [("Page title", previous.get("title"), 100, True),
         ("Section path, separated by /", " / ".join(previous.get("section", ())), 403, False),
         ("Formatted text (Discord Markdown)", previous.get("text"), 4000, False)], save)


async def show_page_editor(interaction, record, index):
    current = decode(record)
    page = current["pages"][index]
    view = ScopedAdminView(interaction)

    async def update(clicked, values):
        pages = list(current["pages"])
        pages[index] = {**page, **values}
        await save_edit(clicked, record, {**current, "pages": pages})

    async def text_open(clicked):
        await clicked.response.send_modal(page_input(view, record, index))

    async def media(clicked):
        async def save(submitted, image, caption, link):
            await update(submitted, {"image": image, "caption": caption, "link": link})
        await clicked.response.send_modal(GuideInput(view, "Page media and website link",
            [("Image URL", page.get("image"), 450, False), ("Image caption", page.get("caption"), 250, False),
             ("Website URL", page.get("link"), 450, False)], save))

    async def references(clicked):
        from utils.database.core_rules import CoreRules
        menu = ScopedAdminView(clicked)
        current_channel = clicked.guild.get_channel_or_thread(page.get("channel_link")) if page.get("channel_link") else None
        channel = discord.ui.ChannelSelect(placeholder="Link a channel or clear the link", min_values=0, max_values=1,
            default_values=[current_channel] if current_channel else [])
        async def save_channel(selected):
            await selected.response.defer()
            await update(selected, {"channel_link": channel.values[0].id if channel.values else None})
        channel.callback = save_channel
        menu.add_item(channel)
        for label, field in (("Choose rules", "rules"), ("Choose guides", "guide_links")):
            async def pick(selected, field=field):
                if field == "rules":
                    rules = await CoreRules(selected.client.core_database).list(selected.guild_id)
                    options = [(f"{rule.category} · Rule {rule.number} · {rule.text}", rule.id) for rule in rules]
                else:
                    options = [(guide["title"] or guide["guide_key"], guide["guide_key"])
                               for guide in await repository(selected).active() if guide["guide_key"] != record["guide_key"]]
                selected_ids = set(page.get(field, ()))
                missing = selected_ids - {key for _, key in options}
                options += [("Remove unavailable reference", key) for key in missing]
                async def toggle(target, key):
                    updated = selected_ids ^ {key}
                    if len(updated) > 5:
                        await target.response.send_message("Choose up to five references of each type.", ephemeral=True)
                        return
                    await target.response.defer()
                    await update(target, {field: sorted(updated)})
                await selected.response.edit_message(content="Choose a reference to add or remove." if options else "No references are available.",
                    view=PagedSelection(selected, [(f'{"Linked · " if key in selected_ids else ""}{name}', key)
                                                  for name, key in options], toggle) if options else menu)
            add_button(menu, label, pick)
        await clicked.response.edit_message(content="Choose the rule, guide, or Discord channel to link from this page.", view=menu)

    async def reorder(clicked):
        async def save(submitted, position):
            target = int(position) - 1
            pages = list(current["pages"])
            if not 0 <= target < len(pages):
                raise ValueError(f"Choose a position from 1 to {len(pages)}.")
            pages.insert(target, pages.pop(index))
            await save_edit(submitted, record, {**current, "pages": pages})
        await clicked.response.send_modal(GuideInput(view, "Move guide page", [("Page position", str(index + 1), 2, True)], save))

    async def rename_section(clicked):
        selected = page.get("section", [])
        async def save(submitted, replacement):
            target = [part.strip() for part in replacement.split("/") if part.strip()]
            if not target:
                raise ValueError("Enter a new section path.")
            pages = [{**item, "section": target + item["section"][len(selected):]}
                     if item.get("section", [])[:len(selected)] == selected else item for item in current["pages"]]
            await save_edit(submitted, record, {**current, "pages": pages})
        await clicked.response.send_modal(GuideInput(view, "Move or rename section",
            [("New section path", " / ".join(selected), 403, True)], save))

    async def required(clicked):
        await clicked.response.defer()
        try:
            await update(clicked, {"required": not page.get("required", True)})
        except ValueError as error:
            await clicked.edit_original_response(content=str(error))

    async def remove(clicked):
        async def confirm(confirmed):
            await confirmed.response.defer()
            pages = list(current["pages"])
            pages.pop(index)
            await save_edit(confirmed, record, {**current, "pages": pages})
        await clicked.response.edit_message(content="Remove this page from the draft?", view=ConfirmOperation(clicked, confirm))

    for label, callback in (("Edit text and section", text_open), ("Media and link", media), ("References", references),
                            ("Move page", reorder), ("Mark optional" if page.get("required", True) else "Mark required", required),
                            ("Remove page", remove)):
        add_button(view, label, callback)
    if page.get("section"):
        add_button(view, "Move or rename section", rename_section)
    await interaction.edit_original_response(content=f"Editing page {index + 1}.", view=view,
                                             embed=await page_embed(interaction, record, page),
                                             allowed_mentions=discord.AllowedMentions.none())
