# utils/realm_profiles/__rp_logic.py

import os
import io
import datetime
from io import BytesIO
import discord
from PIL import Image, ImageDraw, ImageFont
from utils.database.__database import RealmProfile
from utils.helpers.__logging_module import get_log

import requests

_log = get_log(__name__)

FONT_PATH = "./data/fonts/Minecraft-Seven_v2-1.ttf"
TEXT_COLOR = (255, 255, 255, 255)
TEXT_SHADOW_COLOR = (0, 0, 0, 180)
REALM_NAME_BOX = (276, 236, 732, 408)
PANEL_FILL = (12, 5, 18, 175)
PANEL_OUTLINE = (255, 120, 255, 80)
LABEL_COLOR = (210, 190, 225, 255)
PINK_SECTION_TOP = 409
BOTTOM_BORDER_TOP = 888
PINK_SECTION_EXTRA_HEIGHT = 360
PANEL_MARGIN = 28
PANEL_GAP = 18
PANEL_PADDING = 18
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%B %d, %Y", "%b %d, %Y")


def guild_realm_scope(guild):
    channel_ids = [str(channel.id) for channel in guild.text_channels] if guild else []
    return RealmProfile.channel_id.in_(channel_ids)


def guild_realm_profiles(guild):
    return RealmProfile.select().where(guild_realm_scope(guild))


def guild_realm_profile(guild, realm_name):
    return guild_realm_profiles(guild).where(
        (RealmProfile.realm_name == realm_name) & (RealmProfile.archived == False)
    ).first()


async def realm_name_autocomplete(interaction: discord.Interaction, current: str):
    """
    Return autocomplete choices for realm names based on current input.
    """
    names = [
        r.realm_name
        for r in guild_realm_profiles(interaction.guild)
        .where(RealmProfile.archived == False)
        .order_by(RealmProfile.realm_name)
    ]
    return [
        discord.app_commands.Choice(name=name, value=name)
        for name in names
        if current.lower() in name.lower()
    ]


def create_realm_embed(realm_profile: RealmProfile) -> discord.Embed:
    """Builds a fallback embed for a Realm Profile."""
    embed = discord.Embed(
        title=f"{realm_profile.emoji} {realm_profile.realm_name} - Realm Profile",
        color=discord.Color.blue(),
    )

    embed.add_field(name="Realm Name", value=realm_profile.realm_name, inline=False)
    embed.add_field(name="Description", value=realm_profile.long_desc, inline=False)
    embed.add_field(
        name="PvP", value="Enabled" if realm_profile.pvp else "Disabled", inline=True
    )
    embed.add_field(
        name="One Player Sleep",
        value="Enabled" if realm_profile.percent_player_sleep else "Disabled",
        inline=True,
    )
    embed.add_field(
        name="World Start Date",
        value=_format_world_start_date(realm_profile.world_start_date),
        inline=True,
    )
    embed.add_field(
        name="World Age",
        value=_format_world_age(realm_profile.world_start_date),
        inline=True,
    )
    embed.add_field(name="Realm Style", value=realm_profile.play_style, inline=True)
    embed.add_field(name="Game Mode", value=realm_profile.gamemode, inline=True)

    return embed


def create_realm_channel_link_view(
    realm_profile: RealmProfile, guild_id: int | None
) -> discord.ui.View | None:
    channel_id = str(getattr(realm_profile, "channel_id", "0") or "0")
    if channel_id == "0" or guild_id is None:
        return None

    view = discord.ui.View()
    view.add_item(
        discord.ui.Button(
            label=f"Open {realm_profile.realm_name} Channel",
            style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{guild_id}/{channel_id}",
        )
    )
    return view


def _load_realm_name_font(size: int):
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except OSError:
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _realm_name_lines(realm_name: str) -> list[str]:
    words = realm_name.split()
    if not words:
        return [realm_name]
    if len(words) <= 2:
        return [" ".join(words)]
    return [" ".join(words[:2]), " ".join(words[2:])]


