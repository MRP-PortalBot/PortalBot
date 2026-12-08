"""Scoped marker storage, questionnaire validation and website publication intents."""
from decimal import Decimal, InvalidOperation
import json
from uuid import uuid4

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS
from .content import audit, lock_module
from .forms import KEY

DIMENSIONS = ("overworld", "nether", "end")
VISIBILITIES = ("public", "members", "roles", "staff")
STARTERS = {
    "bases": ("Bases", "🏠"), "shops": ("Shops", "🛒"), "builds": ("Builds", "🧱"), "farms": ("Farms", "🌾"),
    "transportation": ("Transportation", "🚉"), "points-of-interest": ("Points of interest", "📍"),
    "spawn": ("Spawn locations", "🧭"), "events": ("Events", "🎉"),
    "legacy": ("Migrated questionnaire", "📍"),
}
CONFIG = "SELECT marker_settings FROM guild_modules WHERE guild_id=%s AND module='map_markers'"
BINDINGS = """SELECT s.id AS season_id,s.name AS season,s.status,r.connection_id,c.label AS realm,
    JSON_VALUE(c.settings,'$.is_default') AS is_default FROM community_seasons s JOIN season_realms r
    ON r.guild_id=s.guild_id AND r.season_id=s.id JOIN realm_connections c ON c.guild_id=r.guild_id AND c.id=r.connection_id
    WHERE s.guild_id=%s ORDER BY s.status='active' DESC,s.season_number DESC,is_default DESC,r.connection_id"""
QUESTIONS = """SELECT question_key,version,position,prompt,definition FROM map_marker_questions
    WHERE guild_id=%s AND active=1 ORDER BY position,question_key,version DESC"""
MARKERS = """SELECT id,dimension,marker_key,x,z,radius,category,style,text_lines,answers,author_id,state,publication,
    screenshot IS NOT NULL AS has_image FROM map_markers WHERE guild_id=%s"""


def load(value, default=None):
    return json.loads(value) if value else ({} if default is None else default)


def categories(config):
    builtins = {key: {"name": name, "icon": icon} for key, (name, icon) in STARTERS.items()}
    return {**builtins, **config.get("categories", {})}


def question_list(records, category):
    latest = {}
    for item in records:
        definition = load(item["definition"])
        if definition.get("category") == category or not definition.get("category") and category == "legacy":
            latest.setdefault(item["question_key"], {**item, **definition})
    return list(latest.values())


def coordinates(value, size=3):
    try:
        numbers = [Decimal(part.strip()) for part in value.split(",")]
        limits = (30000000, 4096, 30000000) if size == 3 else (30000000, 30000000)
        if len(numbers) != size or any(not number.is_finite() or abs(number) > limit for number, limit in zip(numbers, limits)):
            raise ValueError
        return tuple(number.quantize(Decimal("0.0001")) for number in numbers)
    except (ValueError, InvalidOperation):
        raise ValueError("Enter X, Y, Z within world bounds." if size == 3 else "Enter nearby X, Z within world bounds.") from None


def question_value(question, value):
    value = (value or "").strip()
    if not value:
        if question.get("required"):
            raise ValueError(f'Answer “{question["prompt"]}”.')
        return None
    kind = question.get("kind", "text")
    if len(value) > question.get("maximum", 500):
        raise ValueError(f'“{question["prompt"]}” exceeds its configured length.')
    if kind == "number":
        try:
            if not Decimal(value).is_finite():
                raise InvalidOperation
        except InvalidOperation:
            raise ValueError(f'“{question["prompt"]}” requires a finite number.') from None
    if kind == "yes_no" and value.casefold() not in {"yes", "no"}:
        raise ValueError(f'“{question["prompt"]}” accepts yes or no.')
    if kind == "choice" and value not in question.get("choices", ()):
        raise ValueError(f'Choose a listed answer for “{question["prompt"]}”.')
    return value


