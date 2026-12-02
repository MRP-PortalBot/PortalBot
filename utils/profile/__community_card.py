"""Guild-scoped profile card fields, appearance and rendering."""
import asyncio
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import discord
import httpx
from PIL import Image, ImageDraw, ImageOps

from utils.core_features.__branding import resolve_branding
from utils.core_features.__common import calculate_level, get_user_rank
from utils.core_features.__guild import module_enabled
from utils.database.__database import LeveledRoles, ServerScores
from utils.database.__guild_models import CommunityCardSettings

from .__profile_logic import (
    BACKGROUND_IMAGE_PATH, add_rounded_corners, draw_text_with_shadow, fitted_text, load_fonts,
)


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
            if module == "levels" and "next_role" in supplied:
                values["next_role"] = supplied["next_role"]
    return {key: values[key] for key in (*fields, "next_role") if values.get(key)}


def register_community_fields(module, labels, provider):
    """Register rows backed by an existing guild module."""
    if module in FIELD_PROVIDERS:
        raise ValueError(f"Community fields already registered for {module}.")
    FIELDS.update(labels)
    FIELD_PROVIDERS[module] = (tuple(labels), provider)


@dataclass(frozen=True)
class XPProgress:
    score: int
    target: int
    fraction: float

    def __str__(self):
        return f"{self.score:,} / {self.target:,} XP · {self.fraction:.0%}"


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
        "progress": [(XPProgress(score.Score, next_score, fraction), None)],
    }
    if "rank" in selected:
        rank = get_user_rank(guild_id, member.id)
        if rank is not None:
            result["rank"] = [(f"#{rank:,}", None)]
    if "progress" in selected:
        next_roles = LeveledRoles.select().where(
            (LeveledRoles.ServerID == guild_id) & (LeveledRoles.LevelThreshold > level)
        ).order_by(LeveledRoles.LevelThreshold, LeveledRoles.id)
        for entry in next_roles:
            role_id = str(entry.RoleID)
            role = member.guild.get_role(int(role_id)) if role_id.isdecimal() else None
            if role is not None:
                result["next_role"] = [(role.name, None)]
                break
    return result


register_community_fields("levels", {key: FIELDS[key] for key in LEVEL_FIELDS}, level_rows)