def _draw_realm_name(card: Image.Image, realm_name: str) -> None:
    draw = ImageDraw.Draw(card)
    box_x, box_y, box_x2, box_y2 = REALM_NAME_BOX
    box_width = box_x2 - box_x
    box_height = box_y2 - box_y
    lines = _realm_name_lines(realm_name)

    font_size = 60
    font = _load_realm_name_font(font_size)
    while font_size > 10:
        line_sizes = [_text_size(draw, line, font) for line in lines]
        total_height = sum(height for _, height in line_sizes) + 5 * (len(lines) - 1)
        widest_line = max(width for width, _ in line_sizes)
        if widest_line <= box_width - 50 and total_height <= box_height - 20:
            break
        font_size -= 2
        font = _load_realm_name_font(font_size)

    line_sizes = [_text_size(draw, line, font) for line in lines]
    total_height = sum(height for _, height in line_sizes) + 5 * (len(lines) - 1)
    text_y = box_y + (box_height - total_height) // 2

    for line, (text_width, text_height) in zip(lines, line_sizes):
        text_x = box_x + (box_width - text_width) // 2
        draw.text((text_x + 2, text_y + 2), line, font=font, fill=TEXT_SHADOW_COLOR)
        draw.text((text_x, text_y), line, font=font, fill=TEXT_COLOR)
        text_y += text_height + 5


def _clean_value(value, default: str = "Not set") -> str:
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.lower() == "none":
        return default
    return text


def _format_bool_value(value) -> str:
    text = _clean_value(value, "No").lower()
    if text in {"true", "yes", "enabled", "on", "1"}:
        return "Enabled"
    if text in {"false", "no", "disabled", "off", "0"}:
        return "Disabled"
    return _clean_value(value)


def _parse_world_start_date(value: object) -> datetime.date | None:
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "not set", "unknown"}:
        return None

    for date_format in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(text, date_format).date()
        except ValueError:
            continue
    return None


def _format_world_start_date(value: object) -> str:
    start_date = _parse_world_start_date(value)
    if not start_date:
        return _clean_value(value)
    return start_date.strftime("%B %-d, %Y") if os.name != "nt" else start_date.strftime("%B %#d, %Y")


def _format_world_age(value: object) -> str:
    start_date = _parse_world_start_date(value)
    if not start_date:
        return "Unknown"

    today = datetime.date.today()
    if start_date > today:
        return "Starts in the future"

    total_months = (today.year - start_date.year) * 12 + today.month - start_date.month
    if today.day < start_date.day:
        total_months -= 1

    years = total_months // 12
    months = total_months % 12
    parts = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    if months:
        parts.append(f"{months} month{'s' if months != 1 else ''}")
    if not parts:
        days = (today - start_date).days
        return f"{days} day{'s' if days != 1 else ''}"
    return ", ".join(parts)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines = []
    for paragraph in text.splitlines() or [text]:
        words = paragraph.split()
        line = ""
        for word in words:
            test_line = f"{line} {word}".strip()
            if _text_size(draw, test_line, font)[0] <= max_width:
                line = test_line
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
    return lines


def _line_height(draw: ImageDraw.ImageDraw, font, line_gap: int) -> int:
    return _text_size(draw, "Ag", font)[1] + line_gap


def _draw_text_with_shadow(
    draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font, fill=TEXT_COLOR
) -> None:
    draw.text((x + 2, y + 2), text, font=font, fill=TEXT_SHADOW_COLOR)
    draw.text((x, y), text, font=font, fill=fill)


def _draw_wrapped_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    x: int,
    y: int,
    max_width: int,
    max_height: int,
    line_gap: int = 5,
) -> None:
    lines = _wrap_text(draw, text, font, max_width)
    line_height = _line_height(draw, font, line_gap)

    for line in lines:
        _draw_text_with_shadow(draw, x, y, line, font)
        y += line_height


def _draw_panel(
    overlay_draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]
) -> None:
    overlay_draw.rounded_rectangle(box, radius=8, fill=PANEL_FILL, outline=PANEL_OUTLINE)


