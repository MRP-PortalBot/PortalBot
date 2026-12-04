"""Scoped Core profile reads and guarded unverified account edits."""

import json
import re
from datetime import datetime, timedelta, timezone

from pymysql.err import IntegrityError

from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake

CONSOLE_FIELDS = ("playstation", "switch_name", "switch_nnid")
MIGRATION_FIXTURE = re.compile(r"Fixture-[0-9a-f]{12}")


def console_value(value):
    if not value or value.casefold() == "none" or MIGRATION_FIXTURE.fullmatch(value):
        return None
    return value


class CoreProfiles:
    def __init__(self, database):
        self._database = database

    @staticmethod
    def _identity(discord_id):
        discord_id = snowflake(discord_id)
        if discord_id >= SYNTHETIC_ID_START:
            raise ValueError("Synthetic profiles cannot be edited as genuine identities")
        return discord_id

    @staticmethod
    def _save_player(conn, discord_id, display_name):
        rows(conn, """INSERT INTO players(discord_id,display_name) VALUES (%s,%s)
                      ON DUPLICATE KEY UPDATE display_name=VALUES(display_name)""",
             (discord_id, display_name))

    async def refresh_identity(self, discord_id, display_name):
        discord_id = self._identity(discord_id)
        await self._database.transaction(lambda conn: self._save_player(conn, discord_id, display_name))
        return await self.global_profile(discord_id, viewer_id=discord_id)

    async def record_membership(self, guild_id, discord_id, *, active, display_name=None, nickname=None):
        guild_id, discord_id = snowflake(guild_id), self._identity(discord_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return False

        def operation(conn):
            if not rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,)):
                return False
            if active:
                self._save_player(conn, discord_id, display_name)
            profile = rows(conn, """SELECT active FROM guild_profiles
                WHERE guild_id=%s AND discord_id=%s FOR UPDATE""", (guild_id, discord_id))
            if not active and (not profile or not profile[0]["active"]):
                return False
            if active:
                rows(conn, """INSERT INTO guild_profiles(guild_id,discord_id,nickname,active,inactive)
                    VALUES (%s,%s,%s,1,0)
                    ON DUPLICATE KEY UPDATE nickname=VALUES(nickname),active=1,inactive=0""",
                     (guild_id, discord_id, nickname))
            else:
                rows(conn, """UPDATE guild_profiles SET active=0,inactive=1
                               WHERE guild_id=%s AND discord_id=%s""", (guild_id, discord_id))
            if not profile or bool(profile[0]["active"]) != active:
                rows(conn, """INSERT INTO membership_events(guild_id,discord_id,active,occurred_at)
                               VALUES (%s,%s,%s,UTC_TIMESTAMP(6))""", (guild_id, discord_id, active))
            return True

        return await self._database.transaction(operation)

    async def set_console_ids(self, discord_id, *, playstation, switch_name, switch_nnid):
        discord_id = self._identity(discord_id)
        await self._database.transaction(lambda conn: rows(conn, """
            UPDATE players SET playstation=%s,switch_name=%s,switch_nnid=%s,updated_at=UTC_TIMESTAMP(6)
            WHERE discord_id=%s
            """, (playstation or None, switch_name or None, switch_nnid or None, discord_id)))

    async def association_version(self, discord_id):
        discord_id = self._identity(discord_id)
        result = await self._database.fetch("""
            SELECT MAX(id) AS version FROM minecraft_account_history WHERE discord_id=%s
            """, (discord_id,))
        return result[0]["version"]

    @staticmethod
    def _locked_association(conn, discord_id, expected_version):
        profile = rows(conn, """SELECT unverified_xbox_gamertag FROM players
                                WHERE discord_id=%s FOR UPDATE""", (discord_id,))
        if not profile:
            return None
        history = rows(conn, """SELECT id FROM minecraft_account_history
            WHERE discord_id=%s ORDER BY id DESC LIMIT 1 FOR UPDATE""", (discord_id,))
        if (history[0]["id"] if history else None) != expected_version:
            return None
        verified = rows(conn, """SELECT xuid,gamertag FROM verified_minecraft_accounts
                                  WHERE discord_id=%s FOR UPDATE""", (discord_id,))
        return profile[0]["unverified_xbox_gamertag"], verified[0] if verified else None

    @staticmethod
    def _history(conn, discord_id, action, gamertag, xuid=None):
        rows(conn, """INSERT INTO minecraft_account_history(discord_id,action,gamertag,xuid,occurred_at)
                       VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(6))""", (discord_id, action, gamertag, xuid))

    async def unlink(self, discord_id, expected_version):
        discord_id = self._identity(discord_id)

        def operation(conn):
            state = self._locked_association(conn, discord_id, expected_version)
            if state is None:
                return "The association changed. Reopen your profile and try again."
            manual, account = state
            if account and account["xuid"] < SYNTHETIC_ID_START:
                self._history(conn, discord_id, "Unlinked", account["gamertag"], account["xuid"])
            elif manual:
                self._history(conn, discord_id, "Unlinked", manual)
            else:
                return "There is no Minecraft account to unlink."
            rows(conn, "DELETE FROM verified_minecraft_accounts WHERE discord_id=%s AND xuid<%s",
                 (discord_id, SYNTHETIC_ID_START))
            rows(conn, """UPDATE players SET unverified_xbox_gamertag=NULL,updated_at=UTC_TIMESTAMP(6)
                          WHERE discord_id=%s""", (discord_id,))
            return "Minecraft account unlinked."

        return await self._database.transaction(operation)

    async def record_authenticated_xbox(self, discord_id, xuid, gamertag, expected_version):
        """Persist the identity returned by the Xbox verification flow after user confirmation."""
        discord_id, xuid = self._identity(discord_id), snowflake(xuid)
        if xuid >= SYNTHETIC_ID_START or not isinstance(gamertag, str) or not gamertag.strip() or len(gamertag) > 64:
            raise ValueError("Invalid Xbox identity")

        def operation(conn):
            state = self._locked_association(conn, discord_id, expected_version)
            if state is None:
                return False
            manual, previous = state
            if previous and previous["xuid"] >= SYNTHETIC_ID_START:
                return False
            try:
                if previous:
                    rows(conn, """UPDATE verified_minecraft_accounts SET xuid=%s,gamertag=%s,
                                   verified_at=UTC_TIMESTAMP(6) WHERE discord_id=%s""", (xuid, gamertag, discord_id))
                else:
                    rows(conn, """INSERT INTO verified_minecraft_accounts(discord_id,xuid,gamertag,verified_at)
                                   VALUES (%s,%s,%s,UTC_TIMESTAMP(6))""", (discord_id, xuid, gamertag))
            except IntegrityError as error:
                if error.args[0] != 1062:
                    raise
                incumbent = rows(conn, """SELECT discord_id FROM verified_minecraft_accounts
                                           WHERE xuid=%s FOR UPDATE""", (xuid,))
                if not incumbent or incumbent[0]["discord_id"] == discord_id:
                    raise
                rows(conn, """INSERT INTO minecraft_account_conflicts(claimant_id,incumbent_id,xuid,created_at)
                               VALUES (%s,%s,%s,UTC_TIMESTAMP(6))""",
                     (discord_id, incumbent[0]["discord_id"], xuid))
                return False
            if previous:
                self._history(conn, discord_id, "Replaced", previous["gamertag"], previous["xuid"])
            elif manual:
                self._history(conn, discord_id, "Replaced", manual)
            rows(conn, """UPDATE players SET unverified_xbox_gamertag=NULL,updated_at=UTC_TIMESTAMP(6)
                          WHERE discord_id=%s""", (discord_id,))
            self._history(conn, discord_id, "Verified", gamertag, xuid)
            return True

        return await self._database.transaction(operation)

    async def sync_display_name(self, discord_id, display_name):
        discord_id = self._identity(discord_id)
        await self._database.transaction(lambda conn: rows(conn, """
            UPDATE players SET display_name=%s,updated_at=UTC_TIMESTAMP(6)
            WHERE discord_id=%s AND NOT (display_name <=> %s)
            """, (display_name, discord_id, display_name)))

    async def global_profile(self, discord_id, *, viewer_id=None):
        discord_id = snowflake(discord_id)
        if discord_id >= SYNTHETIC_ID_START:
            return None
        columns = ("p.discord_id,p.display_name,p.unverified_xbox_gamertag,"
                   "CASE WHEN p.discord_id<%s AND v.xuid<%s THEN v.gamertag END AS verified_gamertag")
        if viewer_id is not None and snowflake(viewer_id) == discord_id:
            columns += ",p.timezone,p.playstation,p.switch_name,p.switch_nnid"
        result = await self._database.fetch(f"""
            SELECT {columns} FROM players p
            LEFT JOIN verified_minecraft_accounts v ON v.discord_id=p.discord_id
            WHERE p.discord_id=%s
            """, (SYNTHETIC_ID_START, SYNTHETIC_ID_START, discord_id))
        if not result:
            return None
        profile = result[0]
        for field in CONSOLE_FIELDS:
            if field in profile:
                profile[field] = console_value(profile[field])
        return profile

    async def community_profile(self, guild_id, discord_id):
        guild_id, discord_id = snowflake(guild_id), snowflake(discord_id)
        if guild_id not in BETA_TEST_CHANNELS or discord_id >= SYNTHETIC_ID_START:
            return None
        result = await self._database.fetch("""
            SELECT guild_id,discord_id,nickname,active,community,reset_at
            FROM guild_profiles WHERE guild_id=%s AND discord_id=%s
            """, (guild_id, discord_id))
        return result[0] if result else None

    async def membership_history(self, guild_id, discord_id):
        guild_id, discord_id = snowflake(guild_id), self._identity(discord_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return []
        return await self._database.fetch("""SELECT active,occurred_at FROM membership_events
            WHERE guild_id=%s AND discord_id=%s ORDER BY occurred_at DESC,id DESC LIMIT 8
            """, (guild_id, discord_id))

    async def card_settings(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return {}
        settings = await self._database.fetch("""
            SELECT inherit_branding,title,accent,background,logo,visible,ordering,roles
            FROM community_card_settings WHERE guild_id=%s
            """, (guild_id,))
        return {key: value for key, value in settings[0].items() if value is not None} if settings else {}

    async def card_score(self, guild_id, discord_id):
        guild_id, discord_id = snowflake(guild_id), self._identity(discord_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        scores = await self._database.fetch("""
            SELECT s.xp,1+(SELECT COUNT(*) FROM level_scores x
                WHERE x.guild_id=s.guild_id AND (x.xp>s.xp OR (x.xp=s.xp AND x.discord_id<s.discord_id))) AS rank
            FROM level_scores s WHERE s.guild_id=%s AND s.discord_id=%s
            """, (guild_id, discord_id))
        return scores[0] if scores else None

    async def account_history(self, discord_id):
        discord_id = self._identity(discord_id)
        return await self._database.fetch("""SELECT action,gamertag,occurred_at FROM minecraft_account_history
            WHERE discord_id=%s AND (xuid IS NULL OR xuid<%s) ORDER BY id DESC LIMIT 8
            """, (discord_id, SYNTHETIC_ID_START))

    async def pending_conflicts(self):
        return await self._database.fetch("""
            SELECT id,claimant_id,incumbent_id FROM minecraft_account_conflicts
            WHERE reviewed_at IS NULL AND claimant_id<%s AND incumbent_id<%s AND xuid<%s
            ORDER BY id LIMIT 10
            """, (SYNTHETIC_ID_START,) * 3)

    async def review_conflict(self, case, actor_id, decision, evidence_reference):
        actor_id = self._identity(actor_id)
        if decision not in {"Incumbent confirmed", "Insufficient evidence", "Voluntarily unlinked"}:
            raise ValueError("Invalid ownership review")

        def operation(conn):
            records = rows(conn, """SELECT incumbent_id,xuid FROM minecraft_account_conflicts
                WHERE id=%s AND reviewed_at IS NULL AND claimant_id<%s AND incumbent_id<%s AND xuid<%s
                FOR UPDATE""", (case, SYNTHETIC_ID_START, SYNTHETIC_ID_START, SYNTHETIC_ID_START))
            if not records:
                return "There is no pending conflict with that case number."
            if decision == "Voluntarily unlinked" and rows(conn, """
                SELECT discord_id FROM verified_minecraft_accounts WHERE xuid=%s FOR UPDATE
                """, (records[0]["xuid"],)):
                return "The account still has an active association."
            rows(conn, """UPDATE minecraft_account_conflicts
                SET reviewed_by=%s,reviewed_at=UTC_TIMESTAMP(6),decision=%s,evidence_reference=%s WHERE id=%s
                """, (actor_id, decision, evidence_reference, case))
            return "Ownership review recorded."

        return await self._database.transaction(operation)

    async def change_community(self, guild_id, discord_id, actor_id, action, *, community="", expected_reset=None):
        guild_id = snowflake(guild_id)
        discord_id, actor_id = self._identity(discord_id), self._identity(actor_id)
        if guild_id not in BETA_TEST_CHANNELS or action not in {"edit", "reset", "restore"}:
            raise ValueError("Invalid community profile operation")
        if len(community) > 500:
            raise ValueError("Community details exceed the supported length")

        def operation(conn):
            profiles = rows(conn, """SELECT community,reset_community,reset_at FROM guild_profiles
                WHERE guild_id=%s AND discord_id=%s FOR UPDATE""", (guild_id, discord_id))
            if not profiles:
                return "This community profile is unavailable."
            current = profiles[0]
            original = current["community"] or ""
            reset_text, reset_at = current["reset_community"], current["reset_at"]
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            recoverable = reset_at is not None and now - reset_at < timedelta(days=7)
            updated = community
            if action == "reset":
                if original != community:
                    return "The community details changed. Review them before resetting."
                if recoverable:
                    return "A reset is already recoverable. Restore it before resetting again."
                if not original:
                    return "The community profile is already empty."
                updated, reset_text, reset_at = "", original, now
            elif action == "restore":
                if not recoverable:
                    return "There is no reset within the seven-day recovery window."
                if original or reset_at != expected_reset:
                    return "The profile changed since the reset. Review it before restoring."
                updated, reset_text, reset_at = reset_text, None, None
            rows(conn, """UPDATE guild_profiles SET community=%s,reset_community=%s,reset_at=%s
                          WHERE guild_id=%s AND discord_id=%s""", (updated, reset_text, reset_at, guild_id, discord_id))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,
                                                  previous_value,current_value,occurred_at)
                          VALUES(%s,%s,'profile',%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
                 (guild_id, actor_id, f"community.{action}", str(discord_id),
                  json.dumps("configured" if original else "empty"), json.dumps("configured" if updated else "empty")))
            return "Community profile updated."

        return await self._database.transaction(operation)

    async def set_unverified_gamertag(self, discord_id, gamertag, *, expected_version):
        discord_id = self._identity(discord_id)
        value = gamertag.strip() if gamertag is not None else None
        if value is not None and (
            not re.fullmatch(r"[\w ]{1,32}(?:#[0-9]{1,6})?", value) or value.casefold() == "none"
        ):
            return "Enter a gamertag using letters, numbers, spaces, or an Xbox suffix."

        def operation(conn):
            state = self._locked_association(conn, discord_id, expected_version)
            if state is None:
                return "The association changed. Reopen your profile and try again."
            _, account = state
            if account and account["xuid"] < SYNTHETIC_ID_START:
                return "A verified account can only be replaced by fresh verification."
            rows(conn, "UPDATE players SET unverified_xbox_gamertag=%s,updated_at=UTC_TIMESTAMP(6) "
                       "WHERE discord_id=%s", (value, discord_id))
            self._history(conn, discord_id, "Manual entry", value)
            return "Unverified gamertag saved."

        return await self._database.transaction(operation)
