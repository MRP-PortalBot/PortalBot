"""Guild-scoped profile card fields, appearance and rendering."""
import asyncio
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import discord
import httpx
from PIL import Image, ImageDraw, ImageOps

from utils.core_features.__branding import resolve_branding
from utils.core_features.__common import calculate_level, get_user_rank
from utils.core_features.__guild import module_enabled
from utils.database.__database import ServerScores
from utils.database.__guild_models import CommunityCardSettings

from .__profile_logic import BACKGROUND_IMAGE_PATH, add_rounded_corners, fitted_text, load_fonts


FIELDS = {
    "avatar": "Discord avatar", "nickname": "Server nickname", "community": "Community name",
    "logo": "Community logo", "joined": "Membership date", "status": "Membership status",
    "roles": "Selected roles", "level": "Community level", "xp": "Current XP",
    "progress": "XP progress", "rank": "Community rank",
}
ARTWORK = {
    "classic": BACKGROUND_IMAGE_PATH,
    "original": Path(BACKGROUND_IMAGE_PATH).with_name("profilebackground.png"),
    "alternate": Path(BACKGROUND_IMAGE_PATH).with_name("profilebackground2.png"),
    "mosaic": Path(BACKGROUND_IMAGE_PATH).with_name("profilebackground3.png"),
}
CARD_OPTIONS = {
    "inherit_branding": "Inherit guild branding (yes / no)",
    "title": "Card title", "accent": "Accent color", "background": "Background artwork",
    "logo": "Community logo URL", "visible": "Visible fields", "ordering": "Field order",
    "roles": "Displayed roles",
}
DEFAULTS = {
    "inherit_branding": True, "title": None, "accent": None, "background": None, "logo": None,
    "visible": json.dumps(list(FIELDS)), "ordering": json.dumps(list(FIELDS)), "roles": "[]",
}
LEVEL_FIELDS = ("level", "xp", "progress", "rank")
FIELD_PROVIDERS = {}
IMAGE_LIMIT = 2 * 1024 * 1024


def card_settings(guild_id):
    return CommunityCardSettings.get_or_none(guild_id=str(guild_id)) or SimpleNamespace(**DEFAULTS)


def supported_url(value):
    if not value or len(value) > 1024:
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    return (
        url.scheme == "https" and url.netloc in {"cdn.discordapp.com", "media.discordapp.net"}
        and url.path.startswith(("/attachments/", "/icons/", "/banners/")) and not url.fragment
    )


def safe_role(guild, role):
    return (
        role is not None and role.guild.id == guild.id and not role.is_default() and not role.managed
        and not role.permissions.administrator and not role.permissions.manage_guild
        and not role.permissions.manage_roles
    )


def normalize_setting(field, value):
    if field in {"visible", "roles"}:
        allowed = FIELDS if field == "visible" else None
        if not isinstance(value, (list, tuple)):
            raise ValueError("Select values from this server's card configuration.")
        if len(value) > 25 or len(set(value)) != len(value) or (
            allowed is not None and any(key not in allowed for key in value)
        ):
            raise ValueError("Choose valid, distinct values.")
        return json.dumps(list(value))
    value = value.strip()
    if field == "inherit_branding":
        if value.casefold() not in {"yes", "no"}:
            raise ValueError("Enter yes or no.")
        return value.casefold() == "yes"
    if field == "ordering":
        keys = [key.strip().lower() for key in value.split(",")] if value else list(FIELDS)
        if len(set(keys)) != len(keys) or any(key not in FIELDS for key in keys):
            raise ValueError(f"Use distinct comma-separated field keys. Keys: {', '.join(FIELDS)}.")
        return json.dumps([*keys, *(key for key in FIELDS if key not in keys)])
    if not value:
        return None
    if field == "accent":
        if re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            return int(value[1:], 16)
        raise ValueError("Enter a hex color such as #50C878.")
    if field == "title":
        if len(value) > 64 or not value.isprintable():
            raise ValueError("Use a single-line title of up to 64 characters.")
        return value
    if field == "background" and value in ARTWORK:
        return value
    if field in {"background", "logo"} and supported_url(value):
        return value
    if field == "background":
        raise ValueError(f"Enter a Discord CDN image URL or one of: {', '.join(ARTWORK)}.")
    raise ValueError("Enter a Discord CDN image URL.")


async def download_art(client, url):
    if not supported_url(url):
        return None
    try:
        async with asyncio.timeout(4), client.stream("GET", url) as response:
            if response.status_code != 200 or not response.headers.get("content-type", "").startswith("image/"):
                return None
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16_384):
                data.extend(chunk)
                if len(data) > IMAGE_LIMIT:
                    return None
        return bytes(data)
    except (TimeoutError, httpx.HTTPError):
        return None


async def read_asset(asset):
    if asset:
        try:
            async with asyncio.timeout(4):
                return await asset.with_size(256).read()
        except (TimeoutError, discord.HTTPException, OSError):
            return None


def image_asset(data, size):
    if data:
        try:
            with Image.open(io.BytesIO(data)) as source:
                if source.width * source.height <= 8_000_000:
                    return ImageOps.fit(source.convert("RGBA"), size)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass


