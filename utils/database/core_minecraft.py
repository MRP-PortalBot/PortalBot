"""Read historical Realm activity through the centralized Core Beta pool."""

from datetime import datetime, time, timedelta, timezone
import json

from .core_beta import rows
from .core_configuration import BETA_MINECRAFT_CHANNELS, snowflake


class CoreMinecraft:
    def __init__(self, database, guild_id):
        self.guild_id = snowflake(guild_id)
        if self.guild_id not in BETA_MINECRAFT_CHANNELS:
            raise PermissionError("Minecraft is outside the authorized Beta guild.")
        self.database = database

    async def connections(self):
        return await self.database.fetch("""
            SELECT id, realm_id, label, state, COALESCE(JSON_VALUE(settings, '$.is_default'), 0) AS is_default
            FROM realm_connections
            WHERE guild_id=%s ORDER BY label, id
        """, (self.guild_id,))

    async def seasons(self):
        return await self.database.fetch("""SELECT id,season_number,name,status FROM community_seasons
            WHERE guild_id=%s ORDER BY season_number DESC""", (self.guild_id,))

    async def archive_season(self, actor, season_number):
        def operation(conn):
            found = rows(conn, """SELECT status FROM community_seasons
                WHERE guild_id=%s AND season_number=%s FOR UPDATE""", (self.guild_id, season_number))
            if not found or found[0]["status"] == "active":
                raise ValueError("Only a non-active season can be archived.")
            rows(conn, "UPDATE community_seasons SET status='archived' WHERE guild_id=%s AND season_number=%s",
                 (self.guild_id, season_number))
            audit_minecraft(conn, self.guild_id, actor, "archive_season", str(season_number))
        await self.database.transaction(operation)

    async def season(self, season_number=None):
        condition = "status='active'" if season_number is None else "season_number=%s"
        args = (self.guild_id,) if season_number is None else (self.guild_id, season_number)
        result = await self.database.fetch(f"""
            SELECT id, season_number, name, starts_on, ends_on FROM community_seasons
            WHERE guild_id=%s AND {condition}
        """, args)
        return result[0] if result else None

    async def season_display_name(self, season):
        import re

        canonical = season["name"]
        records = await self.database.fetch("""SELECT c.label,JSON_VALUE(h.state,'$.name') AS realm_name
            FROM season_realms sr JOIN realm_connections c ON c.guild_id=sr.guild_id AND c.id=sr.connection_id
            LEFT JOIN realm_panel_sessions h ON h.guild_id=c.guild_id AND h.connection_id=c.id
              AND h.session_key='realm_health'
            WHERE sr.guild_id=%s AND sr.season_id=%s ORDER BY h.updated_at DESC,c.id""",
            (self.guild_id, season["id"]))
        for record in records:
            for value in (record["realm_name"], record["label"]):
                if not isinstance(value, str):
                    continue
                match = re.search(r"(?:\bseason\s*|\bs)(\d+)\s*[:|·–-]\s*(.+)$", value, re.IGNORECASE)
                if match and int(match[1]) == season["season_number"]:
                    provider_name = match[2].strip()
                    if provider_name.casefold().startswith(canonical.casefold() + " "):
                        return provider_name
        return canonical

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

    async def latest_observation(self, connection_id=None, *, season=None):
        filters = ["cs.guild_id=%s", "cs.job='collection'"]
        args = [self.guild_id]
        if connection_id is not None:
            filters.append("cs.connection_id=%s")
            args.append(snowflake(connection_id))
        if season is not None:
            filters.append("""EXISTS (SELECT 1 FROM season_realms sr WHERE
                sr.guild_id=cs.guild_id AND sr.connection_id=cs.connection_id AND sr.season_id=%s)""")
            args.append(season["id"])
        result = await self.database.fetch(f"""SELECT MAX(cs.last_success_at) AS observed
            FROM realm_collection_state cs WHERE {" AND ".join(filters)}""", tuple(args))
        observed = result[0]["observed"] if result else None
        return observed.replace(tzinfo=timezone.utc) if observed else None

    async def season_for_day(self, day):
        result = await self.database.fetch("""SELECT id,season_number,name,starts_on,ends_on FROM community_seasons
            WHERE guild_id=%s AND (starts_on IS NULL OR starts_on<=%s) AND (ends_on IS NULL OR ends_on>=%s)
            ORDER BY (status='active') DESC,season_number DESC LIMIT 1""", (self.guild_id, day, day))
        return result[0] if result else None

    async def status(self, connection_id):
        records = await self.database.fetch("""
            SELECT c.state,p.observed_at,p.online_xuids,t.last_attempt_at,t.last_success_at,t.outcome
            FROM realm_connections c
            LEFT JOIN realm_presence p ON p.guild_id=c.guild_id AND p.connection_id=c.id AND JSON_TYPE(p.online_xuids)='ARRAY'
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

    async def realm_health(self, identifier):
        found = await self.database.fetch("""SELECT state,updated_at FROM realm_panel_sessions
            WHERE guild_id=%s AND connection_id=%s AND session_key='realm_health'""",
            (self.guild_id, identifier))
        return (json.loads(found[0]["state"]) | {"updated_at": found[0]["updated_at"]}) if found else None

    async def record_health(self, connection, state, name=None):
        await self.database.transaction(lambda conn: rows(conn, """
            INSERT INTO realm_panel_sessions(guild_id,connection_id,session_key,state,updated_at)
            SELECT guild_id,id,'realm_health',%s,UTC_TIMESTAMP(6) FROM realm_connections
              WHERE guild_id=%s AND id=%s AND auth_ref=%s AND state='authorized'
            ON DUPLICATE KEY UPDATE state=VALUES(state),updated_at=VALUES(updated_at)
        """, (json.dumps({"state": state, "name": name}), self.guild_id, connection["id"], connection["auth_ref"])))

    async def last_metrics(self, identifier):
        from utils.minecraft.bedrock.metrics import Metrics
        from utils.minecraft.bedrock.models import Snapshot

        found = await self.database.fetch("""SELECT state,updated_at FROM realm_panel_sessions
            WHERE guild_id=%s AND connection_id=%s AND session_key='realm_metrics'""",
            (self.guild_id, identifier))
        if not found:
            return None
        data = json.loads(found[0]["state"])
        return Snapshot(Metrics(data["online"], data["values"]), found[0]["updated_at"].replace(tzinfo=timezone.utc))

    async def record_metrics(self, connection, snapshot):
        await self.database.transaction(lambda conn: rows(conn, """
            INSERT INTO realm_panel_sessions(guild_id,connection_id,session_key,state,updated_at)
            SELECT guild_id,id,'realm_metrics',%s,%s FROM realm_connections
              WHERE guild_id=%s AND id=%s AND auth_ref=%s AND state='authorized'
            ON DUPLICATE KEY UPDATE state=VALUES(state),updated_at=VALUES(updated_at)
        """, (json.dumps({"online": snapshot.data.online, "values": snapshot.data.values}),
              snapshot.observed_at.astimezone(timezone.utc).replace(tzinfo=None),
              self.guild_id, connection["id"], connection["auth_ref"])))

    async def current_online_estimates(self, connection_id, snapshot):
        if not snapshot or snapshot["outcome"] != "success" or not snapshot["observed_at"]:
            return {}
        stamp = snapshot["observed_at"].replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        if not timedelta(0) <= now - stamp <= timedelta(seconds=45):
            return {}
        found = await self.database.fetch("""SELECT state FROM realm_panel_sessions
            WHERE guild_id=%s AND connection_id=%s AND session_key='live_online_since' AND updated_at=%s""",
            (self.guild_id, snowflake(connection_id), snapshot["observed_at"]))
        if not found:
            return {}
        return {xuid: max(0, (now - datetime.fromisoformat(instant)).total_seconds())
                for xuid, instant in json.loads(found[0]["state"]).items()}

    async def cached_player_names(self, connection_id=None):
        clause = "" if connection_id is None else " AND connection_id=%s"
        args = (self.guild_id,) if connection_id is None else (self.guild_id, snowflake(connection_id))
        found = await self.database.fetch(f"""SELECT state FROM realm_panel_sessions WHERE
            guild_id=%s AND session_key='player_names'{clause} ORDER BY updated_at""", args)
        names = {}
        for record in found:
            names.update(json.loads(record["state"]))
        return names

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

    async def audit(self, actor, action, target):
        await self.database.transaction(
            lambda conn: audit_minecraft(conn, self.guild_id, actor, action, target)
        )

    async def authorized_connections(self, connection_id=None):
        condition = "" if connection_id is None else " AND id=%s"
        args = (self.guild_id,) if connection_id is None else (self.guild_id, snowflake(connection_id))
        return await self.database.fetch(f"""
            SELECT id,realm_id,label,auth_ref,JSON_VALUE(settings,'$.account_ref') AS account_ref
            FROM realm_connections
            WHERE guild_id=%s AND state='authorized' AND auth_ref IS NOT NULL{condition}
        """, args)

    async def connect(self, actor, account_ref, realm_id, label):
        from uuid import uuid4

        def operation(conn):
            rows(conn, """
                INSERT INTO realm_connections(guild_id,realm_id,label,state,auth_ref,settings,interval_seconds)
                VALUES(%s,%s,%s,'authorized',%s,JSON_OBJECT('account_ref',%s),300)
                ON DUPLICATE KEY UPDATE state='authorized', auth_ref=VALUES(auth_ref),
                  interval_seconds=300, settings=JSON_SET(COALESCE(settings,JSON_OBJECT()),'$.account_ref',%s)
            """, (self.guild_id, snowflake(realm_id), label[:255], uuid4().hex, account_ref, account_ref))
            audit_minecraft(conn, self.guild_id, actor, "connect_realm", str(realm_id))

        await self.database.transaction(operation)

    async def disconnect(self, actor, connection_id):
        def operation(conn):
            found = rows(conn, "SELECT state FROM realm_connections WHERE guild_id=%s AND id=%s FOR UPDATE",
                         (self.guild_id, snowflake(connection_id)))
            if not found:
                raise ValueError("Connection is unavailable in this guild.")
            if found[0]["state"] != "authorized":
                return
            rows(conn, """UPDATE realm_connections SET state='disabled', auth_ref=NULL
                         WHERE guild_id=%s AND id=%s""", (self.guild_id, connection_id))
            audit_minecraft(conn, self.guild_id, actor, "disconnect_realm", str(connection_id))

        await self.database.transaction(operation)

    async def revoke_connections(self, actor, ref):
        def operation(conn):
            rows(conn, """
                UPDATE realm_connections SET state='disabled', auth_ref=NULL
                WHERE guild_id=%s AND state='authorized' AND JSON_VALUE(settings,'$.account_ref')=%s
            """, (self.guild_id, ref))
            audit_minecraft(conn, self.guild_id, actor, "revoke_account", ref)

        await self.database.transaction(operation)

    async def collection_result(self, connection, outcome, observed_at=None, players=()):
        from hashlib import sha256

        def operation(conn):
            found = rows(conn, """
                SELECT id FROM realm_connections WHERE guild_id=%s AND id=%s
                 AND state='authorized' AND auth_ref=%s FOR UPDATE
            """, (self.guild_id, connection["id"], connection["auth_ref"]))
            if not found:
                return
            identity = (self.guild_id, connection["id"])
            result = outcome
            if observed_at is not None:
                stamp = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
                previous = rows(conn, """
                    SELECT t.last_success_at,p.online_xuids
                    FROM realm_collection_state t JOIN realm_presence p ON p.guild_id=t.guild_id
                      AND p.connection_id=t.connection_id AND p.observed_at=t.last_success_at
                    WHERE t.guild_id=%s AND t.connection_id=%s AND t.job='collection' AND t.outcome='success'
                """, identity)
                complete = all(type(player.online) is bool for player in players)
                if not complete:
                    result = "incomplete"
                online = [player for player in players if player.online is True]
                xuids = sorted({str(snowflake(player.xuid)) for player in online})
                roster = xuids if complete else {"outcome": result, "online": xuids}
                rows(conn, """
                    INSERT IGNORE INTO realm_presence(guild_id,connection_id,observed_at,online_xuids)
                    VALUES(%s,%s,%s,%s)
                """, (*identity, stamp, json.dumps(roster)))
                if previous and complete:
                    start = previous[0]["last_success_at"]
                    if timedelta(0) < stamp - start <= timedelta(seconds=45):
                        with conn.cursor() as cursor:
                            sessions = [
                                (*identity, xuid, sha256(f"{xuid}:{start}:{stamp}".encode()).hexdigest(), start, stamp)
                                for xuid in sorted(set(json.loads(previous[0]["online_xuids"])))
                            ]
                            if sessions:
                                cursor.executemany("""
                                    INSERT IGNORE INTO realm_sessions
                                      (guild_id,connection_id,xuid,session_key,started_at,ended_at,method)
                                    VALUES (%s,%s,%s,%s,%s,%s,'live_presence')
                                """, sessions)
                if complete:
                    saved = rows(conn, """SELECT state,updated_at FROM realm_panel_sessions
                        WHERE guild_id=%s AND connection_id=%s AND session_key='live_online_since'""", identity)
                    continuous = (previous and saved and saved[0]["updated_at"] == previous[0]["last_success_at"]
                                  and timedelta(0) < stamp - saved[0]["updated_at"] <= timedelta(seconds=45))
                    continuity = json.loads(saved[0]["state"]) if continuous else {}
                    sample = observed_at.astimezone(timezone.utc).isoformat()
                    starts = {xuid: continuity.get(xuid, sample) for xuid in xuids}
                    rows(conn, """INSERT INTO realm_panel_sessions(guild_id,connection_id,session_key,state,updated_at)
                        VALUES(%s,%s,'live_online_since',%s,%s)
                        ON DUPLICATE KEY UPDATE state=VALUES(state),updated_at=VALUES(updated_at)""",
                        (*identity, json.dumps(starts), stamp))
                names = {str(snowflake(player.xuid)): player.name[:64] for player in online if player.name}
                if names:
                    rows(conn, """
                        INSERT INTO realm_panel_sessions(guild_id,connection_id,session_key,state,updated_at)
                        VALUES(%s,%s,'player_names',%s,UTC_TIMESTAMP(6))
                        ON DUPLICATE KEY UPDATE state=JSON_MERGE_PATCH(state,VALUES(state)),updated_at=VALUES(updated_at)
                    """, (*identity, json.dumps(names)))
                if not complete:
                    stamp = None
            else:
                stamp = None
                rows(conn, """
                    INSERT IGNORE INTO realm_presence(guild_id,connection_id,observed_at,online_xuids)
                    VALUES(%s,%s,UTC_TIMESTAMP(6),%s)
                """, (*identity, json.dumps({"outcome": result})))
            rows(conn, """
                INSERT INTO realm_collection_state(guild_id,connection_id,job,last_attempt_at,last_success_at,outcome)
                VALUES(%s,%s,'collection',UTC_TIMESTAMP(6),%s,%s)
                ON DUPLICATE KEY UPDATE last_attempt_at=VALUES(last_attempt_at),
                last_success_at=COALESCE(VALUES(last_success_at),last_success_at),outcome=VALUES(outcome)
            """, (*identity, stamp, result))

        await self.database.transaction(operation)


    async def import_activity(self, actor, connection, observations):
        from hashlib import sha256

        def operation(conn):
            identity = (self.guild_id, connection["id"])
            valid = rows(conn, """SELECT id FROM realm_connections
                WHERE guild_id=%s AND id=%s AND auth_ref=%s AND state='authorized' FOR UPDATE""",
                (*identity, connection["auth_ref"]))
            if not valid:
                raise ValueError("The connection changed. Preview the import again.")
            inserted = 0
            with conn.cursor() as cursor:
                for item in observations:
                    start = item.start.astimezone(timezone.utc).replace(tzinfo=None)
                    end = item.end.astimezone(timezone.utc).replace(tzinfo=None)
                    evidence = sha256(f"stories:{item.xuid}:{start}:{end}".encode()).hexdigest()
                    cursor.execute("""INSERT IGNORE INTO realm_observations
                        (guild_id,connection_id,evidence_key,xuid,provider,raw_start,raw_end,parsed_start,parsed_end,status,
                         first_observed,last_observed)
                        VALUES(%s,%s,%s,%s,'bedrock_stories',%s,%s,%s,%s,'observed',UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))""",
                        (*identity, evidence, item.xuid, item.raw_start, item.raw_end, start, end))
                    if cursor.rowcount:
                        cursor.execute("""INSERT IGNORE INTO realm_sessions
                            (guild_id,connection_id,session_key,xuid,started_at,ended_at,method)
                            VALUES(%s,%s,%s,%s,%s,%s,'stories_timeline')""",
                            (*identity, evidence, item.xuid, start, end))
                        inserted += cursor.rowcount
            audit_minecraft(conn, self.guild_id, actor, "backfill_activity", str(connection["id"]))
            return inserted

        return await self.database.transaction(operation)

    async def save_season(self, actor, number, name, start, end, logo):
        from urllib.parse import urlsplit

        if not 1 <= number < 2**31 or not name or (start and end and start > end):
            raise ValueError("Invalid season number, name or dates")
        if logo:
            url = urlsplit(logo)
            if url.scheme != "https" or url.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}:
                raise ValueError("Use an HTTPS Discord CDN logo URL")
        def operation(conn):
            rows(conn, """
                INSERT INTO community_seasons(guild_id,season_number,name,starts_on,ends_on)
                VALUES(%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE name=VALUES(name),starts_on=VALUES(starts_on),ends_on=VALUES(ends_on)
            """, (self.guild_id, number, name, start, end))
            feature = f"season.{number}"
            rows(conn, """
                INSERT INTO guild_branding(guild_id,feature,thumbnail)
                VALUES(%s,%s,%s) ON DUPLICATE KEY UPDATE thumbnail=VALUES(thumbnail)
            """, (self.guild_id, feature, logo or None))
            audit_minecraft(conn, self.guild_id, actor, "save_season", str(number))

        await self.database.transaction(operation)

    async def activate_season(self, actor, number, connections):
        identifiers = {snowflake(value) for value in connections}

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild_id,))
            guild_connections = rows(conn, "SELECT id FROM realm_connections WHERE guild_id=%s", (self.guild_id,))
            if not identifiers.issubset({row["id"] for row in guild_connections}):
                raise ValueError("Every selected connection must belong to this guild")
            target = rows(conn, """
                SELECT id,status FROM community_seasons WHERE guild_id=%s AND season_number=%s FOR UPDATE
            """, (self.guild_id, number))
            if not target or target[0]["status"] == "archived":
                raise ValueError("Choose an available season")
            season_id = target[0]["id"]
            rows(conn, """
                UPDATE community_seasons SET status='historical'
                WHERE guild_id=%s AND status='active' AND id<>%s
            """, (self.guild_id, season_id))
            rows(conn, "UPDATE community_seasons SET status='active' WHERE guild_id=%s AND id=%s",
                 (self.guild_id, season_id))
            for connection_id in identifiers:
                rows(conn, """
                    INSERT IGNORE INTO season_realms(guild_id,season_id,connection_id) VALUES(%s,%s,%s)
                """, (self.guild_id, season_id, connection_id))
            audit_minecraft(conn, self.guild_id, actor, "activate_season", str(number))

        await self.database.transaction(operation)

    async def publication_config(self, actor, kind, connection_id, settings, *, stage=False, confirm=False, expected=None):
        if kind not in {"panel", "timeline", "leaderboard", "story", "metrics"}:
            raise ValueError("Unknown publication feature")
        if kind in {"panel", "story", "metrics"} and connection_id is None:
            raise ValueError("Choose a Realm connection")
        key = f"config:{kind}:{connection_id or 'community'}"
        storage_kind = "panel" if kind == "metrics" else kind
        channel = BETA_MINECRAFT_CHANNELS[self.guild_id]

        def operation(conn):
            if connection_id is not None:
                found = rows(conn, "SELECT id FROM realm_connections WHERE guild_id=%s AND id=%s",
                             (self.guild_id, snowflake(connection_id)))
                if not found:
                    raise ValueError("Connection is unavailable in this guild")
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild_id,))
            current = rows(conn, """SELECT details FROM realm_publications
                WHERE guild_id=%s AND kind=%s AND publication_key=%s FOR UPDATE""", (self.guild_id, storage_kind, key))
            if expected is not None and (json.loads(current[0]["details"]) if current else {}) != expected:
                raise ValueError("This publication changed. Reopen the settings.")
            active = json.loads(current[0]["details"]) if current else {"enabled": False}
            if confirm and active.get("pending_configuration") != settings:
                raise ValueError("These publication settings changed. Review the new draft.")
            details = active | {"pending_configuration": settings} if stage else settings
            rows(conn, """
                INSERT INTO realm_publications(guild_id,connection_id,kind,publication_key,channel_id,state,details)
                VALUES(%s,%s,%s,%s,%s,'configuration',%s)
                ON DUPLICATE KEY UPDATE details=VALUES(details)
            """, (self.guild_id, connection_id, storage_kind, key, channel, json.dumps(details)))
            action = "stage_publication" if stage else "activate_publication" if confirm else "configure_publication"
            audit_minecraft(conn, self.guild_id, actor, action, key)

        await self.database.transaction(operation)

    async def publication_configs(self):
        records = await self.database.fetch("""
            SELECT kind,connection_id,details,publication_key FROM realm_publications
            WHERE guild_id=%s AND channel_id=%s AND state='configuration'
        """, (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id]))
        for record in records:
            record["details"] = json.loads(record["details"])
            if record["publication_key"].startswith("config:metrics:"):
                record["kind"] = "metrics"
        return records

    async def publication_options(self, kind, connection_id):
        for row in await self.publication_configs():
            if row["kind"] == kind and row["connection_id"] == connection_id:
                return row["details"]
        return {}

    async def repair_candidates(self):
        return await self.database.fetch("""SELECT kind,publication_key,message_id FROM realm_publications
            WHERE guild_id=%s AND channel_id=%s AND state='published' AND message_id IS NOT NULL
            ORDER BY id DESC""", (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id]))

    async def mark_missing_publication(self, actor, record):
        def operation(conn):
            with conn.cursor() as cursor:
                cursor.execute("""UPDATE realm_publications SET state='repair',message_id=NULL,signature=NULL
                    WHERE guild_id=%s AND channel_id=%s AND kind=%s AND publication_key=%s
                    AND message_id=%s AND state='published'""",
                    (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], record["kind"],
                     record["publication_key"], record["message_id"]))
                if cursor.rowcount != 1:
                    raise ValueError("The publication changed. Reopen the repair view.")
            audit_minecraft(conn, self.guild_id, actor, "repair_publication", record["publication_key"])
        await self.database.transaction(operation)

    async def reserve_publication(self, kind, key, connection_id, day=None, *, archive=None):
        channel = BETA_MINECRAFT_CHANNELS[self.guild_id]
        def operation(conn):
            with conn.cursor() as cursor:
                cursor.execute("""
                    INSERT IGNORE INTO realm_publications
                    (guild_id,connection_id,kind,publication_key,channel_id,state,local_date,pending_since,details)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),%s)
                """, (self.guild_id, connection_id, kind, key, channel,
                      "archived" if archive is not None else "sending", day,
                      json.dumps(archive) if archive is not None else None))
                created = cursor.rowcount == 1
                if not created and archive is None:
                    cursor.execute("""UPDATE realm_publications SET state='sending',pending_since=UTC_TIMESTAMP(6)
                        WHERE guild_id=%s AND channel_id=%s AND kind=%s AND publication_key=%s AND state='repair'""",
                        (self.guild_id, channel, kind, key))
                    created = cursor.rowcount == 1
            if created:
                return True, None
            found = rows(conn, """
                SELECT message_id FROM realm_publications
                WHERE guild_id=%s AND kind=%s AND publication_key=%s AND channel_id=%s AND state='published'
            """, (self.guild_id, kind, key, channel))
            return False, found[0]["message_id"] if found else None

        return await self.database.transaction(operation)

    async def pending_publication(self, kind, key):
        found = await self.database.fetch("""SELECT pending_since FROM realm_publications
            WHERE guild_id=%s AND channel_id=%s AND kind=%s AND publication_key=%s AND state='sending'""",
            (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], kind, key))
        return found[0]["pending_since"] if found else None

    async def panel_for_message(self, message_id):
        found = await self.database.fetch("""
            SELECT p.connection_id FROM realm_publications p JOIN realm_publications c
              ON c.guild_id=p.guild_id AND c.connection_id=p.connection_id AND c.kind='panel'
            WHERE p.guild_id=%s AND p.channel_id=%s AND p.message_id=%s AND p.kind='panel'
              AND p.state='published' AND c.state='configuration' AND c.publication_key LIKE 'config:panel:%%'
              AND JSON_EXTRACT(c.details,'$.enabled')=JSON_EXTRACT('true','$')
        """, (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], snowflake(message_id)))
        return found[0]["connection_id"] if found else None

    async def published_message(self, kind, key):
        found = await self.database.fetch("""SELECT kind,publication_key,message_id,signature FROM realm_publications
            WHERE guild_id=%s AND channel_id=%s AND kind=%s AND publication_key=%s AND state='published'""",
            (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], kind, key))
        return found[0] if found else None

    async def publication_signature(self, kind, key):
        found = await self.database.fetch("""SELECT signature FROM realm_publications
            WHERE guild_id=%s AND channel_id=%s AND kind=%s AND publication_key=%s AND state='published'""",
            (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], kind, key))
        return found[0]["signature"] if found else None

    async def record_publication_signature(self, kind, key, signature):
        await self.database.transaction(lambda conn: rows(conn, """
            UPDATE realm_publications SET signature=%s WHERE guild_id=%s AND channel_id=%s
                AND kind=%s AND publication_key=%s AND state='published'
        """, (signature, self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], kind, key)))

    async def finish_publication(self, kind, key, message_id):
        await self.database.transaction(lambda conn: rows(conn, """
            UPDATE realm_publications SET message_id=%s,state='published',pending_since=NULL
            WHERE guild_id=%s AND kind=%s AND publication_key=%s AND state='sending' AND channel_id=%s
        """, (message_id, self.guild_id, kind, key, BETA_MINECRAFT_CHANNELS[self.guild_id])))

    async def leaderboard_for_message(self, message_id):
        found = await self.database.fetch("""
            SELECT p.connection_id,COALESCE(JSON_VALUE(c.details,'$.scope'),'current') AS scope,
                   JSON_VALUE(c.details,'$.season') AS season,
                   JSON_EXTRACT(c.details,'$.realm_only')=JSON_EXTRACT('true','$') AS realm_only
            FROM realm_publications p JOIN realm_publications c
              ON c.guild_id=p.guild_id AND c.kind=p.kind AND (c.connection_id <=> p.connection_id)
            WHERE p.guild_id=%s AND p.channel_id=%s AND p.message_id=%s AND p.kind='leaderboard'
              AND p.state='published' AND c.state='configuration' AND JSON_EXTRACT(c.details,'$.enabled')=JSON_EXTRACT('true','$')
        """, (self.guild_id, BETA_MINECRAFT_CHANNELS[self.guild_id], snowflake(message_id)))
        return found[0] if found else None

    async def linked_xuid(self, discord_id):
        records = await self.database.fetch("""
            SELECT a.xuid FROM verified_minecraft_accounts a
            JOIN guild_profiles p ON p.discord_id=a.discord_id AND p.guild_id=%s
            WHERE a.discord_id=%s
        """, (self.guild_id, snowflake(discord_id)))
        return str(records[0]["xuid"]) if records else None


    async def set_staff_role(self, actor, role_id, grant):
        args = (self.guild_id, snowflake(role_id))

        def operation(conn):
            if grant:
                rows(conn, """
                    INSERT IGNORE INTO guild_role_grants(guild_id,module,role_id)
                    VALUES(%s,'minecraft',%s)
                """, args)
            else:
                rows(conn, """
                    DELETE FROM guild_role_grants WHERE guild_id=%s AND module='minecraft' AND role_id=%s
                """, args)
            audit_minecraft(conn, self.guild_id, actor, "grant_staff" if grant else "revoke_staff", str(role_id))

        await self.database.transaction(operation)


def audit_minecraft(conn, guild_id, actor, action, target):
    rows(conn, """
        INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
        VALUES(%s,%s,'minecraft',%s,%s,UTC_TIMESTAMP(6))
    """, (guild_id, snowflake(actor), action, target))
