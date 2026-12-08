"""Gallery submissions, persistent buttons, and private image browsing."""
import asyncio
from io import BytesIO

import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD
from utils.minecraft.admin import PagedSelection
from utils.database.core_beta import rows
from .content import audit, lock_module, prepare_image, staff
from .galleries import Galleries, VISIBLE_SQL, destination, settings, submission_allowed
from .gallery_delivery import activated, destination_allowed


def repository(interaction):
    return Galleries(interaction.client.core_database, interaction.guild_id)


async def available(interaction):
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and (interaction.guild_id != MRP_TEST_GUILD or interaction.channel_id == BETA_TEST_CHANNELS[MRP_TEST_GUILD])
            and await interaction.client.core_module_enabled(interaction.guild_id, "gallery"))


class GallerySelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor) and await available(interaction):
            return True
        await interaction.response.send_message("This gallery menu is unavailable.", ephemeral=True)
        return False


class Submission(discord.ui.Modal, title="Gallery submission"):
    def __init__(self, interaction, source=None):
        super().__init__()
        self.guild, self.actor, self.source = interaction.guild_id, interaction.user.id, source
        self.title_input = discord.ui.TextInput(label="Title", required=False, max_length=100)
        self.caption = discord.ui.TextInput(label="Caption", required=False, max_length=1000, style=discord.TextStyle.paragraph)
        self.add_item(self.title_input)
        self.add_item(self.caption)
        if source is None:
            self.images = discord.ui.FileUpload(min_values=1, max_values=3)
            self.add_item(discord.ui.Label(text="Screenshots", component=self.images))

    async def on_submit(self, interaction):
        if ((interaction.guild_id, interaction.user.id) != (self.guild, self.actor) or not await available(interaction)
                or self.source and self.source.author.id != self.actor):
            await interaction.response.send_message("Submit your own screenshots in this community.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            images = self.source.attachments if self.source else self.images.values
            if not 1 <= len(images) <= 3 or any(not 0 < item.size <= 3 * 1024 * 1024 for item in images):
                raise ValueError("Choose 1–3 still PNG, JPEG or WebP images, each up to 3 MiB.")
            async with asyncio.timeout(12):
                assets = [await asyncio.to_thread(prepare_image, await image.read()) for image in images]
            if len({asset[0] for asset in assets}) != len(assets):
                raise ValueError("The same screenshot appears more than once.")
        except (ValueError, TimeoutError, discord.HTTPException) as error:
            await interaction.edit_original_response(content=str(error)[:1000])
            return
        store = repository(interaction)
        collections = [item for item in await store.collections()
                       if submission_allowed(item, [role.id for role in interaction.user.roles])]
        if not collections:
            await interaction.edit_original_response(content="There are no collections accepting your submissions.")
            return

        async def choose(clicked, collection):
            view = GallerySelection(clicked, [], None)
            view.clear_items()
            options = [("Gallery only", False, False)]
            config = settings(collection)
            if destination_allowed(self.guild, destination(collection)):
                options.append(("Gallery and Discord destination", False, True))
            if config.get("website"):
                options.append(("Gallery and website queue", True, False))
                if len(options) == 3:
                    options.append(("Gallery, Discord and website queue", True, True))
            for label, web, send_to_discord in options:
                button = discord.ui.Button(label=label)
                async def submit(confirmed, web=web, send_to_discord=send_to_discord):
                    await confirmed.response.defer()
                    try:
                        await store.submit(collection["id"], self.actor, self.source.author.display_name if self.source else confirmed.user.display_name,
                                           [role.id for role in confirmed.user.roles], self.title_input.value, self.caption.value,
                                           assets, source=f"discord:{self.source.id}" if self.source else None,
                                           website=web, discord_destination=send_to_discord)
                    except ValueError as error:
                        await confirmed.edit_original_response(content=str(error), view=None, attachments=[], embeds=[])
                        return
                    await confirmed.edit_original_response(content="Submission saved under the collection’s moderation policy.",
                                                           view=None, attachments=[], embeds=[])
                button.callback = submit
                view.add_item(button)
            await clicked.response.edit_message(content=f'Confirm submission to {collection["title"] or collection["season_name"] or "gallery"}.',
                                                view=view, allowed_mentions=discord.AllowedMentions.none())

        files = [discord.File(BytesIO(asset[4]), f"preview-{index}.webp") for index, asset in enumerate(assets)]
        embeds = []
        for file in files:
            embed = discord.Embed(title=self.title_input.value or "Screenshot preview", description=self.caption.value)
            embed.set_image(url=f"attachment://{file.filename}")
            embeds.append(embed)
        try:
            await interaction.edit_original_response(content="Choose a collection and publication destination.", embeds=embeds,
                attachments=files, view=GallerySelection(interaction, [
                    (item["title"] or item["season_name"] or f'Collection {item["id"]}', item) for item in collections], choose),
                allowed_mentions=discord.AllowedMentions.none())
        finally:
            for file in files:
                file.close()


async def submit_message(interaction: discord.Interaction, message: discord.Message):
    if message.guild and message.guild.id == interaction.guild_id and message.author.id == interaction.user.id and await available(interaction):
        await interaction.response.send_modal(Submission(interaction, message))
    else:
        await interaction.response.send_message("Submit your own screenshots from this guild.", ephemeral=True)


class GalleryPanel(discord.ui.DynamicItem[discord.ui.Button], template=r"portalbot:gallery:(?P<guild>[0-9]{1,20}):(?P<source>[0-9]{1,20})"):
    def __init__(self, guild, source=0, item=None):
        super().__init__(item or discord.ui.Button(label="Submit screenshot" if source else "Browse gallery",
                                                  custom_id=f"portalbot:gallery:{guild}:{source}"))
        self.guild, self.source = guild, source

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), int(match["source"]), item)

    async def callback(self, interaction):
        if (interaction.guild_id != self.guild or not await available(interaction)
                or not (destination_allowed(self.guild, interaction.channel_id)
                        or destination_allowed(self.guild, getattr(interaction.channel, "parent_id", None)))):
            await interaction.response.send_message("This gallery panel is unavailable here.", ephemeral=True)
            return
        if self.source:
            try:
                source = await interaction.channel.fetch_message(self.source)
            except discord.HTTPException:
                await interaction.response.send_message("The original screenshot is unavailable.", ephemeral=True)
                return
            await submit_message(interaction, source)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await browse(interaction)


