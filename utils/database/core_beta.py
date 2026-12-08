"""Bounded async database access for the PortalBot Core Beta deployment."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from queue import LifoQueue

import pymysql
from pymysql.cursors import DictCursor

from migrations import phase5_progress, phase6


CORE_HOST = "8adce65d.db.apollopanel.com"
CORE_PORT = 5434
CORE_SCHEMA = "s103498_PortalBot_Core_Beta"
SCHEMA_VERSION = 1
SCHEMA_SHA256 = "4b72fd040a1689eab326af64f97c0fe26acdcc67168504daec2f1f55815a9077"
FOREIGN_KEY_COUNT = 96
DISCONNECTED = {2006, 2013, 2055}
APPROVED_TABLES = frozenset("""
    guilds players guild_preferences guild_branding guild_modules
    guild_routes community_card_settings platform_permits guild_member_permissions guild_role_grants
    guild_profiles membership_events verified_minecraft_accounts minecraft_account_history minecraft_account_conflicts
    community_seasons season_participation questions question_votes daily_question_settings
    daily_question_state daily_question_posts question_rotation question_suggestions mrp_guild
    moderation_reports mrp_profile_affiliations realm_listings realm_listing_applications realm_listing_operators
    realm_owner_checkins realm_directory_state level_settings level_scores level_role_thresholds
    level_reward_history level_import_history user_reminders guild_rules competition_settings
    competitions competition_participants competition_entries competition_votes competition_results
    audit_events realm_connections season_realms realm_observations realm_sessions
    realm_session_evidence realm_presence realm_collection_state realm_publications realm_panel_sessions
    attendance_policies attendance_periods attendance_checkins attendance_deliveries gallery_collections
    gallery_entries gallery_story_imports website_integrations gallery_website_publications application_forms
    community_applications website_application_requests community_guides guide_acknowledgements map_marker_questions
    map_markers schema_versions migration_sources migration_batches migration_records
