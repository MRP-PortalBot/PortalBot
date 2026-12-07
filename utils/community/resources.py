"""Preview the existing Core community resources without publishing to Discord or the website."""
import io
import json
from decimal import Decimal, InvalidOperation
from hashlib import sha256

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
    @app_commands.choices(sort=[app_commands.Choice(name=name.title(), value=name)
                                for name in ("newest", "oldest", "random")])
    @app_commands.describe(season="Filter by community season ID", collection="Filter by collection title")
    async def view(self, interaction: discord.Interaction, search: str = "", season: str = "",
                   collection: str = "", sort: str = "newest"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await enabled(interaction, "gallery"):
            await interaction.edit_original_response(content="Galleries are disabled here.")
            return
        db = interaction.client.core_database
        ordering = {"newest": "e.posted_on DESC,e.id DESC", "oldest": "e.posted_on,e.id",
                    "random": "RAND()"}[sort]
        query = """SELECT e.id,e.title,e.contributor,e.posted_on FROM gallery_entries e
             LEFT JOIN gallery_collections c ON c.guild_id=e.guild_id AND c.id=e.collection_id
             WHERE e.guild_id=%s AND e.removed=0 AND e.image IS NOT NULL AND e.forum_state='published'
               AND LOCATE(%s,CONCAT_WS(' ',e.title,e.caption,e.contributor))>0"""
        parameters = [interaction.guild_id, search[:100]]
        if season:
            query += " AND CAST(c.community_season_id AS CHAR)=%s"
            parameters.append(season)
        if collection:
            query += " AND c.title=%s"
            parameters.append(collection)
        entries = await db.fetch(f"{query} ORDER BY {ordering} LIMIT 100", tuple(parameters))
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


def nearby_coordinates(value):
    if not value.strip():
        return None
    try:
        x, z = (Decimal(part.strip()) for part in value.split(","))
        if all(number.is_finite() and abs(number) <= 30000000 for number in (x, z)):
            return x.quantize(Decimal("0.0001")), z.quantize(Decimal("0.0001"))
    except (InvalidOperation, ValueError):
        pass
    raise ValueError("Enter nearby coordinates as X, Z within the world bounds.")


def marker_coordinates(row, dimension):
    x, z = row["x"], row["z"]
    y = f', {row["y"]}' if row["y"] is not None else ""
    coordinates = f'`{x:g}{y}, {z:g}`'
    if dimension == "end":
        return coordinates
    factor, label = (8, "Overworld") if dimension == "nether" else (Decimal("0.125"), "Nether")
    return f'{coordinates} · {label} `{x * factor:g}, {z * factor:g}`'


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
    @app_commands.describe(near="Find the closest markers to X, Z in this dimension",
                           season="Filter by community season ID", realm="Filter by Realm connection ID")
    async def view(self, interaction: discord.Interaction, dimension: str, search: str = "",
                   season: str = "", realm: str = "", category: str = "", owner: discord.Member | None = None,
                   near: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await enabled(interaction, "map_markers"):
            await interaction.edit_original_response(content="Map markers are disabled here.")
            return
        try:
            origin = nearby_coordinates(near)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        query = """SELECT marker_key,x,z,category,JSON_VALUE(text_lines,'$[0]') AS title,
                    JSON_VALUE(style,'$.y') AS y FROM map_markers
                    WHERE guild_id=%s AND LOWER(dimension)=%s AND state='active'
                      AND JSON_VALUE(style,'$.visibility')='public'
                      AND LOCATE(%s,CONCAT_WS(' ',marker_key,category,text_lines))>0"""
        parameters = [interaction.guild_id, dimension, search[:100]]
        for value, predicate in (
            (season, "JSON_VALUE(style,'$.season_id')=%s"),
            (realm, "JSON_VALUE(style,'$.connection_id')=%s"),
            (category, "category=%s"),
            (owner.id if owner else None, "author_id=%s"),
        ):
            if value:
                query += " AND " + predicate
                parameters.append(value)
        if origin:
            query += " ORDER BY POW(x-%s,2)+POW(z-%s,2), marker_key"
            parameters.extend(origin)
        else:
            query += " ORDER BY marker_key"
        records = await interaction.client.core_database.fetch(query + " LIMIT 30", tuple(parameters))
        lines = [f'{(row["title"] or row["marker_key"])[:70]} · {marker_coordinates(row, dimension)}' for row in records]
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