def _expand_pink_section(base: Image.Image, extra_height: int = PINK_SECTION_EXTRA_HEIGHT) -> Image.Image:
    if extra_height <= 0:
        return base

    width, height = base.size
    top = base.crop((0, 0, width, PINK_SECTION_TOP))
    pink_section = base.crop((0, PINK_SECTION_TOP, width, BOTTOM_BORDER_TOP))
    bottom = base.crop((0, BOTTOM_BORDER_TOP, width, height))
    expanded_pink = pink_section.resize(
        (width, pink_section.height + extra_height),
        Image.NEAREST,
    )

    expanded = Image.new(
        "RGBA", (width, height + extra_height), (0, 0, 0, 0)
    )
    expanded.paste(top, (0, 0), top)
    expanded.paste(expanded_pink, (0, PINK_SECTION_TOP), expanded_pink)
    expanded.paste(bottom, (0, BOTTOM_BORDER_TOP + extra_height), bottom)
    return expanded


def _draw_detail_row(
    draw: ImageDraw.ImageDraw,
    label: str,
    value: str,
    x: int,
    y: int,
    label_font,
    value_font,
) -> None:
    _draw_text_with_shadow(draw, x, y, label.upper(), label_font, fill=LABEL_COLOR)
    _draw_text_with_shadow(draw, x, y + 19, value, value_font)


def _draw_fact_row(
    draw: ImageDraw.ImageDraw,
    label: str,
    value: str,
    x: int,
    y: int,
    max_width: int,
    label_font,
    value_font,
    max_height: int = 56,
) -> int:
    _draw_text_with_shadow(draw, x, y, label.upper(), label_font, fill=LABEL_COLOR)
    value_lines = _wrap_text(draw, value, value_font, max_width)
    line_height = _line_height(draw, value_font, 5)
    value_y = y + 18
    for line_index, line in enumerate(value_lines):
        _draw_text_with_shadow(
            draw, x, value_y + (line_index * line_height), line, value_font
        )
    return value_y + (len(value_lines) * line_height) + 6


def _draw_labeled_block(
    draw: ImageDraw.ImageDraw,
    label: str,
    value: str,
    x: int,
    y: int,
    max_width: int,
    max_height: int,
    label_font,
    value_font,
) -> None:
    _draw_text_with_shadow(draw, x, y, label.upper(), label_font, fill=LABEL_COLOR)
    value_y = y + 19
    lines = _wrap_text(draw, value, value_font, max_width)
    line_height = _line_height(draw, value_font, 4)
    for line_index, line in enumerate(lines):
        _draw_text_with_shadow(
            draw, x, value_y + (line_index * line_height), line, value_font
        )


def _wrapped_text_height(
    draw: ImageDraw.ImageDraw, text: str, font, max_width: int, line_gap: int
) -> int:
    return len(_wrap_text(draw, text, font, max_width)) * _line_height(
        draw, font, line_gap
    )


def _labeled_block_height(
    draw: ImageDraw.ImageDraw,
    value: str,
    max_width: int,
    value_font,
    line_gap: int = 4,
) -> int:
    return 19 + _wrapped_text_height(draw, value, value_font, max_width, line_gap)


