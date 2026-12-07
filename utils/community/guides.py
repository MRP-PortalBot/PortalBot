"""Guild-scoped guide versions and append-only completion evidence."""
from datetime import datetime
from hashlib import sha256
import json
from urllib.parse import urlsplit
from uuid import uuid4

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, SYNTHETIC_ID_START, snowflake
from .content import audit, lock_module
from .forms import KEY

ACTIVE_GUIDES = """SELECT guide_key,version,title,content,effective_at FROM community_guides
    WHERE guild_id=%s AND active_key=1"""
GUIDE_VERSION = """SELECT guide_key,version,title,content,effective_at,active_key FROM community_guides
    WHERE guild_id=%s AND guide_key=%s AND version=%s"""
EVIDENCE = """SELECT id,guide_version,answer,outcome FROM guide_acknowledgements
    WHERE guild_id=%s AND guide_key=%s AND discord_id=%s ORDER BY id"""


def decode(record):
    return json.loads(record["content"] or "{}")


def text(value, limit, label, *, required=False):
    if not isinstance(value, str) or len(value) > limit or required and not value.strip():
        raise ValueError(f"Enter {label} using at most {limit:,} characters.")
    return value.strip()


def url(value):
    value = text(value, 450, "an HTTPS URL")
    if not value:
        return ""
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or any(character.isspace() or character in "<>\\" for character in value)):
        raise ValueError("Use a valid HTTPS URL.")
    return value


def role_ids(value):
    if not isinstance(value, list) or len(value) > 25:
        raise ValueError("Choose up to 25 Discord roles.")
    return sorted({snowflake(role) for role in value})


def guide_page(page):
    if not isinstance(page, dict):
        raise ValueError("Each page must have a title and formatted text.")
    section = page.get("section", [])
    if not isinstance(section, list) or len(section) > 4:
        raise ValueError("Use up to four levels of sections.")
    required = page.get("required", True)
    if type(required) is not bool:
        raise ValueError("A page's required setting must be true or false.")
    guide_links = page.get("guide_links", [])
    if not isinstance(guide_links, list) or len(guide_links) > 5 or any(
            not isinstance(key, str) or not KEY.fullmatch(key) for key in guide_links):
        raise ValueError("Use up to five valid guide keys per page.")
    rules = page.get("rules", [])
    if not isinstance(rules, list) or len(rules) > 5:
        raise ValueError("Use up to five rule IDs per page.")
    return {
        "title": text(page.get("title"), 100, "a page title", required=True),
        "text": text(page.get("text", ""), 4000, "page text"),
        "section": [text(part, 100, "a section name", required=True) for part in section],
        "required": required,
        "image": url(page.get("image", "")), "caption": text(page.get("caption", ""), 250, "an image caption"),
        "link": url(page.get("link", "")), "guide_links": list(dict.fromkeys(guide_links)),
        "rules": [snowflake(rule) for rule in rules],
        "channel_link": snowflake(page["channel_link"]) if page.get("channel_link") else None,
    }


