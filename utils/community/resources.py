"""Preview the existing Core community resources without publishing to Discord or the website."""
import io
import json

import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS
from utils.minecraft.admin import PagedSelection
from .content import ContentAdmin, ResourceModal, staff


async def enabled(interaction, module):
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and await interaction.client.core_module_enabled(interaction.guild_id, module))


class ResourceSelection(PagedSelection):
    def __init__(self, interaction, module, entries, callback):
        super().__init__(interaction, entries, callback)
        self.module = module

    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and await enabled(interaction, self.module)):
            return True
        await interaction.response.send_message("This community menu is unavailable.", ephemeral=True)
        return False


async def guide_visible(interaction, visibility):
    return visibility in ("public", "members") or visibility == "staff" and await staff(interaction, "guides")


class GuidePages(ResourceSelection):
    def __init__(self, interaction, selected, entries, action):
        super().__init__(interaction, "guides", entries, action)
        self.selected = selected
        self.acknowledge.disabled = json.loads(selected["content"]).get("completion") != "guide"

    async def current(self, interaction):
        rows = await interaction.client.core_database.fetch("""SELECT content FROM community_guides
            WHERE guild_id=%s AND guide_key=%s AND version=%s AND active_key=1""",
            (self.guild_id, self.selected["guide_key"], self.selected["version"]))
        return json.loads(rows[0]["content"]) if rows else None

    @discord.ui.button(label="Acknowledge guide", row=2)
    async def acknowledge(self, interaction, button):
        from utils.database.core_beta import rows
        from .content import audit, lock_module

        data = await self.current(interaction)
        if not data or not await guide_visible(interaction, data["visibility"]) or data.get("completion") != "guide":
            await interaction.response.send_message("This guide version is no longer available.", ephemeral=True)
            return
        await interaction.response.defer()
        key, version = self.selected["guide_key"], self.selected["version"]
        actor = interaction.user.id
        def operation(conn):
            lock_module(conn, self.guild_id, "guides")
            found = rows(conn, """SELECT 1 FROM community_guides WHERE guild_id=%s AND guide_key=%s
                AND version=%s AND active_key=1 FOR UPDATE""", (self.guild_id, key, version))
            if not found:
                raise ValueError("The guide version changed.")
            source = f"beta:{key}:{version}:{actor}"
            with conn.cursor() as cursor:
                cursor.execute("""INSERT IGNORE INTO guide_acknowledgements(guild_id,guide_key,guide_version,discord_id,
                    display_name,outcome,submitted_at,source_key) VALUES(%s,%s,%s,%s,%s,'acknowledged',UTC_TIMESTAMP(6),%s)""",
                    (self.guild_id, key, version, actor, interaction.user.display_name[:255], source))
                if cursor.rowcount:
                    audit(conn, self.guild_id, actor, "guides", "acknowledge", f"{key}:{version}")
        try:
            await interaction.client.core_database.transaction(operation)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send("Acknowledgment recorded for this guide version.", ephemeral=True)


