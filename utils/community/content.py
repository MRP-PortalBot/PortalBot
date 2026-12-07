"""Beta community content edits using the Phase 4 canonical tables."""
import asyncio
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4

import discord
from PIL import Image, ImageOps, UnidentifiedImageError

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, ScopedAdminView


async def staff(interaction, module):
    if interaction.guild_id not in BETA_TEST_CHANNELS:
        return False
    if interaction.permissions.administrator:
        return True
    return await CoreConfiguration(interaction.client.core_database).delegated_role(
        interaction.guild_id, module, [role.id for role in interaction.user.roles if not role.managed])


def lock_module(conn, guild, module):
    if not rows(conn, """SELECT g.guild_id FROM guilds g
        JOIN guild_preferences p ON p.guild_id=g.guild_id AND p.setup_step>=6
        JOIN guild_modules m ON m.guild_id=g.guild_id AND m.enabled=1
        WHERE g.guild_id=%s AND m.module=%s FOR UPDATE""", (guild, module)):
        raise ValueError("This module is disabled.")


def audit(conn, guild, actor, module, action, key):
    rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
        VALUES(%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""", (guild, actor, module, action, str(key)))


class ResourceModal(discord.ui.Modal):
    def __init__(self, interaction, kind, *, source=None):
        super().__init__(title="Gallery submission" if kind == "gallery" else "Location marker")
        self.guild, self.actor, self.kind = interaction.guild_id, interaction.user.id, kind
        self.name = discord.ui.TextInput(label="Name", max_length=100)
        self.description = discord.ui.TextInput(label="Description", max_length=1000, required=False,
                                               style=discord.TextStyle.paragraph)
        self.add_item(self.name)
        self.add_item(self.description)
        self.source = source
        if kind == "gallery" and source is None:
            self.images = discord.ui.FileUpload(min_values=1, max_values=3)
            self.add_item(discord.ui.Label(text="Screenshots", component=self.images))
        if kind == "map_markers":
            self.dimension = discord.ui.TextInput(label="Dimension", max_length=10, default="overworld")
            self.coordinates = discord.ui.TextInput(label="X, Y, Z", max_length=80)
            self.category = discord.ui.TextInput(label="Category", max_length=64)
            for item in (self.dimension, self.coordinates, self.category):
                self.add_item(item)

    async def on_submit(self, interaction):
        if ((interaction.guild_id, interaction.user.id) != (self.guild, self.actor)
                or not await interaction.client.core_module_enabled(self.guild, self.kind)):
            await interaction.response.send_message("This submission is unavailable.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.kind == "gallery":
                await self.gallery_preview(interaction)
            else:
                await self.marker_preview(interaction)
        except (discord.HTTPException, ValueError, TimeoutError) as error:
            await interaction.edit_original_response(content=str(error)[:1000], view=None)

    async def gallery_preview(self, interaction):
        images = self.source.attachments if self.source else self.images.values
        if not 1 <= len(images) <= 3 or any(not 0 < item.size <= 3 * 1024 * 1024 for item in images):
            raise ValueError("Choose 1–3 still PNG, JPEG, or WebP screenshots, up to 3 MiB each.")
        assets = []
        for item in images:
            async with asyncio.timeout(8):
                original = await item.read()
            assets.append(await asyncio.to_thread(prepare_image, original))
        if len({asset[0] for asset in assets}) != len(assets):
            raise ValueError("The same screenshot appears more than once.")
        db = interaction.client.core_database
        collections = await db.fetch("""SELECT c.id,c.title FROM gallery_collections c
            LEFT JOIN community_seasons s ON s.guild_id=c.guild_id AND s.id=c.community_season_id
            WHERE c.guild_id=%s AND (s.status='active' OR c.default_collection_key=1)
            ORDER BY s.status='active' DESC,c.id LIMIT 1""", (self.guild,))
        if not collections:
            raise ValueError("There is no active or default gallery collection.")
        collection = collections[0]
        author = self.source.author if self.source else interaction.user
        if author.id != self.actor:
            raise ValueError("Submit only your own screenshots.")
        async def submit(confirmed):
            await confirmed.response.defer()
            def save(conn):
                lock_module(conn, self.guild, self.kind)
                valid = rows(conn, """SELECT c.id FROM gallery_collections c
                    LEFT JOIN community_seasons s ON s.guild_id=c.guild_id AND s.id=c.community_season_id
                    WHERE c.guild_id=%s AND c.id=%s AND (s.status='active' OR c.default_collection_key=1)""",
                    (self.guild, collection["id"]))
                if not valid:
                    raise ValueError("The gallery collection changed. Open the submission again.")
                for digest, original, width, height, thumbnail, tw, th in assets:
                    if rows(conn, "SELECT id FROM gallery_entries WHERE guild_id=%s AND digest=%s", (self.guild, digest)):
                        raise ValueError("A copy of that screenshot is already recorded.")
                    public = uuid4().hex
                    rows(conn, """INSERT INTO gallery_entries(guild_id,collection_id,public_id,source_key,digest,contributor,
                        author_id,title,caption,posted_on,image,thumbnail,width,height,thumbnail_width,thumbnail_height,forum_state)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_DATE(),%s,%s,%s,%s,%s,%s,'pending_review')""",
                        (self.guild, collection["id"], public, f"beta:{public}", digest, author.display_name[:255], author.id,
                         self.name.value, self.description.value, original, thumbnail, width, height, tw, th))
                    audit(conn, self.guild, self.actor, self.kind, "submit", public)
            await db.transaction(save)
            await confirmed.edit_original_response(content="Screenshots submitted for staff review.", view=None)
        await interaction.edit_original_response(content=f"Submit {len(assets)} images to {collection['title'] or 'the active collection'}?",
                                                 view=MemberConfirmation(interaction, self.kind, submit))

    async def marker_preview(self, interaction):
        dimension = self.dimension.value.strip().lower()
        category = self.category.value.strip()
        if not category or dimension not in {"overworld", "nether", "end"}:
            raise ValueError("Enter a category and choose Overworld, Nether, or End.")
        try:
            x, y, z = [Decimal(value.strip()) for value in self.coordinates.value.split(",")]
            if any(not number.is_finite() for number in (x,y,z)) or max(abs(x),abs(z)) > 30000000 or abs(y) > 4096:
                raise ValueError
            x,y,z = (number.quantize(Decimal("0.0001")) for number in (x,y,z))
        except (InvalidOperation, ValueError):
            raise ValueError("Enter valid X, Y, Z coordinates within the supported world bounds.") from None
        db = interaction.client.core_database
        args = (self.guild,)
        scope = """SELECT s.id AS season_id,c.id AS connection_id FROM community_seasons s
            JOIN season_realms sr ON sr.guild_id=s.guild_id AND sr.season_id=s.id
            JOIN realm_connections c ON c.guild_id=sr.guild_id AND c.id=sr.connection_id
            WHERE s.guild_id=%s AND s.status='active' AND JSON_VALUE(c.settings,'$.is_default')=1"""
        found = await db.fetch(scope,args)
        if len(found) != 1:
            raise ValueError("Set a default Realm for the active season first.")
        binding = found[0]
        name, description = self.name.value, self.description.value
        details = json.dumps({"visibility":"private","season_id":binding["season_id"],"connection_id":binding["connection_id"],"y":str(y)})
        async def submit(confirmed):
            await confirmed.response.defer()
            def save(conn):
                lock_module(conn, self.guild, self.kind)
                if rows(conn, scope, args) != found:
                    raise ValueError("The active season or default Realm changed.")
                key = uuid4().hex
                rows(conn, """INSERT INTO map_markers(guild_id,dimension,marker_key,x,z,category,style,text_lines,author_id,submitted_at,state)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),'pending_review')""",
                     (self.guild, dimension, key, x, z, category, details, json.dumps([name,description]), self.actor))
                audit(conn, self.guild, self.actor, self.kind, "submit", key)
            await db.transaction(save)
            await confirmed.edit_original_response(content="Private marker saved for staff review.", view=None)
        await interaction.edit_original_response(content=f"Save {name} at X {x:g}, Y {y:g}, Z {z:g} ({dimension})?",
            view=MemberConfirmation(interaction, self.kind, submit), allowed_mentions=discord.AllowedMentions.none())


class MemberConfirmation(ConfirmOperation):
    def __init__(self, interaction, module, callback):
        super().__init__(interaction, callback)
        self.module = module

    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and await interaction.client.core_module_enabled(self.guild_id, self.module)):
            return True
        await interaction.response.send_message("This submission is unavailable.", ephemeral=True)
        return False


def prepare_image(data):
    if not 0 < len(data) <= 3 * 1024 * 1024:
        raise ValueError("The image exceeds the upload limit.")
    try:
        with Image.open(BytesIO(data), formats=("PNG","JPEG","WEBP")) as source:
            if source.width * source.height > 32_000_000 or getattr(source, "is_animated", False):
                raise ValueError("Choose a still screenshot within the pixel limit.")
            source.verify()
        with Image.open(BytesIO(data), formats=("PNG","JPEG","WEBP")) as source:
            pixels = ImageOps.exif_transpose(source).convert("RGBA")
            width, height = pixels.size
            pixels.thumbnail((520,520))
            output = BytesIO()
            pixels.save(output, format="WEBP", quality=78)
            return sha256(data).digest(), data, width, height, output.getvalue(), pixels.width, pixels.height
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Choose a valid PNG, JPEG, or WebP screenshot.") from error

class ContentAdmin(ScopedAdminView):
    def __init__(self, interaction, module):
        super().__init__(interaction)
        self.module = module

    async def interaction_check(self, interaction):
        if ((interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor)
                and await staff(interaction, self.module)):
            return True
        await interaction.response.send_message("Community staff access is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Review pending submissions")
    async def queue(self, interaction, button):
        from utils.minecraft.admin import PagedSelection

        await interaction.response.defer(ephemeral=True)
        db = interaction.client.core_database
        if self.module == "gallery":
            query = """SELECT id,title AS label FROM gallery_entries WHERE guild_id=%s
                AND forum_state='pending_review' AND removed=0 ORDER BY id LIMIT 100"""
        else:
            query = """SELECT id,JSON_VALUE(text_lines,'$[0]') AS label FROM map_markers
                WHERE guild_id=%s AND state='pending_review' ORDER BY id LIMIT 100"""
        found = await db.fetch(query, (self.guild_id,))
        if not found:
            await interaction.edit_original_response(content="No submissions are awaiting review.")
            return

        parent = self
        class StaffMenu(PagedSelection):
            async def interaction_check(self, clicked):
                return await parent.interaction_check(clicked)

        async def choose(clicked, record):
            view = discord.ui.View(timeout=180)
            for publish in (True, False):
                button = discord.ui.Button(label="Publish in Discord" if publish else "Decline")
                async def decide(confirmed, publish=publish):
                    if not await self.interaction_check(confirmed):
                        return
                    await confirmed.response.defer()
                    def save(conn):
                        lock_module(conn, self.guild_id, self.module)
                        if self.module == "gallery":
                            sql = """UPDATE gallery_entries SET forum_state=%s WHERE guild_id=%s
                                AND id=%s AND forum_state='pending_review' AND removed=0"""
                        else:
                            sql = """UPDATE map_markers SET state=%s,
                                style=JSON_SET(style,'$.visibility',%s)
                                WHERE guild_id=%s AND id=%s AND state='pending_review'"""
                        if self.module == "gallery":
                            args = ("published" if publish else "declined", self.guild_id, record["id"])
                        else:
                            args = ("active" if publish else "declined", "public" if publish else "private",
                                    self.guild_id, record["id"])
                        with conn.cursor() as cursor:
                            cursor.execute(sql, args)
                            if cursor.rowcount != 1:
                                raise ValueError("This submission has already been reviewed.")
                        audit(conn, self.guild_id, self.actor, self.module, "publish" if publish else "decline", record["id"])
                    try:
                        await db.transaction(save)
                    except ValueError as error:
                        await confirmed.edit_original_response(content=str(error), view=None)
                        return
                    await confirmed.edit_original_response(content="Submission reviewed.", view=None, embed=None, attachments=[])
                button.callback = decide
                view.add_item(button)
            if self.module == "gallery":
                images = await db.fetch("""SELECT thumbnail,caption,contributor FROM gallery_entries
                    WHERE guild_id=%s AND id=%s AND forum_state='pending_review' AND removed=0""",
                    (self.guild_id, record["id"]))
                if images and images[0]["thumbnail"]:
                    asset = discord.File(BytesIO(images[0]["thumbnail"]), "review.webp")
                    try:
                        await clicked.response.edit_message(content=f'Review {record["label"] or "submission"} · {images[0]["contributor"]}',
                            attachments=[asset], view=view, allowed_mentions=discord.AllowedMentions.none())
                    finally:
                        asset.close()
                    return
            await clicked.response.edit_message(content=f'Review {record["label"] or "submission"}.',
                                                view=view, allowed_mentions=discord.AllowedMentions.none())
        await interaction.edit_original_response(content="Choose a submission to review.", view=StaffMenu(
            interaction, [(row["label"] or f'#{row["id"]}', row) for row in found], choose))