def render_community_card(title, fields, values, *, accent, background, avatar, logo):
    width, left, right = 767, 16, 206
    edge = width - 16
    portrait = image_asset(avatar, (144, 144)) if "avatar" in fields else None
    badge = image_asset(logo, (44, 44)) if "logo" in fields else None
    header = [key for key in fields if key in {"nickname", "community"} and values.get(key)]
    membership = [key for key in fields if key in {"joined", "status"} and values.get(key)]
    metadata = [key for key in fields if key in {"level", "rank"} and values.get(key)]
    progress = values["progress"][0][0] if values.get("progress") else None
    next_role = values["next_role"][0][0] if progress and values.get("next_role") else None
    xp = values["xp"][0][0] if values.get("xp") else None
    detail_fields = [key for key in fields if key not in {
        "avatar", "logo", "nickname", "community", "joined", "status", *LEVEL_FIELDS,
    } and values.get(key)]
    details = [(FIELDS[key] if index == 0 else "", str(value), color)
               for key in detail_fields for index, (value, color) in enumerate(values[key])]

    sidebar_height = (155 if portrait else 0) + 44 * len(membership)
    if not sidebar_height:
        right = left
    header_height = 114 if len(header) == 2 else 91 if header else 66
    stats_height = (64 + (22 if next_role else 0)) if progress else (44 if xp else 0)
    details_y = 16 + header_height + (stats_height + 8 if stats_height else 0) + 8
    details_height = 20 + ((len(details) + 1) // 2) * 43 if details else 0
    height = max(16 + sidebar_height + 16, details_y + details_height + 16)
    image = image_asset(background, (width, height))
    if image is None:
        with Image.open(BACKGROUND_IMAGE_PATH) as artwork:
            image = ImageOps.fit(artwork.convert("RGBA"), (width, height))
    draw = ImageDraw.Draw(image)
    title_font, body_font, small_font, _ = load_fonts()
    panel = (33, 18, 43, 255)
    secondary = (49, 24, 59, 255)
    muted = (228, 212, 229)
    white = (255, 255, 255)

    if sidebar_height:
        draw.rounded_rectangle((left, 16, right - 9, height - 16), radius=20, fill=panel)
        y = 25
        if portrait:
            mask = Image.new("L", portrait.size)
            ImageDraw.Draw(mask).ellipse((0, 0, 143, 143), fill=255)
            image.paste(portrait, (left + 18, y), mask)
            y += 155
        for key in membership:
            draw.text((left + 13, y), FIELDS[key], font=small_font, fill=muted)
            value = fitted_text(str(values[key][0][0]), body_font, right - left - 37)
            draw_text_with_shadow(draw, left + 13, y + 18, value, body_font)
            y += 44

    draw.rounded_rectangle((right, 16, edge, 16 + header_height), radius=18, fill=panel)
    x = right + 13
    y = 24
    logo_y = 66 if metadata and header_height >= 100 else 22
    reserve_logo_column = badge is not None and logo_y == 22
    reserved = (118 if metadata else 0) + (58 if reserve_logo_column else 0)
    text_width = edge - x - 13 - reserved
    card_title = fitted_text(title, small_font, text_width)
    draw.text((x, y), card_title, font=small_font, fill=muted)
    y += 21
    for key in header:
        font = title_font if key == "nickname" else body_font
        line = fitted_text(str(values[key][0][0]), font, text_width)
        draw_text_with_shadow(draw, x, y, line, font)
        y += 41 if key == "nickname" else 25
    draw.line((x, 16 + header_height - 8, edge - 13, 16 + header_height - 8), fill=accent, width=2)
    if metadata:
        for index, key in enumerate(metadata):
            prefix = "Level" if key == "level" else "Rank"
            line = fitted_text(f"{prefix} {values[key][0][0]}", small_font, 104)
            draw.text((edge - 13 - small_font.getlength(line), 24 + index * 20), line, font=small_font, fill=white)
    if badge:
        logo_x = edge - 57 if not metadata or logo_y == 66 else edge - 175
        image.paste(badge, (logo_x, logo_y), badge)

    if stats_height:
        y = 16 + header_height + 8
        draw.rounded_rectangle((right, y, edge, y + stats_height), radius=17, fill=secondary)
        if progress:
            bar = (x, y + 9, edge - 13, y + 35)
            draw.rounded_rectangle(bar, radius=13, fill=(14, 11, 17))
            fill_width = round((bar[2] - bar[0]) * max(0, min(1, progress.fraction)))
            if fill_width:
                draw.rounded_rectangle((bar[0], bar[1], bar[0] + fill_width, bar[3]),
                                       radius=min(13, fill_width // 2), fill=accent)
            score = f"{progress.score:,} / {progress.target:,}" if xp else f"{progress.fraction:.0%}"
            score_width = body_font.getlength(score)
            score_x = (bar[0] + bar[2] - score_width) / 2
            draw.rounded_rectangle((score_x - 7, y + 11, score_x + score_width + 7, y + 33),
                                   radius=6, fill=(20, 13, 23))
            draw_text_with_shadow(draw, score_x, y + 10, score, body_font)
            draw.text((x, y + 40), "Server Score" if xp else "XP Progress", font=small_font, fill=muted)
            if next_role:
                label = fitted_text(f"Next Role: {next_role}", small_font, edge - x - 25)
                draw.text((x, y + 61), label, font=small_font, fill=white)
        else:
            draw_text_with_shadow(draw, x, y + 10, str(xp), body_font)

    if details:
        draw.rounded_rectangle((right, details_y, edge, details_y + details_height), radius=18, fill=panel)
        cell_width = (edge - right - 26) // 2
        for index, (label, value, color) in enumerate(details):
            col_x = x + (index % 2) * cell_width
            row_y = details_y + 10 + (index // 2) * 43
            if label:
                draw.text((col_x, row_y), label, font=small_font, fill=muted)
            if color:
                draw.rounded_rectangle((col_x, row_y + 20, col_x + 6, row_y + 35), radius=2, fill=color)
                col_x += 12
            draw_text_with_shadow(draw, col_x, row_y + 17, fitted_text(value, body_font, cell_width - 22), body_font)

    output = io.BytesIO()
    add_rounded_corners(image, 25).save(output, format="PNG")
    output.seek(0)
    description = [title]
    for key in fields:
        if values.get(key):
            text = (f"{progress.fraction:.0%}" if key == "progress" and not xp else
                    ", ".join(str(value) for value, _ in values[key]))
            description.append(f"{FIELDS[key]}: {text}")
    if next_role:
        description.append(f"Next role: {next_role}")
    return discord.File(output, filename="community_profile.png", description="\n".join(description)[:1024])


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