def _measure_realm_detail_layout(
    draw: ImageDraw.ImageDraw, profile: RealmProfile, card_width: int
) -> dict[str, object]:
    body_font = _load_realm_name_font(19)
    value_font = _load_realm_name_font(18)

    top_y = REALM_NAME_BOX[3] + PANEL_GAP
    left_box_right = 448
    right_box_left = left_box_right + PANEL_GAP
    description_width = left_box_right - PANEL_MARGIN - (PANEL_PADDING * 2)
    facts_width = card_width - PANEL_MARGIN - right_box_left - (PANEL_PADDING * 2)
    description = _clean_value(profile.long_desc, _clean_value(profile.short_desc))

    description_height = (
        PANEL_PADDING
        + 38
        + _wrapped_text_height(draw, description, body_font, description_width, 8)
        + PANEL_PADDING
    )

    facts = [
        ("Game Mode", _clean_value(profile.gamemode)),
        ("PvP", _format_bool_value(profile.pvp)),
        ("Sleep", _format_bool_value(profile.percent_player_sleep)),
        ("World Start Date", _format_world_start_date(profile.world_start_date)),
        ("World Age", _format_world_age(profile.world_start_date)),
        ("Style", _clean_value(profile.play_style)),
        ("Addons", _clean_value(profile.realm_addons)),
    ]
    facts_gap = 6
    fact_heights = [
        18 + _wrapped_text_height(draw, value, value_font, facts_width, 5) + 6
        for _, value in facts
    ]
    facts_height = (
        PANEL_PADDING + 42 + sum(fact_heights) + facts_gap * (len(facts) - 1) + PANEL_PADDING
    )
    upper_height = max(350, description_height, facts_height)

    community_details = [
        ("Members", _clean_value(getattr(profile, "member_count", None))),
        ("Community Age", _clean_value(profile.community_age)),
        ("How Often Do Resets Occur?", _clean_value(profile.reset_schedule)),
        ("Admin Team", _clean_value(profile.admin_team)),
        ("Future", _clean_value(profile.foreseeable_future)),
    ]
    column_width = (card_width - (PANEL_MARGIN * 2) - (PANEL_PADDING * 2) - 24) // 2
    row_heights = []
    for row_start in range(0, len(community_details), 2):
        row_values = community_details[row_start : row_start + 2]
        row_heights.append(
            max(
                _labeled_block_height(draw, value, column_width, value_font)
                for _, value in row_values
            )
        )
    community_gap = 14
    community_height = (
        PANEL_PADDING
        + 38
        + sum(row_heights)
        + community_gap * (len(row_heights) - 1)
        + PANEL_PADDING
    )
    community_height = max(280, community_height)

    apply_width = card_width - (PANEL_MARGIN * 2) - (PANEL_PADDING * 2)
    apply_height = (
        PANEL_PADDING
        + 38
        + _wrapped_text_height(
            draw, _clean_value(profile.application_process), value_font, apply_width, 7
        )
        + PANEL_PADDING
    )
    apply_height = max(120, apply_height)

    footer_top = top_y + upper_height + PANEL_GAP
    apply_top = footer_top + community_height + PANEL_GAP
    card_height = apply_top + apply_height + PANEL_MARGIN

    return {
        "description_box": (PANEL_MARGIN, top_y, left_box_right, top_y + upper_height),
        "facts_box": (right_box_left, top_y, card_width - PANEL_MARGIN, top_y + upper_height),
        "community_box": (
            PANEL_MARGIN,
            footer_top,
            card_width - PANEL_MARGIN,
            footer_top + community_height,
        ),
        "apply_box": (PANEL_MARGIN, apply_top, card_width - PANEL_MARGIN, apply_top + apply_height),
        "facts": facts,
        "fact_heights": fact_heights,
        "community_details": community_details,
        "community_row_heights": row_heights,
        "community_gap": community_gap,
        "card_height": card_height,
    }


