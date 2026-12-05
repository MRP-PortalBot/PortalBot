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
from utils.database.__database import LeveledRoles, RealmCheckIn, ServerScores
from utils.database.__guild_models import CommunityCardSettings

from .__profile_service import association
from .__profile_logic import (
    BACKGROUND_IMAGE_PATH, XBOX_LOGO_PATH, add_rounded_corners, draw_text_with_shadow, fitted_text, load_fonts,
)


FIELDS = {
    "avatar": "Discord avatar", "nickname": "Server nickname", "community": "Community name",
    "logo": "Community logo", "joined": "Membership date", "status": "Membership status",
    "roles": "Selected roles", "level": "Community level", "xp": "Current XP",
    "progress": "XP progress", "rank": "Community rank",
    "realm_playtime": "Minecraft playtime", "realm_rank": "Minecraft rank",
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
    "visible": json.dumps([key for key in FIELDS if not key.startswith("realm_")]),
    "ordering": json.dumps(list(FIELDS)), "roles": "[]",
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


def community_rows(member, profile, fields, role_ids, *, core_score=None, core_rewards=(), use_core=False):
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
    if use_core:
        if core_score and core_score["xp"] >= 0:
            xp = core_score["xp"]
            level, fraction, target = calculate_level(xp)
            values.update(level=[(f"{level:,}", None)], xp=[(f"{xp:,} XP", None)],
                          rank=[(f"#{core_score['rank']:,}", None)],
                          progress=[(XPProgress(xp, target, fraction), None)])
            rewards = [(row, role) for row in core_rewards
                       if (role := guild.get_role(row["role_id"])) is not None and safe_role(guild, role)]
            if "roles" in fields:
                owned = {role.id for role in member.roles}
                displayed = set(role_ids)
                for _, role in rewards:
                    if role.id in owned and str(role.id) not in displayed:
                        values["roles"].append((role.name, role.color.to_rgb() if role.color.value else None))
                        displayed.add(str(role.id))
                earned = next(((row, role) for row, role in reversed(rewards) if row["xp"] <= xp), None)
                if earned and earned[1].id not in owned:
                    row, role = earned
                    values["roles"].append((f'Earned: {row["role_name"] or role.name}', None))
            if "progress" in fields:
                upcoming = next(((row, role) for row, role in rewards if row["xp"] > xp), None)
                if upcoming:
                    row, role = upcoming
                    values["next_role"] = [(row["role_name"] or role.name, None)]
        return {key: values[key] for key in (*fields, "next_role") if values.get(key)}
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


def last_manual_checkin(guild_id, member_id):
    return RealmCheckIn.select(RealmCheckIn.checked_in_at).where(
        (RealmCheckIn.guild_id == str(guild_id))
        & (RealmCheckIn.checked_in_by_id == str(member_id))
        & RealmCheckIn.method.in_(("reaction", "slash"))
    ).order_by(RealmCheckIn.checked_in_at.desc()).first()


def render_community_card(
    title, fields, values, *, accent, background, avatar, logo, gamertag="", verified=False, checkin=None,
):
    width, height = 767, 345
    left, right = 16, 206
    edge = width - 30  # Leave the default portal's dark right border exposed.
    portrait = image_asset(avatar, (144, 144)) if "avatar" in fields else None
    badge = image_asset(logo, (26, 26)) if "logo" in fields else None
    community_name = values["community"][0][0] if values.get("community") else ""
    nickname = values["nickname"][0][0] if values.get("nickname") else ""
    branding_height = 38 if badge or community_name else 0
    header_y = 16 + branding_height + (7 if branding_height else 0)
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

    sidebar_height = (155 if portrait else 0) + 44 * (len(membership) + (checkin is not None))
    if not sidebar_height:
        right = left
    header_height = max(
        18 + (19 if title else 0) + (41 if nickname else 0) + (25 if gamertag else 0),
        54 if metadata else 38,
    )
    stats_height = 64 if progress else 44 if xp else 0
    stats_y = header_y + header_height + 8
    details_y = stats_y + (stats_height + 8 if stats_height else 0)
    max_details = max(0, (height - 16 - details_y - 12) // 38) * 2
    total_details = len(details)
    if len(details) > max_details and max_details:
        details = [*details[:max_details - 1], ("", f"+{total_details - max_details + 1} more", None)]
    details = details[:max_details]
    details_height = 12 + ((len(details) + 1) // 2) * 38 if details else 0
    image = image_asset(background, (width, height))
    if image is None:
        with Image.open(BACKGROUND_IMAGE_PATH) as artwork:
            image = ImageOps.fit(artwork.convert("RGBA"), (width, height))
    overlay = Image.new("RGBA", image.size)
    backing = ImageDraw.Draw(overlay)
    title_font, body_font, small_font, _ = load_fonts()
    panel = (19, 9, 25, 128)
    secondary = (25, 12, 32, 128)
    muted = (228, 212, 229)
    white = (255, 255, 255)
    # The default artwork's obsidian strip is 196 pixels wide.
    sidebar_left, sidebar_right = 10, 186

    if sidebar_height:
        backing.rounded_rectangle((sidebar_left, 16, sidebar_right, height - 16), radius=20, fill=panel)
    if branding_height:
        backing.rounded_rectangle((right, 16, edge, 16 + branding_height), radius=13, fill=panel)
    backing.rounded_rectangle((right, header_y, edge, header_y + header_height), radius=16, fill=panel)
    if stats_height:
        backing.rounded_rectangle((right, stats_y, edge, stats_y + stats_height), radius=17, fill=secondary)
    if details:
        backing.rounded_rectangle((right, details_y, edge, details_y + details_height), radius=18, fill=panel)
    image.alpha_composite(overlay)
    draw = ImageDraw.Draw(image)

    if sidebar_height:
        y = 25
        if portrait:
            mask = Image.new("L", portrait.size)
            ImageDraw.Draw(mask).ellipse((0, 0, 143, 143), fill=255)
            avatar_x = (sidebar_left + sidebar_right - portrait.width) // 2
            image.paste(portrait, (avatar_x, y), mask)
            y += 155
        fields_on_left = [(FIELDS[key], str(values[key][0][0])) for key in membership]
        if checkin is not None:
            fields_on_left.append(("Last Check-in:", checkin))
        for label, value in fields_on_left:
            draw_text_with_shadow(draw, sidebar_left + 13, y, label, small_font)
            value = fitted_text(value, body_font, sidebar_right - sidebar_left - 26)
            draw_text_with_shadow(draw, sidebar_left + 13, y + 18, value, body_font)
            y += 44

    x = right + 13
    if branding_height:
        brand_x = x
        if badge:
            image.paste(badge, (x, 22), badge)
            brand_x += 35
        if community_name:
            label = fitted_text(str(community_name), body_font, edge - brand_x - 13)
            draw_text_with_shadow(draw, brand_x, 24, label, body_font)

    y = header_y + 5
    reserved = 118 if metadata else 0
    text_width = edge - x - 13 - reserved
    if title:
        draw_text_with_shadow(draw, x, y, fitted_text(title, small_font, text_width), small_font)
        y += 19
    if nickname:
        draw_text_with_shadow(draw, x, y, fitted_text(str(nickname), title_font, text_width), title_font)
        y += 41
    if gamertag:
        with Image.open(XBOX_LOGO_PATH) as source:
            xbox_logo = source.convert("RGBA").resize((20, 20), Image.Resampling.LANCZOS)
        image.paste(xbox_logo, (x, y), xbox_logo)
        tag_x = x + 27
        text = fitted_text(gamertag, body_font, text_width - 27 - (21 if verified else 0))
        draw_text_with_shadow(draw, tag_x, y - 1, text, body_font)
        if verified:
            check_x = round(tag_x + body_font.getlength(text)) + 7
            points = [(check_x, y + 11), (check_x + 4, y + 15), (check_x + 12, y + 6)]
            draw.line(points, fill=(13, 48, 29), width=5, joint="curve")
            draw.line(points, fill=(134, 255, 159), width=3, joint="curve")
    accent_y = header_y + header_height - 6
    draw.line((x, accent_y, edge - 13, accent_y), fill=accent, width=2)
    if "level" in metadata:
        line = fitted_text(f"Level {values['level'][0][0]}", small_font, 104)
        draw_text_with_shadow(
            draw, edge - 13 - small_font.getlength(line), header_y + 8, line, small_font,
        )
    if "rank" in metadata:
        number = str(values["rank"][0][0])
        label_width = small_font.getlength("Rank")
        rank_top = header_y + (29 if "level" in metadata else 8)
        rank_bottom = accent_y - 4
        rank_font = title_font
        for size in range(40, 11, -1):
            if hasattr(title_font, "font_variant"):
                rank_font = title_font.font_variant(size=size)
            left_bound, top_bound, right_bound, bottom_bound = rank_font.getbbox(number)
            if (right_bound - left_bound + label_width + 6 <= 104
                    and bottom_bound - top_bound <= rank_bottom - rank_top):
                break
        number_x = edge - 13 - right_bound
        number_y = rank_bottom - bottom_bound
        draw_text_with_shadow(draw, number_x, number_y, number, rank_font)
        draw_text_with_shadow(
            draw, number_x + left_bound - label_width - 6,
            rank_bottom - small_font.getbbox("Rank")[3], "Rank", small_font,
        )

    if stats_height:
        y = stats_y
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
            caption = "Server Score" if xp else "XP Progress"
            draw_text_with_shadow(draw, x, y + 40, caption, small_font)
            caption_end = x + small_font.getlength(caption)
            if xp:
                arrow_x = round(caption_end) + 5
                points = [(arrow_x, y + 51), (arrow_x + 5, y + 51), (arrow_x + 8, y + 47),
                          (arrow_x + 8, y + 43)]
                tip = [(arrow_x + 5, y + 46), (arrow_x + 8, y + 43), (arrow_x + 11, y + 46)]
                draw.line(points, fill=white, width=2)
                draw.line(tip, fill=white, width=2)
                caption_end += 16
            if next_role:
                label = fitted_text(f"Next Role: {next_role}", small_font, edge - caption_end - 28)
                label_x = edge - 13 - small_font.getlength(label)
                draw_text_with_shadow(draw, label_x, y + 40, label, small_font)
        else:
            draw_text_with_shadow(draw, x, y + 10, str(xp), body_font)

    if details:
        cell_width = (edge - right - 26) // 2
        for index, (label, value, color) in enumerate(details):
            col_x = x + (index % 2) * cell_width
            row_y = details_y + 5 + (index // 2) * 38
            if label:
                draw_text_with_shadow(draw, col_x, row_y, label, small_font)
            if color:
                draw.rounded_rectangle((col_x, row_y + 20, col_x + 6, row_y + 35), radius=2, fill=color)
                col_x += 12
            draw_text_with_shadow(draw, col_x, row_y + 17, fitted_text(value, body_font, cell_width - 22), body_font)

    output = io.BytesIO()
    add_rounded_corners(image, 25).save(output, format="PNG")
    output.seek(0)
    description = [title or "Community Profile"]
    if gamertag:
        description.append(f"Xbox gamertag: {gamertag}" + (" (verified)" if verified else ""))
    if checkin is not None:
        description.append(f"Last check-in: {checkin}")
    for key in fields:
        if values.get(key):
            text = (f"{progress.fraction:.0%}" if key == "progress" and not xp else
                    ", ".join(str(value) for value, _ in values[key]))
            description.append(f"{FIELDS[key]}: {text}")
    if next_role:
        description.append(f"Next role: {next_role}")
    return discord.File(output, filename="community_profile.png", description="\n".join(description)[:1024])


async def generate_community_card(member, profile, *, own=False, core_data=None, realm_stats=None, core_rewards=()):
    guild = member.guild
    if core_data is not None:
        core_settings, core_branding, minecraft, score = core_data
        settings = SimpleNamespace(**(DEFAULTS | core_settings))
    else:
        settings = card_settings(guild.id)
    visible = set(json.loads(settings.visible))
    ordering = json.loads(settings.ordering)
    fields = [key for key in [*ordering, *(key for key in FIELDS if key not in ordering)] if key in visible]
    values = community_rows(member, profile, fields, set(map(str, json.loads(settings.roles))),
                            use_core=core_data is not None, core_score=score if core_data is not None else None,
                            core_rewards=core_rewards)
    if realm_stats:
        values.update({key: [(value, None)] for key, value in realm_stats.items()})
        fields.extend(key for key in realm_stats if key not in fields)
    branding = {}
    if settings.inherit_branding:
        branding = core_branding if core_data is not None else resolve_branding(guild.id, "profile")
    background = settings.background or branding.get("banner")
    logo = settings.logo or branding.get("thumbnail") or branding.get("author_icon")
    accent = settings.accent if settings.accent is not None else branding.get("color", 0x77CBAC)
    title = settings.title
    gamertag, verified = minecraft if core_data is not None else association(profile.player)
    checkin = None
    if core_data is None and own and module_enabled(guild.id, "realm_profiles"):
        latest = last_manual_checkin(guild.id, member.id)
        checkin = f"{latest.checked_in_at:%b %d, %Y}" if latest else "None yet"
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
        background=art_data, avatar=avatar_data, logo=logo_data, gamertag=gamertag[:64],
        verified=verified, checkin=checkin,
    )