def validate(key, title, data, *, publish=False):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("Use a lowercase guide key up to 64 characters.")
    title = text(title, 200, "a guide title", required=True)
    pages = data.get("pages", [])
    if not isinstance(pages, list) or len(pages) > 40:
        raise ValueError("Use up to 40 pages.")
    pages = [guide_page(page) for page in pages]
    season = data.get("season")
    visibility = data.get("visibility", "staff")
    mode = data.get("completion", "reference")
    if visibility not in ("public", "members", "roles", "staff") or mode not in ("reference", "guide", "section", "page"):
        raise ValueError("Choose a supported guide visibility and acknowledgment mode.")
    selected = role_ids(data.get("visibility_roles", []))
    award, remove = (role_ids(data.get(field, [])) for field in ("award_roles", "remove_roles"))
    if set(award) & set(remove):
        raise ValueError("A role cannot be both awarded and removed.")
    deadline = data.get("deadline") or None
    if deadline:
        try:
            deadline = datetime.strptime(deadline, "%Y-%m-%d").date().isoformat()
        except (ValueError, TypeError):
            raise ValueError("Use YYYY-MM-DD for the completion deadline.") from None
    interval = data.get("reminder_days", 0)
    if type(interval) is not int or not 0 <= interval <= 90:
        raise ValueError("Enter 0 to disable reminders or 1–90 days between reminders.")
    if publish:
        if not pages or any(not (page["text"] or page["image"] or page["link"] or page["channel_link"]
                                 or page["rules"] or page["guide_links"]) for page in pages):
            raise ValueError("Add content to every page before publishing.")
        if visibility == "roles" and not selected:
            raise ValueError("Select at least one visibility role.")
        if mode == "section" and any(not page["section"] for page in pages):
            raise ValueError("Assign each page to a section.")
        if mode == "page" and not any(page["required"] for page in pages):
            raise ValueError("Mark at least one page as required.")
    return title, {
        "pages": pages, "season": snowflake(season) if season else None,
        "visibility": visibility, "visibility_roles": selected, "completion": mode,
        "award_roles": award, "remove_roles": remove, "deadline": deadline, "reminder_days": interval,
        "reminder_roles": role_ids(data.get("reminder_roles", [])),
        "notify_staff": data.get("notify_staff") is True,
    }


def guide_unit(data, index):
    page = data["pages"][index]
    mode = data.get("completion")
    if mode == "page" and page.get("required", True):
        return f"page:{index}"
    if mode == "section" and page.get("section"):
        section = json.dumps(page["section"], ensure_ascii=False)
        return "section:" + sha256(section.encode()).hexdigest()
    return None


def required_units(data):
    return {unit for index in range(len(data.get("pages", []))) if (unit := guide_unit(data, index))}


def visible(data, *, member, roles=(), staff=False):
    visibility = data.get("visibility", "staff")
    return (visibility == "public" or visibility == "members" and member
            or visibility == "roles" and member and bool(set(data.get("visibility_roles", ())) & set(roles))
            or visibility == "staff" and staff)


def completion_state(record, versions, evidence):
    """Evaluate usable evidence while retaining resets, prior completion and reading history."""
    version = record["version"]
    data = decode(record)
    required = required_units(data)
    progress = {entry["answer"] for entry in evidence if entry["guide_version"] == version and entry["outcome"] == "progress"}
    current = [entry for entry in evidence if entry["guide_version"] == version]
    reset = max((entry["id"] for entry in current if entry["outcome"] == "reset"), default=0)
    if reset:
        progress = {entry["answer"] for entry in current if entry["outcome"] == "progress" and entry["id"] > reset}
    bookmark = next((entry["answer"] for entry in reversed(current)
                     if entry["outcome"] == "bookmark" and entry["id"] > reset), None)
    if data.get("completion", "reference") == "reference":
        return False, set(), bookmark
    history = {item["version"]: item for item in versions}
    prior = record
    while prior:
        events = [entry for entry in evidence if entry["guide_version"] == prior["version"]]
        last_reset = max((entry["id"] for entry in events if entry["outcome"] == "reset"), default=0)
        if any(entry["id"] > last_reset and entry["outcome"] == "acknowledged" for entry in events):
            return True, required, bookmark
        info = decode(prior)
        ancestor = info.get("preserve_from")
        if last_reset or type(ancestor) is not int or ancestor >= prior["version"]:
            break
        prior = history.get(ancestor)
        if prior and decode(prior).get("season") != data.get("season"):
            break
    return False, progress, bookmark


def completed_in_transaction(conn, guild, member, key, *, season=None):
    """Eligibility for applications, onboarding and future attendance."""
    current = rows(conn, ACTIVE_GUIDES + " AND guide_key=%s", (guild, key))
    if not current or (season is not None and decode(current[0]).get("season") not in (None, season)):
        return False
    return completion_state(current[0], guide_versions(conn, guild, key), rows(conn, EVIDENCE, (guild, key, member)))[0]


def guide_versions(conn, guild, key):
    return rows(conn, """SELECT guide_key,version,title,content,effective_at,active_key FROM community_guides
        WHERE guild_id=%s AND guide_key=%s ORDER BY version DESC""", (guild, key))