def _draw_realm_details(card: Image.Image, profile: RealmProfile) -> None:
    overlay = Image.new("RGBA", card.size, (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    draw = ImageDraw.Draw(card)
    layout = _measure_realm_detail_layout(draw, profile, card.width)
    description_box = layout["description_box"]
    facts_box = layout["facts_box"]
    community_box = layout["community_box"]
    apply_box = layout["apply_box"]

    for box in (description_box, facts_box, community_box, apply_box):
        _draw_panel(overlay_draw, box)
    card.alpha_composite(overlay)

    title_font = _load_realm_name_font(24)
    body_font = _load_realm_name_font(19)
    label_font = _load_realm_name_font(14)
    value_font = _load_realm_name_font(18)

    description_x = description_box[0] + PANEL_PADDING
    description_y = description_box[1] + PANEL_PADDING
    description_width = description_box[2] - description_box[0] - (PANEL_PADDING * 2)
    description_text_y = description_y + 38
    description_height = description_box[3] - description_text_y - PANEL_PADDING
    _draw_text_with_shadow(draw, description_x, description_y, "Description", title_font)
    description = _clean_value(profile.long_desc, _clean_value(profile.short_desc))
    _draw_wrapped_text(
        draw,
        description,
        body_font,
        description_x,
        description_text_y,
        description_width,
        description_height,
        line_gap=8,
    )

    facts_x = facts_box[0] + PANEL_PADDING
    facts_y = facts_box[1] + PANEL_PADDING
    facts_width = facts_box[2] - facts_box[0] - (PANEL_PADDING * 2)
    _draw_text_with_shadow(draw, facts_x, facts_y, "Current Realm Facts", title_font)
    facts = layout["facts"]
    fact_heights = layout["fact_heights"]
    y = facts_y + 42
    facts_gap = 6
    for (label, value), fact_height in zip(facts, fact_heights):
        y = _draw_fact_row(
            draw,
            label,
            value,
            facts_x,
            y,
            facts_width,
            label_font,
            value_font,
            max_height=fact_height,
        )
        y += facts_gap

    footer_x = community_box[0] + PANEL_PADDING
    footer_y = community_box[1] + PANEL_PADDING
    _draw_text_with_shadow(draw, footer_x, footer_y, "Community Facts", title_font)
    footer_details = layout["community_details"]

    left_x = footer_x
    right_x = community_box[0] + ((community_box[2] - community_box[0]) // 2) + 12
    footer_content_top = footer_y + 38
    row_heights = layout["community_row_heights"]
    community_gap = layout["community_gap"]
    y_positions = []
    row_y = footer_content_top
    for row_height in row_heights:
        y_positions.append(row_y)
        row_y += row_height + community_gap
    column_width = (
        (community_box[2] - community_box[0] - (PANEL_PADDING * 2) - 24) // 2
    )
    for index, (label, value) in enumerate(footer_details):
        x = left_x if index % 2 == 0 else right_x
        y = y_positions[index // 2]
        _draw_labeled_block(
            draw,
            label,
            value,
            x,
            y,
            column_width,
            row_heights[index // 2],
            label_font,
            value_font,
        )

    apply_x = apply_box[0] + PANEL_PADDING
    apply_y = apply_box[1] + PANEL_PADDING
    apply_width = apply_box[2] - apply_box[0] - (PANEL_PADDING * 2)
    apply_text_y = apply_y + 38
    apply_height = apply_box[3] - apply_text_y - PANEL_PADDING
    _draw_text_with_shadow(draw, apply_x, apply_y, "How to Apply", title_font)
    _draw_wrapped_text(
        draw,
        _clean_value(profile.application_process),
        value_font,
        apply_x,
        apply_text_y,
        apply_width,
        apply_height,
        line_gap=7,
    )


async def generate_realm_profile_card(
    interaction: discord.Interaction, realm_name: str
):
    """
    Builds and returns the realm profile card with banner/logo and overlaid text.
    """
    profile = guild_realm_profile(interaction.guild, realm_name)
    if not profile:
        return None, "Invalid realm name provided."

    try:
        background_path = "./data/images/realm_background4.png"
        fallback_banner = "./data/images/realm_backround_banner.png"
        fallback_logo = Image.new("RGBA", (200, 200), (255, 0, 0, 255))

        original_base = Image.open(background_path).convert("RGBA")
        layout_probe = Image.new("RGBA", original_base.size, (0, 0, 0, 0))
        layout = _measure_realm_detail_layout(
            ImageDraw.Draw(layout_probe), profile, original_base.width
        )
        extra_height = max(
            PINK_SECTION_EXTRA_HEIGHT, int(layout["card_height"]) - original_base.height
        )
        base = _expand_pink_section(original_base, extra_height)
        banner = (
            Image.open(profile.banner_url).convert("RGBA")
            if os.path.exists(profile.banner_url)
            else Image.open(fallback_banner).convert("RGBA")
        )
        logo = (
            Image.open(profile.logo_url).convert("RGBA").resize((200, 200))
            if os.path.exists(profile.logo_url)
            else fallback_logo
        )

        card = Image.new("RGBA", base.size, (0, 0, 0, 0))
        card.paste(banner, (5, 5), banner)
        card.paste(base, (0, 0), base)
        card.paste(logo, (45, 194), logo)
        _draw_realm_name(card, profile.realm_name)
        _draw_realm_details(card, profile)

        buffer = io.BytesIO()
        card.save(buffer, format="PNG")
        buffer.seek(0)

        _log.info(f"Realm profile card generated for {realm_name}")
        return buffer, None

    except Exception as e:
        _log.error(f"Failed to generate card: {e}", exc_info=True)
        return None, "Error generating profile card."


async def update_realm_logo_attachment(
    interaction: discord.Interaction, realm_name: str, attachment: discord.Attachment
):
    try:
        if not attachment.content_type or not attachment.content_type.startswith(
            "image"
        ):
            await interaction.response.send_message(
                "Only image files are supported.", ephemeral=True
            )
            return

        os.makedirs("./data/images/realms/logos/", exist_ok=True)
        path = f"./data/images/realms/logos/{realm_name}_logo.png"
        await attachment.save(path)

        profile = guild_realm_profile(interaction.guild, realm_name)
        if profile:
            profile.logo_url = path
            profile.save()
            await interaction.response.send_message(
                "✅ Realm logo uploaded successfully.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "⚠️ Realm not found.", ephemeral=True
            )
    except Exception as e:
        _log.error(f"Failed to upload logo: {e}", exc_info=True)
        await interaction.response.send_message("Error uploading logo.", ephemeral=True)


async def update_realm_banner_attachment(
    interaction: discord.Interaction, realm_name: str, attachment: discord.Attachment
):
    try:
        if not attachment.content_type or not attachment.content_type.startswith(
            "image"
        ):
            await interaction.response.send_message(
                "Only image files are supported.", ephemeral=True
            )
            return

        os.makedirs("./data/images/realms/banners/", exist_ok=True)
        path = f"./data/images/realms/banners/{realm_name}_banner.png"
        await attachment.save(path)

        profile = guild_realm_profile(interaction.guild, realm_name)
        if profile:
            profile.banner_url = path
            profile.save()
            await interaction.response.send_message(
                "✅ Realm banner uploaded successfully.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "⚠️ Realm not found.", ephemeral=True
            )
    except Exception as e:
        _log.error(f"Failed to upload banner: {e}", exc_info=True)
        await interaction.response.send_message(
            "Error uploading banner.", ephemeral=True
        )


def ensure_realm_profile_exists(realm_name: str) -> RealmProfile:
    profile, created = RealmProfile.get_or_create(
        realm_name=realm_name,
        defaults={
            "emoji": "🌐",
            "pvp": False,
            "percent_player_sleep": False,
            "world_start_date": None,
            "play_style": "Unknown",
            "gamemode": "Survival",
            "logo_url": "./data/images/default_logo.png",
            "banner_url": "./data/images/default_banner.png",
        },
    )
    return profile


def has_realm_operator_role(member: discord.Member, realm_name: str) -> bool:
    profile = guild_realm_profile(getattr(member, "guild", None), realm_name)
    if profile is None:
        return False
    member_roles = getattr(member, "roles", [])

    if profile and getattr(profile, "op_role_id", None):
        role_id = str(profile.op_role_id)
        if role_id != "0":
            return any(str(role.id) == role_id for role in member_roles)

    expected_role = f"{realm_name} OP"
    return any(role.name == expected_role for role in member_roles)


def save_image_from_url(url: str, save_path: str) -> bool:
    """
    Validates and saves an image from a URL to the given path.
    Returns True if successful, False otherwise.
    """
    try:
        response = requests.get(url, timeout=5)
        response.raise_for_status()

        # Load the image with PIL to validate it's a real image
        image = Image.open(BytesIO(response.content))
        image.verify()  # Verify that it is an image

        # Save it
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        with open(save_path, "wb") as f:
            f.write(response.content)

        return True

    except Exception as e:
        import logging

        logging.getLogger(__name__).error(f"Failed to save image from {url}: {e}")
        return False
