"""Core Beta competition status for the local guild and its approved MRP binding."""

from .core_configuration import BETA_TEST_CHANNELS, snowflake
from .core_mrp import CoreMRP


class CoreCompetitions:
    def __init__(self, database):
        self._database = database

    async def summary(self, guild_id):
        guild_id = snowflake(guild_id)
        if guild_id not in BETA_TEST_CHANNELS:
            return (), ()
        local = await self._database.fetch("""
            SELECT c.theme,c.status,c.voting_end,
                   (SELECT COUNT(*) FROM competition_entries e WHERE e.competition_id=c.id) AS entries,
                   (SELECT COUNT(*) FROM competition_votes v WHERE v.competition_id=c.id) AS votes
            FROM competitions c
            WHERE c.guild_id=%s AND c.scope='local' ORDER BY c.submission_start DESC,c.id DESC LIMIT 5
            """, (guild_id,))
        return local, await CoreMRP(self._database).closed_network_competitions(guild_id)
