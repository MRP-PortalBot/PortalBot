"""Feature approvals, public snapshots and durable website synchronization state."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import re
from urllib.parse import urlsplit

import aiohttp
from discord.ext import tasks

from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, CoreConfiguration
from .content import audit
from .forms import KEY
from .website_sync import GitDestination, encoded, fingerprint, plan

FEATURES = {"guides": "guides", "gallery": "gallery", "map_markers": "map_markers", "applications": "applications"}
LOCKS = {}


def decode(value):
    return json.loads(value) if value else {}


def origin(url):
    result = urlsplit(url)
    if (result.scheme != "https" or not result.hostname or result.username is not None
            or result.port not in (None, 443) or result.query or result.fragment
            or any(character.isspace() or character in "<>\\" for character in url)):
        raise ValueError("Enter an HTTPS Beta website URL.")
    return result.hostname.lower()


def targets():
    value = decode(os.getenv("PORTALBOT_BETA_WEBSITE_DESTINATIONS"))
    return value if isinstance(value, dict) else {}


def destination(reference, url):
    if not isinstance(reference, str) or not isinstance(url, str):
        raise ValueError("Configure an approved Beta destination.")
    target = targets().get(reference)
    if not isinstance(target, dict) or target.get("url", "").rstrip("/") != url.rstrip("/"):
        raise ValueError("Use an allowlisted Beta destination and matching website URL.")
    repo, branch = target.get("repo", ""), target.get("branch", "")
    site = origin(url)
    if (site in {"coastalcraft.github.io", "coastalcraft.net", "www.coastalcraft.net"}
            or repo.casefold() == "coastalcraft/coastalcraft.github.io"
            or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", branch)
            or ".." in branch or not re.fullmatch(r"PORTALBOT_BETA_WEBSITE_TOKEN_[A-Z0-9_]+", target.get("token_env", ""))):
        raise ValueError("Configure a separate Beta repository, branch and secret reference.")
    return target


def application_hold():
    return os.getenv("PORTALBOT_BETA_WEBSITE_APPLICATIONS") == "1"


class WebsiteIntegration:
    def __init__(self, db, guild):
        if guild not in BETA_TEST_CHANNELS:
            raise PermissionError("Website integration is unavailable here.")
        self.db, self.guild = db, guild

    def feature(self, feature):
        if feature not in FEATURES or feature == "applications" and self.guild != COASTAL_BETA_GUILD:
            raise PermissionError("This website feature is unavailable.")

    async def approved_features(self):
        found = await self.db.fetch("""SELECT feature,enabled,public_base_url,approved_at,integration_ref,website_settings,sync_state
            FROM website_integrations WHERE guild_id=%s AND approved_by IS NOT NULL
            AND approved_at IS NOT NULL AND revoked_at IS NULL""", (self.guild,))
        return {row["feature"]: row for row in found if row["feature"] in FEATURES
                and (row["feature"] != "applications" or self.guild == COASTAL_BETA_GUILD)}

    async def authorized(self, feature, *, active=False):
        self.feature(feature)
        approval = (await self.approved_features()).get(feature)
        if not approval or active and not approval["enabled"]:
            raise PermissionError("This feature is paused or lacks platform approval.")
        return approval

    async def platform(self, actor, feature, action, reference=None, url=None):
        self.feature(feature)
        if await CoreConfiguration(self.db).permit_tier(actor) < 3:
            raise PermissionError("Platform administrator access is required.")
        if action == "authorize":
            destination(reference, url)
            def operation(conn):
                found = rows(conn, """SELECT integration_ref,public_base_url,sync_state FROM website_integrations
                    WHERE guild_id=%s AND feature=%s FOR UPDATE""", (self.guild, feature))
                if found and decode(found[0]["sync_state"]).get("owned") and (
                        found[0]["integration_ref"], found[0]["public_base_url"]) != (reference, url):
                    raise ValueError("Clear managed content from the existing destination before changing it.")
                rows(conn, """INSERT INTO website_integrations
                    (guild_id,feature,enabled,approved_by,approved_at,public_base_url,integration_ref)
                    VALUES(%s,%s,0,%s,UTC_TIMESTAMP(6),%s,%s) ON DUPLICATE KEY UPDATE
                    enabled=0,approved_by=VALUES(approved_by),approved_at=VALUES(approved_at),revoked_at=NULL,
                    public_base_url=VALUES(public_base_url),integration_ref=VALUES(integration_ref)""",
                    (self.guild, feature, actor, url, reference))
                audit(conn, self.guild, actor, "website", "authorize", feature)
        else:
            def operation(conn):
                rows(conn, """UPDATE website_integrations SET enabled=0,
                    revoked_at=IF(%s,UTC_TIMESTAMP(6),revoked_at) WHERE guild_id=%s AND feature=%s""",
                    (action == "revoke", self.guild, feature))
                audit(conn, self.guild, actor, "website", action, feature)
        await self.db.transaction(operation)

    async def configure(self, actor, feature, *, enabled=None, toggle=None):
        self.feature(feature)
        def operation(conn):
            found = rows(conn, """SELECT website_settings,public_base_url,integration_ref FROM website_integrations
                WHERE guild_id=%s AND feature=%s AND approved_by IS NOT NULL AND approved_at IS NOT NULL
                  AND revoked_at IS NULL FOR UPDATE""", (self.guild, feature))
            if not found:
                raise PermissionError("This feature needs platform approval.")
            if enabled is True:
                destination(found[0]["integration_ref"], found[0]["public_base_url"])
            if enabled is not None:
                rows(conn, "UPDATE website_integrations SET enabled=%s WHERE guild_id=%s AND feature=%s", (enabled, self.guild, feature))
            else:
                settings = decode(found[0]["website_settings"])
                selected = set(settings.get("selected", []))
                selected.symmetric_difference_update({toggle})
                settings["selected"] = sorted(selected, key=str)
                rows(conn, "UPDATE website_integrations SET website_settings=%s WHERE guild_id=%s AND feature=%s",
                     (json.dumps(settings), self.guild, feature))
            audit(conn, self.guild, actor, "website", "activation" if enabled is not None else "selection", feature)
        await self.db.transaction(operation)

    async def choices(self, feature):
        if feature == "guides":
            return [(row["title"] or row["guide_key"], row["guide_key"]) for row in await self.db.fetch(
                "SELECT guide_key,title FROM community_guides WHERE guild_id=%s AND active_key=1 ORDER BY title", (self.guild,))]
        if feature == "gallery":
            from .galleries import Galleries
            return [(row["title"] or row["season_name"] or str(row["id"]), row["id"]) for row in await Galleries(self.db, self.guild).collections()]
        if feature == "map_markers":
            from .map_markers import Markers, categories
            return [(row.get("name", key), key) for key, row in categories(await Markers(self.db, self.guild).config()).items()]
        return [(json.loads(row["definition"])["name"], row["form_key"]) for row in await self.db.fetch(
            "SELECT definition,form_key FROM application_forms WHERE guild_id=%s AND published_key IS NOT NULL ORDER BY version",
            (self.guild,))]

    async def snapshot(self, feature, approval):
        selected = set(decode(approval["website_settings"]).get("selected", ()))
        config = await CoreConfiguration(self.db).guild(self.guild)
        if not selected or not config or not config.module_enabled(FEATURES[feature]):
            return []
        if feature == "guides":
            records = await self.db.fetch("""SELECT g.guide_key,g.title,g.version,g.content,s.status AS season_status
                FROM community_guides g LEFT JOIN community_seasons s ON s.guild_id=g.guild_id
                    AND s.id=JSON_VALUE(g.content,'$.season') WHERE g.guild_id=%s AND g.active_key=1
                    AND JSON_VALUE(g.content,'$.visibility')='public' ORDER BY g.guide_key""", (self.guild,))
            result = []
            for row in records:
                data = decode(row["content"])
                if row["guide_key"] not in selected or not KEY.fullmatch(row["guide_key"]) or (
                        data.get("season") and row["season_status"] not in {"active", "historical"}):
                    continue
                result.append({"guide_key": row["guide_key"], "title": row["title"] or row["guide_key"], "version": row["version"],
                    "pages": [{key: page[key] for key in ("title", "text", "image", "caption", "link") if key in page}
                              for page in data.get("pages", ())]})
            return result
        if feature == "gallery":
            records = await self.db.fetch("""SELECT e.id,e.public_id,e.collection_id,e.title,e.caption,e.contributor,e.posted_on,
                HEX(e.digest) AS digest,e.source_key,e.width,e.height,e.thumbnail_width,e.thumbnail_height,e.image,e.thumbnail,
                s.season_number,c.settings FROM gallery_entries e JOIN gallery_collections c ON c.guild_id=e.guild_id AND c.id=e.collection_id
                JOIN community_seasons s ON s.guild_id=c.guild_id AND s.id=c.community_season_id
                LEFT JOIN gallery_website_publications p ON p.guild_id=e.guild_id AND p.entry_id=e.id
                WHERE e.guild_id=%s AND e.removed=0 AND e.forum_state IN ('published','posted','original')
                 AND (p.state IN ('publish_pending','published_beta') OR
                      p.entry_id IS NULL AND JSON_CONTAINS(e.workflow,'true','$.website')=1)
                 AND s.status IN ('active','historical') AND e.posted_on IS NOT NULL
                 AND e.image IS NOT NULL AND e.thumbnail IS NOT NULL ORDER BY e.id""", (self.guild,))
            return [{**{key: row[key] for key in ("id", "public_id", "title", "caption", "contributor", "image", "thumbnail",
                                                "width", "height", "thumbnail_width", "thumbnail_height")},
                     "digest": row["digest"].lower(), "season": row["season_number"], "day": str(row["posted_on"]),
                     "source_type": "realm-story" if row["source_key"].startswith("realm:") else "player-submission"}
                    for row in records if row["collection_id"] in selected and decode(row["settings"]).get("website")
                    and decode(row["settings"]).get("state") != "archived"]
        if feature == "map_markers":
            from .map_markers import Markers, public_marker
            store = Markers(self.db, self.guild)
            marker_config = await store.config()
            bindings = {(row["season_id"], row["connection_id"]) for row in await store.bindings()
                        if row["status"] in {"active", "historical"}}
            target = destination(approval["integration_ref"], approval["public_base_url"])
            paths = target.get("marker_paths", {})
            if (not isinstance(paths, dict) or any(not isinstance(path, str) for path in paths.values())
                    or len(set(paths.values())) != len(paths)):
                raise ValueError("Each approved Realm and dimension must have a distinct uNmINeD file.")
            output = []
            for record in await store.records():
                public = public_marker(record, marker_config)
                if not public or public["category"] not in selected or (public["season_id"], public["connection_id"]) not in bindings:
                    continue
                key = f'{public["season_id"]}:{public["connection_id"]}:{public["dimension"]}'
                path = paths.get(key)
                if not path:
                    raise ValueError("Configure the Beta uNmINeD file for every selected marker scope.")
                if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)+custom\.markers\.js", path):
                    raise ValueError("Invalid approved uNmINeD file path.")
                output.append({**public, "path": path, "_id": record["id"]})
            return output
        return []

    async def preview(self, feature):
        approval = await self.authorized(feature)
        if feature == "applications":
            return {"feature": feature, "state": "Enabled" if approval["enabled"] and application_hold() else "Held",
                    "forms": await self.choices(feature)}
        state = decode(approval["sync_state"])
        records = await self.snapshot(feature, approval)
        result = {"feature": feature, "records": [{key: value for key, value in row.items()
                                                  if not isinstance(value, bytes) and key != "_id"}
                                                  for row in records], "currently_managed": state.get("owned", {}),
                "destination": approval["public_base_url"]}
        target = destination(approval["integration_ref"], approval["public_base_url"])
        if token := os.getenv(target["token_env"]):
            async def guard():
                current = await self.authorized(feature)
                if any(current[key] != approval[key] for key in ("integration_ref", "public_base_url", "website_settings")):
                    raise PermissionError("Website approval changed during preview.")
                if destination(current["integration_ref"], current["public_base_url"]) != target:
                    raise PermissionError("The approved Beta destination changed.")
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                    remote = GitDestination(session, target, token, guard)
                    head = await remote.head()
                    prefix = f"portalbot-{self.guild}"
                    existing = await remote.read(f"assets/{prefix}/{feature}-managed.json", head)
                    changes, desired = await plan(feature, records, decode(existing) if existing else state.get("owned", {}),
                                                  lambda path: remote.read(path, head), prefix)
                    result["changes"] = {}
                    for path, data in changes.items():
                        previous = await remote.read(path, head)
                        if previous != data:
                            result["changes"][path] = "remove" if data is None else "add" if previous is None else "update"
                    result["desired_managed"] = desired
            except (OSError, ValueError, TimeoutError, aiohttp.ClientError) as error:
                result["destination_preview_error"] = type(error).__name__
        return result

    async def sync(self, feature, *, actor=None):
        if feature == "applications":
            raise ValueError("Applications use secure intake.")
        lock = LOCKS.setdefault((self.guild, feature), asyncio.Lock())
        async with lock:
            approval = await self.authorized(feature, active=True)
            if str(self.guild) not in os.getenv("PORTALBOT_BETA_WEBSITE_SYNC_GUILDS", "").split(","):
                raise PermissionError("Outbound synchronization is held for this Beta guild.")
            state = decode(approval["sync_state"])
            now = datetime.now(timezone.utc)
            if not actor and state.get("retry_at") and datetime.fromisoformat(state["retry_at"]) > now:
                return "Retry scheduled."
            expected = (approval["integration_ref"], approval["public_base_url"], approval["website_settings"])
            async def guard():
                current = await self.authorized(feature, active=True)
                if (current["integration_ref"], current["public_base_url"], current["website_settings"]) != expected:
                    raise PermissionError("Website approval or selections changed during synchronization.")
                if str(self.guild) not in os.getenv("PORTALBOT_BETA_WEBSITE_SYNC_GUILDS", "").split(","):
                    raise PermissionError("Website synchronization is held.")
                if destination(expected[0], expected[1]) != target:
                    raise PermissionError("The approved Beta destination changed.")
            try:
                target = destination(expected[0], expected[1])
                token = os.getenv(target["token_env"])
                if not token:
                    raise ValueError("The approved Beta credential is not configured.")
                snapshot = await self.snapshot(feature, approval)
                signature = fingerprint(snapshot)
                if not actor and state.get("fingerprint") == signature and not state.get("error"):
                    return "Unchanged."
                async def verify():
                    await guard()
                    if fingerprint(await self.snapshot(feature, approval)) != signature:
                        raise ValueError("Publication content changed while preparing the batch.")
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=35)) as session:
                    remote = GitDestination(session, target, token, guard)
                    head = await remote.head()
                    prefix = f"portalbot-{self.guild}"
                    index = f"assets/{prefix}/{feature}-managed.json"
                    raw_index = await remote.read(index, head)
                    previous = decode(raw_index) if raw_index else state.get("owned", {})
                    changes, managed = await plan(feature, snapshot, previous,
                                                 lambda path: remote.read(path, head), prefix)
                    if managed or raw_index:
                        changes[index] = encoded(managed)
                    revision = await remote.publish(head, changes, verify)
                await self._result(feature, actor, {**state, "owned": managed, "fingerprint": signature,
                    "revision": revision, "error": None, "retry_at": None, "attempts": 0}, "unchanged" if head == revision else "published",
                    snapshot, expected)
                return "Website unchanged." if head == revision else "Website batch published."
            except (aiohttp.ClientError, OSError, TimeoutError, ValueError, PermissionError) as error:
                attempts = state.get("attempts", 0) + 1
                message = str(error) if isinstance(error, (ValueError, PermissionError, OSError)) and not isinstance(error, aiohttp.ClientError) else type(error).__name__
                await self._result(feature, actor, {**state, "attempts": attempts, "error": message[:500],
                    "retry_at": (now + timedelta(minutes=min(360, 2 ** min(attempts, 9)))).isoformat()}, "failed", (), expected)
                return f"Retry scheduled. {message[:300]}"

    async def _result(self, feature, actor, state, outcome, snapshot, expected):
        def operation(conn):
            found = rows(conn, """SELECT enabled,integration_ref,public_base_url,website_settings FROM website_integrations
                WHERE guild_id=%s AND feature=%s FOR UPDATE""", (self.guild, feature))
            if not found or (found[0]["integration_ref"], found[0]["public_base_url"], found[0]["website_settings"]) != expected:
                return
            rows(conn, "UPDATE website_integrations SET sync_state=%s WHERE guild_id=%s AND feature=%s",
                 (json.dumps(state), self.guild, feature))
            if outcome != "failed" and feature == "gallery":
                ids = [row["id"] for row in snapshot if row["public_id"] in state["owned"].get(str(row["season"]), ())]
                rows(conn, """UPDATE gallery_website_publications SET state=IF(state='remove_pending','removed_beta','publish_pending'),live=0
                    WHERE guild_id=%s AND state IN ('published_beta','remove_pending')""" +
                     (" AND entry_id NOT IN (" + ",".join(["%s"] * len(ids)) + ")" if ids else ""), (self.guild, *ids))
                for identifier in ids:
                    rows(conn, """INSERT INTO gallery_website_publications(guild_id,entry_id,state,published_on)
                        SELECT guild_id,id,'published_beta',UTC_DATE() FROM gallery_entries
                        WHERE guild_id=%s AND id=%s AND removed=0
                        ON DUPLICATE KEY UPDATE
                        published_on=IF(state IN ('publish_pending','published_beta'),COALESCE(published_on,UTC_DATE()),published_on),
                        state=IF(state IN ('publish_pending','published_beta'),'published_beta',state)""", (self.guild, identifier))
            if outcome != "failed" and feature == "map_markers":
                ids = [row["_id"] for row in snapshot]
                rows(conn, """UPDATE map_markers SET publication=JSON_SET(publication,'$.state','removed_beta')
                    WHERE guild_id=%s AND JSON_VALUE(publication,'$.state') IN ('remove_pending','published_beta')""" +
                     (" AND id NOT IN (" + ",".join(["%s"] * len(ids)) + ")" if ids else ""), (self.guild, *ids))
                for identifier in ids:
                    rows(conn, """UPDATE map_markers SET publication=JSON_SET(COALESCE(publication,'{}'),'$.state','published_beta')
                        WHERE guild_id=%s AND id=%s AND state='active'
                          AND COALESCE(JSON_VALUE(publication,'$.state'),'')<>'remove_pending'""", (self.guild, identifier))
            rows(conn, """INSERT INTO audit_events(guild_id,actor_id,category,action,target_key,current_value,occurred_at)
                VALUES(%s,%s,'website',%s,%s,%s,UTC_TIMESTAMP(6))""",
                (self.guild, actor, outcome, feature, json.dumps({key: state.get(key) for key in ("revision", "error", "retry_at")})))
        await self.db.transaction(operation)


def sync_worker(bot):
    @tasks.loop(minutes=5)
    async def run():
        allowed = os.getenv("PORTALBOT_BETA_WEBSITE_SYNC_GUILDS", "").split(",")
        for guild in BETA_TEST_CHANNELS:
            if str(guild) not in allowed:
                continue
            service = WebsiteIntegration(bot.core_database, guild)
            for feature, approval in (await service.approved_features()).items():
                if feature != "applications" and approval["enabled"]:
                    try:
                        await service.sync(feature)
                    except PermissionError:
                        continue

    @run.before_loop
    async def wait():
        await bot.wait_until_ready()
    return run
