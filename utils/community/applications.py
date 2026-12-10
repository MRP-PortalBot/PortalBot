"""Guild-bound application drafts and decisions in Core Beta."""
from datetime import datetime, timedelta, timezone
import json
import os

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, SYNTHETIC_ID_START, snowflake
from .forms import KEY, answer_value, ready_to_publish, validate_form, visible

ACTIVE = ("draft", "submitted", "information_requested")
REVIEW_VOTES = {"approve": "Approve", "deny": "Deny", "moreinfo": "Need more information"}
REVIEW_ROUTE = """SELECT channel_id FROM guild_routes
    WHERE guild_id=%s AND route='applications.review_posts' AND channel_id=%s"""


def delivery_enabled(guild):
    return guild in BETA_TEST_CHANNELS and str(guild) in os.getenv("PORTALBOT_BETA_APPLICATION_DELIVERY_GUILDS", "").split(",")


def test_delivery_enabled(guild, identifier):
    application, _, deadline = os.getenv("PORTALBOT_BETA_MANUAL_APPLICATION_DELIVERY", "").partition(":")
    return (guild == COASTAL_BETA_GUILD and application == str(identifier)
            and deadline.isascii() and deadline.isdecimal() and len(deadline) <= 12
            and datetime.now(timezone.utc).timestamp() < int(deadline))