def owners(record):
    style = load(record["style"])
    if "owners" in style:
        return set(style["owners"])
    return {record["author_id"]} if record["author_id"] else set()


def visible(record, config, *, member=False, roles=(), staff=False, website=False):
    if record["state"] != "active":
        return False
    style = load(record["style"])
    category = categories(config).get(record["category"], {})
    scopes = ((style.get("visibility", "staff"), style.get("roles", ())),
              (category.get("visibility", "public"), category.get("visibility_roles", ())))
    if website:
        return (bool(style.get("season_id") and style.get("connection_id")) and all(scope == "public" for scope, _ in scopes)
                and category.get("website", False) and not category.get("archived"))
    role_ids = set(roles)
    return all(scope == "public" or scope == "members" and member or scope == "staff" and staff
               or scope == "roles" and member and bool(role_ids.intersection(allowed)) for scope, allowed in scopes)


def submission_allowed(category, roles, staff):
    selected = set(category.get("submit_roles", ()))
    return not category.get("archived") and (category.get("visibility") != "staff" or staff) and (
        not selected or bool(selected.intersection(roles))) and (category.get("visibility") != "roles" or
        bool(set(category.get("visibility_roles", ())).intersection(roles)))


def scoped_publication(conn, guild, record, config):
    old = load(record.get("publication"))
    eligible = visible(record, config, website=True)
    if eligible:
        eligible = bool(rows(conn, """SELECT 1 FROM website_integrations WHERE guild_id=%s AND feature='map_markers'
            AND enabled=1 AND approved_at IS NOT NULL AND approved_by IS NOT NULL AND revoked_at IS NULL""", (guild,)))
    if not eligible and not old:
        return
    state = "publish_pending" if eligible else "remove_pending"
    pending = {**old, "state": state, "revision": old.get("revision", 0) + 1}
    rows(conn, "UPDATE map_markers SET publication=%s WHERE guild_id=%s AND id=%s",
         (json.dumps(pending), guild, record["id"]))


def public_marker(record, config):
    if not visible(record, config, website=True):
        return None
    style = load(record["style"])
    category = categories(config).get(record["category"], {})
    return {"marker_key": record["marker_key"], "dimension": record["dimension"], "x": record["x"], "z": record["z"],
            "y": style.get("y"), "season_id": style.get("season_id"), "connection_id": style.get("connection_id"),
            "category": record["category"], "radius": record.get("radius"), "text_lines": load(record["text_lines"], []),
            "icon": style.get("icon") or category.get("icon"), "style": {key: value for key, value in style.items() if key.isdecimal()}}