async def forum_submission_button(bot, message):
    guild = message.guild
    if (not guild or message.author.bot or not message.attachments or not isinstance(message.channel, discord.Thread)
            or not activated(guild.id, "DISCORD") or not await bot.core_module_enabled(guild.id, "gallery")):
        return
    channel = message.channel
    if not isinstance(channel.parent, discord.ForumChannel):
        return
    store = Galleries(bot.core_database, guild.id)
    if not any(settings(item).get("forum_intake") and submission_allowed(item, [role.id for role in message.author.roles])
               and destination(item) in (channel.id, channel.parent_id)
               for item in await store.collections()):
        return
    if not (destination_allowed(guild.id, channel.id) or destination_allowed(guild.id, channel.parent_id)):
        return
    def reserve(conn):
        lock_module(conn, guild.id, "gallery")
        if rows(conn, """SELECT id FROM audit_events WHERE guild_id=%s AND category='gallery'
            AND action='forum_button' AND target_key=%s""", (guild.id, str(message.id))):
            return False
        audit(conn, guild.id, message.author.id, "gallery", "forum_button", message.id)
        return True
    if not await store.db.transaction(reserve):
        return
    view = discord.ui.View(timeout=None)
    view.add_item(GalleryPanel(guild.id, message.id))
    publications = getattr(getattr(bot, "minecraft_runtime", None), "publications", None)
    options = {"content": "Add these screenshots to a gallery and choose a caption.", "view": view,
               "allowed_mentions": discord.AllowedMentions.none(), "nonce": str(message.id)}
    if publications:
        await publications.write_message(channel.id, message.reply, **options)
    else:
        await message.reply(**options)


def active_scope(collections):
    return next((item["community_season_id"] for item in collections if item["season_status"] == "active"), None)


