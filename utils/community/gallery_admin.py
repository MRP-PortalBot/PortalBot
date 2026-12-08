"""Editable collection configuration and staff and contributor controls."""
from io import BytesIO
import json

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, snowflake
from utils.minecraft.admin import ConfirmOperation, PagedSelection, ScopedAdminView
from .content import staff
from .galleries import VISIBLE_SQL, destination, settings
from .gallery_delivery import destination_allowed
from .gallery_views import GalleryPanel, GallerySelection, available, repository
from .guide_admin import GuideInput, add_button
from .guides import url

GALLERY_SETTINGS = {
    "title": "Collection name", "season": "Collection season", "description": "Collection description",
    "cover": "Cover image URL", "state": "Submission state", "submit_roles": "Submission roles",
    "moderation": "Moderation policy", "trusted_roles": "Trusted contributor roles", "destination": "Discord destination",
    "stories": "Realm Stories imports", "story_realm": "Realm Stories connection", "forum_intake": "Forum submission buttons",
    "website": "Website publication", "default": "Default collection",
}
CHOICES = {
    "state": [("Season default", "default"), ("Open", "open"), ("Closed", "closed"), ("Archived", "archived")],
    "moderation": [("Automatic", "automatic"), ("Staff review", "review"), ("Trusted roles", "trusted")],
}


async def seasons(interaction):
    return await interaction.client.core_database.fetch("SELECT id,name,status FROM community_seasons WHERE guild_id=%s ORDER BY season_number DESC",
                                                        (interaction.guild_id,))