class Markers:
    def __init__(self, db, guild):
        if guild not in BETA_TEST_CHANNELS:
            raise ValueError("Map Markers are outside approved Beta guilds.")
        self.db, self.guild = db, guild

    @staticmethod
    def config_of(found):
        return load(found[0]["marker_settings"]) if found else {}

    async def config(self):
        return self.config_of(await self.db.fetch(CONFIG, (self.guild,)))

    async def bindings(self):
        return await self.db.fetch(BINDINGS, (self.guild,))

    async def questions(self, category):
        return question_list(await self.db.fetch(QUESTIONS, (self.guild,)), category)

    async def records(self, identifier=None):
        return await self.db.fetch(MARKERS + (" AND id=%s" if identifier else " ORDER BY id DESC"),
                                   (self.guild, identifier) if identifier else (self.guild,))

    async def update_config(self, actor, category, field, value):
        if field in {"create", "name"} and (not isinstance(value, str) or not value.strip() or len(value) > 64):
            raise ValueError("Enter a category name up to 64 characters.")
        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild,))
            config = self.config_of(rows(conn, CONFIG, (self.guild,)))
            if category:
                current = categories(config).get(category)
                if field == "create" and (current or not KEY.fullmatch(category)):
                    raise ValueError("Enter a unique lowercase category key.")
                if current is None and field != "create":
                    raise ValueError("This category is unavailable.")
                changed = {**(current or {}), "name" if field == "create" else field: value}
                config.setdefault("categories", {})[category] = changed
            elif field == "map_link":
                binding, link = value
                season, connection, dimension = binding.split(":")
                if dimension not in DIMENSIONS or not rows(conn, """SELECT 1 FROM season_realms
                    WHERE guild_id=%s AND season_id=%s AND connection_id=%s""", (self.guild, season, connection)):
                    raise ValueError("This season and Realm association is unavailable.")
                config.setdefault("maps", {})[binding] = link
            else:
                config[field] = value
            rows(conn, """INSERT INTO guild_modules(guild_id,module,enabled,marker_settings) VALUES(%s,'map_markers',0,%s)
                ON DUPLICATE KEY UPDATE marker_settings=VALUES(marker_settings)""", (self.guild, json.dumps(config)))
            audit(conn, self.guild, actor, "map_markers", field, category or "settings")
            if category and field in {"visibility", "visibility_roles", "website", "archived", "icon", "name"}:
                for record in rows(conn, MARKERS + " AND category=%s", (self.guild, category)):
                    scoped_publication(conn, self.guild, record, config)
        await self.db.transaction(operation)

    async def save_question(self, actor, category, original, prompt, definition, position, *, archive=False):
        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild,))
            if category not in categories(self.config_of(rows(conn, CONFIG, (self.guild,)))):
                raise ValueError("Choose a current category.")
            key = original["question_key"] if original else uuid4().hex
            current = next((item for item in question_list(rows(conn, QUESTIONS, (self.guild,)), category)
                            if item["question_key"] == key), None)
            if original and (not current or current["version"] != original["version"]):
                raise ValueError("This question changed. Reopen the questionnaire.")
            rows(conn, "UPDATE map_marker_questions SET active=0 WHERE guild_id=%s AND question_key=%s AND active=1",
                 (self.guild, key))
            if not archive:
                rows(conn, """INSERT INTO map_marker_questions(guild_id,question_key,version,position,prompt,definition)
                    VALUES(%s,%s,%s,%s,%s,%s)""",
                    (self.guild, key, original["version"] + 1 if original else 1, position, prompt,
                     json.dumps({**definition, "category": category})))
            audit(conn, self.guild, actor, "map_markers", "archive_question" if archive else "save_question", key)
        await self.db.transaction(operation)

    async def save(self, actor, roles, staff, data, *, screenshot=None, remove_screenshot=False, original=None):
        def operation(conn):
            lock_module(conn, self.guild, "map_markers")
            config = self.config_of(rows(conn, CONFIG, (self.guild,)))
            current = None
            if original:
                found = rows(conn, MARKERS + " AND id=%s FOR UPDATE", (self.guild, original["id"]))
                current = found[0] if found else None
                if not current or current != original or current["state"] in {"archived", "removed"}:
                    raise ValueError("The marker changed. Reopen it before editing.")
                if not staff and actor not in owners(current):
                    raise ValueError("Only marker owners or staff can edit it.")
            category = categories(config).get(data["category"])
            if category is None or (not staff and not submission_allowed(category, roles, staff)):
                raise ValueError("This category is unavailable to you.")
            bindings = rows(conn, BINDINGS, (self.guild,))
            if not any((item["season_id"], item["connection_id"]) == (data["season"], data["realm"])
                       and item["status"] != "planned" for item in bindings):
                raise ValueError("Choose a Realm linked to this season.")
            if current:
                original_scope = load(current["style"])
                if (original_scope.get("season_id") is not None and original_scope["season_id"] != data["season"]
                        or original_scope.get("connection_id") is not None and original_scope["connection_id"] != data["realm"]):
                    raise ValueError("An existing marker keeps its original season and Realm.")
            if data["dimension"] not in DIMENSIONS or data["visibility"] not in VISIBILITIES:
                raise ValueError("Choose a valid dimension and visibility.")
            if data["community"] and not staff:
                raise ValueError("Staff manage community ownership.")
            if data["visibility"] == "roles" and not data["visibility_roles"]:
                raise ValueError("Choose roles for selected-role visibility.")
            questions = question_list(rows(conn, QUESTIONS, (self.guild,)), data["category"])
            if [(q["question_key"], q["version"]) for q in questions] != data["question_versions"]:
                raise ValueError("The questionnaire changed. Reopen the marker editor.")
            submitted = {}
            for question in questions:
                key = question["question_key"]
                value = question_value(question, data["answers"].get(key))
                if value is not None:
                    submitted[key] = {"value": value, "directory": bool(question.get("directory")), "prompt": question["prompt"]}
            x, y, z = coordinates(data["coordinates"])
            assigned = set(data["owners"]) or {actor}
            if not staff:
                assigned.add(actor)
            if len(assigned) > 10:
                raise ValueError("Choose up to 10 marker owners.")
            if not data["title"].strip():
                raise ValueError("Enter a marker name.")
            style = {**(load(current["style"]) if current else {}), "season_id": data["season"], "connection_id": data["realm"],
                     "visibility": data["visibility"], "roles": data["visibility_roles"], "y": str(y), "icon": data["icon"],
                     "owners": [] if data["community"] else sorted(assigned), "community": data["community"]}
            state = current["state"] if current and staff else "active" if category.get("moderation") == "automatic" else "pending_review"
            key = current["marker_key"] if current else uuid4().hex
            params = (data["dimension"], x, z, data["category"], json.dumps(style),
                      json.dumps([data["title"], data["description"]]), json.dumps(submitted), state)
            if current:
                identifier = current["id"]
                rows(conn, """UPDATE map_markers SET dimension=%s,x=%s,z=%s,category=%s,style=%s,text_lines=%s,answers=%s,
                    state=%s,screenshot=IF(%s,NULL,COALESCE(%s,screenshot)) WHERE guild_id=%s AND id=%s""",
                    (*params, remove_screenshot, screenshot, self.guild, identifier))
            else:
                rows(conn, """INSERT INTO map_markers(guild_id,marker_key,dimension,x,z,category,style,text_lines,answers,state,
                    author_id,submitted_at,screenshot) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),%s)""",
                    (self.guild, key, *params, actor, screenshot))
                identifier = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
            updated = rows(conn, MARKERS + " AND id=%s", (self.guild, identifier))[0]
            scoped_publication(conn, self.guild, updated, config)
            audit(conn, self.guild, actor, "map_markers", "edit" if current else "submit", key)
            if current and owners(current) != owners(updated):
                rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,previous_value,current_value,occurred_at)
                    VALUES(%s,%s,'map_markers','change_owners',%s,%s,%s,UTC_TIMESTAMP(6))""",
                    (self.guild, actor, key, json.dumps(sorted(owners(current))), json.dumps(sorted(owners(updated)))))
            return identifier, state
        return await self.db.transaction(operation)

    async def moderate(self, actor, identifier, action):
        transitions = {"approve": ("pending_review", "active"), "reject": ("pending_review", "declined"),
                       "archive": ("active", "archived"), "remove": (None, "removed")}
        before, after = transitions[action]
        def operation(conn):
            lock_module(conn, self.guild, "map_markers")
            found = rows(conn, MARKERS + " AND id=%s FOR UPDATE", (self.guild, identifier))
            if not found or found[0]["state"] == "removed" or before and before != found[0]["state"]:
                raise ValueError("This action is no longer available.")
            record = found[0]
            rows(conn, "UPDATE map_markers SET state=%s WHERE guild_id=%s AND id=%s", (after, self.guild, identifier))
            scoped_publication(conn, self.guild, {**record, "state": after}, self.config_of(rows(conn, CONFIG, (self.guild,))))
            audit(conn, self.guild, actor, "map_markers", action, record["marker_key"])
        await self.db.transaction(operation)
