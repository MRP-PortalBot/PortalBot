"""Beta's narrowly scoped access to the approved MRP dataset."""

import json

from .core_beta import rows
from .core_configuration import BETA_GUILD, BETA_TEST_CHANNELS, MRP_OWNER_FILTER, MRP_OWNER_PARAMS, SYNTHETIC_ID_START, snowflake


class CoreMRP:
    def __init__(self, database):
        self._database = database

    async def owns_binding(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return False
        return bool(await self._database.fetch(f"""
            SELECT 1 AS bound FROM mrp_guild mg
            WHERE mg.singleton=1 AND {MRP_OWNER_FILTER}
            """, MRP_OWNER_PARAMS))

    async def listings(self, discord_guild_id, search=""):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch(f"""
            SELECT l.id,l.name,l.emoji,l.logo_url,l.banner_url,l.details
            FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} AND l.archived=0 AND LOCATE(%s,l.name)>0
            ORDER BY l.name,l.id LIMIT 25
            """, (*MRP_OWNER_PARAMS, search))

    async def affiliations(self, discord_guild_id, actor_id):
        discord_guild_id, actor_id = snowflake(discord_guild_id), snowflake(actor_id)
        if discord_guild_id != BETA_GUILD or actor_id >= SYNTHETIC_ID_START:
            return None, None
        return await self._profile_affiliations(actor_id)

    async def own_global_affiliations(self, discord_guild_id, member_id, viewer_id):
        guild, member, viewer = map(snowflake, (discord_guild_id, member_id, viewer_id))
        if guild not in BETA_TEST_CHANNELS or member != viewer or member >= SYNTHETIC_ID_START:
            return None, None
        return await self._profile_affiliations(member)

    async def _profile_affiliations(self, actor_id):
        result = await self._database.fetch(f"""
            SELECT a.joined_realms,a.admin_realms FROM mrp_profile_affiliations a
            JOIN mrp_guild mg ON mg.guild_id=a.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} AND a.discord_id=%s
            """, (*MRP_OWNER_PARAMS, actor_id))
        if not result:
            return None, None

        def names(value):
            parsed = json.loads(value) if value else None
            return ", ".join(item for item in parsed if isinstance(item, str)) if isinstance(parsed, list) else None

        return names(result[0]["joined_realms"]), names(result[0]["admin_realms"])

    async def listing(self, discord_guild_id, listing_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return None
        result = await self._database.fetch(f"""
            SELECT l.id,l.name,l.emoji,l.logo_url,l.banner_url,l.details,l.archived,l.last_checkin_at
            FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} AND l.id=%s
            """, (*MRP_OWNER_PARAMS, snowflake(listing_id)))
        return result[0] if result else None

    async def closed_network_competitions(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch(f"""
            SELECT c.id,c.theme,c.description,c.submission_start,c.voting_end
            FROM competitions c JOIN mrp_guild mg
              ON mg.guild_id=c.guild_id AND mg.guild_id=c.mrp_owner_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} AND c.scope='mrp_network' AND c.status='closed'
            ORDER BY c.voting_end,c.id
            """, MRP_OWNER_PARAMS)

    async def applications(self, discord_guild_id):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch(f"""
            SELECT a.id,a.name,a.status,a.submitted_at,a.applicant_id,a.listing_id FROM realm_listing_applications a
            JOIN mrp_guild mg ON mg.guild_id=a.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} ORDER BY a.submitted_at DESC,a.id DESC
            """, MRP_OWNER_PARAMS)

    async def checkins(self, discord_guild_id, month_start):
        if snowflake(discord_guild_id) != BETA_GUILD:
            return ()
        return await self._database.fetch(f"""
            SELECT l.name,c.checked_in_at FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            LEFT JOIN realm_owner_checkins c ON c.guild_id=l.guild_id AND c.listing_id=l.id AND c.month_start=%s
            WHERE {MRP_OWNER_FILTER} AND l.archived=0 ORDER BY l.name,l.id
            """, (month_start, *MRP_OWNER_PARAMS))

    async def owned_checkin_listings(self, discord_guild_id, actor):
        if discord_guild_id != BETA_GUILD or snowflake(actor) >= SYNTHETIC_ID_START:
            return ()
        return await self._database.fetch(f"""
            SELECT l.id,l.name FROM realm_listings l
            JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER} AND l.archived=0 AND l.owner_discord_id=%s
            ORDER BY l.name,l.id
        """, (*MRP_OWNER_PARAMS, actor))

    async def owner_checkin(self, discord_guild_id, actor, display_name, listing_id, month_start):
        if discord_guild_id != BETA_GUILD or snowflake(actor) >= SYNTHETIC_ID_START or month_start.day != 1:
            raise PermissionError("Realm owner check-in is outside the approved MRP scope.")

        def operation(conn):
            found = rows(conn, f"""
                SELECT l.guild_id FROM realm_listings l
                JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
                WHERE {MRP_OWNER_FILTER} AND l.archived=0 AND l.owner_discord_id=%s AND l.id=%s FOR UPDATE
            """, (*MRP_OWNER_PARAMS, actor, snowflake(listing_id)))
            if len(found) != 1:
                raise PermissionError("Only the current Realm owner can record this check-in.")
            identity = (found[0]["guild_id"], listing_id)
            with conn.cursor() as cursor:
                cursor.execute("""INSERT IGNORE INTO realm_owner_checkins
                    (guild_id,listing_id,month_start,actor_id,actor_name,method,checked_in_at)
                    VALUES(%s,%s,%s,%s,%s,'beta_manual',UTC_TIMESTAMP(6))""",
                    (*identity, month_start, actor, display_name[:255]))
                if cursor.rowcount != 1:
                    return False
                cursor.execute("""UPDATE realm_listings SET last_checkin_at=UTC_TIMESTAMP(6)
                    WHERE guild_id=%s AND id=%s""", identity)
                cursor.execute("""INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
                    VALUES(%s,%s,'mrp','owner_checkin',%s,UTC_TIMESTAMP(6))""",
                    (found[0]["guild_id"], actor, str(listing_id)))
            return True

        return await self._database.transaction(operation)

    async def claim_monthly_checkin(self, discord_guild_id, channel_id, month):
        from .core_configuration import BETA_TEST_CHANNELS

        if discord_guild_id != BETA_GUILD or channel_id != BETA_TEST_CHANNELS[BETA_GUILD] or month.day != 1:
            return False

        def operation(conn):
            binding = rows(conn, f"""
                SELECT mg.guild_id FROM mrp_guild mg
                JOIN guild_routes r ON r.guild_id=%s AND r.route='realm_directory.checkin' AND r.channel_id=%s
                WHERE mg.singleton=1 AND {MRP_OWNER_FILTER} FOR UPDATE
            """, (BETA_GUILD, channel_id, *MRP_OWNER_PARAMS))
            if not binding:
                return False
            guild = binding[0]["guild_id"]
            current = rows(conn, "SELECT last_posted_month FROM realm_directory_state WHERE guild_id=%s", (guild,))
            if current and current[0]["last_posted_month"] and current[0]["last_posted_month"] >= month:
                return False
            rows(conn, """INSERT INTO realm_directory_state(guild_id,last_posted_month) VALUES(%s,%s)
                ON DUPLICATE KEY UPDATE last_posted_month=VALUES(last_posted_month)""", (guild, month))
            return True

        return await self._database.transaction(operation)

    async def provision(self, discord_guild_id, actor, application_id, *, channel_id=None, role_id=None, expected_applicant=None):
        if discord_guild_id != BETA_GUILD:
            raise PermissionError("Provisioning is restricted to the approved MRP guild.")

        if (channel_id is None) != (role_id is None):
            raise ValueError("Provisioning requires both the approved channel and operator role.")
        if channel_id is not None:
            channel_id, role_id = map(snowflake, (channel_id, role_id))

        def operation(conn):
            permits = rows(conn, "SELECT tier FROM platform_permits WHERE discord_id=%s FOR UPDATE", (actor,))
            if not permits or permits[0]["tier"] < 3:
                raise PermissionError("Platform permit level 3 is required.")
            applications = rows(conn, f"""
                SELECT a.* FROM realm_listing_applications a JOIN mrp_guild mg
                  ON mg.singleton=1 AND mg.guild_id=a.guild_id
                WHERE {MRP_OWNER_FILTER} AND a.id=%s AND a.listing_id IS NULL FOR UPDATE
            """, (*MRP_OWNER_PARAMS, application_id))
            if not applications:
                raise ValueError("This application is unavailable.")
            app = applications[0]
            expected = {"approved", "accepted"} if channel_id is None else {"beta_provisioning"}
            if app["status"] not in expected or not 0 < (app["applicant_id"] or 0) < SYNTHETIC_ID_START:
                raise ValueError("The application is not eligible for provisioning.")
            if expected_applicant is not None and app["applicant_id"] != expected_applicant:
                raise ValueError("The application owner changed. Reopen provisioning.")
            if channel_id is None:
                rows(conn, "UPDATE realm_listing_applications SET status='beta_provisioning' WHERE id=%s", (application_id,))
                return app
            rows(conn, """INSERT INTO realm_listings(guild_id,owner_discord_id,owner_name,name,emoji,details)
                VALUES(%s,%s,%s,%s,%s,%s)""", (app["guild_id"], app["applicant_id"], app["applicant_name"],
                                                app["name"], app["emoji"], app["details"]))
            listing = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
            rows(conn, "INSERT INTO realm_listing_operators(guild_id,listing_id,channel_id,role_id) VALUES(%s,%s,%s,%s)",
                 (app["guild_id"], listing, channel_id, role_id))
            rows(conn, "UPDATE realm_listing_applications SET status='provisioned',listing_id=%s WHERE id=%s",
                 (listing, application_id))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
                VALUES(%s,%s,'mrp','beta_provision',%s,UTC_TIMESTAMP(6))""", (app["guild_id"], actor, str(listing)))
            return listing

        return await self._database.transaction(operation)

    async def operator_channel(self, discord_guild_id, channel_id):
        if discord_guild_id != BETA_GUILD:
            return None
        found = await self._database.fetch(f"""SELECT l.owner_discord_id,l.emoji,o.role_id
            FROM realm_listing_operators o JOIN realm_listings l
              ON l.guild_id=o.guild_id AND l.id=o.listing_id
            JOIN mrp_guild mg ON mg.singleton=1 AND mg.guild_id=l.guild_id
            WHERE {MRP_OWNER_FILTER} AND l.archived=0 AND o.channel_id=%s AND o.role_id IS NOT NULL
              AND EXISTS (SELECT 1 FROM audit_events a WHERE a.guild_id=l.guild_id AND a.category='mrp'
                AND a.action='beta_provision' AND a.target_key=CAST(l.id AS CHAR))
            """, (*MRP_OWNER_PARAMS, snowflake(channel_id)))
        return found[0] if len(found) == 1 else None

    async def moderation_search(self, discord_guild_id, term):
        if snowflake(discord_guild_id) != BETA_GUILD or not 2 <= len(term.strip()) <= 255:
            return ()
        return await self._database.fetch(f"""
            SELECT r.id,r.subject_discord_name,r.gamertag_raw,r.banned_from,r.ban_type
            FROM moderation_reports r JOIN mrp_guild mg ON mg.guild_id=r.guild_id AND mg.singleton=1
            WHERE {MRP_OWNER_FILTER}
              AND LOCATE(%s,CONCAT_WS(' ',r.subject_discord_name,r.subject_discord_id_raw,
                                    r.gamertag_raw,r.banned_from,r.ban_type))>0
            ORDER BY r.id DESC LIMIT 25
            """, (*MRP_OWNER_PARAMS, term.strip()))
