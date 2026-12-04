"""Rule storage with per-guild serialization for ordered mutations."""

from dataclasses import dataclass

from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, snowflake


@dataclass(frozen=True)
class Rule:
    id: int
    category: str
    number: int
    text: str


class CoreRules:
    def __init__(self, database):
        self._database = database

    @staticmethod
    def _guild(guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            raise ValueError("Rules are outside the authorized Beta guild")
        return guild_id

    async def list(self, guild_id):
        found = await self._database.fetch("""
            SELECT id,category,sort_order AS number,body AS text
            FROM guild_rules WHERE guild_id=%s ORDER BY category,sort_order
            """, (self._guild(guild_id),))
        return [Rule(**item) for item in found]

    async def append(self, guild_id, category, body):
        guild_id = self._guild(guild_id)
        if not category.strip() or len(category) > 128 or not body.strip() or len(body) > 4000:
            raise ValueError("Invalid rule content")

        def operation(conn):
            if not rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,)):
                raise ValueError("Guild has not been configured")
            number = rows(conn, """SELECT COALESCE(MAX(sort_order),0)+1 AS number
                FROM guild_rules WHERE guild_id=%s AND category=%s""", (guild_id, category))[0]["number"]
            rows(conn, """INSERT INTO guild_rules(guild_id,category,sort_order,body)
                          VALUES(%s,%s,%s,%s)""", (guild_id, category, number, body))
            rule_id = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
            return Rule(rule_id, category, number, body)

        return await self._database.transaction(operation)

    async def change(self, guild_id, original, *, body=None, remove=False):
        guild_id = self._guild(guild_id)
        if not remove and (body is None or not body.strip() or len(body) > 4000):
            raise ValueError("Invalid rule content")

        def operation(conn):
            if not rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,)):
                return False
            found = rows(conn, """SELECT id,category,sort_order AS number,body AS text
                FROM guild_rules WHERE guild_id=%s AND id=%s FOR UPDATE""", (guild_id, original.id))
            if not found or Rule(**found[0]) != original:
                return False
            if remove:
                rows(conn, "DELETE FROM guild_rules WHERE guild_id=%s AND id=%s", (guild_id, original.id))
                rows(conn, """UPDATE guild_rules SET sort_order=sort_order-1
                    WHERE guild_id=%s AND category=%s AND sort_order>%s ORDER BY sort_order ASC""",
                     (guild_id, original.category, original.number))
            else:
                rows(conn, "UPDATE guild_rules SET body=%s WHERE guild_id=%s AND id=%s",
                     (body, guild_id, original.id))
            return True

        return await self._database.transaction(operation)
