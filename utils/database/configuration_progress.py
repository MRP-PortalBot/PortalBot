"""Optimistic revision checks for persisted guild configuration navigation."""
import json

from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, snowflake


class ConfigurationProgress:
    def __init__(self, database, guild_id, module, entity_id=0):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("Configuration is outside the approved Beta guilds.")
        self.database = database
        self.key = (guild_id, module, snowflake(entity_id) if entity_id else 0)

    async def load(self, actor_id):
        actor_id = snowflake(actor_id)
        def operation(conn):
            rows(conn, """INSERT IGNORE INTO configuration_progress
                (guild_id,module,entity_id,wizard_version,current_step,completed,skipped,actor_id)
                VALUES(%s,%s,%s,1,0,'[]','[]',%s)""", (*self.key, actor_id))
            return rows(conn, """SELECT wizard_version,current_step,completed,skipped,actor_id,edit_revision
                FROM configuration_progress WHERE guild_id=%s AND module=%s AND entity_id=%s""", self.key)[0]

        result = await self.database.transaction(operation)
        if result["wizard_version"] != 1:
            raise ValueError("This wizard was opened with an unsupported version.")
        return result

    async def move(self, actor_id, previous, destination, *, mark=None):
        completed = set(json.loads(previous["completed"]))
        skipped = set(json.loads(previous["skipped"]))
        step = previous["current_step"]
        if mark == "completed":
            completed.add(step)
            skipped.discard(step)
        elif mark == "skipped":
            skipped.add(step)
            completed.discard(step)
        elif mark == "finish":
            skipped.update(set(range(destination)) - completed)
        def operation(conn):
            with conn.cursor() as cursor:
                cursor.execute("""UPDATE configuration_progress
                    SET current_step=%s,completed=%s,skipped=%s,actor_id=%s,edit_revision=edit_revision+1
                    WHERE guild_id=%s AND module=%s AND entity_id=%s AND wizard_version=1 AND edit_revision=%s""",
                    (destination, json.dumps(sorted(completed)), json.dumps(sorted(skipped)), snowflake(actor_id),
                     *self.key, previous["edit_revision"]))
                if cursor.rowcount != 1:
                    raise ValueError("Another configuration session changed this wizard. Reopen Setup to resume.")
            return {**previous, "current_step": destination, "completed": json.dumps(sorted(completed)),
                    "skipped": json.dumps(sorted(skipped)), "edit_revision": previous["edit_revision"] + 1}

        return await self.database.transaction(operation)