def community_rows(member, profile, fields, role_ids):
    guild = member.guild
    if str(guild.id) != profile.guild_id or str(member.id) != profile.player.DiscordLongID:
        raise ValueError("Community card identity must belong to this member and server.")
    joined = getattr(member, "joined_at", None)
    values = {
        "nickname": [(profile.nickname or profile.player.DiscordName, None)],
        "community": [(guild.name, None)],
        "joined": [(f"{joined:%b %d, %Y}", None)] if joined else [],
        "status": [("Active" if profile.active else "Inactive", None)],
        "roles": [
            (role.name, role.color.to_rgb() if role.color.value else None)
            for role in member.roles if str(role.id) in role_ids and safe_role(guild, role)
        ] if "roles" in fields else [],
    }
    requested = set(fields)
    for module, (keys, provider) in FIELD_PROVIDERS.items():
        selected = requested.intersection(keys)
        if selected and module_enabled(guild.id, module):
            supplied = provider(member, profile, selected)
            values.update({key: supplied[key] for key in selected if key in supplied})
    return {key: values[key] for key in fields if values.get(key)}


def register_community_fields(module, labels, provider):
    """Register rows backed by an existing guild module."""
    if module in FIELD_PROVIDERS:
        raise ValueError(f"Community fields already registered for {module}.")
    FIELDS.update(labels)
    FIELD_PROVIDERS[module] = (tuple(labels), provider)


def level_rows(member, profile, selected):
    guild_id = profile.guild_id
    score = ServerScores.get_or_none(
        (ServerScores.ServerID == guild_id) & (ServerScores.DiscordLongID == str(member.id))
    )
    if score is None or score.Score < 0:
        return {}
    level, fraction, next_score = calculate_level(score.Score)
    result = {
        "level": [(f"{level:,}", None)],
        "xp": [(f"{score.Score:,} XP", None)],
        "progress": [(f"{score.Score:,} / {next_score:,} XP · {fraction:.0%}", None)],
    }
    if "rank" in selected:
        rank = get_user_rank(guild_id, member.id)
        if rank is not None:
            result["rank"] = [(f"#{rank:,}", None)]
    return result


register_community_fields("levels", {key: FIELDS[key] for key in LEVEL_FIELDS}, level_rows)


def render_community_card(title, fields, values, *, accent, background, avatar, logo):
    width = 767
    columns = []
    icons = {"avatar": image_asset(avatar, (64, 64)), "logo": image_asset(logo, (64, 64))}
    for key in fields:
        if icon := icons.get(key):
            columns.append((FIELDS[key], "", None, icon))
        else:
            columns.extend(
                (FIELDS[key] if index == 0 else "", value, color, None)
                for index, (value, color) in enumerate(values.get(key, ()))
            )
    pairs = [columns[i:i + 2] for i in range(0, len(columns), 2)]
    row_heights = [91 if any(item[3] is not None for item in pair) else 56 for pair in pairs]
    height = max(130, 104 + sum(row_heights))
    image = image_asset(background, (width, height))
    if image is None:
        with Image.open(BACKGROUND_IMAGE_PATH) as artwork:
            image = ImageOps.fit(artwork.convert("RGBA"), (width, height))
    shade = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(shade)
    draw.rounded_rectangle((15, 15, width - 15, height - 15), radius=19, fill=(15, 21, 30, 206))
    image.alpha_composite(shade)
    draw = ImageDraw.Draw(image)
    header_font, body_font, label_font, _ = load_fonts()
    draw.text((31, 29), fitted_text(title, header_font, width - 64), font=header_font, fill="white")
    draw.line((30, 71, width - 30, 71), fill=accent, width=3)
    y = 83
    for pair, row_height in zip(pairs, row_heights, strict=True):
        for index, (label, value, color, icon) in enumerate(pair):
            x = 31 + index * 354
            if label:
                draw.text((x, y), label, font=label_font, fill=(182, 204, 202))
            if icon:
                mask = Image.new("L", icon.size)
                ImageDraw.Draw(mask).ellipse((0, 0, 63, 63), fill=255)
                image.paste(icon, (x, y + 19), mask)
                continue
            if color:
                draw.rounded_rectangle((x, y + 19, x + 7, y + 39), radius=2, fill=color)
                x += 13
            draw.text((x, y + 20), fitted_text(value, body_font, 330), font=body_font, fill="white")
        y += row_height
    output = io.BytesIO()
    add_rounded_corners(image, 25).save(output, format="PNG")
    output.seek(0)
    description = "\n".join([
        title,
        *(f"{FIELDS[key]}: {', '.join(value for value, _ in values[key])}" for key in fields if key in values),
    ])
    return discord.File(output, filename="community_profile.png", description=description[:1024])


async def generate_community_card(member, profile):
    guild = member.guild
    settings = card_settings(guild.id)
    visible = set(json.loads(settings.visible))
    ordering = json.loads(settings.ordering)
    fields = [key for key in [*ordering, *(key for key in FIELDS if key not in ordering)] if key in visible]
    values = community_rows(member, profile, fields, set(json.loads(settings.roles)))
    branding = resolve_branding(guild.id, "profile") if settings.inherit_branding else {}
    background = settings.background or branding.get("banner")
    logo = settings.logo or branding.get("thumbnail") or branding.get("author_icon")
    accent = settings.accent if settings.accent is not None else branding.get("color", 0x77CBAC)
    title = settings.title or branding.get("author_name") or "Community Profile"
    async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
        avatar_data, logo_data, art_data = await asyncio.gather(
            read_asset(member.display_avatar if "avatar" in fields else None),
            (download_art(client, logo) if "logo" in fields and supported_url(logo)
             else read_asset(guild.icon if "logo" in fields else None)),
            download_art(client, background),
        )
    if "logo" in fields and logo and not logo_data:
        logo_data = await read_asset(guild.icon)
    if not art_data and background in ARTWORK:
        art_data = ARTWORK[background].read_bytes()
    return render_community_card(
        title, fields, values, accent=((accent >> 16) & 255, (accent >> 8) & 255, accent & 255),
        background=art_data, avatar=avatar_data, logo=logo_data,
    )
