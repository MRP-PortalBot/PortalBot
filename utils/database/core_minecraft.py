"""Read historical Realm activity through the centralized Core Beta pool."""

from datetime import datetime, time, timedelta, timezone
import json

from .core_beta import rows
from .core_configuration import BETA_GUILD, snowflake


class CoreMinecraft:
    def __init__(self, database, guild_id):
        self.guild_id = snowflake(guild_id)
        if self.guild_id != BETA_GUILD:
            raise PermissionError("Minecraft is outside the authorized Beta guild.")
        self.database = database

    async def connections(self):
        return await self.database.fetch("""
            SELECT id, label, state, COALESCE(JSON_VALUE(settings, '$.is_default'), 0) AS is_default
            FROM realm_connections
            WHERE guild_id=%s ORDER BY label, id
        """, (self.guild_id,))

    async def season(self, season_number=None):
        condition = "status='active'" if season_number is None else "season_number=%s"
        args = (self.guild_id,) if season_number is None else (self.guild_id, season_number)
        result = await self.database.fetch(f"""
            SELECT id, season_number, name, starts_on, ends_on FROM community_seasons
            WHERE guild_id=%s AND {condition}
        """, args)
        return result[0] if result else None

    async def sessions(self, *, connection_id=None, season=None, start=None, end=None, zone=timezone.utc):
        filters = ["s.guild_id=%s"]
        args = [self.guild_id]
        join = ""
        if season:
            join = """
                JOIN season_realms sr ON sr.guild_id=s.guild_id
                  AND sr.connection_id=s.connection_id AND sr.season_id=%s
            """
            args.insert(0, season["id"])
        if connection_id is not None:
            filters.append("s.connection_id=%s")
            args.append(snowflake(connection_id))
        if start is not None:
            filters.append("s.ended_at>%s")
            args.append(start.astimezone(timezone.utc).replace(tzinfo=None))
        if end is not None:
            filters.append("s.started_at<%s")
            args.append(end.astimezone(timezone.utc).replace(tzinfo=None))
        boundaries = ", sr.starts_at AS realm_start, sr.ends_at AS realm_end" if season else ""
        records = await self.database.fetch(f"""
            SELECT s.connection_id, s.xuid, s.started_at, s.ended_at, s.method,
                   s.derived_at {boundaries}
            FROM realm_sessions s {join}
            WHERE {" AND ".join(filters)}
        """, tuple(args))
        if season is None:
            return records
        season_start = season["starts_on"]
        season_end = season["ends_on"]

        def midnight(day):
            return datetime.combine(day, time.min, zone).astimezone(timezone.utc).replace(tzinfo=None)

        starts_at = midnight(season_start) if season_start else None
        ends_at = midnight(season_end + timedelta(days=1)) if season_end and season_end < datetime.max.date() else None
        for record in records:
            lower = [record["started_at"], record["realm_start"], starts_at]
            upper = [record["ended_at"], record["realm_end"], ends_at]
            record["started_at"] = max(value for value in lower if value is not None)
            record["ended_at"] = min(value for value in upper if value is not None)
        return [record for record in records if record["started_at"] < record["ended_at"]]

    async def set_default(self, actor_id, connection_id):
        actor_id, connection_id = snowflake(actor_id), snowflake(connection_id)

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild_id,))
            records = rows(conn, """
                SELECT id, COALESCE(JSON_VALUE(settings, '$.is_default'), 0) AS is_default
                FROM realm_connections WHERE guild_id=%s FOR UPDATE
            """, (self.guild_id,))
            if connection_id not in {record["id"] for record in records}:
                raise ValueError("Choose a connection from this guild.")
            previous = [record["id"] for record in records if int(record["is_default"])]
            if previous == [connection_id]:
                return
            rows(conn, """
                UPDATE realm_connections
                SET settings=JSON_SET(COALESCE(settings, JSON_OBJECT()), '$.is_default', id=%s)
                WHERE guild_id=%s AND (id=%s OR JSON_VALUE(settings,'$.is_default')=1)
            """, (connection_id, self.guild_id, connection_id))
            rows(conn, """
                INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,
                    previous_value,current_value,occurred_at)
                VALUES(%s,%s,'minecraft','set_default','connection',%s,%s,UTC_TIMESTAMP(6))
            """, (self.guild_id, actor_id, json.dumps(previous), json.dumps(connection_id)))

        await self.database.transaction(operation)

    async def status(self, connection_id):
        records = await self.database.fetch("""
            SELECT c.state,p.observed_at,p.online_xuids,t.last_attempt_at,t.last_success_at,t.outcome
            FROM realm_connections c
            LEFT JOIN realm_presence p ON p.guild_id=c.guild_id AND p.connection_id=c.id
            LEFT JOIN realm_collection_state t ON t.guild_id=c.guild_id AND t.connection_id=c.id AND t.job='collection'
            WHERE c.guild_id=%s AND c.id=%s
            ORDER BY p.observed_at DESC LIMIT 1
        """, (self.guild_id, snowflake(connection_id)))
        return records[0] if records else None

    async def player_names(self, xuids):
        if not xuids:
            return {}
        placeholders = ",".join(["%s"] * len(xuids))
        records = await self.database.fetch(f"""
            SELECT a.xuid, a.gamertag, gp.discord_id FROM verified_minecraft_accounts a
            JOIN guild_profiles gp ON gp.discord_id=a.discord_id AND gp.guild_id=%s
            WHERE a.xuid IN ({placeholders})
        """, (self.guild_id, *xuids))
        return {str(record["xuid"]): record for record in records}

    async def presence(self, *, connection_id=None, season=None, start=None, end=None):
        filters = ["p.guild_id=%s"]
        args = [self.guild_id]
        join = ""
        if season:
            join = """
                JOIN season_realms sr ON sr.guild_id=p.guild_id
                  AND sr.connection_id=p.connection_id AND sr.season_id=%s
            """
            args.insert(0, season["id"])
            filters.append("(sr.starts_at IS NULL OR p.observed_at>=sr.starts_at)")
            filters.append("(sr.ends_at IS NULL OR p.observed_at<=sr.ends_at)")
        if connection_id is not None:
            filters.append("p.connection_id=%s")
            args.append(snowflake(connection_id))
        if start is not None:
            filters.append("p.observed_at>=%s")
            args.append(start.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(seconds=45))
        if end is not None:
            filters.append("p.observed_at<=%s")
            args.append(end.astimezone(timezone.utc).replace(tzinfo=None) + timedelta(seconds=45))
        return await self.database.fetch(f"""
            SELECT p.connection_id, p.observed_at, p.online_xuids FROM realm_presence p {join}
            WHERE {" AND ".join(filters)}
            ORDER BY p.connection_id,p.observed_at
        """, tuple(args))
