"""Scoped daily-question lookups and voting against confirmed Discord posts."""

from .core_beta import rows
from .core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake


class CoreQuestions:
    def __init__(self, database):
        self._database = database

    async def post_time(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        result = await self._database.fetch("""
            SELECT local_post_time FROM daily_question_settings WHERE guild_id=%s
            """, (guild_id,))
        return result[0]["local_post_time"] if result else None

    async def claim_post(self, guild_id, date, now, *, question_id=None):
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        def operation(conn):
            route = rows(conn, """
                SELECT g.guild_id FROM guild_preferences g
                JOIN guild_routes r ON r.guild_id=g.guild_id AND r.route='daily_questions.post'
                JOIN guild_modules m ON m.guild_id=g.guild_id AND m.module='daily_questions'
                WHERE g.guild_id=%s AND g.setup_step>=6 AND m.enabled=1 AND r.channel_id=%s FOR UPDATE
                """, (guild_id, BETA_TEST_CHANNELS[guild_id]))
            if not route or rows(conn, """SELECT question_id FROM daily_question_posts
                WHERE guild_id=%s AND local_date=%s""", (guild_id, date)):
                return None
            if question_id is not None:
                question = rows(conn, "SELECT id,display_order,body FROM questions WHERE id=%s AND enabled=1",
                                (snowflake(question_id),))
            else:
                query = """SELECT q.id,q.display_order,q.body FROM questions q
                    LEFT JOIN question_rotation r ON q.id=r.question_id AND r.guild_id=%s
                    WHERE q.enabled=1 AND COALESCE(r.used,0)=0 ORDER BY q.id LIMIT 1"""
                question = rows(conn, query, (guild_id,))
                if not question:
                    rows(conn, "UPDATE question_rotation SET used=0 WHERE guild_id=%s", (guild_id,))
                    question = rows(conn, query, (guild_id,))
            if not question:
                return None
            selected = question[0]
            rows(conn, """INSERT INTO daily_question_posts(guild_id,local_date,question_id,posted_at)
                          VALUES(%s,%s,%s,%s)""", (guild_id, date, selected["id"], now))
            return selected

        return await self._database.transaction(operation)

    async def confirm_post(self, guild_id, date, question_id, message_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return
        message_id = snowflake(message_id)

        def operation(conn):
            confirmed = rows(conn, """SELECT message_id FROM daily_question_posts
                WHERE guild_id=%s AND local_date=%s AND question_id=%s FOR UPDATE""",
                (guild_id, date, question_id))
            if not confirmed or confirmed[0]["message_id"] is not None:
                return
            rows(conn, """UPDATE daily_question_posts SET message_id=%s
                WHERE guild_id=%s AND local_date=%s AND question_id=%s""", (message_id, guild_id, date, question_id))
            rows(conn, """INSERT INTO question_rotation(guild_id,question_id,used) VALUES(%s,%s,1)
                          ON DUPLICATE KEY UPDATE used=1""", (guild_id, question_id))
            rows(conn, """INSERT INTO daily_question_state(guild_id,last_question_id,last_attempt_at)
                VALUES(%s,%s,UTC_TIMESTAMP(6)) ON DUPLICATE KEY UPDATE last_question_id=VALUES(last_question_id),
                last_attempt_at=VALUES(last_attempt_at)""", (guild_id, question_id))

        await self._database.transaction(operation)

    async def repost_source(self, guild_id, day):
        if guild_id not in BETA_TEST_CHANNELS:
            return None
        result = await self._database.fetch("""SELECT p.message_id
            FROM daily_question_posts p WHERE p.guild_id=%s AND p.local_date=%s AND p.message_id>0
            AND NOT EXISTS (SELECT 1 FROM audit_events a WHERE a.guild_id=p.guild_id
                AND a.category='daily_questions' AND a.action='repost_reserved' AND a.target_key=%s)""",
            (guild_id, day, day.isoformat()))
        return result[0]["message_id"] if result else None

    async def claim_repost(self, guild_id, day, actor=None):
        if guild_id not in BETA_TEST_CHANNELS:
            return None

        def operation(conn):
            route = rows(conn, """
                SELECT g.guild_id FROM guild_preferences g
                JOIN guild_routes r ON r.guild_id=g.guild_id AND r.route='daily_questions.post'
                JOIN guild_modules m ON m.guild_id=g.guild_id AND m.module='daily_questions'
                WHERE g.guild_id=%s AND g.setup_step>=6 AND m.enabled=1 AND r.channel_id=%s FOR UPDATE
                """, (guild_id, BETA_TEST_CHANNELS[guild_id]))
            if not route:
                return None
            question = rows(conn, """SELECT p.message_id,q.id,q.body,q.display_order
                FROM daily_question_posts p JOIN questions q ON q.id=p.question_id
                WHERE p.guild_id=%s AND p.local_date=%s AND p.message_id>0 FOR UPDATE""", (guild_id, day))
            key = day.isoformat()
            if not question or rows(conn, """SELECT 1 FROM audit_events
                WHERE guild_id=%s AND category='daily_questions' AND action='repost_reserved' AND target_key=%s""",
                (guild_id, key)):
                return None
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
                VALUES(%s,%s,'daily_questions','repost_reserved',%s,UTC_TIMESTAMP(6))""", (guild_id, actor, key))
            return question[0]

        return await self._database.transaction(operation)

    async def confirm_repost(self, guild_id, day, previous, message_id):
        if guild_id in BETA_TEST_CHANNELS:
            await self._database.transaction(lambda conn: rows(conn, """UPDATE daily_question_posts
                SET message_id=%s WHERE guild_id=%s AND local_date=%s AND message_id=%s""",
                (snowflake(message_id), guild_id, day, previous)))

    async def toggle_vote(self, guild_id, channel_id, message_id, voter_id, vote_type):
        guild_id, channel_id, message_id, voter_id = map(snowflake, (guild_id, channel_id, message_id, voter_id))
        if (BETA_TEST_CHANNELS.get(guild_id) != channel_id
                or voter_id >= SYNTHETIC_ID_START or vote_type not in {"up", "down"}):
            return None

        def operation(conn):
            confirmed = rows(conn, """
                SELECT p.question_id FROM daily_question_posts p
                JOIN guild_routes r ON r.guild_id=p.guild_id AND r.route='daily_questions.post'
                JOIN guild_modules m ON m.guild_id=p.guild_id AND m.module='daily_questions'
                JOIN guild_preferences g ON g.guild_id=p.guild_id
                WHERE p.guild_id=%s AND p.message_id=%s AND r.channel_id=%s AND m.enabled=1 AND g.setup_step>=6
                """, (guild_id, message_id, channel_id))
            if len(confirmed) != 1:
                return None
            question = confirmed[0]["question_id"]
            rows(conn, "SELECT id FROM questions WHERE id=%s FOR UPDATE", (question,))
            existing = rows(conn, """SELECT vote_type FROM question_votes
                WHERE question_id=%s AND voter_id=%s FOR UPDATE""", (question, voter_id))
            if existing and existing[0]["vote_type"] == vote_type:
                rows(conn, "DELETE FROM question_votes WHERE question_id=%s AND voter_id=%s", (question, voter_id))
            else:
                rows(conn, """INSERT INTO question_votes(question_id,voter_id,vote_type) VALUES(%s,%s,%s)
                              ON DUPLICATE KEY UPDATE vote_type=VALUES(vote_type)""", (question, voter_id, vote_type))
            return rows(conn, """
                SELECT COALESCE(SUM(vote_type='up'),0) AS upvotes,
                       COALESCE(SUM(vote_type='down'),0) AS downvotes
                FROM question_votes WHERE question_id=%s
                """, (question,))[0]

        return await self._database.transaction(operation)

    async def suggest(self, guild_id, actor, display_name, body):
        guild_id, actor = map(snowflake, (guild_id, actor))
        if guild_id not in BETA_TEST_CHANNELS or not body.strip() or len(body) > 1000:
            raise ValueError("Enter a suggestion of 1–1000 characters in an approved guild.")
        await self._database.transaction(lambda conn: rows(conn, """
            INSERT INTO question_suggestions(guild_id,submitter_id,submitter_name,body,status,submitted_at)
            VALUES(%s,%s,%s,%s,'pending',UTC_TIMESTAMP(6))
        """, (guild_id, actor, display_name[:255], body)))

    async def suggestions(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            return []
        return await self._database.fetch("""SELECT id,body FROM question_suggestions
            WHERE guild_id=%s AND status='pending' ORDER BY id LIMIT 250""", (guild_id,))

    async def decide_suggestion(self, guild_id, actor, suggestion, *, approve):
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("This guild is outside approved Beta.")

        def operation(conn):
            permit = rows(conn, "SELECT tier FROM platform_permits WHERE discord_id=%s FOR UPDATE", (actor,))
            if not permit or permit[0]["tier"] < 2:
                raise PermissionError("Platform permit level 2 is required.")
            found = rows(conn, """SELECT body FROM question_suggestions
                WHERE guild_id=%s AND id=%s AND status='pending' FOR UPDATE""", (guild_id, suggestion))
            if not found:
                raise ValueError("This suggestion has already been reviewed.")
            if approve:
                rows(conn, "INSERT INTO questions(body,enabled) VALUES(%s,1)", (found[0]["body"],))
            status = "approved" if approve else "rejected"
            rows(conn, "UPDATE question_suggestions SET status=%s WHERE guild_id=%s AND id=%s",
                 (status, guild_id, suggestion))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
                VALUES(%s,%s,'daily_questions',%s,%s,UTC_TIMESTAMP(6))""",
                (guild_id, actor, f"suggestion_{status}", str(suggestion)))

        await self._database.transaction(operation)

    async def bank(self, guild_id):
        if guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("This guild is not approved.")
        return await self._database.fetch("SELECT id,body,enabled FROM questions ORDER BY id")

    async def save_question(self, guild_id, actor, body, *, question=None, enabled=True):
        if guild_id not in BETA_TEST_CHANNELS or not 0 < len(body.strip()) <= 1000:
            raise ValueError("Enter a question of 1–1000 characters.")

        def operation(conn):
            permission = rows(conn, "SELECT tier FROM platform_permits WHERE discord_id=%s FOR UPDATE",
                              (snowflake(actor),))
            if not permission or permission[0]["tier"] < 2:
                raise PermissionError("Platform permit level 2 is required.")
            if question:
                prior = rows(conn, "SELECT body,enabled FROM questions WHERE id=%s FOR UPDATE", (question["id"],))
                if not prior or prior[0]["body"] != question["body"] or prior[0]["enabled"] != question["enabled"]:
                    raise ValueError("The question changed. Open the bank again.")
                rows(conn, "UPDATE questions SET body=%s,enabled=%s WHERE id=%s", (body, enabled, question["id"]))
                identifier = question["id"]
            else:
                rows(conn, "INSERT INTO questions(body,enabled) VALUES(%s,%s)", (body, enabled))
                identifier = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
                VALUES(%s,%s,'daily_questions','bank_edit',%s,UTC_TIMESTAMP(6))""", (guild_id, actor, str(identifier)))

        await self._database.transaction(operation)
