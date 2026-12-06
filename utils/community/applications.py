"""Guild-bound application drafts and decisions in Core Beta."""
from datetime import datetime, timedelta, timezone
import json

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake
from .forms import KEY, answer_value, validate_form, visible

ACTIVE = ("draft", "submitted", "information_requested")


def document(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


class Applications:
    def __init__(self, database, guild_id):
        self.db, self.guild_id = database, snowflake(guild_id)
        if self.guild_id not in BETA_TEST_CHANNELS:
            raise PermissionError("Applications are unavailable here.")

    def lock(self, conn):
        permitted = rows(conn, """SELECT g.guild_id FROM guilds g
            JOIN guild_preferences p ON p.guild_id=g.guild_id AND p.setup_step>=6
            JOIN guild_modules m ON m.guild_id=g.guild_id AND m.module='applications' AND m.enabled=1
            WHERE g.guild_id=%s FOR UPDATE""", (self.guild_id,))
        if not permitted:
            raise ValueError("Applications are disabled.")

    async def forms(self, *, published=True):
        condition = "AND published_key IS NOT NULL" if published else ""
        return await self.db.fetch(f"""SELECT form_key,version,definition,published_key FROM application_forms
            WHERE guild_id=%s AND form_key IS NOT NULL {condition} ORDER BY version DESC""", (self.guild_id,))

    async def save_form(self, actor, key, form):
        if not KEY.fullmatch(key):
            raise ValueError("Use a lowercase form key, up to 64 letters, digits, dashes or underscores.")
        form = validate_form(form)

        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild_id,))
            found = rows(conn, "SELECT COALESCE(MAX(version),0)+1 AS version FROM application_forms WHERE guild_id=%s",
                         (self.guild_id,))
            version = found[0]["version"]
            rows(conn, """INSERT INTO application_forms(guild_id,version,form_key,definition,created_at)
                VALUES(%s,%s,%s,%s,UTC_TIMESTAMP(6))""", (self.guild_id, version, key, document(form)))
            self.audit(conn, actor, "form_draft", version)
            return version
        return await self.db.transaction(operation)

    async def publish(self, actor, version):
        def operation(conn):
            self.lock(conn)
            form = rows(conn, """SELECT form_key,definition FROM application_forms
                WHERE guild_id=%s AND version=%s AND form_key IS NOT NULL FOR UPDATE""", (self.guild_id, version))
            if not form:
                raise ValueError("This draft is unavailable.")
            key = form[0]["form_key"]
            validate_form(json.loads(form[0]["definition"]))
            rows(conn, "UPDATE application_forms SET published_key=NULL WHERE guild_id=%s AND published_key=%s",
                 (self.guild_id, key))
            rows(conn, "UPDATE application_forms SET published_key=%s WHERE guild_id=%s AND version=%s",
                 (key, self.guild_id, version))
            self.audit(conn, actor, "form_publish", version)

        await self.db.transaction(operation)

    async def pause(self, actor, version):
        def operation(conn):
            self.lock(conn)
            with conn.cursor() as cursor:
                cursor.execute("""UPDATE application_forms SET published_key=NULL WHERE guild_id=%s
                    AND version=%s AND published_key IS NOT NULL""", (self.guild_id, version))
                if cursor.rowcount != 1:
                    raise ValueError("The published form changed. Reopen the form menu.")
            self.audit(conn, actor, "form_pause", version)
        await self.db.transaction(operation)

    async def information(self, actor, identifier, message, *, staff=False):
        message = message.strip()
        if not 1 <= len(message) <= 1500:
            raise ValueError("Enter up to 1,500 characters.")
        previous = "submitted" if staff else "information_requested"
        upcoming = "information_requested" if staff else "submitted"
        def operation(conn):
            self.lock(conn)
            clause = "" if staff else " AND discord_id=%s"
            params = (self.guild_id, identifier, previous) if staff else (self.guild_id, identifier, previous, actor)
            found = rows(conn, f"""SELECT answers FROM community_applications
                WHERE guild_id=%s AND id=%s AND status=%s{clause} FOR UPDATE""", params)
            if not found:
                raise ValueError("The application has already changed.")
            data = json.loads(found[0]["answers"] or "{}")
            if not isinstance(data, dict):
                raise ValueError("This historical application is read-only.")
            history = data.setdefault("!additional_information", [])
            if len(history) >= 20:
                raise ValueError("This application has reached the information request limit.")
            history.append({"kind": "request" if staff else "reply", "text": message})
            rows(conn, """UPDATE community_applications SET status=%s,answers=%s,edit_revision=edit_revision+1
                WHERE guild_id=%s AND id=%s""", (upcoming, document(data), self.guild_id, identifier))
            self.audit(conn, actor, "request_information" if staff else "provide_information", identifier)
        await self.db.transaction(operation)

    def eligible(self, conn, form, member_id, is_member, role_ids):
        membership = form["membership"]
        if (membership == "member" and not is_member) or (membership == "nonmember" and is_member):
            raise ValueError("You do not meet the membership requirement for this form.")
        if (not set(form.get("required_roles", ())).issubset(role_ids)
                or set(form.get("excluded_roles", ())).intersection(role_ids)):
            raise ValueError("You do not meet the role requirements for this form.")
        if form["verified"] and not rows(conn, "SELECT 1 FROM verified_minecraft_accounts WHERE discord_id=%s", (member_id,)):
            raise ValueError("Verify your Minecraft account first.")

    async def start(self, member_id, name, version, *, is_member, role_ids=()):
        member_id = snowflake(member_id)
        if member_id >= SYNTHETIC_ID_START:
            raise ValueError("Use a valid Discord account.")

        def operation(conn):
            self.lock(conn)
            found = rows(conn, """SELECT form_key,definition FROM application_forms
                WHERE guild_id=%s AND version=%s AND published_key IS NOT NULL""", (self.guild_id, version))
            if not found:
                raise ValueError("The application is closed or changed. Open the menu again.")
            form = found[0]
            settings = json.loads(form["definition"])
            self.eligible(conn, settings, member_id, is_member, role_ids)
            prior = rows(conn, """SELECT a.id,a.status,COALESCE(a.reviewed_at,a.submitted_at) AS seen
                FROM community_applications a JOIN application_forms f
                  ON a.guild_id=f.guild_id AND a.form_version=f.version
                WHERE a.guild_id=%s AND a.discord_id=%s AND f.form_key=%s ORDER BY a.id DESC FOR UPDATE""",
                (self.guild_id, member_id, form["form_key"]))
            for row in prior:
                if row["status"] == "draft":
                    return row["id"]
                if row["status"] in ACTIVE:
                    raise ValueError("You already have an active application for this form.")
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if prior and prior[0]["seen"] and now - prior[0]["seen"] < timedelta(hours=settings["cooldown_hours"]):
                raise ValueError("The reapplication cooldown has not expired.")
            rows(conn, """INSERT IGNORE INTO players(discord_id,display_name) VALUES(%s,%s)""", (member_id, name[:255]))
            rows(conn, """INSERT IGNORE INTO guild_profiles(guild_id,discord_id) VALUES(%s,%s)""", (self.guild_id, member_id))
            with conn.cursor() as cursor:
                cursor.execute("""INSERT INTO community_applications(guild_id,form_version,discord_id,discord_name,
                    answers,status) VALUES(%s,%s,%s,%s,'{}','draft')""", (self.guild_id, version, member_id, name[:255]))
                return cursor.lastrowid
        return await self.db.transaction(operation)

    async def own(self, member_id):
        return await self.db.fetch("""SELECT a.id,a.status,a.submitted_at,f.definition FROM community_applications a
            LEFT JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.discord_id=%s ORDER BY id DESC LIMIT 100""", (self.guild_id, member_id))

    async def draft(self, member_id, identifier):
        result = await self.db.fetch("""SELECT a.id,a.answers,a.wizard_page,a.edit_revision,f.definition
            FROM community_applications a JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.discord_id=%s AND a.id=%s AND a.status='draft' AND f.form_key IS NOT NULL""",
            (self.guild_id, member_id, identifier))
        return result[0] if result else None

    async def progress(self, member_id, identifier, revision, direction, value=None, *, is_member=True, role_ids=()):
        def operation(conn):
            self.lock(conn)
            result = rows(conn, """SELECT a.answers,a.wizard_page,a.edit_revision,f.definition
                FROM community_applications a JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
                WHERE a.guild_id=%s AND a.discord_id=%s AND a.id=%s AND a.status='draft' AND f.form_key IS NOT NULL FOR UPDATE""",
                (self.guild_id, member_id, identifier))
            if not result or result[0]["edit_revision"] != revision:
                raise ValueError("This application changed. Reopen it from /applications.")
            state = result[0]
            form = json.loads(state["definition"])
            questions, answers = form["questions"], json.loads(state["answers"])
            index = state["wizard_page"]
            if direction == "submit":
                self.eligible(conn, form, member_id, is_member, role_ids)
                if index != len(questions) or any(q["required"] and visible(q, answers) and q["id"] not in answers
                                                   for q in questions):
                    raise ValueError("Review and complete the required questions first.")
                clean = {}
                for question in questions:
                    key = question["id"]
                    if key in answers and visible(question, clean):
                        clean[key] = answer_value(question, answers[key])
                rows(conn, """UPDATE community_applications SET status='submitted',answers=%s,submitted_at=UTC_TIMESTAMP(6),
                    edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s""", (document(clean), self.guild_id, identifier))
                self.audit(conn, member_id, "submit", identifier)
                return
            if direction in {"answer", "skip"}:
                if index >= len(questions) or not visible(questions[index], answers):
                    raise ValueError("Open the current question again.")
                q = questions[index]
                if direction == "answer":
                    answers[q["id"]] = answer_value(q, value)
                elif q["required"]:
                    raise ValueError("This question is required.")
                else:
                    answers.pop(q["id"], None)
                for question in questions[index + 1:]:
                    if not visible(question, answers):
                        answers.pop(question["id"], None)
            step = -1 if direction == "back" else 1
            index = max(0, index + step)
            while 0 <= index < len(questions) and not visible(questions[index], answers):
                index += step
            if index < 0:
                index = state["wizard_page"]
            rows(conn, """UPDATE community_applications SET answers=%s,wizard_page=%s,
                edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s""",
                (document(answers), max(0, index), self.guild_id, identifier))
        await self.db.transaction(operation)

    async def change_status(self, actor, identifier, before, after, *, staff=False):
        transitions = {("submitted","accepted"), ("submitted","declined"), ("submitted","information_requested")} if staff else {
            ("draft","discarded"), ("submitted","withdrawn"), ("information_requested","withdrawn"),
        }
        if (before, after) not in transitions:
            raise ValueError("This action is unavailable.")

        def operation(conn):
            self.lock(conn)
            actor_filter = "" if staff else " AND discord_id=%s"
            values = (self.guild_id, identifier, before) if staff else (self.guild_id, identifier, before, actor)
            with conn.cursor() as cursor:
                cursor.execute(f"""UPDATE community_applications SET status=%s,reviewed_by=%s,reviewed_at=UTC_TIMESTAMP(6)
                    WHERE guild_id=%s AND id=%s AND status=%s{actor_filter}""", (after, actor if staff else None, *values))
                if cursor.rowcount != 1:
                    raise ValueError("Another action already changed this application.")
            self.audit(conn, actor, after, identifier)
        await self.db.transaction(operation)

    def audit(self, conn, actor, action, identifier):
        rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
            VALUES(%s,%s,'applications',%s,%s,UTC_TIMESTAMP(6))""", (self.guild_id, actor, action, str(identifier)))