async def browse(interaction, *, season=None, collection=None, search="", sort="newest"):
    if not await available(interaction):
        await interaction.edit_original_response(content="Galleries are disabled here.")
        return
    store = repository(interaction)
    collections = await store.collections()
    scope = active_scope(collections) if season is None else None if season == 0 else season
    chosen = [item for item in collections if (scope == "all" or item["community_season_id"] == scope
              or season is None and item["community_season_id"] is None) and item["season_status"] != "planned"
              and (collection is None or collection in {item["id"], item["title"]})]
    ids = [item["id"] for item in chosen]
    ordering = {"newest": "posted_on DESC,id DESC", "oldest": "posted_on,id", "random": "RAND()"}[sort]
    entries = await store.db.fetch(f"""SELECT id,title,contributor FROM gallery_entries WHERE guild_id=%s
        AND removed=0 AND {VISIBLE_SQL} AND image IS NOT NULL AND collection_id IN ({','.join(['%s'] * len(ids))})
        AND LOCATE(%s,CONCAT_WS(' ',title,caption,contributor))>0 ORDER BY {ordering} LIMIT 100""",
        (store.guild, *ids, search[:100])) if ids else []

    async def season_menu(clicked):
        await clicked.response.defer()
        seasons = {item["community_season_id"]: item["season_name"] for item in collections
                   if item["community_season_id"] and item["season_status"] != "planned"}
        async def choose(selected, value):
            await selected.response.defer()
            await browse(selected, season=value, search=search, sort=sort)
        await clicked.edit_original_response(content="Choose a season.", embed=None, attachments=[],
            view=GallerySelection(clicked, [("Active season and permanent", None), ("All seasons", "all"),
                ("Permanent collections", 0), *((label, key) for key, label in seasons.items())], choose))

    async def collection_menu(clicked):
        await clicked.response.defer()
        async def choose(selected, value):
            await selected.response.defer()
            await browse(selected, season=season, collection=value, search=search, sort=sort)
        available_collections = [item for item in collections if item["season_status"] != "planned"
                                 and (scope == "all" or item["community_season_id"] == scope
                                      or season is None and item["community_season_id"] is None)]
        await clicked.edit_original_response(content="Choose a collection.", embed=None, attachments=[],
            view=GallerySelection(clicked, [("All collections", None), *((item["title"] or item["season_name"] or str(item["id"]),
                item["id"]) for item in available_collections)], choose))

    async def open_image(clicked, index):
        await clicked.response.defer()
        await reader.show(clicked, index)

    async def search_menu(clicked):
        from .guide_admin import GuideInput
        async def search_images(submitted, term):
            await browse(submitted, season=season, collection=collection, search=term, sort=sort)
        await clicked.response.send_modal(GuideInput(reader, "Search gallery",
            [("Title, caption or contributor", search, 100, False)], search_images))

    async def sort_menu(clicked):
        async def choose(selected, order):
            await selected.response.defer()
            await browse(selected, season=season, collection=collection, search=search, sort=order)
        await clicked.response.edit_message(content="Choose a sort order.", embed=None, attachments=[],
            view=GallerySelection(clicked, [(item.title(), item) for item in ("newest", "oldest", "random")], choose))

    reader = GalleryReader(interaction, entries, open_image)
    if not entries:
        reader.clear_items()
    for label, callback in (("Season", season_menu), ("Collection", collection_menu), ("Search", search_menu), ("Sort", sort_menu)):
        button = discord.ui.Button(label=label, row=3)
        button.callback = callback
        reader.add_item(button)
    if entries:
        await reader.show(interaction, 0)
    else:
        embed = None
        if collection is not None and len(chosen) == 1:
            item = chosen[0]
            config = settings(item)
            embed = discord.Embed(title=item["title"] or item["season_name"] or "Gallery",
                                  description=config.get("description"))
            if config.get("cover"):
                embed.set_image(url=config["cover"])
        await interaction.edit_original_response(content="No published images match these filters.", embed=embed, attachments=[], view=reader)


