"""Resolve optional embed styling without replacing feature message content."""
from utils.database.__guild_models import GuildBranding

BRAND_FIELDS = {
    "author_name": "Author name",
    "author_icon": "Author icon URL",
    "color": "Primary color",
    "thumbnail": "Thumbnail URL",
    "footer_text": "Footer text",
    "footer_icon": "Footer icon URL",
    "banner": "Banner URL",
}


def resolve_branding(guild_id, feature="", defaults=None):
    result = dict(defaults or {})
    if guild_id is None:
        return result
    rows = {row.feature: row for row in GuildBranding.select().where(
        (GuildBranding.guild_id == str(guild_id))
        & GuildBranding.feature.in_(("", feature))
    )}
    for scope in dict.fromkeys(("", feature)):
        row = rows.get(scope)
        if row:
            result.update({
                field: getattr(row, field) for field in BRAND_FIELDS
                if getattr(row, field) is not None
            })
    return result


def brand_embed(embed, guild_id, feature="", *, keep_footer=False):
    return apply_branding(embed, resolve_branding(guild_id, feature), keep_footer=keep_footer)


def apply_branding(embed, settings, *, keep_footer=False):
    original = embed.copy() if settings else embed
    if "color" in settings:
        embed.color = settings["color"]
    if "author_name" in settings or "author_icon" in settings:
        embed.set_author(
            name=settings.get("author_name") or embed.author.name or "PortalBot",
            icon_url=settings.get("author_icon") or embed.author.icon_url,
            url=embed.author.url,
        )
    if not keep_footer and ("footer_text" in settings or "footer_icon" in settings):
        embed.set_footer(
            text=settings.get("footer_text") or embed.footer.text or "PortalBot",
            icon_url=settings.get("footer_icon") or embed.footer.icon_url,
        )
    if "thumbnail" in settings:
        embed.set_thumbnail(url=settings["thumbnail"])
    if "banner" in settings:
        embed.set_image(url=settings["banner"])
    return embed if len(embed) <= 6000 else original
