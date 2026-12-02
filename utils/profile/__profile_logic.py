import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from textwrap import wrap
import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps
from discord import File, Embed, Member
from utils.database import __database as database
from utils.core_features.__common import (
    calculate_level,
    get_user_rank,
    ensure_profile_exists,
)
from .__profile_service import association
from utils.core_features.__branding import brand_embed

DATA = Path(__file__).resolve().parents[2] / "data"
FONT_PATH = DATA / "fonts/Minecraft-Seven_v2-1.ttf"
EMOJI_FONT_PATH = DATA / "fonts/NotoColorEmoji-Regular.ttf"
BACKGROUND_IMAGE_PATH = DATA / "images/profilebackground4.png"
PS_LOGO_PATH = DATA / "images/ps-logo.png"
XBOX_LOGO_PATH = DATA / "images/xbox-logo.png"
NS_LOGO_PATH = DATA / "images/ns-logo.png"

AVATAR_SIZE = 145
PADDING = 25
TEXT_EXTRA_PADDING = PADDING * 2
SMALL_PADDING = 10
TEXT_COLOR = (255, 255, 255, 255)
SHADOW_COLOR = (0, 0, 0, 200)
SHADOW_OFFSET = 2


# ───────────────────────── IMAGE PROFILE ─────────────────────────


async def generate_profile_card(member, player, *, own):
    """Render the original card with only the data visible to this viewer."""
    try:
        async with asyncio.timeout(3):
            avatar = await (member.avatar or member.default_avatar).read()
    except (discord.HTTPException, TimeoutError, OSError):
        avatar = None

    tag, verified = association(player)
    consoles = SimpleNamespace(
        XBOX=tag[:64],
        xbox_verified=verified,
        Playstation=player.Playstation if own else "",
        Switch=player.Switch if own else "",
        SwitchNNID=player.SwitchNNID if own else "",
    )
    # Stable stores these affiliations on the global profile, independent of the request guild.
    realm_profile = player if own else None
    card = render_profile_card(member.name, avatar, consoles, realm_profile)
    identities = [f"Discord username: {member.name}", f"Discord display name: {player.DiscordName}"]
    identities.append(f"Minecraft: {consoles.XBOX or 'Unlinked'}")
    if consoles.XBOX and verified:
        identities.append("Xbox account verified")
    if own:
        for label, value in (("PlayStation", player.Playstation), ("Nintendo Switch", player.Switch),
                             ("Timezone", player.Timezone)):
            if value and value != "None":
                identities.append(f"{label}: {value}")
        if realm_profile:
            if realm_profile.RealmsJoined and realm_profile.RealmsJoined != "None":
                identities.append(f"Realm member: {realm_profile.RealmsJoined}")
            if realm_profile.RealmsAdmin and realm_profile.RealmsAdmin != "None":
                identities.append(f"Realm operator: {realm_profile.RealmsAdmin}")
    card.description = "\n".join(identities)[:1024]
    return card


def render_section_card(section, name, paragraphs, *, accent=None):
    title_font, body_font, _, _ = load_fonts()
    with Image.open(BACKGROUND_IMAGE_PATH) as background:
        width, original_height = background.size
        max_width = width - 2 * PADDING - 24
        lines = []
        for paragraph in paragraphs:
            # Wrap by measured pixel width after a conservative character limit.
            for candidate in wrap(paragraph, width=66):
                while body_font.getlength(candidate) > max_width:
                    shortened = len(candidate) - 1
                    while body_font.getlength(candidate[:shortened]) > max_width:
                        shortened -= 1
                    lines.append(candidate[:shortened].rstrip())
                    candidate = candidate[shortened:].lstrip()
                lines.append(candidate)
        line_height = 27
        height = max(original_height, 128 + len(lines) * line_height)
        image = ImageOps.fit(background.convert("RGBA"), (width, height))
    shade = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(shade)
    draw.rounded_rectangle(
        (PADDING, PADDING, width - PADDING, height - PADDING),
        radius=17, fill=(11, 17, 23, 224),
    )
    image.alpha_composite(shade)
    draw = ImageDraw.Draw(image)
    x = PADDING + 12
    draw_text_with_shadow(draw, x, 35, section, title_font)
    draw_text_with_shadow(draw, x, 83, fitted_text(name, body_font, max_width), body_font)
    color = (134, 190, 144) if accent is None else (
        (accent >> 16) & 255, (accent >> 8) & 255, accent & 255,
    )
    draw.line((x, 107, width - x, 107), fill=color, width=2)
    for index, line in enumerate(lines):
        draw_text_with_shadow(draw, x, 118 + index * line_height, line, body_font)
    output = io.BytesIO()
    add_rounded_corners(image, radius=30).save(output, format="PNG")
    output.seek(0)
    return File(
        fp=output, filename=f"profile_{section.lower()}.png",
        description="\n".join([f"{section} · {name}", *paragraphs])[:1024],
    )