class Guides:
    def __init__(self, database, guild):
        if guild not in BETA_TEST_CHANNELS:
            raise ValueError("Guides are outside the approved Beta guilds.")
        self.db, self.guild = database, guild

    async def seasons(self):
        return await self.db.fetch("""SELECT id,name,status FROM community_seasons WHERE guild_id=%s
            ORDER BY season_number DESC""", (self.guild,))

    async def versions(self):
        return await self.db.fetch("""SELECT guide_key,version,title,content,effective_at,active_key
            FROM community_guides WHERE guild_id=%s AND content IS NOT NULL ORDER BY guide_key,version DESC""", (self.guild,))

    async def active(self, key=None):
        query = ACTIVE_GUIDES + " AND content IS NOT NULL"
        return await self.db.fetch(query + (" AND guide_key=%s" if key else " ORDER BY title,guide_key"),
                                   (self.guild, key) if key else (self.guild,))

    async def get(self, key, version):
        found = await self.db.fetch(GUIDE_VERSION, (self.guild, key, version))
        return found[0] if found else None

    async def save(self, actor, key, title, data, *, original=None):
        title, clean = validate(key, title, data)
        def operation(conn):
            if not rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild,)):
                raise ValueError("Complete guild setup before editing guides.")
            versions = guide_versions(conn, self.guild, key)
            if clean["season"] and not rows(conn, "SELECT id FROM community_seasons WHERE guild_id=%s AND id=%s",
                                            (self.guild, clean["season"])):
                raise ValueError("Select a season from this guild.")
            if original is None and versions:
                raise ValueError("This guide key already exists.")
            if original:
                existing = versions[0] if versions else None
                if not existing or any(existing[field] != original[field] for field in ("version", "title", "content")):
                    raise ValueError("The guide changed. Reopen the latest version before editing.")
                if any(decode(version).get("season") != clean["season"] for version in versions
                       if version["active_key"] or version["effective_at"]):
                    raise ValueError("Copy this guide to a new key to change its season.")
                if decode(existing).get("draft") and not (existing["active_key"] or existing["effective_at"]):
                    clean["draft"] = True
                    rows(conn, "UPDATE community_guides SET title=%s,content=%s WHERE guild_id=%s AND guide_key=%s AND version=%s",
                         (title, json.dumps(clean, ensure_ascii=False), self.guild, key, existing["version"]))
                    audit(conn, self.guild, actor, "guides", "edit_draft", f'{key}:{existing["version"]}')
                    return existing["version"]
            version = versions[0]["version"] + 1 if versions else 1
            clean["draft"] = True
            rows(conn, """INSERT INTO community_guides(guild_id,guide_key,version,title,content)
                VALUES(%s,%s,%s,%s,%s)""", (self.guild, key, version, title, json.dumps(clean, ensure_ascii=False)))
            audit(conn, self.guild, actor, "guides", "draft", f"{key}:{version}")
            return version
        return await self.db.transaction(operation)

    async def publish(self, actor, record, *, preserve=False):
        key, version = record["guide_key"], record["version"]
        def operation(conn):
            lock_module(conn, self.guild, "guides")
            versions = guide_versions(conn, self.guild, key)
            draft = versions[0] if versions else None
            if (not draft or draft["version"] != version or draft["title"] != record["title"]
                    or draft["content"] != record["content"] or draft["effective_at"] or draft["active_key"]):
                raise ValueError("Choose the latest unpublished version.")
            if rows(conn, """SELECT id FROM guide_acknowledgements WHERE guild_id=%s AND guide_key=%s
                AND guide_version=%s LIMIT 1""", (self.guild, key, version)):
                raise ValueError("This historical version has acknowledgment evidence. Edit a new version instead.")
            _, data = validate(key, draft["title"], decode(draft), publish=True)
            previous = next((item for item in versions if item["active_key"]), None)
            if preserve and previous and data["completion"] != "reference":
                if decode(previous).get("season") != data["season"]:
                    raise ValueError("Completion cannot carry forward between seasons.")
                data["preserve_from"] = previous["version"]
            rows(conn, "UPDATE community_guides SET active_key=NULL WHERE guild_id=%s AND guide_key=%s AND active_key=1",
                 (self.guild, key))
            rows(conn, """UPDATE community_guides SET active_key=1,effective_at=UTC_TIMESTAMP(6),content=%s
                WHERE guild_id=%s AND guide_key=%s AND version=%s""", (json.dumps(data, ensure_ascii=False), self.guild, key, version))
            audit(conn, self.guild, actor, "guides", "publish_preserve" if preserve else "publish_renew", f"{key}:{version}")
        await self.db.transaction(operation)

    async def state(self, record, member):
        key = record["guide_key"]
        evidence = await self.db.fetch(EVIDENCE, (self.guild, key, member))
        versions = await self.db.fetch("""SELECT version,content FROM community_guides
            WHERE guild_id=%s AND guide_key=%s ORDER BY version DESC""", (self.guild, key))
        return completion_state(record, versions, evidence)

    async def eligible(self, member, key, *, season=None):
        active = await self.active(key)
        if not active or (season is not None and decode(active[0]).get("season") not in (None, season)):
            return False
        return (await self.state(active[0], member))[0]

    async def track(self, record, member, name, event, *, index=None, actor=None, reason=None):
        key, version = record["guide_key"], record["version"]
        if not 0 < member < SYNTHETIC_ID_START:
            raise ValueError("Use a verified Discord member ID.")
        if event not in ("bookmark", "acknowledge", "manual_acknowledge", "reset") or (
                event in ("manual_acknowledge", "reset") and (not actor or not reason)):
            raise ValueError("A staff audit reason is required for this action.")
        def operation(conn):
            lock_module(conn, self.guild, "guides")
            versions = guide_versions(conn, self.guild, key)
            current = next((item for item in versions if item["active_key"]), None)
            if not current or current["version"] != version:
                raise ValueError("This guide version changed. Reopen it to continue.")
            data = decode(current)
            evidence = rows(conn, EVIDENCE, (self.guild, key, member))
            complete, units, _ = completion_state(current, versions, evidence)
            if event == "bookmark":
                if not 0 <= index < len(data.get("pages", [])):
                    raise ValueError("That page is unavailable.")
                # Refresh the current bookmark without growing history on every read.
                latest = next((entry for entry in reversed(evidence)
                               if entry["guide_version"] == version and entry["outcome"] in ("bookmark", "reset")), None)
                if latest and latest["outcome"] == "bookmark":
                    rows(conn, "UPDATE guide_acknowledgements SET answer=%s WHERE guild_id=%s AND id=%s",
                         (str(index), self.guild, latest["id"]))
                else:
                    self._evidence(conn, key, version, member, name, "bookmark", str(index))
                return complete, False
            if data.get("completion", "reference") == "reference":
                raise ValueError("This guide does not track acknowledgments.")
            if event == "reset":
                self._evidence(conn, key, version, member, name, "reset", reason)
            elif not complete:
                if event == "acknowledge" and data["completion"] != "guide":
                    if index is None or not 0 <= index < len(data.get("pages", [])) or not (unit := guide_unit(data, index)):
                        raise ValueError("Choose a required page or section first.")
                    if unit not in units:
                        self._evidence(conn, key, version, member, name, "progress", unit)
                        audit(conn, self.guild, member, "guides", "acknowledge_unit", f"{key}:{version}")
                    if not required_units(data).issubset(units | {unit}):
                        return False, False
                self._evidence(conn, key, version, member, name, "acknowledged", reason)
            else:
                return True, False
            audit(conn, self.guild, actor or member, "guides", event, f"{key}:{version}:{member}")
            return event != "reset", event != "reset"
        return await self.db.transaction(operation)

    def _evidence(self, conn, key, version, member, name, outcome, answer):
        rows(conn, """INSERT INTO guide_acknowledgements(guild_id,guide_key,guide_version,discord_id,display_name,
            answer,outcome,submitted_at,source_key) VALUES(%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),%s)""",
            (self.guild, key, version, member, name[:255], answer, outcome, f"guide:{uuid4().hex}"))