def document(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


def advance_answers(questions, answers, index, direction, value=None):
    original_index = index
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
        index = original_index
    return index


def validated_answers(questions, answers, index):
    clean = {}
    for question in questions:
        key = question["id"]
        if visible(question, clean):
            if key in answers:
                clean[key] = answer_value(question, answers[key])
            elif question["required"]:
                raise ValueError("Review and complete the required questions first.")
    if index != len(questions):
        raise ValueError("Review and complete the required questions first.")
    return clean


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
        return await self.db.fetch(f"""SELECT form_key,version,definition,published_key,availability FROM application_forms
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
            ready_to_publish(validate_form(json.loads(form[0]["definition"])))
            rows(conn, "UPDATE application_forms SET published_key=NULL,availability='superseded' WHERE guild_id=%s AND published_key=%s",
                 (self.guild_id, key))
            rows(conn, "UPDATE application_forms SET published_key=%s,availability='open' WHERE guild_id=%s AND version=%s",
                 (key, self.guild_id, version))
            self.audit(conn, actor, "form_publish", version)

        await self.db.transaction(operation)

    async def pause(self, actor, version, *, close=False):
        def operation(conn):
            self.lock(conn)
            state = "closed" if close else "paused"
            with conn.cursor() as cursor:
                cursor.execute("""UPDATE application_forms SET published_key=NULL,availability=%s WHERE guild_id=%s
                    AND version=%s AND (published_key IS NOT NULL OR (%s AND availability='paused'))""",
                    (state, self.guild_id, version, close))
                if cursor.rowcount != 1:
                    raise ValueError("The published form changed. Reopen the form menu.")
            self.audit(conn, actor, "form_close" if close else "form_pause", version)
        await self.db.transaction(operation)

    async def information(self, actor, identifier, message, *, staff=False, roles=(), administrator=False):
        message = message.strip()
        if not 1 <= len(message) <= 1500:
            raise ValueError("Enter up to 1,500 characters.")
        previous = "submitted" if staff else "information_requested"
        upcoming = "information_requested" if staff else "submitted"
        def operation(conn):
            self.lock(conn)
            if staff:
                record = self.staff_record(conn, identifier, roles, administrator)
                if json.loads(record["workflow"] or "{}").get("claimed_by") not in (None, actor) and not administrator:
                    raise ValueError("This application is assigned to another reviewer.")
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
            rows(conn, """UPDATE community_applications SET status=%s,answers=%s,activity_at=UTC_TIMESTAMP(6),edit_revision=edit_revision+1
                WHERE guild_id=%s AND id=%s""", (upcoming, document(data), self.guild_id, identifier))
            if staff:
                rows(conn, """UPDATE community_applications SET workflow=JSON_REMOVE(COALESCE(workflow,'{}'),'$.notify_information_requested')
                    WHERE guild_id=%s AND id=%s""", (self.guild_id, identifier))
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
        if required := form.get("required_guides"):
            from .guides import completed_in_transaction
            missing = [key for key in required if not completed_in_transaction(conn, self.guild_id, member_id, key)]
            if missing:
                raise ValueError("Complete these community guides first: " + ", ".join(missing))

    async def start(self, member_id, name, version, *, is_member, role_ids=(), authorize=None):
        member_id = snowflake(member_id)
        if member_id >= SYNTHETIC_ID_START:
            raise ValueError("Use a valid Discord account.")

        def operation(conn):
            if authorize:
                authorize(conn)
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
            initial = {}
            questions = {question["id"]: question for question in settings["questions"]}
            gamertag = questions.get("gamertag")
            if settings.get("autofill") and gamertag and gamertag["type"] in {"short", "long"} and "when" not in gamertag:
                accounts = rows(conn, "SELECT gamertag FROM verified_minecraft_accounts WHERE discord_id=%s", (member_id,))
                if accounts:
                    try:
                        initial["gamertag"] = answer_value(gamertag, accounts[0]["gamertag"])
                    except ValueError:
                        pass
            with conn.cursor() as cursor:
                cursor.execute("""INSERT INTO community_applications(guild_id,form_version,discord_id,discord_name,
                    answers,status,activity_at) VALUES(%s,%s,%s,%s,%s,'draft',UTC_TIMESTAMP(6))""",
                    (self.guild_id, version, member_id, name[:255], document(initial)))
                return cursor.lastrowid
        return await self.db.transaction(operation)

    async def own(self, member_id):
        return await self.db.fetch("""SELECT a.id,a.guild_id,a.status,a.submitted_at,f.form_key FROM community_applications a
            LEFT JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.discord_id=%s ORDER BY id DESC LIMIT 100""", (self.guild_id, member_id))

    async def draft(self, member_id, identifier):
        result = await self.db.fetch("""SELECT a.id,a.answers,a.wizard_page,a.edit_revision,f.definition,f.form_key
            FROM community_applications a JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.discord_id=%s AND a.id=%s AND a.status='draft' AND f.form_key IS NOT NULL""",
            (self.guild_id, member_id, identifier))
        return result[0] if result else None

    async def progress(self, member_id, identifier, revision, direction, value=None, *, is_member=True, role_ids=(),
                       authorize=None, request_id=None):
        def operation(conn):
            self.lock(conn)
            if authorize and authorize(conn):
                return False
            result = rows(conn, """SELECT a.answers,a.wizard_page,a.edit_revision,f.definition,f.availability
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
                if state["availability"] == "closed":
                    raise ValueError("This form version is closed.")
                self.eligible(conn, form, member_id, is_member, role_ids)
                clean = validated_answers(questions, answers, index)
                auto = delivery_enabled(self.guild_id) and form.get("automation") == "accept_eligible"
                status = "accepted" if auto else "submitted"
                workflow = {"delivery_requested": delivery_enabled(self.guild_id)}
                if self.guild_id == COASTAL_BETA_GUILD and form.get("review_channel") == BETA_TEST_CHANNELS[self.guild_id]:
                    workflow["review_requested"] = bool(rows(conn, REVIEW_ROUTE, (self.guild_id, form["review_channel"])))
                if auto:
                    workflow["onboarding"] = "pending"
                rows(conn, """UPDATE community_applications SET status=%s,answers=%s,submitted_at=UTC_TIMESTAMP(6),
                    reviewed_at=IF(%s,UTC_TIMESTAMP(6),NULL),workflow=%s,activity_at=UTC_TIMESTAMP(6),
                    edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s""",
                    (status, document(clean), auto, document(workflow), self.guild_id, identifier))
                self.audit(conn, member_id, "submit", identifier)
                if auto:
                    self.audit(conn, None, "auto_accept", identifier)
                if request_id:
                    rows(conn, """INSERT INTO website_application_requests(guild_id,request_id,application_id,received_at,state)
                        VALUES(%s,%s,%s,UTC_TIMESTAMP(6),'accepted')""", (self.guild_id, request_id, identifier))
                return True
            index = advance_answers(questions, answers, index, direction, value)
            rows(conn, """UPDATE community_applications SET answers=%s,wizard_page=%s,activity_at=UTC_TIMESTAMP(6),
                edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s""",
                (document(answers), max(0, index), self.guild_id, identifier))
        return await self.db.transaction(operation)

    async def change_status(self, actor, identifier, before, after, *, staff=False, reason="", roles=(), administrator=False):
        transitions = {
            ("submitted", "accepted"), ("submitted", "declined"), ("information_requested", "accepted"),
            ("information_requested", "declined"), ("declined", "submitted"),
        } if staff else {
            ("draft","discarded"), ("submitted","withdrawn"), ("information_requested","withdrawn"),
        }
        if (before, after) not in transitions:
            raise ValueError("This action is unavailable.")

        def operation(conn):
            self.lock(conn)
            actor_filter = "" if staff else " AND discord_id=%s"
            values = (self.guild_id, identifier, before) if staff else (self.guild_id, identifier, before, actor)
            if staff:
                record = self.staff_record(conn, identifier, roles, administrator)
                if record["status"] != before:
                    raise ValueError("Another action already changed this application.")
                workflow = json.loads(record["workflow"] or "{}")
                if workflow.get("claimed_by") not in (None, actor) and not administrator:
                    raise ValueError("This application is assigned to another reviewer.")
                if after == "accepted":
                    workflow["onboarding"] = "pending"
                workflow["delivery_requested"] = delivery_enabled(self.guild_id)
                if after == "submitted":
                    self.check_reopen(conn, record)
                    workflow.pop("notify_declined", None)
                workflow.setdefault("decisions", []).append({"actor": actor, "status": after, "reason": reason[:1500],
                    "at": datetime.now(timezone.utc).isoformat()})
                rows(conn, """UPDATE community_applications SET workflow=%s,status=%s,reviewed_by=%s,
                    reviewed_at=UTC_TIMESTAMP(6),activity_at=UTC_TIMESTAMP(6),edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s""",
                    (document(workflow), after, actor, self.guild_id, identifier))
            else:
                with conn.cursor() as cursor:
                    cursor.execute(f"""UPDATE community_applications SET status=%s,reviewed_at=UTC_TIMESTAMP(6),
                        edit_revision=edit_revision+1 WHERE guild_id=%s AND id=%s AND status=%s{actor_filter}""", (after, *values))
                    if cursor.rowcount != 1:
                        raise ValueError("Another action already changed this application.")
            self.audit(conn, actor, after, identifier)
        await self.db.transaction(operation)

    def staff_record(self, conn, identifier, roles, administrator):
        found = rows(conn, """SELECT a.*,f.definition,f.form_key FROM community_applications a
            LEFT JOIN application_forms f ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.id=%s FOR UPDATE""", (self.guild_id, identifier))
        if not found:
            raise ValueError("Application unavailable.")
        record = found[0]
        form = json.loads(record["definition"] or "{}")
        allowed = form.get("reviewer_roles", ())
        if not administrator and allowed and not set(allowed).intersection(roles):
            raise ValueError("You are not a reviewer for this form.")
        return record

    def check_reopen(self, conn, record):
        if rows(conn, """SELECT a.id FROM community_applications a JOIN application_forms f
            ON f.guild_id=a.guild_id AND f.version=a.form_version
            WHERE a.guild_id=%s AND a.discord_id=%s AND f.form_key=%s AND a.id<>%s
            AND a.status IN ('draft','submitted','information_requested')""",
            (self.guild_id, record["discord_id"], record["form_key"], record["id"])):
            raise ValueError("This applicant already has an active application for the form.")

    async def review_vote(self, actor, identifier, choice, *, administrator):
        if not administrator:
            raise ValueError("Administrator access is required to vote.")
        if choice not in REVIEW_VOTES:
            raise ValueError("Unknown vote choice.")

        def operation(conn):
            record = self.staff_record(conn, identifier, (), administrator)
            if record["status"] not in {"submitted", "information_requested"}:
                raise ValueError("This application review is closed.")
            workflow = json.loads(record["workflow"] or "{}")
            votes = workflow.setdefault("review_votes", {})
            if votes.get(str(actor)) != choice:
                votes[str(actor)] = choice
                rows(conn, "UPDATE community_applications SET workflow=%s WHERE guild_id=%s AND id=%s",
                     (document(workflow), self.guild_id, identifier))
                self.audit(conn, actor, f"vote_{choice}", identifier)
            return votes

        return await self.db.transaction(operation)

    async def manage_review(self, actor, identifier, action, value, *, roles, administrator):
        def operation(conn):
            self.lock(conn)
            record = self.staff_record(conn, identifier, roles, administrator)
            workflow = json.loads(record["workflow"] or "{}")
            assigned = workflow.get("claimed_by")
            if action in {"claim", "release", "assign"}:
                if action == "assign" and not administrator:
                    raise ValueError("Administrator access is required to assign a reviewer.")
                if assigned not in (None, actor) and not administrator:
                    raise ValueError("This application is assigned to another reviewer.")
                if action == "release":
                    workflow.pop("claimed_by", None)
                else:
                    workflow["claimed_by"] = value if action == "assign" else actor
            elif action == "note":
                notes = workflow.setdefault("notes", [])
                if len(notes) >= 50 or not 1 <= len(value.strip()) <= 1500:
                    raise ValueError("Private notes are limited to 50 entries of up to 1,500 characters.")
                notes.append({"actor": actor, "text": value.strip(), "at": datetime.now(timezone.utc).isoformat()})
            elif action == "deliver":
                full_delivery = delivery_enabled(self.guild_id)
                if not administrator or not (full_delivery or test_delivery_enabled(self.guild_id, identifier)):
                    raise ValueError("Application delivery is held for this Beta community.")
                if record["status"] not in {"submitted", "accepted", "declined", "information_requested"} or not record["form_key"]:
                    raise ValueError("This application does not support delivery.")
                if full_delivery:
                    workflow["delivery_requested"] = True
            else:
                raise ValueError("Unknown review action.")
            rows(conn, "UPDATE community_applications SET workflow=%s WHERE guild_id=%s AND id=%s",
                 (document(workflow), self.guild_id, identifier))
            self.audit(conn, actor, action, identifier)
        await self.db.transaction(operation)

    def audit(self, conn, actor, action, identifier):
        rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,occurred_at)
            VALUES(%s,%s,'applications',%s,%s,UTC_TIMESTAMP(6))""", (self.guild_id, actor, action, str(identifier)))
