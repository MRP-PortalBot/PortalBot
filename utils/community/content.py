"""Beta community content edits using the Phase 4 canonical tables."""
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration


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