class GalleryReader(GallerySelection):
    def __init__(self, interaction, entries, callback):
        self.index = 0
        super().__init__(interaction, [(item["title"] or item["contributor"] or "Screenshot", item["id"]) for item in entries], callback)

    async def show(self, interaction, identifier, *, original=False, index=None):
        if index is not None:
            identifier = self.entries[index][1]
        elif not original and identifier == 0:
            identifier = self.entries[0][1]
        store = repository(interaction)
        column = "image" if original else "COALESCE(thumbnail,image)"
        found = await store.db.fetch(f"""SELECT e.title,e.caption,e.contributor,e.posted_on,{column} AS asset,
            CASE WHEN wp.live=1 AND wi.enabled=1 AND wi.approved_by IS NOT NULL AND wi.approved_at IS NOT NULL
                      AND wi.revoked_at IS NULL THEN wi.public_base_url END AS website
            FROM gallery_entries e LEFT JOIN gallery_website_publications wp ON wp.guild_id=e.guild_id AND wp.entry_id=e.id
            LEFT JOIN website_integrations wi ON wi.guild_id=wp.guild_id AND wi.feature='gallery'
            WHERE e.guild_id=%s AND e.id=%s AND e.removed=0 AND e.{VISIBLE_SQL} AND e.image IS NOT NULL""",
            (store.guild, identifier))
        if not found or not found[0]["asset"] or len(found[0]["asset"]) > interaction.guild.filesize_limit:
            await interaction.followup.send("This image is unavailable at the requested resolution.", ephemeral=True)
            return
        item = found[0]
        data = item["asset"]
        suffix = "png" if data.startswith(b"\x89PNG") else "jpg" if data.startswith(b"\xff\xd8") else "webp"
        self.index = next(i for i, entry in enumerate(self.entries) if entry[1] == identifier)
        self.previous_image.disabled = self.index == 0
        self.next_image.disabled = self.index + 1 == len(self.entries)
        with discord.File(BytesIO(data), f"screenshot.{suffix}") as file:
            embed = discord.Embed(title=item["title"] or "Community gallery", description=item["caption"] or "")
            embed.set_image(url=f"attachment://{file.filename}")
            embed.set_footer(text=f'{item["contributor"] or "Unknown contributor"} · {item["posted_on"] or "Date unavailable"}')
            if item["website"] and item["website"].startswith("https://"):
                embed.add_field(name="Website gallery", value=item["website"][:1024])
            await interaction.edit_original_response(content=f"Image {self.index + 1} of {len(self.entries)}", embed=embed,
                                                     attachments=[file], view=self, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Previous image", row=2)
    async def previous_image(self, interaction, button):
        await interaction.response.defer()
        await self.show(interaction, None, index=max(0, self.index - 1))

    @discord.ui.button(label="Next image", row=2)
    async def next_image(self, interaction, button):
        await interaction.response.defer()
        await self.show(interaction, None, index=min(len(self.entries) - 1, self.index + 1))

    @discord.ui.button(label="Full resolution", row=2)
    async def original(self, interaction, button):
        await interaction.response.defer()
        await self.show(interaction, self.entries[self.index][1], original=True)

    @discord.ui.button(label="Report image", row=2)
    async def report(self, interaction, button):
        from .gallery_admin import entry_form
        await entry_form(interaction, self, self.entries[self.index][1], "report")


class Gallery(app_commands.Group, name="gallery", description="Browse and manage community screenshots"):
    @app_commands.command(name="submit", description="Submit screenshots to a gallery collection.")
    async def submit(self, interaction: discord.Interaction):
        if await available(interaction):
            await interaction.response.send_modal(Submission(interaction))
        else:
            await interaction.response.send_message("Galleries are disabled here.", ephemeral=True)

    @app_commands.command(name="manage", description="Manage gallery collections and moderation.")
    async def manage(self, interaction: discord.Interaction):
        from .gallery_admin import Manager
        if await available(interaction) and await staff(interaction, "gallery"):
            await interaction.response.send_message("Gallery management", view=Manager(interaction), ephemeral=True)
        else:
            await interaction.response.send_message("Gallery staff access is required.", ephemeral=True)

    @app_commands.command(name="mine", description="Edit your captions or request screenshot removal.")
    async def mine(self, interaction: discord.Interaction):
        from .gallery_admin import list_entries
        await interaction.response.defer(ephemeral=True, thinking=True)
        await list_entries(interaction, "mine")

    @app_commands.command(name="view", description="Browse the community’s gallery images.")
    @app_commands.choices(sort=[app_commands.Choice(name=value.title(), value=value) for value in ("newest", "oldest", "random")])
    async def view(self, interaction: discord.Interaction, search: str = "", season: str = "", collection: str = "",
                   sort: str = "newest"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if season and season != "all" and not (season.isascii() and season.isdecimal() and len(season) <= 20):
            await interaction.edit_original_response(content="Use a season ID or all.")
            return
        await browse(interaction, season=season if season == "all" else int(season) if season else None,
                     collection=collection or None, sort=sort, search=search)
