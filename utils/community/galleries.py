"""Collection policy, provenance and moderation for Community Galleries."""
import json
from uuid import uuid4

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD
from .content import audit, lock_module

COLLECTIONS = """SELECT c.*,s.status AS season_status,s.name AS season_name
    FROM gallery_collections c LEFT JOIN community_seasons s
      ON s.guild_id=c.guild_id AND s.id=c.community_season_id WHERE c.guild_id=%s"""
VISIBLE_STATES = ("published", "posted", "original")
VISIBLE_SQL = "forum_state IN ('published','posted','original')"


def settings(collection):
    return json.loads(collection["settings"] or "{}")


def destination(collection):
    return settings(collection).get("destination", collection["thread_id"])


def submission_allowed(collection, roles=(), *, story=False):
    config = settings(collection)
    state, season = config.get("state", "default"), collection["season_status"]
    if state in {"closed", "archived"} or season == "planned":
        return False
    if season in {"historical", "archived"} and state != "open":
        return False
    if story and (not config.get("stories") or season != "active"):
        return False
    required = set(config.get("submit_roles", ()))
    return not required or bool(required.intersection(roles))


def auto_publish(guild, collection, roles):
    policy = settings(collection).get("moderation", "automatic" if guild == COASTAL_BETA_GUILD else "review")
    return policy == "automatic" or (policy == "trusted"
                                     and bool(set(settings(collection).get("trusted_roles", ())).intersection(roles)))


def website_queue(conn, guild, entry, action):
    existing = rows(conn, """SELECT live,state FROM gallery_website_publications
        WHERE guild_id=%s AND entry_id=%s FOR UPDATE""", (guild, entry))
    if action == "remove":
        if existing:
            state = "remove_pending" if existing[0]["live"] or existing[0]["state"] not in {"publish_pending", "cancelled"} else "cancelled"
            rows(conn, "UPDATE gallery_website_publications SET state=%s WHERE guild_id=%s AND entry_id=%s",
                 (state, guild, entry))
        return
    rows(conn, """INSERT INTO gallery_website_publications(guild_id,entry_id,state)
        SELECT guild_id,%s,'publish_pending' FROM website_integrations
        WHERE guild_id=%s AND feature='gallery' AND enabled=1 AND approved_by IS NOT NULL
          AND approved_at IS NOT NULL AND revoked_at IS NULL
        ON DUPLICATE KEY UPDATE state='publish_pending'""", (entry, guild))