def render_profile_card(name, avatar, consoles, realm_profile):
    with Image.open(BACKGROUND_IMAGE_PATH) as background:
        image = background.convert("RGBA")
    if avatar:
        try:
            with Image.open(io.BytesIO(avatar)) as asset:
                avatar_image = asset.convert("RGBA").resize((AVATAR_SIZE, AVATAR_SIZE))
            mask = Image.new("L", (AVATAR_SIZE, AVATAR_SIZE), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, AVATAR_SIZE - 1, AVATAR_SIZE - 1), fill=255)
            image.paste(avatar_image, (PADDING, PADDING - 10), mask)
        except OSError:
            pass

    draw = ImageDraw.Draw(image)
    font, small_font, _, _ = load_fonts()
    x = PADDING + AVATAR_SIZE + TEXT_EXTRA_PADDING
    name = fitted_text(name, font, image.width - x - PADDING)
    draw_text_with_shadow(draw, x, PADDING, name, font)
    draw_text_with_shadow(draw, x, PADDING + 54, "Minecraft Realm Portal", small_font)

    draw_console_usernames(image, consoles)
    if realm_profile:
        draw_realms_info(image, realm_profile)
    image = add_rounded_corners(image, radius=30)
    output = io.BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return File(fp=output, filename="profile_card.png")


# ───────────────────────── EMBED PROFILE ─────────────────────────


async def generate_profile_embed(profile: Member, guild_id: int) -> Embed | None:
    if ensure_profile_exists(profile) is None:
        return None

    longid = str(profile.id)
    avatar_url = profile.display_avatar.url

    try:
        query = database.PortalbotProfile.get(
            database.PortalbotProfile.DiscordLongID == longid
        )
    except database.PortalbotProfile.DoesNotExist:
        return None

    score_query = database.ServerScores.get_or_none(
        (database.ServerScores.DiscordLongID == longid)
        & (database.ServerScores.ServerID == str(guild_id))
    )
    server_score = score_query.Score if score_query else "N/A"
    level, progress, next_level_score = (
        calculate_level(server_score) if isinstance(server_score, int) else (0, 0, 0)
    )
    rank = get_user_rank(guild_id, profile.id)

    embed = Embed(
        title=f"{profile.display_name}'s Profile",
        description=f"**Profile for {profile.display_name}**",
        color=Embed.Empty,
    )
    embed.set_thumbnail(url=avatar_url)
    embed.set_footer(text="Generated with PortalBot")

    embed.add_field(name="👤 Discord Name", value=query.DiscordName, inline=True)
    embed.add_field(name="🆔 Long ID", value=query.DiscordLongID, inline=True)
    embed.add_field(
        name="💬 Server Score",
        value=f"{server_score} / {next_level_score}",
        inline=False,
    )
    embed.add_field(name="🎮 Level", value=f"Level {level}", inline=True)
    embed.add_field(
        name="📈 % to Next Level", value=f"{round(progress * 100, 2)}%", inline=True
    )
    embed.add_field(name="🏆 Server Rank", value=rank, inline=False)

    if query.Timezone != "None":
        embed.add_field(name="🕓 Timezone", value=query.Timezone, inline=False)
    if query.XBOX != "None":
        embed.add_field(name="🎮 XBOX Gamertag", value=query.XBOX, inline=False)
    if query.Playstation != "None":
        embed.add_field(name="🎮 Playstation ID", value=query.Playstation, inline=False)
    if query.Switch != "None":
        embed.add_field(
            name="🎮 Switch Friend Code",
            value=f"{query.Switch} - {query.SwitchNNID}",
            inline=False,
        )
    if legacy_realm_guild(guild_id) and query.RealmsJoined != "None":
        embed.add_field(
            name="🏰 Member of Realms", value=query.RealmsJoined, inline=False
        )
    if legacy_realm_guild(guild_id) and query.RealmsAdmin != "None":
        embed.add_field(name="🛡️ Admin of Realms", value=query.RealmsAdmin, inline=False)

    return brand_embed(embed, guild_id, "profile")