""".split())

REQUIRED_COLUMNS = {
    "schema_versions": {"version", "artifact_sha256"},
    "guilds": {"guild_id"},
    "guild_preferences": {"guild_id", "timezone", "setup_step"},
    "guild_branding": {"guild_id", "feature"},
    "guild_routes": {"guild_id", "route", "channel_id", "role_id", "message_id"},
    "guild_modules": {"guild_id", "module", "enabled"},
    "platform_permits": {"discord_id", "tier"},
    "guild_member_permissions": {"guild_id", "member_id", "permission"},
    "guild_role_grants": {"guild_id", "module", "role_id"},
    "players": {"discord_id", "unverified_xbox_gamertag"},
    "guild_profiles": {"guild_id", "discord_id", "active"},
    "membership_events": {"guild_id", "discord_id"},
    "verified_minecraft_accounts": {"discord_id", "xuid", "gamertag"},
    "minecraft_account_history": {"discord_id", "xuid"},
    "minecraft_account_conflicts": {"claimant_id", "incumbent_id", "xuid"},
    "mrp_guild": {"guild_id"},
    "mrp_profile_affiliations": {"guild_id", "discord_id"},
    "audit_events": {"guild_id", "actor_id", "action"},
}


class CoreDatabaseError(RuntimeError):
    """A database error safe to expose in application startup logs."""


def rows(connection, sql, parameters=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchall()


class CoreBetaDatabase:
    def __init__(self, *, username, password, size=4):
        if not username or not password or size < 1:
            raise CoreDatabaseError("Core Beta database configuration is incomplete")
        self._credentials = (username, password)
        self._pool = LifoQueue(size)
        for _ in range(size):
            self._pool.put_nowait(None)
        self._workers = ThreadPoolExecutor(max_workers=size, thread_name_prefix="portalbot-core")
        self._validated = False
        self._closed = False

    @classmethod
    def from_environment(cls, environment, application_id):
        expected = environment.get("PORTALBOT_APPLICATION_ID", "")
        target = (
            environment.get("dev_database_ip", "").casefold(),
            environment.get("dev_database_port", ""),
            environment.get("dev_database_schema", ""),
        )
        if environment.get("PORTALBOT_ENV") != "development" or not expected.isdecimal() or str(application_id) != expected:
            raise CoreDatabaseError("Core Beta requires the approved development Discord application")
        if target != (CORE_HOST, str(CORE_PORT), CORE_SCHEMA):
            raise CoreDatabaseError("Development database is outside the authorized Core Beta endpoint")
        user = environment.get("dev_database_username", "")
        if environment.get("PORTALBOT_APPROVED_DEV_DATABASE") != f"{CORE_HOST}:{CORE_PORT}/{CORE_SCHEMA}:{user}":
            raise CoreDatabaseError("Development database approval does not match the selected account")
        if any(environment.get(f"database_{key}") for key in ("ip", "port", "schema", "username", "password")):
            raise CoreDatabaseError("Mixed development and production database settings")
        return cls(username=user, password=environment.get("dev_database_password", ""))

    def _connect(self):
        username, password = self._credentials
        conn = pymysql.connect(
            host=CORE_HOST, port=CORE_PORT, database=CORE_SCHEMA,
            user=username, password=password, charset="utf8mb4", cursorclass=DictCursor,
            # A nonempty TLS configuration forces encryption before authentication.
            # The certificate exception applies only to the hard-pinned Apollo target.
            ssl={"verify_mode": False, "check_hostname": False},
            ssl_verify_cert=False, ssl_verify_identity=False,
            autocommit=True, connect_timeout=8, read_timeout=15, write_timeout=15,
        )
        try:
            status = rows(conn, "SHOW SESSION STATUS LIKE 'Ssl_cipher'")
            if not status or not status[0]["Value"]:
                raise CoreDatabaseError("Core Beta session did not negotiate TLS")
            values = rows(conn, "SELECT DATABASE() AS name, @@foreign_key_checks AS fk, "
                               "@@unique_checks AS uq, @@check_constraint_checks AS ck")[0]
            if values != {"name": CORE_SCHEMA, "fk": 1, "uq": 1, "ck": 1}:
                raise CoreDatabaseError("Core Beta database identity or integrity enforcement failed")
            rows(conn, "SET SESSION time_zone = '+00:00'")
        except BaseException:
            conn.close()
            raise
        return conn

    def _run(self, operation, *, write):
        conn = self._pool.get_nowait()
        try:
            for attempt in range(1 if write else 2):
                try:
                    if conn is None:
                        conn = self._connect()
                    if write:
                        conn.begin()
                    else:
                        rows(conn, "START TRANSACTION READ ONLY")
                    result = operation(conn)
                    if write:
                        conn.commit()
                    else:
                        conn.rollback()
                    return result
                except pymysql.MySQLError as error:
                    code = error.args[0] if error.args and isinstance(error.args[0], int) else None
                    if conn is not None:
                        if conn.open:
                            conn.close()
                        conn = None
                    if write or code not in DISCONNECTED or attempt:
                        raise CoreDatabaseError(f"Core Beta database operation failed (code {code})") from None
                except BaseException:
                    if conn is not None:
                        if conn.open:
                            conn.close()
                        conn = None
                    raise
        finally:
            self._pool.put_nowait(conn)

    async def _submit(self, operation, *, write=False, startup=False):
        if self._closed or not (self._validated or startup):
            raise CoreDatabaseError("Core Beta database has not passed startup validation")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._workers, lambda: self._run(operation, write=write))

    async def start(self):
        await self._submit(self._migrate_and_validate, write=True, startup=True)
        self._validated = True

    def _migrate_and_validate(self, connection):
        lock = rows(connection, "SELECT GET_LOCK('portalbot_core_beta_phase5_schema', 10) AS acquired")[0]
        if lock["acquired"] != 1:
            raise CoreDatabaseError("Core Beta schema migration is busy")
        try:
            version = rows(connection, "SELECT version, LOWER(HEX(artifact_sha256)) AS sha FROM schema_versions ORDER BY version")
            baseline = {"version": SCHEMA_VERSION, "sha": SCHEMA_SHA256}
            upgraded = {"version": 2, "sha": phase5_progress.DIGEST}
            community = {"version": 3, "sha": phase6.DIGEST}
            if tuple(version) not in ((baseline,), (baseline, upgraded), (baseline, upgraded, community)):
                raise CoreDatabaseError("Unsupported Core Beta schema version or checksum")
            version = list(version)
            existing = rows(connection, """SELECT 1 FROM information_schema.TABLES
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='configuration_progress'""")
            if version == [baseline] and not existing:
                self._validate_schema(connection, progress=False)
                rows(connection, phase5_progress.DDL)
            if version == [baseline]:
                rows(connection, phase5_progress.LEVEL_DDL)
            self._validate_schema(connection, progress=True)
            key = rows(connection, """SELECT COLUMN_NAME AS name FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='configuration_progress'
                  AND CONSTRAINT_NAME='PRIMARY' ORDER BY ORDINAL_POSITION""")
            foreign = rows(connection, """SELECT COLUMN_NAME AS name,REFERENCED_TABLE_NAME AS target,
                REFERENCED_COLUMN_NAME AS target_column FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='configuration_progress' AND REFERENCED_TABLE_SCHEMA=DATABASE()""")
            if ([part["name"] for part in key] != ["guild_id", "module", "entity_id"]
                    or list(foreign) != [{"name": "guild_id", "target": "guilds", "target_column": "guild_id"}]):
                raise CoreDatabaseError("Unexpected configuration progress keys")
            if version == [baseline]:
                rows(connection, "INSERT INTO schema_versions(version,artifact_sha256) VALUES(2,UNHEX(%s))",
                     (phase5_progress.DIGEST,))
                connection.commit()
            if community not in version:
                for statement in phase6.DDL:
                    rows(connection, statement)
            extensions = (*phase6.APPLICATION_DDL, *phase6.GALLERY_DDL, *phase6.MARKER_DDL, *phase6.WEBSITE_DDL)
            def column_inventory():
                return {(row["table_name"], row["column_name"]) for row in rows(connection, """
                    SELECT TABLE_NAME AS table_name,COLUMN_NAME AS column_name FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA=DATABASE()""")}
            before = column_inventory()
            expected = {(table, name) for table, names in phase6.COLUMNS.items() for name in names}
            for statement in extensions:
                parts = statement.split()
                column = (parts[2], parts[8])
                expected.add(column)
                if column not in before:
                    rows(connection, statement)
            if not expected <= column_inventory():
                raise CoreDatabaseError("Phase 6 community columns are missing")
            if community not in version:
                rows(connection, "INSERT INTO schema_versions(version,artifact_sha256) VALUES(3,UNHEX(%s))",
                     (phase6.DIGEST,))
                connection.commit()
        finally:
            rows(connection, "SELECT RELEASE_LOCK('portalbot_core_beta_phase5_schema')")

    def _validate_schema(self, connection, *, progress):
        tables = rows(connection, """SELECT TABLE_NAME AS name,TABLE_TYPE AS kind,ENGINE AS engine,
            TABLE_COLLATION AS collation FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()""")
        fks = rows(connection, """SELECT COUNT(*) AS total FROM information_schema.REFERENTIAL_CONSTRAINTS
            WHERE CONSTRAINT_SCHEMA=DATABASE() AND UNIQUE_CONSTRAINT_SCHEMA=DATABASE()""")[0]
        approved = APPROVED_TABLES | ({phase5_progress.TABLE} if progress else set())
        if ({item["name"] for item in tables} != approved
                or any((item["kind"], item["engine"], item["collation"]) !=
                       ("BASE TABLE", "InnoDB", "utf8mb4_unicode_ci") for item in tables)
                or fks["total"] != FOREIGN_KEY_COUNT + progress):
            raise CoreDatabaseError("Core Beta table or foreign-key inventory differs from the approved schema")
        columns = rows(connection, """SELECT TABLE_NAME AS name, COLUMN_NAME AS column_name
            FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()""")
        present = {}
        for item in columns:
            present.setdefault(item["name"], set()).add(item["column_name"])
        if progress and "earning_policy" not in present.get("level_settings", set()):
            raise CoreDatabaseError("Phase 5 leveling policy column is missing")
        if progress and present.get(phase5_progress.TABLE) != phase5_progress.COLUMNS:
            raise CoreDatabaseError("Unexpected configuration progress columns")
        if any(not required <= present.get(name, set()) for name, required in REQUIRED_COLUMNS.items()):
            raise CoreDatabaseError("Core Beta runtime columns are missing")

    async def fetch(self, sql, parameters=()):
        return await self._submit(lambda connection: rows(connection, sql, parameters))

    async def transaction(self, operation):
        return await self._submit(operation, write=True)

    async def close(self):
        self._closed = True
        await asyncio.to_thread(self._workers.shutdown, wait=True)
        while not self._pool.empty():
            conn = self._pool.get_nowait()
            if conn is not None and conn.open:
                conn.close()