@app_commands.guild_only()
async def guide(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if not await enabled(interaction, "guides"):
        await interaction.edit_original_response(content="Guides are disabled here.")
        return
    records = await interaction.client.core_database.fetch("""SELECT guide_key,title,content,version
        FROM community_guides WHERE guild_id=%s AND active_key=1
          AND JSON_VALUE(content,'$.visibility') IN ('public','members','staff') LIMIT 100""", (interaction.guild_id,))
    eligible = [row for row in records if await guide_visible(interaction, json.loads(row["content"])["visibility"])]
    if not eligible:
        await interaction.edit_original_response(content="This community has no guides available to you.")
        return

    async def choose(clicked, selected):
        data = json.loads(selected["content"])
        pages = data.get("pages") or []
        entries = [(page["title"], (page["title"], page["text"])) for page in pages
                   if isinstance(page, dict) and isinstance(page.get("title"), str) and isinstance(page.get("text"), str)]
        if not entries:
            await clicked.response.edit_message(content="This guide has no readable pages.", view=None)
            return

        async def show(page_click, page):
            live = await view.current(page_click)
            if not live or not await guide_visible(page_click, live["visibility"]):
                await page_click.response.send_message("This guide version is no longer available.", ephemeral=True)
                return
            await page_click.response.edit_message(embed=discord.Embed(title=page[0][:256], description=page[1][:4000]),
                                                   allowed_mentions=discord.AllowedMentions.none())
        view = GuidePages(clicked, selected, entries, show)
        await clicked.response.edit_message(content=selected["title"] or "Choose a page.", view=view)
    await interaction.edit_original_response(content="Choose a community guide.", view=ResourceSelection(
        interaction, "guides", [(row["title"] or row["guide_key"], row) for row in eligible], choose))


class Gallery(app_commands.Group, name="gallery", description="Browse the community gallery"):
    @app_commands.command(name="submit", description="Submit screenshots to the active gallery collection.")
    async def submit(self, interaction: discord.Interaction):
        if await enabled(interaction, "gallery"):
            await interaction.response.send_modal(ResourceModal(interaction, "gallery"))
        else:
            await interaction.response.send_message("Galleries are disabled here.", ephemeral=True)

    @app_commands.command(name="manage", description="Review community gallery submissions.")
    async def manage(self, interaction: discord.Interaction):
        if await enabled(interaction, "gallery") and await staff(interaction, "gallery"):
            await interaction.response.send_message("Gallery moderation", view=ContentAdmin(interaction, "gallery"), ephemeral=True)
        else:
            await interaction.response.send_message("Gallery staff access is required.", ephemeral=True)

    @app_commands.command(name="view", description="Browse the community’s gallery images.")
    async def view(self, interaction: discord.Interaction, search: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await enabled(interaction, "gallery"):
            await interaction.edit_original_response(content="Galleries are disabled here.")
            return
        db = interaction.client.core_database
        entries = await db.fetch("""SELECT id,title,contributor,posted_on FROM gallery_entries
             WHERE guild_id=%s AND removed=0 AND image IS NOT NULL AND forum_state='published'
               AND LOCATE(%s,CONCAT_WS(' ',title,caption,contributor))>0
             ORDER BY posted_on DESC,id DESC LIMIT 100""", (interaction.guild_id, search[:100]))
        if not entries:
            await interaction.edit_original_response(content="No matching published images.")
            return

        async def show(clicked, selected):
            rows = await db.fetch("""SELECT image,thumbnail,caption,title,contributor,posted_on FROM gallery_entries
               WHERE guild_id=%s AND id=%s AND removed=0 AND forum_state='published'""",
                (clicked.guild_id, selected["id"]))
            if not rows or not rows[0]["image"]:
                await clicked.response.send_message("That image is no longer available.", ephemeral=True)
                return
            row = rows[0]
            image = row["image"] if len(row["image"]) <= clicked.guild.filesize_limit else row["thumbnail"]
            if not image or len(image) > clicked.guild.filesize_limit:
                await clicked.response.send_message("The image is too large to send here.", ephemeral=True)
                return
            suffix = "png" if image.startswith(b"\x89PNG") else "jpg" if image.startswith(b"\xff\xd8") else "webp"
            filename = f"gallery.{suffix}"
            file = discord.File(io.BytesIO(image), filename)
            try:
                embed = discord.Embed(title=row["title"] or "Community gallery", description=(row["caption"] or "")[:4000])
                embed.set_image(url=f"attachment://{filename}")
                embed.set_footer(text=f'{row["contributor"] or "Unknown contributor"} · {row["posted_on"] or "Date unavailable"}')
                await clicked.response.edit_message(embed=embed, attachments=[file], allowed_mentions=discord.AllowedMentions.none())
            finally:
                file.close()
        await interaction.edit_original_response(content="Choose an image.", view=ResourceSelection(interaction, "gallery",
            [(row["title"] or row["contributor"] or f'Image {row["id"]}', row) for row in entries], show))


class CommunityMap(app_commands.Group, name="map", description="Browse community map markers"):
    @app_commands.command(name="submit", description="Submit a marker for the active season and default Realm.")
    async def submit(self, interaction: discord.Interaction):
        if await enabled(interaction, "map_markers"):
            await interaction.response.send_modal(ResourceModal(interaction, "map_markers"))
        else:
            await interaction.response.send_message("Map markers are disabled here.", ephemeral=True)

    @app_commands.command(name="mine", description="List your own markers and their review status.")
    async def mine(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await enabled(interaction, "map_markers"):
            await interaction.edit_original_response(content="Map markers are disabled here.")
            return
        records = await interaction.client.core_database.fetch("""SELECT JSON_VALUE(text_lines,'$[0]') AS title,state,x,z
            FROM map_markers WHERE guild_id=%s AND author_id=%s ORDER BY id DESC LIMIT 25""",
            (interaction.guild_id, interaction.user.id))
        lines = [f'{row["title"] or "Marker"} · {row["state"]} · X {row["x"]:g}, Z {row["z"]:g}' for row in records]
        await interaction.edit_original_response(content="\n".join(lines)[:1900] or "You have no markers.",
                                                 allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="view", description="List published markers and their coordinates.")
    @app_commands.choices(dimension=[app_commands.Choice(name=name.title(), value=name) for name in ("overworld", "nether", "end")])
    async def view(self, interaction: discord.Interaction, dimension: str, search: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await enabled(interaction, "map_markers"):
            await interaction.edit_original_response(content="Map markers are disabled here.")
            return
        records = await interaction.client.core_database.fetch("""SELECT marker_key,x,z,category,JSON_VALUE(text_lines,'$[0]') AS title FROM map_markers
            WHERE guild_id=%s AND LOWER(dimension)=%s AND state='active'
              AND JSON_VALUE(style,'$.visibility')='public'
              AND LOCATE(%s,CONCAT_WS(' ',marker_key,category,text_lines))>0
            ORDER BY marker_key LIMIT 30""", (interaction.guild_id, dimension, search[:100]))
        lines = [f'{(row["title"] or row["marker_key"])[:70]} · X {row["x"]:g}, Z {row["z"]:g}' for row in records]
        await interaction.edit_original_response(embed=discord.Embed(title=f"{dimension.title()} markers",
             description="\n".join(lines)[:4000] or "No matching public markers."), allowed_mentions=discord.AllowedMentions.none())


async def website_integration_status(interaction):
    from utils.database.core_configuration import CoreConfiguration
    from utils.minecraft.admin import ScopedAdminView
    from .website import WebsiteIntegration

    database = interaction.client.core_database
    permits = CoreConfiguration(database)
    service = WebsiteIntegration(database, interaction.guild_id)
    records = await service.approved_features()
    if not records and await permits.permit_tier(interaction.user.id) < 3:
        await interaction.edit_original_response(content="Website integration requires platform approval.")
        return

    class PreviewTools(ScopedAdminView):
        def __init__(self, source):
            super().__init__(source)
            choice = discord.ui.Select(placeholder="Choose authorized feature to preview",
                options=[discord.SelectOption(label=key.replace("_", " ").title(), value=key) for key in records])
            async def select(clicked):
                await clicked.response.defer(ephemeral=True, thinking=True)
                try:
                    payload = await service.preview(choice.values[0])
                except PermissionError as error:
                    await clicked.edit_original_response(content=str(error))
                    return
                file = discord.File(io.BytesIO(json.dumps(payload, default=str, indent=2).encode()), "website-preview.json")
                try:
                    await clicked.edit_original_response(content="Preview only.", attachments=[file])
                finally:
                    file.close()
            choice.callback = select
            self.add_item(choice)

    lines = [f"{key.replace('_', ' ').title()} · {'Authorized' if row['enabled'] else 'Paused'}"
             for key, row in records.items()]
    embed = discord.Embed(title="Website Integration", description="\n".join(lines) or "No active website approvals.")
    embed.set_footer(text="Beta publication requires a separately approved test website and credentials.")
    await interaction.edit_original_response(embed=embed, view=PreviewTools(interaction) if records else None)
