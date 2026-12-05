"""Guild-scoped leveling reads and transactional XP accrual for Core Beta."""

import json
from datetime import datetime, timedelta, timezone
from random import randint

from utils.core_features.__common import calculate_level
from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake
from .core_profiles import CoreProfiles


def reward_level_xp(level):
    return 0 if level == 0 else 1 if level == 1 else level ** 2 * 100


class CoreLevels:
    def __init__(self, database):
        self._database = database

    async def leaderboard(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return []
        return await self._database.fetch("""
            SELECT discord_id,display_name,xp,level FROM level_scores
            WHERE guild_id=%s AND discord_id<%s ORDER BY xp DESC,discord_id
            """, (guild_id, SYNTHETIC_ID_START))

    async def award_message_xp(self, guild_id, member_id, channel_id, display_name, nickname, role_ids=()):
        guild_id, member_id, channel_id = map(snowflake, (guild_id, member_id, channel_id))
        if guild_id not in BETA_TEST_CHANNELS or member_id >= SYNTHETIC_ID_START:
            return None

        def operation(conn):
            settings = rows(conn, """
                SELECT s.cooldown_seconds,s.points_per_message,s.blocked_channels,s.earning_policy
                FROM level_settings s JOIN guild_modules m ON m.guild_id=s.guild_id
                JOIN guild_preferences p ON p.guild_id=s.guild_id
                WHERE s.guild_id=%s AND m.module='levels' AND m.enabled=1 AND p.setup_step>=6
                """, (guild_id,))
            if not settings:
                return None
            setting = settings[0]
            if str(channel_id) in set(map(str, json.loads(setting["blocked_channels"] or "[]"))):
                return None
            policy = json.loads(setting["earning_policy"] or "{}")
            if set(map(str, role_ids)) & set(map(str, policy.get("excluded_roles", []))):
                return None
            base = max(0, setting["points_per_message"])
            minimum, maximum = policy.get("minimum", base), policy.get("maximum", base * 3)
            if not maximum:
                return None
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s LOCK IN SHARE MODE", (guild_id,))
            CoreProfiles._save_player(conn, member_id, display_name)
            rows(conn, """INSERT INTO guild_profiles(guild_id,discord_id,nickname,active,inactive)
                          VALUES(%s,%s,%s,1,0) ON DUPLICATE KEY UPDATE discord_id=VALUES(discord_id)
                          """, (guild_id, member_id, nickname))
            profile = rows(conn, """SELECT active FROM guild_profiles
                WHERE guild_id=%s AND discord_id=%s FOR UPDATE""", (guild_id, member_id))[0]
            if profile["active"] is not None and not profile["active"]:
                return None
            existing = rows(conn, """SELECT xp,level,last_message_at FROM level_scores
                WHERE guild_id=%s AND discord_id=%s FOR UPDATE""", (guild_id, member_id))
            current = existing[0] if existing else {"xp": 0, "level": 0, "last_message_at": None}
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            cooldown = max(0, setting["cooldown_seconds"])
            if current["last_message_at"] and cooldown and now - current["last_message_at"] < timedelta(seconds=cooldown):
                return None
            xp = min(2**31 - 1, current["xp"] + randint(minimum, maximum))
            level, progress, _ = calculate_level(xp)
            rows(conn, """INSERT INTO level_scores(guild_id,discord_id,display_name,xp,level,progress,last_message_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE display_name=VALUES(display_name),
                xp=VALUES(xp),level=VALUES(level),progress=VALUES(progress),last_message_at=VALUES(last_message_at)
                """, (guild_id, member_id, display_name, xp, level, int(progress * 100), now))
            leveled_up = level > current["level"]
            crossed = any(current["xp"] < target <= xp for target in policy.get("reward_xp", {}).values())
            return (xp, level if leveled_up else None) if leveled_up or crossed else None

        return await self._database.transaction(operation)


    async def earning_options(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("Leveling is outside the approved Beta guilds.")
        found = await self._database.fetch("""SELECT points_per_message,cooldown_seconds,earning_policy
            FROM level_settings WHERE guild_id=%s""", (guild_id,))
        row = found[0] if found else {"points_per_message": 10, "cooldown_seconds": 120, "earning_policy": None}
        base = row["points_per_message"]
        return {"minimum": base, "maximum": base * 3, "excluded_roles": [], "announce": True,
                "cooldown_seconds": row["cooldown_seconds"]} | json.loads(row["earning_policy"] or "{}")

    async def update_earning(self, guild_id, actor, **changes):
        guild_id, actor = snowflake(guild_id), snowflake(actor)
        if guild_id not in BETA_TEST_CHANNELS or actor >= SYNTHETIC_ID_START:
            raise PermissionError("Leveling is outside the approved Beta guilds.")

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,))
            prior = rows(conn, """SELECT earning_policy,cooldown_seconds FROM level_settings
                WHERE guild_id=%s FOR UPDATE""", (guild_id,))
            before = json.loads(prior[0]["earning_policy"] or "{}") if prior else {}
            changes_to_policy = {key: value for key, value in changes.items() if key != "cooldown_seconds"}
            policy = before | changes_to_policy
            cooldown = changes.get("cooldown_seconds", prior[0]["cooldown_seconds"] if prior else 120)
            rows(conn, """INSERT INTO level_settings(guild_id,cooldown_seconds,earning_policy) VALUES(%s,%s,%s)
                ON DUPLICATE KEY UPDATE cooldown_seconds=VALUES(cooldown_seconds),earning_policy=VALUES(earning_policy)""",
                (guild_id, cooldown, json.dumps(policy)))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,
                current_value,occurred_at) VALUES(%s,%s,'levels','configure','earning_policy',%s,%s,UTC_TIMESTAMP(6))""",
                (guild_id, actor, json.dumps(before), json.dumps(changes)))

        await self._database.transaction(operation)

    async def reward_bindings(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("Leveling is outside the approved Beta guilds.")
        bindings = await self._database.fetch("""SELECT r.role_id,r.threshold,r.role_name,s.earning_policy
            FROM level_role_thresholds r LEFT JOIN level_settings s ON s.guild_id=r.guild_id
            WHERE r.guild_id=%s ORDER BY r.threshold,r.role_id""", (guild_id,))
        for row in bindings:
            policy = json.loads(row.pop("earning_policy") or "{}")
            row["xp"] = policy.get("reward_xp", {}).get(f'{row["role_id"]}:{row["threshold"]}',
                                                       reward_level_xp(row["threshold"]))
        return sorted(bindings, key=lambda row: (row["xp"], row["role_id"]))

    async def replace_reward_list(self, guild_id, actor, entries, *, previous, rainbow, created_roles=()):
        guild_id, actor = map(snowflake, (guild_id, actor))
        if guild_id not in BETA_TEST_CHANNELS or actor >= SYNTHETIC_ID_START:
            raise PermissionError("Leveling is outside approved Beta.")
        if len({item[0] for item in entries}) != len(entries):
            raise ValueError("Use each Discord role only once in a full reward list.")
        for role_id, name, xp in entries:
            snowflake(role_id)
            if not 1 <= xp < 2**31 or not 1 <= len(name) <= 255:
                raise ValueError("Reward XP or rank name is invalid.")

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,))
            found = rows(conn, "SELECT earning_policy FROM level_settings WHERE guild_id=%s FOR UPDATE", (guild_id,))
            policy = json.loads(found[0]["earning_policy"] or "{}") if found else {}
            targets = policy.get("reward_xp", {})
            current = rows(conn, """SELECT role_id,threshold,role_name FROM level_role_thresholds
                WHERE guild_id=%s FOR UPDATE""", (guild_id,))
            for row in current:
                row["xp"] = targets.get(f'{row["role_id"]}:{row["threshold"]}', reward_level_xp(row["threshold"]))
            if sorted(current, key=lambda row: (row["xp"], row["role_id"])) != previous:
                raise ValueError("Reward bindings changed. Preview the list again.")
            rows(conn, "DELETE FROM level_role_thresholds WHERE guild_id=%s", (guild_id,))
            targets = {}
            for role_id, name, xp in entries:
                level = calculate_level(xp)[0]
                rows(conn, "INSERT INTO level_role_thresholds(guild_id,role_id,threshold,role_name) VALUES(%s,%s,%s,%s)",
                     (guild_id, role_id, level, name))
                targets[f"{role_id}:{level}"] = xp
            policy["reward_xp"] = targets
            policy["reward_rainbow"] = rainbow
            if created_roles:
                policy["created_reward_roles"] = sorted(set(policy.get("created_reward_roles", ())) | set(created_roles))
            rows(conn, """INSERT INTO level_settings(guild_id,earning_policy) VALUES(%s,%s)
                ON DUPLICATE KEY UPDATE earning_policy=VALUES(earning_policy)""", (guild_id, json.dumps(policy)))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,
                current_value,occurred_at) VALUES(%s,%s,'levels','reward_bulk','reward_bindings',%s,%s,UTC_TIMESTAMP(6))""",
                (guild_id, actor, json.dumps(previous), json.dumps(entries)))
            return len(entries)

        return await self._database.transaction(operation)

    async def update_reward_binding(self, guild_id, actor, role_id, threshold, name, *, previous=None, remove=False):
        guild_id, actor, role_id = map(snowflake, (guild_id, actor, role_id))
        if guild_id not in BETA_TEST_CHANNELS or actor >= SYNTHETIC_ID_START:
            raise PermissionError("Leveling is outside the approved Beta guilds.")
        if not 0 < threshold < 1000000 or not name or len(name) > 255:
            raise ValueError("Invalid reward threshold or rank name.")

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,))
            found = rows(conn, """SELECT threshold,role_name FROM level_role_thresholds
                WHERE guild_id=%s AND role_id=%s FOR UPDATE""", (guild_id, role_id))
            current = next((row for row in found if previous and row["threshold"] == previous["threshold"]), None)
            if previous and (current is None or current["role_name"] != previous["role_name"]):
                raise ValueError("The reward binding changed. Reopen the level settings.")
            if not remove and any(row["threshold"] == threshold for row in found) and (
                    previous is None or threshold != previous["threshold"]):
                raise ValueError("That role is already bound to the selected level.")
            if previous:
                rows(conn, "DELETE FROM level_role_thresholds WHERE guild_id=%s AND role_id=%s AND threshold=%s",
                     (guild_id, role_id, previous["threshold"]))
            if previous:
                saved = rows(conn, "SELECT earning_policy FROM level_settings WHERE guild_id=%s FOR UPDATE", (guild_id,))
                if saved:
                    policy = json.loads(saved[0]["earning_policy"] or "{}")
                    targets = policy.get("reward_xp", {})
                    target_key = f'{role_id}:{previous["threshold"]}'
                    if target_key in targets and (remove or previous["threshold"] != threshold):
                        del targets[target_key]
                        rows(conn, "UPDATE level_settings SET earning_policy=%s WHERE guild_id=%s",
                             (json.dumps(policy), guild_id))
            if not remove:
                rows(conn, "INSERT INTO level_role_thresholds(guild_id,role_id,threshold,role_name) VALUES(%s,%s,%s,%s)",
                     (guild_id, role_id, threshold, name))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,
                current_value,occurred_at) VALUES(%s,%s,'levels','reward_binding',%s,%s,%s,UTC_TIMESTAMP(6))""",
                (guild_id, actor, str(role_id), json.dumps(previous),
                 json.dumps(None if remove else {"threshold": threshold, "role_name": name})))

        await self._database.transaction(operation)

    async def delegated_reward_conflicts(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return set()
        records = await self._database.fetch("""SELECT role_id FROM guild_role_grants WHERE guild_id=%s
            UNION SELECT role_id FROM guild_routes WHERE guild_id=%s AND route='legacy_admin_review'""",
            (guild_id, guild_id))
        return {row["role_id"] for row in records if row["role_id"] is not None}

    async def reward_deletion_conflicts(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return set()
        records = await self._database.fetch("""SELECT role_id FROM guild_role_grants WHERE guild_id=%s
            UNION SELECT role_id FROM guild_routes WHERE guild_id=%s AND role_id IS NOT NULL
            UNION SELECT role_id FROM realm_listing_operators WHERE role_id IS NOT NULL""", (guild_id, guild_id))
        return {row["role_id"] for row in records}

    async def record_reward(self, guild_id, member_id, role_id, evidence):
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("Reward is outside the approved Beta guilds.")
        await self._database.transaction(lambda conn: rows(conn, """INSERT IGNORE INTO level_reward_history
            (guild_id,discord_id,role_id,awarded_at,evidence_key)
            VALUES(%s,%s,%s,UTC_TIMESTAMP(6),%s)""", (guild_id, member_id, role_id, evidence)))

    async def import_tatsu_score(self, guild_id, actor, member_id, display_name, score):
        from .core_configuration import BETA_GUILD

        guild_id, actor, member_id = map(snowflake, (guild_id, actor, member_id))
        if guild_id != BETA_GUILD or max(actor, member_id) >= SYNTHETIC_ID_START or not 0 <= score < 2**31:
            raise PermissionError("Tatsu import is outside the approved MRP scope.")

        def operation(conn):
            scope = (guild_id, member_id)
            guard = rows(conn, """SELECT p.discord_id FROM platform_permits p JOIN guild_modules m ON m.guild_id=%s
                WHERE p.discord_id=%s AND p.tier>=3 AND m.module='levels' AND m.enabled=1""", (guild_id, actor))
            if not guard:
                raise PermissionError("An active MRP leveling module and platform permit are required.")
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,))
            current = rows(conn, "SELECT xp,tatsu_xp FROM level_scores WHERE guild_id=%s AND discord_id=%s FOR UPDATE",
                           scope)
            before = current[0] if current else {"xp": 0, "tatsu_xp": 0}
            if score <= before["tatsu_xp"]:
                return False
            xp = (min(2**31-1, before["xp"] + score - before["tatsu_xp"])
                  if before["tatsu_xp"] else max(score, before["xp"]))
            level, progress, _ = calculate_level(xp)
            CoreProfiles._save_player(conn, member_id, display_name)
            rows(conn, """INSERT IGNORE INTO guild_profiles(guild_id,discord_id,active,inactive)
                VALUES(%s,%s,1,0)""", scope)
            rows(conn, """INSERT INTO level_scores(guild_id,discord_id,display_name,xp,level,progress,tatsu_xp)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE xp=VALUES(xp),level=VALUES(level),
                progress=VALUES(progress),tatsu_xp=VALUES(tatsu_xp)""",
                (*scope, display_name, xp, level, int(progress*100), score))
            rows(conn, """INSERT IGNORE INTO level_import_history
                (guild_id,discord_id,provider,evidence_key,imported_xp,recorded_at)
                VALUES(%s,%s,'tatsu',%s,%s,UTC_TIMESTAMP(6))""", (*scope, f"beta:{member_id}:{score}", score))
            return True

        return await self._database.transaction(operation)