class Manager(ScopedAdminView):
    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and await available(interaction) and await staff(interaction, "gallery")):
            return True
        await interaction.response.send_message("Gallery staff access is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Published images")
    async def published(self, interaction, button):
        await self.show(interaction, "published")

    @discord.ui.button(label="Pending review")
    async def pending(self, interaction, button):
        await self.show(interaction, "pending_review")

    @discord.ui.button(label="Reported images")
    async def reports(self, interaction, button):
        await self.show(interaction, "report")

    @discord.ui.button(label="Removal requests")
    async def requests(self, interaction, button):
        await self.show(interaction, "request")

    @discord.ui.button(label="Archived images")
    async def archived(self, interaction, button):
        await self.show(interaction, "archived")

    @discord.ui.button(label="Collections")
    async def collections(self, interaction, button):
        if not interaction.permissions.administrator:
            await interaction.response.send_message("Collection configuration requires Administrator permission.", ephemeral=True)
            return
        await interaction.response.edit_message(content="Manage gallery collections.", view=CollectionAdmin(interaction))

    @discord.ui.button(label="Moderation history")
    async def history(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        records = await repository(interaction).db.fetch("""SELECT actor_id,action,target_key,current_value,occurred_at
            FROM audit_events WHERE guild_id=%s AND category='gallery' ORDER BY id DESC LIMIT 250""", (interaction.guild_id,))
        with discord.File(BytesIO(json.dumps(records, default=str, indent=2).encode()), "gallery-moderation.json") as file:
            await interaction.edit_original_response(content="Recent gallery moderation and configuration actions.", attachments=[file])

    async def show(self, interaction, mode):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await list_entries(interaction, mode)


class CollectionAdmin(ScopedAdminView):
    @discord.ui.button(label="Create collection")
    async def create(self, interaction, button):
        scope = ScopedAdminView(interaction)
        options = [("Permanent", None)] + [(f'{item["name"]} · {item["status"]}', item["id"]) for item in await seasons(interaction)]
        async def choose(clicked, season):
            async def save(submitted, title):
                await repository(submitted).save_collection(submitted.user.id, title=title, season=season)
                await pick_collection(submitted, edit_collection)
            await clicked.response.send_modal(GuideInput(scope, "Create collection", [("Collection name", "", 200, True)], save))
        await interaction.response.edit_message(content="Choose a season for the collection.",
                                                 view=PagedSelection(interaction, options, choose))

    @discord.ui.button(label="Edit collections")
    async def collection(self, interaction, button):
        await interaction.response.defer()
        await pick_collection(interaction, edit_collection)

    @discord.ui.button(label="Publish browsing panel")
    async def panel(self, interaction, button):
        async def confirm(clicked):
            await clicked.response.defer()
            channel = clicked.guild.get_channel(BETA_TEST_CHANNELS[clicked.guild_id])
            if not isinstance(channel, discord.TextChannel) or not await available(clicked):
                await clicked.edit_original_response(content="Enable Galleries and check the approved Beta channel.")
                return
            view = discord.ui.View(timeout=None)
            view.add_item(GalleryPanel(clicked.guild_id))
            await channel.send("Community gallery", view=view, allowed_mentions=discord.AllowedMentions.none())
            await clicked.edit_original_response(content="Gallery panel published.", view=None)
        await interaction.response.edit_message(content="Publish this panel in the approved Beta channel?",
                                                 view=ConfirmOperation(interaction, confirm))


async def pick_collection(interaction, callback):
    options = [(f'{item["title"] or "Gallery"} · {item["season_name"] or "Permanent"}', item)
               for item in await repository(interaction).collections()]
    await interaction.edit_original_response(content="Choose a collection." if options else "Create a collection first.",
        view=PagedSelection(interaction, options, callback) if options else CollectionAdmin(interaction), embed=None)


async def edit_collection(interaction, collection):
    async def choose(clicked, field):
        await edit_setting(clicked, collection, field)
    config = settings(collection)
    embed = discord.Embed(title=collection["title"] or "Gallery collection", description=config.get("description"))
    if config.get("cover"):
        embed.set_image(url=config["cover"])
    await interaction.response.edit_message(content="Choose a collection setting.", embed=embed,
        view=PagedSelection(interaction, [(label, field) for field, label in GALLERY_SETTINGS.items()], choose))


async def edit_setting(interaction, collection, field):
    view = ScopedAdminView(interaction)
    config = settings(collection)
    label = GALLERY_SETTINGS[field]
    value = {"title": collection["title"], "season": collection["community_season_id"],
             "default": bool(collection["default_collection_key"]),
             "destination": destination(collection)}.get(field, config.get(field))
    async def save(clicked, new):
        try:
            await repository(clicked).save_collection(clicked.user.id, collection["id"], field=field, value=new)
        except ValueError as error:
            await clicked.edit_original_response(content=str(error))
            return
        await clicked.edit_original_response(content=f"{label} saved.", view=CollectionAdmin(clicked), embed=None)
    if field in {"title", "description", "cover"}:
        async def text_save(clicked, new):
            await save(clicked, url(new) if field == "cover" else new)
        await interaction.response.send_modal(GuideInput(view, label, [(label, value, 200 if field == "title" else 450 if field == "cover" else 1000,
                                                                       field == "title")], text_save))
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if field.endswith("_roles"):
        select = discord.ui.RoleSelect(placeholder=label, min_values=0, max_values=25,
            default_values=[role for identifier in (value or []) if (role := interaction.guild.get_role(identifier)) is not None])
        async def roles(clicked):
            await clicked.response.defer()
            await save(clicked, [role.id for role in select.values if not role.managed and not role.is_default()])
        select.callback = roles
        view.add_item(select)
    elif field == "destination":
        channel = interaction.guild.get_channel_or_thread(value) if value else None
        select = discord.ui.ChannelSelect(placeholder=label, min_values=0, max_values=1,
            channel_types=[discord.ChannelType.text, discord.ChannelType.forum, discord.ChannelType.public_thread],
            default_values=[channel] if channel else [])
        async def channels(clicked):
            await clicked.response.defer()
            new = select.values[0].id if select.values else None
            if new and not destination_allowed(clicked.guild_id, new):
                await clicked.edit_original_response(content="Choose an approved Beta destination.")
                return
            await save(clicked, new)
        select.callback = channels
        view.add_item(select)
    else:
        options = CHOICES.get(field, [])
        if field == "season":
            options = [("Permanent", None)] + [(f'{item["name"]} · {item["status"]}', item["id"]) for item in await seasons(interaction)]
        elif field == "story_realm":
            found = await interaction.client.core_database.fetch("""SELECT c.id,c.realm_id FROM realm_connections c
                JOIN season_realms s ON s.guild_id=c.guild_id AND s.connection_id=c.id
                WHERE c.guild_id=%s AND s.season_id=%s""", (interaction.guild_id, collection["community_season_id"]))
            options = [("All linked Realms", None)] + [(str(item["realm_id"]), item["id"]) for item in found]
        elif not options:
            options = [("Enabled", True), ("Disabled", False)]
        async def choose(clicked, new):
            await clicked.response.defer()
            await save(clicked, new)
        view = PagedSelection(interaction, options, choose)
    await interaction.edit_original_response(content=f"{label} · {value if value is not None else 'Default'}", view=view, embed=None)


async def setup_setting(interaction, field):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await pick_collection(interaction, lambda clicked, item: edit_setting(clicked, item, field))


class ModeratorSelection(GallerySelection):
    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if await staff(interaction, "gallery"):
            return True
        await interaction.response.send_message("Gallery staff access is required.", ephemeral=True)
        return False


async def list_entries(interaction, mode):
    own = mode == "mine"
    if not await available(interaction) or not own and not await staff(interaction, "gallery"):
        await interaction.edit_original_response(content="Gallery access is required.")
        return
    clauses = {"published": f"removed=0 AND {VISIBLE_SQL}", "pending_review": "removed=0 AND forum_state='pending_review'",
               "report": "removed=0 AND JSON_EXTRACT(workflow,'$.report') IS NOT NULL",
               "request": "removed=0 AND JSON_EXTRACT(workflow,'$.request') IS NOT NULL", "archived": "removed=1",
               "mine": "removed=0 AND author_id=%s"}
    parameters = (interaction.guild_id, interaction.user.id) if own else (interaction.guild_id,)
    records = await repository(interaction).db.fetch(f"""SELECT id,title,contributor,forum_state FROM gallery_entries
        WHERE guild_id=%s AND {clauses[mode]} ORDER BY id DESC LIMIT 100""", parameters)
    async def choose(clicked, record):
        await entry_details(clicked, record["id"], own)
    selector = GallerySelection if own else ModeratorSelection
    await interaction.edit_original_response(content="Choose an image." if records else "No matching gallery entries.",
        view=selector(interaction, [(item["title"] or item["contributor"] or str(item["id"]), item) for item in records],
                      choose) if records else None)


async def entry_form(interaction, parent, identifier, action, *, moderator=False, record=None):
    record = record or {}
    if action == "attribute":
        scope = ModeratorSelection(interaction, [], None)
        scope.clear_items()
        picker = discord.ui.UserSelect(min_values=0, max_values=1, placeholder="Choose the contributor or clear the account link",
            default_values=[discord.SelectDefaultValue(id=record["author_id"], type=discord.SelectDefaultValueType.user)]
            if record.get("author_id") else [])
        async def choose(clicked):
            user = picker.values[0] if picker.values else None
            async def update(submitted, name):
                await repository(submitted).change(submitted.user.id, identifier, "attribute", staff=True,
                                                   value=(user.id if user else None, name))
                await submitted.edit_original_response(content="Gallery attribution updated.", view=None)
            await clicked.response.send_modal(GuideInput(scope, "Correct gallery attribution", [
                ("Contributor display name", user.display_name if user else record.get("contributor"), 200, True)], update))
        picker.callback = choose
        scope.add_item(picker)
        await interaction.response.edit_message(content="Choose the contributor’s account. Clear it for name-only credit.", view=scope)
        return
    fields = {
        "edit": [("Title", record.get("title"), 100, False), ("Caption", record.get("caption"), 1000, False)],
        "report": [("Report reason", "", 500, True)], "request": [("Removal reason", "", 500, True)],
    }
    async def save(clicked, *values):
        value = values if action == "edit" else values[0]
        await repository(clicked).change(clicked.user.id, identifier, action, staff=moderator, value=value)
        await clicked.edit_original_response(content="Gallery entry updated.", view=None)
    await interaction.response.send_modal(GuideInput(parent, action.title(), fields[action], save))


async def entry_details(interaction, identifier, own):
    await interaction.response.defer()
    store = repository(interaction)
    found = await store.db.fetch("""SELECT id,public_id,title,caption,contributor,author_id,forum_state,removed,workflow,thumbnail
        FROM gallery_entries WHERE guild_id=%s AND id=%s""", (store.guild, identifier))
    if not found or own and found[0]["author_id"] != interaction.user.id:
        await interaction.edit_original_response(content="Image unavailable.")
        return
    record = found[0]
    view = (GallerySelection if own else ModeratorSelection)(interaction, [], None)
    view.clear_items()

    async def mutate(clicked, action, value=None):
        await clicked.response.defer()
        try:
            await store.change(clicked.user.id, identifier, action, staff=not own, value=value)
        except ValueError as error:
            await clicked.edit_original_response(content=str(error))
            return
        await clicked.edit_original_response(content="Gallery moderation updated.", view=None, embed=None, attachments=[])

    actions = [("Edit title and caption", "edit"), ("Request removal", "request")] if own else (
        [("Restore", "restore")] if record["removed"] else [
            ("Edit title and caption", "edit"), ("Correct attribution", "attribute"), ("Archive image", "remove"),
            ("Dismiss reports or requests", "dismiss"), *((("Approve", "approve"), ("Decline", "decline"))
                if record["forum_state"] == "pending_review" else ())])
    for label, action in actions:
        async def choose(clicked, action=action):
            if action in {"edit", "attribute", "request"}:
                await entry_form(clicked, view, identifier, action, moderator=not own, record=record)
            else:
                await mutate(clicked, action)
        add_button(view, label, choose)
    if not own:
        async def history(clicked):
            records = await store.db.fetch("""SELECT actor_id,action,current_value,occurred_at FROM audit_events WHERE guild_id=%s
                AND category='gallery' AND target_key=%s ORDER BY id DESC""", (store.guild, record["public_id"]))
            with discord.File(BytesIO(json.dumps(records, default=str, indent=2).encode()), "gallery-moderation.json") as file:
                await clicked.response.send_message(ephemeral=True, file=file)
        add_button(view, "Moderation history", history)
        if not record["removed"]:
            async def move(clicked):
                choices = [(item["title"] or item["season_name"] or str(item["id"]), item["id"])
                           for item in await store.collections() if settings(item).get("state") != "archived"]
                if choices:
                    await clicked.response.edit_message(content="Choose the destination collection.",
                        view=ModeratorSelection(clicked, choices, lambda selected, value: mutate(selected, "move", value)))
            add_button(view, "Move image", move)
    embed = discord.Embed(title=record["title"] or "Gallery image", description=record["caption"] or "")
    embed.set_footer(text=record["contributor"] or "Unknown contributor")
    if not own:
        workflow = json.loads(record["workflow"] or "{}")
        for event in ("report", "request"):
            if workflow.get(event):
                embed.add_field(name=event.title(), value=workflow[event]["reason"])
    if record["thumbnail"]:
        with discord.File(BytesIO(record["thumbnail"]), "gallery-preview.webp") as file:
            embed.set_image(url=f"attachment://{file.filename}")
            await interaction.edit_original_response(embed=embed, view=view, attachments=[file],
                                                     allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.edit_original_response(embed=embed, view=view, attachments=[], allowed_mentions=discord.AllowedMentions.none())
