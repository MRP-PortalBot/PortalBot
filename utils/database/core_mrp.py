"""Beta's narrowly scoped access to the sanitized MRP dataset."""

import json

from .core_configuration import BETA_GUILD, SYNTHETIC_ID_START, snowflake

SYNTHETIC_GUILD_END = SYNTHETIC_ID_START + 2**61 - 1


class CoreMRP:
    def __init__(self, database):
        self._database = database

    async def owns_binding(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return False
        return bool(await self._database.fetch("""
            SELECT 1 AS bound FROM mrp_guild
            WHERE singleton=1 AND guild_id BETWEEN %s AND %s
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END)))

    async def listings(self, discord_guild_id, search=""):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch("""
            SELECT l.id,l.name,l.emoji,l.logo_url,l.banner_url,l.details
            FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s AND l.archived=0 AND LOCATE(%s,l.name)>0
            ORDER BY l.name,l.id LIMIT 25
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END, search))

    async def affiliations(self, discord_guild_id, actor_id):
        discord_guild_id, actor_id = snowflake(discord_guild_id), snowflake(actor_id)
        if discord_guild_id != BETA_GUILD or actor_id >= SYNTHETIC_ID_START:
            return None, None
        result = await self._database.fetch("""
            SELECT a.joined_realms,a.admin_realms FROM mrp_profile_affiliations a
            JOIN mrp_guild mg ON mg.guild_id=a.guild_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s AND a.discord_id=%s
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END, actor_id))
        if not result:
            return None, None

        def names(value):
            parsed = json.loads(value) if value else None
            return ", ".join(item for item in parsed if isinstance(item, str)) if isinstance(parsed, list) else None

        return names(result[0]["joined_realms"]), names(result[0]["admin_realms"])

    async def listing(self, discord_guild_id, listing_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return None
        result = await self._database.fetch("""
            SELECT l.id,l.name,l.emoji,l.logo_url,l.banner_url,l.details,l.archived,l.last_checkin_at
            FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s AND l.id=%s
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END, snowflake(listing_id)))
        return result[0] if result else None

    async def closed_network_competitions(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch("""
            SELECT c.id,c.theme,c.description,c.submission_start,c.voting_end
            FROM competitions c JOIN mrp_guild mg
              ON mg.guild_id=c.guild_id AND mg.guild_id=c.mrp_owner_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s AND c.scope='mrp_network' AND c.status='closed'
            ORDER BY c.voting_end,c.id
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END))

    async def applications(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch("""
            SELECT a.id,a.name,a.status,a.submitted_at FROM realm_listing_applications a
            JOIN mrp_guild mg ON mg.guild_id=a.guild_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s ORDER BY a.submitted_at DESC,a.id DESC
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END))

    async def checkins(self, discord_guild_id, month_start):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch("""
            SELECT l.name,c.checked_in_at FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            LEFT JOIN realm_owner_checkins c ON c.guild_id=l.guild_id AND c.listing_id=l.id AND c.month_start=%s
            WHERE mg.guild_id BETWEEN %s AND %s AND l.archived=0 ORDER BY l.name,l.id
            """, (month_start, SYNTHETIC_ID_START, SYNTHETIC_GUILD_END))

    async def moderation_search(self, discord_guild_id, term):
        if snowflake(discord_guild_id) != BETA_GUILD or not 2 <= len(term.strip()) <= 255:
            return ()
        return await self._database.fetch("""
            SELECT r.id,r.subject_discord_name,r.gamertag_raw,r.banned_from,r.ban_type
            FROM moderation_reports r JOIN mrp_guild mg ON mg.guild_id=r.guild_id AND mg.singleton=1
            WHERE mg.guild_id BETWEEN %s AND %s
              AND LOCATE(%s,CONCAT_WS(' ',r.subject_discord_name,r.subject_discord_id_raw,
                                    r.gamertag_raw,r.banned_from,r.ban_type))>0
            ORDER BY r.id DESC LIMIT 25
            """, (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END, term.strip()))