class Galleries:
    def __init__(self, database, guild):
        if guild not in BETA_TEST_CHANNELS:
            raise ValueError("Galleries are outside the approved Beta guilds.")
        self.db, self.guild = database, guild

    async def collections(self):
        return await self.db.fetch(COLLECTIONS + """ ORDER BY COALESCE(s.status='active',0) DESC,
            COALESCE(c.default_collection_key,0) DESC,c.id""", (self.guild,))

    async def save_collection(self, actor, collection=None, *, title=None, season=None, field=None, value=None):
        name = title if collection is None else value if field == "title" else None
        if (collection is None or field == "title") and (not isinstance(name, str) or not name.strip() or len(name) > 200):
            raise ValueError("Enter a collection name of up to 200 characters.")
        def operation(conn):
            rows(conn, "SELECT guild_id FROM guilds WHERE guild_id=%s FOR UPDATE", (self.guild,))
            if collection is None:
                if season and not rows(conn, "SELECT id FROM community_seasons WHERE guild_id=%s AND id=%s", (self.guild, season)):
                    raise ValueError("Choose a season from this guild.")
                rows(conn, "INSERT INTO gallery_collections(guild_id,community_season_id,title) VALUES(%s,%s,%s)",
                     (self.guild, season, title))
                identifier = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
            else:
                found = rows(conn, COLLECTIONS + " AND c.id=%s FOR UPDATE", (self.guild, collection))
                if not found:
                    raise ValueError("Collection unavailable.")
                config = settings(found[0])
                if field == "title":
                    rows(conn, "UPDATE gallery_collections SET title=%s WHERE guild_id=%s AND id=%s", (value, self.guild, collection))
                elif field == "season":
                    if value and not rows(conn, "SELECT id FROM community_seasons WHERE guild_id=%s AND id=%s", (self.guild, value)):
                        raise ValueError("Choose a season from this guild.")
                    if rows(conn, "SELECT id FROM gallery_entries WHERE guild_id=%s AND collection_id=%s LIMIT 1", (self.guild, collection)):
                        raise ValueError("Create another collection to preserve existing season associations.")
                    rows(conn, "UPDATE gallery_collections SET community_season_id=%s WHERE guild_id=%s AND id=%s", (value, self.guild, collection))
                elif field == "default":
                    if value:
                        rows(conn, "UPDATE gallery_collections SET default_collection_key=NULL WHERE guild_id=%s", (self.guild,))
                    rows(conn, "UPDATE gallery_collections SET default_collection_key=%s WHERE guild_id=%s AND id=%s",
                         (1 if value else None, self.guild, collection))
                else:
                    config[field] = value
                    rows(conn, "UPDATE gallery_collections SET settings=%s WHERE guild_id=%s AND id=%s",
                         (json.dumps(config), self.guild, collection))
                identifier = collection
            audit(conn, self.guild, actor, "gallery", field or "create_collection", identifier)
        await self.db.transaction(operation)

    async def submit(self, collection, actor, contributor, roles, title, caption, assets, *, source=None,
                     story=False, website=False, day=None, discord_destination=True, connection=None):
        def operation(conn):
            lock_module(conn, self.guild, "gallery")
            found = rows(conn, COLLECTIONS + " AND c.id=%s FOR UPDATE", (self.guild, collection))
            if not found or not submission_allowed(found[0], roles, story=story):
                raise ValueError("This collection is closed or your submission permission changed.")
            target = found[0]
            if story and not rows(conn, """SELECT connection_id FROM season_realms
                WHERE guild_id=%s AND season_id=%s AND connection_id=%s""", (self.guild, target["community_season_id"], connection)):
                raise ValueError("The Realm is outside the collection's active season.")
            published = auto_publish(self.guild, target, roles)
            identifiers = []
            for index, (digest, original, width, height, thumbnail, tw, th) in enumerate(assets):
                public = uuid4().hex
                key = f"{source}:{index}" if source else f"beta:{public}"
                if rows(conn, "SELECT id FROM gallery_entries WHERE guild_id=%s AND (digest=%s OR source_key=%s)",
                        (self.guild, digest, key)):
                    if story:
                        continue
                    raise ValueError("A copy of this screenshot is already recorded.")
                config = settings(target)
                workflow = {"website": bool(website and config.get("website")),
                            "destination": destination(target) if discord_destination else None}
                rows(conn, """INSERT INTO gallery_entries(guild_id,collection_id,public_id,source_key,digest,contributor,
                    author_id,title,caption,posted_on,image,thumbnail,width,height,thumbnail_width,thumbnail_height,forum_state,workflow)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,COALESCE(%s,UTC_DATE()),%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (self.guild, collection, public, key, digest, contributor, actor, title, caption, day,
                     original, thumbnail, width, height, tw, th, "published" if published else "pending_review", json.dumps(workflow)))
                identifier = rows(conn, "SELECT LAST_INSERT_ID() AS id")[0]["id"]
                identifiers.append(identifier)
                if published and workflow["website"]:
                    website_queue(conn, self.guild, identifier, "publish")
                audit(conn, self.guild, actor, "gallery", "story_import" if story else "submit", public)
            if story and identifiers:
                rows(conn, """UPDATE gallery_story_imports SET processed_count=processed_count+%s
                    WHERE guild_id=%s AND connection_id=%s""", (len(identifiers), self.guild, connection))
            return identifiers
        return await self.db.transaction(operation)

    async def change(self, actor, identifier, action, *, staff=False, value=None):
        def operation(conn):
            lock_module(conn, self.guild, "gallery")
            found = rows(conn, """SELECT id,author_id,forum_state,removed,archived_at,image IS NOT NULL AS recoverable,
                workflow,public_id FROM gallery_entries WHERE guild_id=%s AND id=%s FOR UPDATE""", (self.guild, identifier))
            if not found:
                raise ValueError("Image unavailable.")
            entry = found[0]
            owner = entry["author_id"] == actor
            status = entry["forum_state"]
            workflow = json.loads(entry["workflow"] or "{}")
            if entry["removed"] and action != "restore":
                raise ValueError("This image is archived.")
            if not staff and not ((owner and action in {"edit", "request"}) or action == "report" and status in VISIBLE_STATES):
                raise ValueError("You cannot change this image.")
            if action in {"approve", "decline"} and status == "pending_review":
                rows(conn, "UPDATE gallery_entries SET forum_state=%s WHERE guild_id=%s AND id=%s",
                     ("published" if action == "approve" else "declined", self.guild, identifier))
            elif action == "edit":
                rows(conn, "UPDATE gallery_entries SET title=%s,caption=%s WHERE guild_id=%s AND id=%s",
                     (*value, self.guild, identifier))
            elif action == "attribute":
                rows(conn, "UPDATE gallery_entries SET author_id=%s,contributor=%s WHERE guild_id=%s AND id=%s",
                     (*value, self.guild, identifier))
            elif action == "move":
                target = rows(conn, COLLECTIONS + " AND c.id=%s FOR UPDATE", (self.guild, value))
                if not target or settings(target[0]).get("state") == "archived":
                    raise ValueError("Choose an eligible collection from this guild.")
                rows(conn, "UPDATE gallery_entries SET collection_id=%s WHERE guild_id=%s AND id=%s", (value, self.guild, identifier))
                workflow["website"] = bool(workflow.get("website") and settings(target[0]).get("website"))
            elif action == "remove":
                previous = rows(conn, "SELECT state,live FROM gallery_website_publications WHERE guild_id=%s AND entry_id=%s",
                                (self.guild, identifier))
                if previous and (previous[0]["live"] or previous[0]["state"] not in {"cancelled", "remove_pending"}):
                    workflow["website"] = True
                rows(conn, """UPDATE gallery_entries SET removed=1,remove_forum=IF(forum_message_id IS NULL,0,1),
                    archived_at=UTC_TIMESTAMP(6) WHERE guild_id=%s AND id=%s""", (self.guild, identifier))
                workflow.pop("request", None)
                workflow.pop("report", None)
            elif action == "restore" and entry["removed"] and entry["recoverable"] and entry["archived_at"]:
                found = rows(conn, """SELECT id FROM gallery_entries WHERE guild_id=%s AND id=%s
                    AND archived_at>UTC_TIMESTAMP(6)-INTERVAL 30 DAY""", (self.guild, identifier))
                if not found:
                    raise ValueError("The 30-day recovery window has ended.")
                rows(conn, "UPDATE gallery_entries SET removed=0,remove_forum=0,archived_at=NULL WHERE guild_id=%s AND id=%s",
                     (self.guild, identifier))
            elif action in {"report", "request"}:
                workflow[action] = {"actor": actor, "reason": value}
            elif action == "dismiss":
                workflow.pop("request", None)
                workflow.pop("report", None)
            else:
                raise ValueError("This action is no longer available.")
            rows(conn, "UPDATE gallery_entries SET workflow=%s WHERE guild_id=%s AND id=%s",
                 (json.dumps(workflow), self.guild, identifier))
            if action == "remove" or action == "move" and not workflow.get("website"):
                website_queue(conn, self.guild, identifier, "remove")
            if workflow.get("website") and (action == "approve" or (status in VISIBLE_STATES and action in {"edit", "attribute", "move", "restore"})):
                website_queue(conn, self.guild, identifier, "publish")
            audit(conn, self.guild, actor, "gallery", action, entry["public_id"])
            if value is not None:
                rows(conn, """UPDATE audit_events SET current_value=%s WHERE id=LAST_INSERT_ID() AND guild_id=%s""",
                     (json.dumps(value, ensure_ascii=False), self.guild))
        await self.db.transaction(operation)

    async def purge(self):
        def operation(conn):
            lock_module(conn, self.guild, "gallery")
            rows(conn, """UPDATE gallery_entries SET image=NULL,thumbnail=NULL,title=NULL,caption=NULL,contributor=NULL,author_id=NULL
                WHERE guild_id=%s AND removed=1
                AND archived_at<=UTC_TIMESTAMP(6)-INTERVAL 30 DAY AND image IS NOT NULL""", (self.guild,))
        await self.db.transaction(operation)
