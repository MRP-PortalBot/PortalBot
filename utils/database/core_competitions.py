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

    async def local_seasons(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return []
        return await self._database.fetch("""SELECT id,theme,status,forum_channel_id,announce_message_id,
            submission_start,submission_end,voting_start,voting_end,min_server_messages FROM competitions
            WHERE guild_id=%s AND scope='local' ORDER BY id DESC LIMIT 100""", (guild_id,))

    async def create_draft(self, guild_id, actor, theme, dates):
        from .core_beta import rows

        if guild_id not in BETA_TEST_CHANNELS or not theme.strip() or not (dates[0] < dates[1] <= dates[2] < dates[3]):
            raise ValueError("Enter a theme and ordered submission/voting dates.")

        def operation(conn):
            rows(conn, """INSERT IGNORE INTO competition_settings(guild_id,scope) VALUES(%s,'local')""", (guild_id,))
            with conn.cursor() as cursor:
                cursor.execute("""INSERT INTO competitions(guild_id,scope,theme,submission_start,submission_end,
                    voting_start,voting_end,status) VALUES(%s,'local',%s,%s,%s,%s,%s,'draft')""",
                    (guild_id, theme[:255], *dates))
                identifier = cursor.lastrowid
            self.audit(conn, guild_id, actor, identifier, "draft")
            return identifier
        return await self._database.transaction(operation)

    async def set_message_minimum(self, guild_id, actor, identifier, minimum):
        from .core_beta import rows

        if guild_id not in BETA_TEST_CHANNELS or not 0 <= minimum <= 2**31 - 1:
            raise ValueError("Enter a nonnegative server message minimum.")
        def operation(conn):
            found = rows(conn, """SELECT id FROM competitions
                WHERE guild_id=%s AND id=%s AND scope='local' AND status='draft' FOR UPDATE""", (guild_id, identifier))
            if not found:
                raise ValueError("Only an inactive local draft can change this rule.")
            rows(conn, "UPDATE competitions SET min_server_messages=%s WHERE guild_id=%s AND id=%s",
                 (minimum, guild_id, identifier))
            self.audit(conn, guild_id, actor, identifier, "message_minimum")
        await self._database.transaction(operation)

    async def activate(self, guild_id, actor, identifier, forum_id):
        from .core_beta import rows

        if guild_id not in BETA_TEST_CHANNELS:
            raise ValueError("Competition is outside approved Beta.")
        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (guild_id,))
            if rows(conn, """SELECT id FROM competitions WHERE guild_id=%s AND scope='local'
                AND status IN ('submissions','voting') AND voting_end>UTC_TIMESTAMP(6) FOR UPDATE""", (guild_id,)):
                raise ValueError("A local competition is already active.")
            with conn.cursor() as cursor:
                cursor.execute("""UPDATE competitions SET status='submissions',forum_channel_id=%s
                    WHERE guild_id=%s AND id=%s AND scope='local' AND status='draft' AND submission_end>UTC_TIMESTAMP(6) AND EXISTS (
                      SELECT 1 FROM guild_modules m WHERE m.guild_id=competitions.guild_id
                        AND m.module='build' AND m.enabled=1)""",
                    (forum_id, guild_id, identifier))
                if cursor.rowcount != 1:
                    raise ValueError("The competition is no longer a valid draft.")
            rows(conn, """INSERT IGNORE INTO competition_participants(competition_id,owner_guild_id,scope,guild_id,opted_in_at)
                VALUES(%s,%s,'local',%s,UTC_TIMESTAMP(6))""", (identifier, guild_id, guild_id))
            self.audit(conn, guild_id, actor, identifier, "activate")
        await self._database.transaction(operation)

    async def submission_minimum(self, guild_id, forum_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        found = await self._database.fetch("""SELECT min_server_messages FROM competitions
            WHERE guild_id=%s AND scope='local' AND forum_channel_id=%s AND status='submissions'
              AND UTC_TIMESTAMP(6)>=submission_start AND UTC_TIMESTAMP(6)<submission_end
            ORDER BY id DESC LIMIT 1""", (guild_id, forum_id))
        return found[0]["min_server_messages"] if found else None

    async def reserve_entry(self, guild_id, member, forum_id, caption, images, world_link, *, message_count=0):
        from .core_beta import rows
        from .core_profiles import CoreProfiles
        from .core_configuration import SYNTHETIC_ID_START

        if guild_id not in BETA_TEST_CHANNELS or snowflake(member.id) >= SYNTHETIC_ID_START:
            raise ValueError("Submission is outside approved Beta.")
        def operation(conn):
            seasons = rows(conn, """SELECT c.* FROM competitions c JOIN guild_modules m ON m.guild_id=c.guild_id
                AND m.module='build' AND m.enabled=1 WHERE c.guild_id=%s AND c.scope='local' AND c.status='submissions'
                AND c.forum_channel_id=%s AND UTC_TIMESTAMP(6)>=c.submission_start
                AND UTC_TIMESTAMP(6)<c.submission_end ORDER BY c.id DESC LIMIT 1 FOR UPDATE""", (guild_id, forum_id))
            if not seasons:
                raise ValueError("No local competition is accepting submissions here.")
            season = seasons[0]
            if message_count < season["min_server_messages"]:
                raise ValueError("The minimum server message count could not be verified.")
            from datetime import datetime, timezone
            if (datetime.now(timezone.utc) - member.created_at).days < season["min_account_days"]:
                raise ValueError("Your Discord account does not meet the minimum age.")
            if not 0 < len(images) <= min(5, season["max_images"]):
                raise ValueError("The number of images does not match competition rules.")
            if rows(conn, """SELECT id FROM competition_entries WHERE competition_id=%s AND origin_guild_id=%s
                AND player_id=%s AND (thread_id IS NULL OR %s=0)""",
                (season["id"], guild_id, member.id, season["allow_multiple_entries"])):
                raise ValueError("You already submitted or have an unresolved submission.")
            CoreProfiles._save_player(conn, member.id, member.display_name)
            rows(conn, """INSERT IGNORE INTO guild_profiles(guild_id,discord_id,active,inactive)
                VALUES(%s,%s,1,0)""", (guild_id, member.id))
            import json
            with conn.cursor() as cursor:
                cursor.execute("""INSERT INTO competition_entries(competition_id,origin_guild_id,player_id,caption,
                    image_urls,world_url,created_at) VALUES(%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
                    (season["id"], guild_id, member.id, caption, json.dumps(images), world_link))
                return cursor.lastrowid
        return await self._database.transaction(operation)

    async def confirm_entry(self, guild_id, entry, thread, message):
        from .core_beta import rows

        await self._database.transaction(lambda conn: rows(conn, """UPDATE competition_entries SET thread_id=%s,message_id=%s
            WHERE origin_guild_id=%s AND id=%s AND thread_id IS NULL""", (thread, message, guild_id, entry)))

    async def announce(self, guild_id, actor, identifier, forum_id, channel_id, *, message_id=None):
        from .core_beta import rows

        if BETA_TEST_CHANNELS.get(guild_id) != channel_id:
            raise PermissionError("Announcements require the approved testing destination.")

        def operation(conn):
            existing = rows(conn, """
                SELECT c.announce_message_id FROM competitions c
                JOIN guild_modules m ON m.guild_id=c.guild_id AND m.module='build' AND m.enabled=1
                JOIN guild_routes r ON r.guild_id=c.guild_id AND r.route='competition.local.announce' AND r.channel_id=%s
                WHERE c.guild_id=%s AND c.id=%s AND c.scope='local' AND c.forum_channel_id=%s
                  AND c.status='submissions' AND UTC_TIMESTAMP(6)<c.submission_end FOR UPDATE
                """, (channel_id, guild_id, identifier, forum_id))
            if not existing or existing[0]["announce_message_id"] != (None if message_id is None else 0):
                raise ValueError("The announcement is ineligible or has already been reserved.")
            rows(conn, "UPDATE competitions SET announce_message_id=%s WHERE guild_id=%s AND id=%s",
                 (snowflake(message_id) if message_id is not None else 0, guild_id, identifier))
            self.audit(conn, guild_id, actor, identifier, "announce_reserved" if message_id is None else "announced")

        await self._database.transaction(operation)

    async def finalize(self, guild_id, actor, identifier, forum_id):
        from .core_beta import rows

        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("This competition is outside approved Beta.")

        def operation(conn):
            eligible = rows(conn, """SELECT c.id FROM competitions c
                JOIN guild_modules m ON m.guild_id=c.guild_id AND m.module='build' AND m.enabled=1
                WHERE c.guild_id=%s AND c.id=%s AND c.scope='local' AND c.forum_channel_id=%s
                  AND c.status IN ('submissions','voting') AND c.voting_end<=UTC_TIMESTAMP(6) FOR UPDATE""",
                (guild_id, identifier, forum_id))
            if not eligible:
                raise ValueError("This local competition is no longer eligible to finalize.")
            results = rows(conn, """SELECT e.id,COUNT(v.entry_id) AS votes FROM competition_entries e
                LEFT JOIN competition_votes v ON v.competition_id=e.competition_id AND v.entry_id=e.id
                WHERE e.competition_id=%s AND e.origin_guild_id=%s AND e.thread_id IS NOT NULL
                GROUP BY e.id ORDER BY votes DESC,e.id""", (identifier, guild_id))
            rank, previous = 0, None
            for position, result in enumerate(results, 1):
                if result["votes"] != previous:
                    rank = position
                    previous = result["votes"]
                rows(conn, """INSERT INTO competition_results(competition_id,entry_id,`rank`,vote_count,finalized_at)
                    VALUES(%s,%s,%s,%s,UTC_TIMESTAMP(6))""", (identifier, result["id"], rank, previous))
            rows(conn, "UPDATE competitions SET status='closed' WHERE guild_id=%s AND id=%s", (guild_id, identifier))
            self.audit(conn, guild_id, actor, identifier, "finalize")
            return len(results)

        return await self._database.transaction(operation)

    async def ballot(self, guild_id, forum_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return []
        return await self._database.fetch("""SELECT e.id,e.thread_id,c.id AS season_id,c.theme,c.min_server_messages FROM competition_entries e
            JOIN competitions c ON c.id=e.competition_id AND c.guild_id=e.origin_guild_id
            WHERE c.guild_id=%s AND c.scope='local' AND c.status IN ('submissions','voting')
              AND UTC_TIMESTAMP(6)>=c.voting_start AND UTC_TIMESTAMP(6)<c.voting_end
              AND e.thread_id IS NOT NULL AND c.forum_channel_id=%s ORDER BY e.id""", (guild_id, forum_id))

    async def vote(self, guild_id, member, entry, forum_id, *, message_count=0):
        from .core_beta import rows
        from .core_profiles import CoreProfiles
        from .core_configuration import SYNTHETIC_ID_START

        if guild_id not in BETA_TEST_CHANNELS or snowflake(member.id) >= SYNTHETIC_ID_START:
            raise ValueError("Vote is outside approved Beta.")
        def operation(conn):
            found = rows(conn, """SELECT c.id,e.player_id,c.min_account_days,c.min_server_messages FROM competition_entries e
                JOIN competitions c ON c.id=e.competition_id AND c.guild_id=e.origin_guild_id
                JOIN guild_modules m ON m.guild_id=c.guild_id AND m.module='build' AND m.enabled=1
                WHERE c.guild_id=%s AND c.scope='local' AND c.status IN ('submissions','voting')
                  AND UTC_TIMESTAMP(6)>=c.voting_start AND UTC_TIMESTAMP(6)<c.voting_end
                  AND e.thread_id IS NOT NULL AND e.id=%s AND c.forum_channel_id=%s FOR UPDATE""", (guild_id, entry, forum_id))
            if not found or found[0]["player_id"] == member.id:
                raise ValueError("This entry is unavailable or belongs to you.")
            from datetime import datetime, timezone
            if message_count < found[0]["min_server_messages"] or (
                    datetime.now(timezone.utc) - member.created_at).days < found[0]["min_account_days"]:
                raise ValueError("Your voting eligibility could not be confirmed.")
            CoreProfiles._save_player(conn, member.id, member.display_name)
            rows(conn, "INSERT IGNORE INTO guild_profiles(guild_id,discord_id,active,inactive) VALUES(%s,%s,1,0)",
                 (guild_id, member.id))
            rows(conn, """INSERT INTO competition_votes(competition_id,voter_id,voting_guild_id,entry_id,created_at)
                VALUES(%s,%s,%s,%s,UTC_TIMESTAMP(6))
                ON DUPLICATE KEY UPDATE entry_id=VALUES(entry_id),created_at=VALUES(created_at)""",
                (found[0]["id"], member.id, guild_id, entry))
        await self._database.transaction(operation)

    @staticmethod
    def audit(conn, guild_id, actor, identifier, action):
        from .core_beta import rows

        rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
            VALUES(%s,%s,'build',%s,%s,UTC_TIMESTAMP(6))""", (guild_id, actor, action, str(identifier)))