# ───────────────────────── SUPPORTING ─────────────────────────


def draw_console_usernames(image, query):
    draw = ImageDraw.Draw(image)
    _, _, smallest_font, _ = load_fonts()
    x = SMALL_PADDING
    y = PADDING + AVATAR_SIZE

    consoles = [
        ("Xbox", XBOX_LOGO_PATH, query.XBOX),
        ("PlayStation", PS_LOGO_PATH, query.Playstation),
        ("Nintendo Switch", NS_LOGO_PATH, query.Switch),
    ]
    for console, path, username in consoles:
        if username and username != "None":
            try:
                logo = Image.open(path).resize((24, 24))
                image.paste(logo, (x, y), logo)
            except Exception:
                pass
            if console == "Xbox" and query.xbox_verified:
                check = [(x + 29, y + 12), (x + 33, y + 16), (x + 41, y + 7)]
                draw.line(check, fill=(13, 48, 29, 255), width=5, joint="curve")
                draw.line(check, fill=(134, 255, 159, 255), width=3, joint="curve")
            username = fitted_text(username, smallest_font, image.width - x - PADDING)
            draw_text_with_shadow(draw, x + 5, y + 26, username, smallest_font)
            y += 50

    if query.SwitchNNID and query.SwitchNNID != "None":
        draw_text_with_shadow(draw, x + 10, y, query.SwitchNNID, smallest_font)


def draw_realms_info(image, query):
    _, heading, body, _ = load_fonts()
    overlay = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(overlay)
    left, right = 206, image.width - 30
    center = (left + right) / 2
    width = right - left - 32
    sections = (("Realms as OP:", query.RealmsAdmin), ("Realms as Member:", query.RealmsJoined))

    for index, (title, stored) in enumerate(sections):
        top = 107 + index * 111
        bottom = top + 104
        draw.rounded_rectangle((left, top, right, bottom), radius=15, fill=(0, 0, 0, 88))
        names = [name.strip() for name in (stored or "").split(",") if name.strip() and name.strip() != "None"]
        lines = []
        for name in names:
            label = fitted_text(name, body, width)
            if lines and body.getlength(f"{lines[-1]}, {label}") <= width:
                lines[-1] = f"{lines[-1]}, {label}"
            else:
                lines.append(label)
        if len(lines) > 4:
            lines = [*lines[:3], "More in the card description"]
        text = [(title, heading, 0)] + [
            (line, body, 24 + row * 17) for row, line in enumerate(lines or ["None listed"])
        ]
        text_top = heading.getbbox(title)[1]
        last_line, last_font, last_offset = text[-1]
        text_bottom = last_offset + last_font.getbbox(last_line)[3]
        baseline = round((top + bottom - text_top - text_bottom) / 2)
        for line, font, offset in text:
            line_left, _, line_right, _ = font.getbbox(line)
            line_x = round(center - (line_left + line_right) / 2)
            draw_text_with_shadow(draw, line_x, baseline + offset, line, font)
    image.alpha_composite(overlay)


def fitted_text(text, font, width):
    text = text.replace("\n", " ").replace("\r", " ")
    if font.getlength(text) <= width:
        return text
    while text and font.getlength(text + "...") > width:
        text = text[:-1]
    return text + "..."


def draw_text_with_shadow(draw, x, y, text, font):
    draw.text(
        (x + SHADOW_OFFSET, y + SHADOW_OFFSET), text, font=font, fill=SHADOW_COLOR
    )
    draw.text((x, y), text, font=font, fill=TEXT_COLOR)


def load_fonts():
    try:
        return (
            ImageFont.truetype(FONT_PATH, 40),
            ImageFont.truetype(FONT_PATH, 20),
            ImageFont.truetype(FONT_PATH, 17),
            ImageFont.truetype(EMOJI_FONT_PATH, 20),
        )
    except IOError:
        return (ImageFont.load_default(),) * 4


def add_rounded_corners(image, radius):
    mask = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0) + image.size, radius=radius, fill=255)
    rounded_image = Image.new("RGBA", image.size)
    rounded_image.paste(image, (0, 0), mask=mask)
    return rounded_image



