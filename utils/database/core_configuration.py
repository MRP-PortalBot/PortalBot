"""Guild configuration and permission reads scoped to the approved Core schema."""

from dataclasses import dataclass
import json
import os

from .core_beta import rows


BETA_GUILD = 448488274562908170
BETA_CHANNEL = 1577426015578235073
COASTAL_BETA_GUILD = 305767872410419211
COASTAL_BETA_CHANNEL = 1578497285409480907
MRP_TEST_GUILD = 587495640502763521
MRP_TEST_CHANNEL = 1578922797949001939
BETA_TEST_CHANNELS = {
    BETA_GUILD: BETA_CHANNEL,
    COASTAL_BETA_GUILD: COASTAL_BETA_CHANNEL,
    MRP_TEST_GUILD: MRP_TEST_CHANNEL,
}
BETA_MINECRAFT_CHANNELS = BETA_TEST_CHANNELS
SYNTHETIC_ID_START = 2**62
SYNTHETIC_GUILD_END = SYNTHETIC_ID_START + 2**61 - 1
# The correction records the exact genuine owner after validating the protected policy.
MRP_OWNER_FILTER = """(
    mg.guild_id BETWEEN %s AND %s OR (
        mg.guild_id<%s AND EXISTS (
            SELECT 1 FROM audit_events a WHERE a.guild_id=mg.guild_id AND a.category='migration'
              AND a.action='phase4f_bind_genuine_mrp' AND a.target_key=%s
        )
    )
)"""
MRP_OWNER_PARAMS = (SYNTHETIC_ID_START, SYNTHETIC_GUILD_END, SYNTHETIC_ID_START, str(BETA_GUILD))
COMMUNITY_MODULES = {"applications": "Applications", "guides": "Guides", "gallery": "Galleries",
                     "map_markers": "Map Markers", "website": "Website Integration"}
KNOWN_MODULES = frozenset(COMMUNITY_MODULES) | frozenset({
    "daily_questions", "build", "levels", "profile", "realm_profiles", "realm_management",
    "rules", "moderation", "welcome", "minecraft",
})
MRP_MODULES = frozenset({"realm_profiles", "realm_management", "moderation"})
PREFERENCES = {
    "server_name": "display_name", "server_desc": "description", "server_invite": "invite_url",
    "timezone": "timezone", "nickname": "nickname", "enable_weekly_audit": "weekly_audit", "prefix": "prefix",
}
LEVEL_FIELDS = {"cooldown_time": "cooldown_seconds", "points_per_message": "points_per_message"}
EXTRA_FIELDS = {
    "other_info_1_title": (0, "title"), "other_info_1_text": (0, "text"),
    "other_info_2_title": (1, "title"), "other_info_2_text": (1, "text"),
}
CARD_FIELDS = frozenset({"inherit_branding", "title", "accent", "background", "logo", "visible", "ordering", "roles"})
ROLE_ROUTES = {"admin_role": "legacy_admin_review", "announce_role_id": "competition.local.announce"}
DELEGATED_MODULES = frozenset({"applications", "guides", "gallery", "map_markers","profile", "daily_questions", "build", "rules", "levels", "moderation", "minecraft"})
ROUTES = {
    "welcome_channel": "welcome", "rule_channel": "rules", "bannedlist_response_channel": "moderation",
    "daily_question_channel": "daily_questions.post", "question_suggest_channel": "daily_questions.suggestions",
    "realm_channel_response": "realm_response", "monthly_checkin_channel": "realm_directory.checkin",
    "audit_channel": "configuration.audit", "announce_channel_id": "competition.local.announce",
    "discussion_channel_id": "competition.local.discussion", "rules_channel_id": "competition.local.rules",
    "submission_forum_id": "competition.local.submission_forum_id", "bot_spam_channel": "bot_spam",
    "general_channel": "general", "mod_channel": "mod", "message_log": "message_log",
    "member_log": "member_log", "server_log": "server_log",
}
BRANDING_FIELDS = frozenset({"author_name", "author_icon", "color", "thumbnail", "footer_text", "footer_icon", "banner"})


