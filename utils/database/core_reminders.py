"""Durable reminder claims for the Core schema."""

from datetime import datetime, timezone
import re

from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake

MESSAGE_LINK = re.compile(r"https://discord\.com/channels/(\d+)/(\d+)/(\d+)\Z")


class CoreReminders:
    def __init__(self, database):
        self._database = database

    @staticmethod
    def _owner_query():
        return """SELECT DISTINCT p.discord_id FROM platform_permits p
            JOIN audit_events a ON a.target_key=CAST(p.discord_id AS CHAR) AND a.actor_id=p.discord_id
            WHERE p.tier=4 AND p.discord_id<%s AND a.category='platform_permit'
              AND a.action='phase4f_owner_verified_p4'"""

    async def recipient(self):
        found = await self._database.fetch(self._owner_query(), (SYNTHETIC_ID_START,))
        return found[0]["discord_id"] if len(found) == 1 else None

    async def schedule(self, guild_id, user_id, interaction_id, link, due):
        guild_id, user_id, interaction_id = map(snowflake, (guild_id, user_id, interaction_id))
        target = MESSAGE_LINK.fullmatch(link)
        if (guild_id not in BETA_TEST_CHANNELS or user_id >= SYNTHETIC_ID_START or target is None
                or tuple(map(int, target.groups()[:2])) != (guild_id, BETA_TEST_CHANNELS[guild_id])):
            raise ValueError("Use a message from the approved Beta test channel")
        if due.tzinfo is None or due <= datetime.now(timezone.utc):
            raise ValueError("A future reminder time with a timezone is required")
        utc_due = due.astimezone(timezone.utc).replace(tzinfo=None)
        key = f"discord-interaction:{interaction_id}"

        def operation(conn):
            found = rows(conn, self._owner_query(), (SYNTHETIC_ID_START,))
            if len(found) != 1 or found[0]["discord_id"] != user_id:
                raise PermissionError("Beta reminder delivery is restricted to the verified owner")
            rows(conn, """INSERT INTO user_reminders
                (guild_id,user_id,message_link,due_at,state,delivery_key) VALUES (%s,%s,%s,%s,'pending',%s)
                ON DUPLICATE KEY UPDATE delivery_key=VALUES(delivery_key)""",
                 (guild_id, user_id, link, utc_due, key))

        await self._database.transaction(operation)

    async def claim_due(self, *, limit=20):
        if not 1 <= limit <= 100:
            raise ValueError("Invalid reminder batch size")

        def operation(conn):
            found = rows(conn, self._owner_query(), (SYNTHETIC_ID_START,))
            if len(found) != 1:
                return []
            targets = " OR ".join("(guild_id=%s AND message_link LIKE %s)" for _ in BETA_TEST_CHANNELS)
            parameters = tuple(value for guild, channel in BETA_TEST_CHANNELS.items()
                               for value in (guild, f"https://discord.com/channels/{guild}/{channel}/%"))
            pending = rows(conn, f"""SELECT id,guild_id,user_id,message_link FROM user_reminders
                WHERE state='pending' AND delivered_at IS NULL
                  AND due_at<=UTC_TIMESTAMP(6) AND user_id=%s
                  AND delivery_key LIKE 'discord-interaction:%%' AND ({targets})
                ORDER BY due_at,id LIMIT %s FOR UPDATE SKIP LOCKED""",
                (found[0]["discord_id"], *parameters, limit))
            for item in pending:
                rows(conn, """UPDATE user_reminders SET state='claimed',
                    lease_until=UTC_TIMESTAMP(6)+INTERVAL 5 MINUTE WHERE id=%s""", (item["id"],))
            return pending

        return await self._database.transaction(operation)

    async def finish(self, guild_id, reminder_id, *, delivered):
        if guild_id not in BETA_TEST_CHANNELS:
            return
        reminder_id = snowflake(reminder_id)

        def operation(conn):
            # An uncertain send is never put back into pending automatically.
            if delivered:
                rows(conn, """UPDATE user_reminders SET state='delivered',
                    delivered_at=UTC_TIMESTAMP(6),lease_until=NULL
                    WHERE guild_id=%s AND id=%s AND state='claimed'""",
                    (guild_id, reminder_id))
            else:
                rows(conn, """UPDATE user_reminders SET state='needs_review',lease_until=NULL
                    WHERE guild_id=%s AND id=%s AND state='claimed'""", (guild_id, reminder_id))

        await self._database.transaction(operation)
