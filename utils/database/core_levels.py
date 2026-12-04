"""Guild-scoped leveling reads and transactional XP accrual for Core Beta."""

import json
from datetime import datetime, timedelta, timezone
from random import randint

from utils.core_features.__common import calculate_level
from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake
from .core_profiles import CoreProfiles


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

    async def award_message_xp(self, guild_id, member_id, channel_id, display_name, nickname):
        guild_id, member_id, channel_id = map(snowflake, (guild_id, member_id, channel_id))
        if guild_id not in BETA_TEST_CHANNELS or member_id >= SYNTHETIC_ID_START:
            return None

        def operation(conn):
            settings = rows(conn, """
                SELECT s.cooldown_seconds,s.points_per_message,s.blocked_channels
                FROM level_settings s JOIN guild_modules m ON m.guild_id=s.guild_id
                JOIN guild_preferences p ON p.guild_id=s.guild_id
                WHERE s.guild_id=%s AND m.module='levels' AND m.enabled=1 AND p.setup_step>=6
                """, (guild_id,))
            if not settings:
                return None
            setting = settings[0]
            if str(channel_id) in set(map(str, json.loads(setting["blocked_channels"] or "[]"))):
                return None
            points = max(0, setting["points_per_message"])
            if not points:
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
            xp = min(2**31 - 1, current["xp"] + randint(points, points * 3))
            level, progress, _ = calculate_level(xp)
            rows(conn, """INSERT INTO level_scores(guild_id,discord_id,display_name,xp,level,progress,last_message_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE display_name=VALUES(display_name),
                xp=VALUES(xp),level=VALUES(level),progress=VALUES(progress),last_message_at=VALUES(last_message_at)
                """, (guild_id, member_id, display_name, xp, level, int(progress * 100), now))
            return level if level > current["level"] else None

        return await self._database.transaction(operation)