def approved_build_forum_id(guild_id):
    if guild_id not in BETA_TEST_CHANNELS:
        return None
    try:
        configured = json.loads(os.getenv("PORTALBOT_BETA_BUILD_FORUMS", "{}"))
        return snowflake(configured.get(str(guild_id)))
    except (ValueError, TypeError, AttributeError):
        return None


def snowflake(value):
    if isinstance(value, bool):
        raise ValueError("A Discord identifier is required")
    text = str(value)
    if not text.isascii() or not text.isdecimal() or not 0 < int(text) < 2**64:
        raise ValueError("A Discord identifier is required")
    return int(text)


def prefix_entry(sections):
    # The first two entries are reserved for the existing community information sections.
    if not isinstance(sections, list):
        return None
    return next((entry for entry in sections[2:] if isinstance(entry, dict) and "command_prefix" in entry), None)


def configured_prefix(extra_info):
    entry = prefix_entry(json.loads(extra_info or "[]"))
    value = entry["command_prefix"] if entry is not None else None
    return value if isinstance(value, str) and 1 <= len(value) <= 16 and value.isprintable() else None


@dataclass(frozen=True)
class GuildConfig:
    guild_id: int
    timezone: str
    setup_step: int
    nickname: str | None
    enabled_modules: frozenset[str]
    is_mrp: bool

    def module_enabled(self, module):
        return (
            (self.setup_step >= 6 or self.guild_id == COASTAL_BETA_GUILD and module == "minecraft")
            and module in KNOWN_MODULES
            and module in self.enabled_modules
            and (module not in MRP_MODULES or self.is_mrp)
        )


def ensure_edit_revision(conn, guild_id, guard):
    if guard is None:
        return
    module, entity, revision = guard
    found = rows(conn, """SELECT edit_revision FROM configuration_progress
        WHERE guild_id=%s AND module=%s AND entity_id=%s FOR UPDATE""", (guild_id, module, entity))
    if not found or found[0]["edit_revision"] != revision:
        raise ValueError("This setup step changed. Reopen Setup to resume.")


class CoreConfiguration:
    def __init__(self, database):
        self._database = database

    @property
    def database(self):
        return self._database

    async def guild(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        records = await self._database.fetch(f"""
            SELECT p.guild_id,p.timezone,p.setup_step,p.nickname,m.module,m.enabled,
                   EXISTS(SELECT 1 FROM mrp_guild mg WHERE mg.singleton=1 AND {MRP_OWNER_FILTER}) AS is_mrp
            FROM guild_preferences p
            LEFT JOIN guild_modules m ON m.guild_id=p.guild_id
            WHERE p.guild_id=%s
            """, (*MRP_OWNER_PARAMS, guild_id))
        if not records:
            return None
        base = records[0]
        return GuildConfig(
            guild_id, base["timezone"], base["setup_step"], base["nickname"],
            frozenset(item["module"] for item in records if item["enabled"]),
            guild_id == BETA_GUILD and bool(base["is_mrp"]),
        )

    async def register_guild(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            raise ValueError("Guild is outside the authorized Beta deployment")

        def operation(conn):
            rows(conn, """INSERT INTO guilds (guild_id) VALUES (%s)
                          ON DUPLICATE KEY UPDATE guild_id=VALUES(guild_id)""", (guild_id,))
            rows(conn, """INSERT INTO guild_preferences (guild_id,timezone,setup_step)
                          VALUES (%s,'America/Chicago',0)
                          ON DUPLICATE KEY UPDATE guild_id=VALUES(guild_id)""", (guild_id,))

        await self._database.transaction(operation)

    async def preferences(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return {}
        records = await self._database.fetch("""
            SELECT p.display_name,p.description,p.invite_url,p.timezone,p.nickname,p.weekly_audit,
                   p.setup_step,p.extra_info,l.cooldown_seconds,l.points_per_message,l.blocked_channels
            FROM guild_preferences p LEFT JOIN level_settings l ON l.guild_id=p.guild_id
            WHERE p.guild_id=%s
            """, (guild_id,))
        if not records:
            return {}
        preferences = records[0]
        preferences["prefix"] = configured_prefix(preferences["extra_info"])
        return preferences

    async def command_prefix(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        records = await self._database.fetch(
            "SELECT extra_info FROM guild_preferences WHERE guild_id=%s", (guild_id,),
        )
        return configured_prefix(records[0]["extra_info"]) if records else None

    async def set_setting(self, guild_id, actor_id, category, field, value, *, feature="", guard=None):
        guild_id, actor_id = snowflake(guild_id), snowflake(actor_id)
        if guild_id not in BETA_TEST_CHANNELS or actor_id >= SYNTHETIC_ID_START:
            raise PermissionError("Only the authorized Beta guild can edit these settings.")
        table, key, scope_name, scope_value = "guild_preferences", None, None, None
        if category == "general":
            key = PREFERENCES.get(field)
            if field in LEVEL_FIELDS:
                table, key = "level_settings", LEVEL_FIELDS[field]
            elif field in EXTRA_FIELDS or field == "prefix":
                key = "extra_info"
                if field == "prefix" and (
                    not isinstance(value, str) or not 1 <= len(value) <= 16
                    or value != value.strip() or not value.isprintable()
                ):
                    raise ValueError("Enter a prefix of 1–16 printable characters without surrounding spaces.")
        elif category == "branding" and feature in KNOWN_MODULES | {"", "utility"} and field in BRANDING_FIELDS:
            table, key, scope_name, scope_value = "guild_branding", field, "feature", feature
        elif category == "modules" and field in KNOWN_MODULES and isinstance(value, bool):
            table, key, scope_name, scope_value = "guild_modules", "enabled", "module", field
        elif category == "channels" and field == "blocked_channels":
            table, key = "level_settings", "blocked_channels"
        elif category == "channels" and field in ROUTES:
            destination = (approved_build_forum_id(guild_id) if field == "submission_forum_id"
                           else BETA_TEST_CHANNELS[guild_id])
            if value not in (None, destination):
                raise ValueError("Choose the authorized Beta destination.")
            table, key, scope_name, scope_value = "guild_routes", "channel_id", "route", ROUTES[field]
        elif category == "roles" and field in ROLE_ROUTES:
            if value is not None:
                value = snowflake(value)
            table, key, scope_name, scope_value = "guild_routes", "role_id", "route", ROLE_ROUTES[field]
        elif category == "community profiles" and field in CARD_FIELDS:
            table, key = "community_card_settings", field
        elif category == "setup" and field == "setup_step" and isinstance(value, int) and 1 <= value <= 6:
            key = "setup_step"
        if key is None:
            raise ValueError("This setting is unavailable in Beta.")

        def operation(conn):
            ensure_edit_revision(conn, guild_id, guard)
            parent = rows(conn, "SELECT setup_step FROM guild_preferences WHERE guild_id=%s FOR UPDATE", (guild_id,))
            if not parent:
                raise ValueError("Guild configuration is unavailable.")
            if category == "setup" and parent[0]["setup_step"] + 1 != value:
                raise ValueError("Setup changed. Reopen the panel.")
            scope_sql = f" AND {scope_name}=%s" if scope_name else ""
            keys = (guild_id, scope_value) if scope_name else (guild_id,)
            found = rows(conn, f"SELECT {key} FROM {table} WHERE guild_id=%s{scope_sql} FOR UPDATE", keys)
            previous = found[0][key] if found else None
            current = value
            if key == "extra_info":
                sections = json.loads(previous or "[]")
                sections = sections if isinstance(sections, list) else []
                while len(sections) < 2:
                    sections.append({})
                if field == "prefix":
                    entry = prefix_entry(sections)
                    if entry is None:
                        entry = {}
                        sections.append(entry)
                    entry["command_prefix"] = value
                else:
                    index, property_name = EXTRA_FIELDS[field]
                    section = sections[index] if isinstance(sections[index], dict) else {}
                    sections[index] = section | {property_name: value}
                current = json.dumps(sections, ensure_ascii=False)
            if previous == current:
                return False
            if found:
                rows(conn, f"UPDATE {table} SET {key}=%s WHERE guild_id=%s{scope_sql}", (current, *keys))
            elif scope_name:
                rows(conn, f"INSERT INTO {table}(guild_id,{scope_name},{key}) VALUES(%s,%s,%s)", (*keys, current))
            else:
                rows(conn, f"INSERT INTO {table}(guild_id,{key}) VALUES(%s,%s)", (*keys, current))
            prior_audit = configured_prefix(previous) if field == "prefix" else previous
            current_audit = value if field == "prefix" else current
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,
                previous_value,current_value,occurred_at) VALUES (%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))
                """, (guild_id, actor_id, category, "configure", f"{feature}.{field}" if feature else field,
                      json.dumps(prior_audit), json.dumps(current_audit)))
            return True

        return await self._database.transaction(operation)

    async def finish_setup(self, guild_id, actor_id):
        guild_id, actor_id = snowflake(guild_id), snowflake(actor_id)
        if guild_id not in BETA_TEST_CHANNELS or actor_id >= SYNTHETIC_ID_START:
            raise PermissionError("Only the authorized Beta guild can finish setup.")

        def operation(conn):
            found = rows(conn, "SELECT setup_step FROM guild_preferences WHERE guild_id=%s FOR UPDATE", (guild_id,))
            if not found or found[0]["setup_step"] >= 6:
                return
            rows(conn, "UPDATE guild_preferences SET setup_step=6 WHERE guild_id=%s", (guild_id,))
            rows(conn, """INSERT INTO audit_events
                (guild_id,actor_id,category,action,target_key,previous_value,current_value,occurred_at)
                VALUES(%s,%s,'setup','complete','setup_step',%s,'6',UTC_TIMESTAMP(6))""",
                (guild_id, actor_id, json.dumps(found[0]["setup_step"])))

        await self._database.transaction(operation)

    async def branding(self, guild_id, feature, *, inherit=True):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return {}
        records = await self._database.fetch("""
            SELECT feature,author_name,author_icon,color,thumbnail,footer_text,footer_icon,banner
            FROM guild_branding WHERE guild_id=%s AND feature IN ('',%s)
            ORDER BY (feature=%s)
            """, (guild_id, feature, feature))
        return {
            key: value for record in records for key, value in record.items()
            if key != "feature" and value is not None
        }

    async def outbound_channel(self, guild_id, route):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        records = await self._database.fetch("""
            SELECT channel_id FROM guild_routes WHERE guild_id=%s AND route=%s
            """, (guild_id, route))
        channel = BETA_TEST_CHANNELS[guild_id]
        return channel if records and records[0]["channel_id"] == channel else None

    async def route_settings(self, guild_id, route):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return {}
        legacy = "audit" if route == "configuration.audit" else route
        found = await self._database.fetch("""
            SELECT channel_id,role_id FROM guild_routes
            WHERE guild_id=%s AND route IN (%s,%s) ORDER BY (route=%s) DESC LIMIT 1
        """, (guild_id, route, legacy, route))
        return found[0] if found else {}

    async def role_grants(self, guild_id, module):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS or module not in DELEGATED_MODULES:
            return []
        records = await self._database.fetch("""
            SELECT role_id FROM guild_role_grants WHERE guild_id=%s AND module=%s ORDER BY role_id
        """, (guild_id, module))
        return [record["role_id"] for record in records]

    async def set_role_grants(self, guild_id, actor_id, module, role_ids, *, guard=None):
        guild_id, actor_id = snowflake(guild_id), snowflake(actor_id)
        if guild_id not in BETA_TEST_CHANNELS or actor_id >= SYNTHETIC_ID_START or module not in DELEGATED_MODULES:
            raise PermissionError("This guild cannot change these grants.")
        role_ids = sorted({snowflake(role_id) for role_id in role_ids})

        def operation(conn):
            ensure_edit_revision(conn, guild_id, guard)
            rows(conn, "SELECT guild_id FROM guild_preferences WHERE guild_id=%s FOR UPDATE", (guild_id,))
            rows(conn, "INSERT IGNORE INTO guild_modules(guild_id,module,enabled) VALUES(%s,%s,0)",
                 (guild_id, module))
            found = rows(conn, """SELECT role_id FROM guild_role_grants
                WHERE guild_id=%s AND module=%s ORDER BY role_id FOR UPDATE""", (guild_id, module))
            previous = [record["role_id"] for record in found]
            if previous == role_ids:
                return False
            rows(conn, "DELETE FROM guild_role_grants WHERE guild_id=%s AND module=%s", (guild_id, module))
            for role_id in role_ids:
                rows(conn, "INSERT INTO guild_role_grants(guild_id,module,role_id) VALUES(%s,%s,%s)",
                     (guild_id, module, role_id))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,current_value,occurred_at)
                VALUES(%s,%s,'permissions','configure',%s,%s,%s,UTC_TIMESTAMP(6))""",
                 (guild_id, actor_id, module, json.dumps(previous), json.dumps(role_ids)))
            return True

        return await self._database.transaction(operation)

    async def reset_branding(self, guild_id, actor_id, feature):
        guild_id, actor_id = snowflake(guild_id), snowflake(actor_id)
        if guild_id not in BETA_TEST_CHANNELS or actor_id >= SYNTHETIC_ID_START or feature not in KNOWN_MODULES | {"utility"}:
            raise PermissionError("This branding scope cannot be reset.")

        def operation(conn):
            previous = rows(conn, "SELECT * FROM guild_branding WHERE guild_id=%s AND feature=%s FOR UPDATE",
                            (guild_id, feature))
            if not previous:
                return False
            rows(conn, "DELETE FROM guild_branding WHERE guild_id=%s AND feature=%s", (guild_id, feature))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,occurred_at)
                VALUES(%s,%s,'branding','reset',%s,%s,UTC_TIMESTAMP(6))""", (guild_id, actor_id, feature, json.dumps(previous[0])))
            return True

        return await self._database.transaction(operation)

    async def permit_tier(self, discord_id):
        discord_id = snowflake(discord_id)
        if discord_id >= SYNTHETIC_ID_START:
            return 0
        records = await self._database.fetch(
            "SELECT tier FROM platform_permits WHERE discord_id=%s", (discord_id,))
        return records[0]["tier"] if records else 0

    async def permits(self):
        return await self._database.fetch("""
            SELECT discord_id,tier,display_name FROM platform_permits
            WHERE discord_id<%s ORDER BY tier,discord_id
            """, (SYNTHETIC_ID_START,))

    async def delegated_permission(self, guild_id, member_id, permission):
        guild_id, member_id = snowflake(guild_id), snowflake(member_id)
        if guild_id not in BETA_TEST_CHANNELS or member_id >= SYNTHETIC_ID_START:
            return False
        return bool(await self._database.fetch("""
            SELECT 1 AS granted FROM guild_member_permissions
            WHERE guild_id=%s AND member_id=%s AND permission=%s
            """, (guild_id, member_id, permission)))

    async def delegated_role(self, guild_id, module, member_role_ids):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return False
        roles = {snowflake(role_id) for role_id in member_role_ids}
        if not roles:
            return False
        config = await self.guild(guild_id)
        if config is None or not config.module_enabled(module):
            return False
        grants = await self._database.fetch("""
            SELECT role_id FROM guild_role_grants WHERE guild_id=%s AND module=%s
            """, (guild_id, module))
        return any(grant["role_id"] in roles for grant in grants)
