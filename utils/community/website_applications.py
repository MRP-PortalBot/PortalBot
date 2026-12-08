"""Same-origin HTTPS API for Coastal Craft's shared PortalBot application drafts."""
from collections import deque
from hashlib import sha256
from hmac import compare_digest
import json
import os
import secrets
import time
from urllib.parse import urlencode
from uuid import UUID

import aiohttp
from aiohttp import web
import discord

from utils.database.core_beta import rows
from utils.database.core_configuration import COASTAL_BETA_GUILD, snowflake
from .applications import Applications
from .application_delivery import deliver, invitation_for
from .website import WebsiteIntegration, application_hold, decode, destination, origin

ROOT = "/portalbot"
CALLBACK = ROOT + "/oauth/callback"
SESSION = "__Host-portalbot-session"
STATE = "__Host-portalbot-oauth"
FIELDS = {"id", "prompt", "type", "required", "options", "min_length", "max_length", "when"}


def applicant_form(definition):
    return {**{key: definition[key] for key in ("name", "description", "color") if key in definition},
            "questions": [{key: value for key, value in item.items() if key in FIELDS}
                          for item in definition["questions"]]}


def startup_config():
    base = os.getenv("PORTALBOT_BETA_OAUTH_ORIGIN", "").rstrip("/")
    client = os.getenv("PORTALBOT_BETA_OAUTH_CLIENT_ID", "")
    secret = os.getenv("PORTALBOT_BETA_OAUTH_CLIENT_SECRET", "")
    if not base or not client or not secret:
        raise ValueError("Configure the Beta OAuth origin, client ID and client secret.")
    if base != "https://" + origin(base):
        raise ValueError("OAuth requires an exact HTTPS origin.")
    snowflake(client)
    return base, client, secret


class Intake:
    def __init__(self, bot, base, client, secret):
        self.bot, self.base, self.client, self.secret = bot, base, client, secret
        self.service = WebsiteIntegration(bot.core_database, COASTAL_BETA_GUILD)
        self.applications = Applications(bot.core_database, COASTAL_BETA_GUILD)
        self.pending, self.sessions = {}, {}
        self.requests = deque()

    async def approval(self):
        try:
            approval = await self.service.authorized("applications", active=True)
            if (not application_hold() or approval["public_base_url"].rstrip("/") != self.base
                    or not await self.bot.core_module_enabled(COASTAL_BETA_GUILD, "applications")):
                raise PermissionError
            destination(approval["integration_ref"], approval["public_base_url"])
        except (PermissionError, ValueError, AttributeError):
            raise web.HTTPServiceUnavailable(text="Coastal website applications are on hold.") from None
        return approval

    def authorize_transaction(self, approval, identifier=None, request_id=None, actor=None):
        def authorize(conn):
            found = rows(conn, """SELECT enabled,integration_ref,public_base_url,website_settings FROM website_integrations
                WHERE guild_id=%s AND feature='applications' AND approved_by IS NOT NULL AND approved_at IS NOT NULL
                AND revoked_at IS NULL FOR UPDATE""", (COASTAL_BETA_GUILD,))
            if not application_hold() or not found or not found[0]["enabled"] or any(
                    found[0][key] != approval[key] for key in ("integration_ref", "public_base_url", "website_settings")):
                raise ValueError("Website authorization changed. Refresh to continue.")
            if identifier:
                forms = rows(conn, """SELECT f.form_key FROM community_applications a JOIN application_forms f
                    ON f.guild_id=a.guild_id AND f.version=a.form_version WHERE a.guild_id=%s AND a.id=%s AND a.discord_id=%s""",
                    (COASTAL_BETA_GUILD, identifier, actor))
                if not forms or forms[0]["form_key"] not in decode(approval["website_settings"]).get("selected", ()):
                    raise ValueError("This form is unavailable for website editing.")
            if request_id:
                previous = rows(conn, """SELECT w.application_id FROM website_application_requests w JOIN community_applications a
                ON a.guild_id=w.guild_id AND a.id=w.application_id WHERE w.guild_id=%s AND w.request_id=%s
                AND a.discord_id=%s""", (COASTAL_BETA_GUILD, request_id, actor))
                if previous:
                    if previous[0]["application_id"] != identifier:
                        raise ValueError("The submission identifier belongs to another application.")
                    return True
            return False
        return authorize

    def rate_limit(self, request):
        now = time.monotonic()
        while self.requests and self.requests[0] < now - 60:
            self.requests.popleft()
        if len(self.requests) >= 300:
            raise web.HTTPTooManyRequests()
        self.requests.append(now)
        self.pending = {key: expiry for key, expiry in self.pending.items() if expiry > now}
        self.sessions = {key: item for key, item in self.sessions.items() if item["expires"] > now}

    def origin_check(self, request):
        if request.headers.get("Origin") != self.base:
            raise web.HTTPForbidden(text="Same-origin requests are required.")

    async def login(self, request):
        await self.approval()
        self.rate_limit(request)
        if len(self.pending) >= 512:
            raise web.HTTPTooManyRequests()
        state = secrets.token_urlsafe(32)
        self.pending[state] = time.monotonic() + 300
        query = urlencode(dict(client_id=self.client, response_type="code", redirect_uri=self.base + CALLBACK,
                               scope="identify", state=state, prompt="consent"))
        response = web.HTTPFound("https://discord.com/oauth2/authorize?" + query)
        response.set_cookie(STATE, state, secure=True, httponly=True, samesite="Lax", max_age=300, path="/")
        return response

    async def callback(self, request):
        await self.approval()
        self.rate_limit(request)
        state, code = request.query.get("state", ""), request.query.get("code", "")
        cookie = request.cookies.get(STATE, "")
        if not state or not code or len(code) > 512 or not compare_digest(state.encode(), cookie.encode()) or not self.pending.pop(state, None):
            raise web.HTTPForbidden(text="The Discord login expired. Start again.")
        if len(self.sessions) >= 2048:
            raise web.HTTPTooManyRequests()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as client:
                async with client.post("https://discord.com/api/oauth2/token", allow_redirects=False,
                    data={"client_id": self.client, "client_secret": self.secret, "code": code,
                          "redirect_uri": self.base + CALLBACK, "grant_type": "authorization_code"}) as response:
                    if response.status != 200:
                        raise ValueError
                    token = (await response.json())["access_token"]
                async with client.get("https://discord.com/api/v10/users/@me", allow_redirects=False,
                                      headers={"Authorization": f"Bearer {token}"}) as response:
                    if response.status != 200:
                        raise ValueError
                    user = await response.json()
            identifier = snowflake(user["id"])
            if user.get("bot") or user.get("system"):
                raise ValueError
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError):
            raise web.HTTPBadGateway(text="Discord sign-in could not be verified.") from None
        await self.approval()
        self.sessions.pop(request.cookies.get(SESSION), None)
        session = secrets.token_urlsafe(32)
        self.sessions[session] = {"id": identifier, "name": (user.get("global_name") or user["username"])[:255],
                                  "csrf": secrets.token_urlsafe(32), "expires": time.monotonic() + 3600, "events": deque()}
        response = web.HTTPFound(self.base + "/apply/")
        response.del_cookie(STATE, path="/", secure=True, httponly=True, samesite="Lax")
        response.set_cookie(SESSION, session, secure=True, httponly=True, samesite="Lax", max_age=3600, path="/")
        return response

    async def membership(self, member_id):
        guild = self.bot.get_guild(COASTAL_BETA_GUILD)
        if guild is None:
            raise web.HTTPServiceUnavailable(text="Coastal community membership is unavailable.")
        try:
            member = await guild.fetch_member(member_id)
        except discord.NotFound:
            return {"is_member": False, "role_ids": ()}
        except discord.HTTPException:
            raise web.HTTPServiceUnavailable(text="Coastal community membership could not be verified.") from None
        return {"is_member": True, "role_ids": [role.id for role in member.roles]}

    async def api(self, request):
        approval = await self.approval()
        self.rate_limit(request)
        session = self.sessions.get(request.cookies.get(SESSION))
        if not session:
            raise web.HTTPUnauthorized(text="Sign in with Discord.")
        actor = session["id"]
        operation = request.match_info["operation"]
        selected = decode(approval["website_settings"]).get("selected", ())
        mutating = request.method == "POST"
        if mutating:
            self.origin_check(request)
            if not compare_digest(request.headers.get("X-PortalBot-CSRF", "").encode(), session["csrf"].encode()):
                raise web.HTTPForbidden(text="Invalid form session.")
            now = time.monotonic()
            events = session["events"]
            while events and events[0] < now - 60:
                events.popleft()
            if len(events) >= 45:
                raise web.HTTPTooManyRequests()
            events.append(now)
            try:
                body = await request.json()
            except (ValueError, TypeError):
                raise web.HTTPBadRequest(text="A JSON object is required.") from None
            if not isinstance(body, dict):
                raise web.HTTPBadRequest(text="A JSON object is required.")
        try:
            if operation == "session" and not mutating:
                return response({"id": str(actor), "name": session["name"], "csrf": session["csrf"]})
            if operation == "logout" and mutating:
                self.sessions.pop(request.cookies.get(SESSION), None)
                result = response({"signed_out": True})
                result.del_cookie(SESSION, path="/", secure=True, httponly=True, samesite="Lax")
                return result
            if operation == "forms" and not mutating:
                return response([{"key": row["form_key"], "version": row["version"],
                                  "form": applicant_form(json.loads(row["definition"]))} for row in await self.applications.forms()
                                 if row["form_key"] in selected])
            if operation == "applications" and not mutating:
                return response([{**row, "id": str(row["id"]), "guild_id": str(row["guild_id"])}
                                 for row in await self.applications.own(actor)])
            if operation == "start" and mutating:
                form = next((row for row in await self.applications.forms() if row["version"] == body.get("version")
                             and row["form_key"] in selected), None)
                if form is None:
                    raise ValueError("This form is not open for website applications.")
                identifier = await self.applications.start(actor, session["name"], form["version"],
                    authorize=self.authorize_transaction(approval), **await self.membership(actor))
                return response({"id": str(identifier)})
            identifier = snowflake(request.query["id"] if not mutating else body["id"])
            if operation == "invitation" and not mutating:
                return response({"url": await invitation_for(self.bot, self.applications, identifier, actor)})
            if operation == "draft" and not mutating:
                draft = await self.applications.draft(actor, identifier)
                if not draft or draft["form_key"] not in selected:
                    raise web.HTTPNotFound()
                return response({"id": str(draft["id"]), **{key: draft[key] for key in ("wizard_page", "edit_revision")},
                                 "form": applicant_form(json.loads(draft["definition"])), "answers": json.loads(draft["answers"])})
            if operation == "progress" and mutating:
                direction, value, revision = body["direction"], body.get("value"), body["revision"]
                if direction not in ("back", "skip", "answer", "submit") or type(revision) is not int or revision < 0:
                    raise ValueError("Invalid application action.")
                if direction == "answer" and not (isinstance(value, (bool, str)) or isinstance(value, list)
                                                    and all(isinstance(item, str) for item in value)):
                    raise ValueError("Invalid answer.")
                request_id = sha256(f'{actor}:{UUID(body["request_id"])}'.encode()).hexdigest() if direction == "submit" else None
                changed = await self.applications.progress(actor, identifier, revision, direction, value,
                    authorize=self.authorize_transaction(approval, identifier, request_id, actor), request_id=request_id,
                    **(await self.membership(actor) if direction == "submit" else {}))
                if direction == "submit" and changed:
                    await deliver(self.bot, self.applications, identifier)
                return response({"id": str(identifier), "submitted": direction == "submit"})
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise web.HTTPBadRequest(text=str(error)[:250]) from None
        raise web.HTTPNotFound()


def response(data):
    return web.json_response(data, dumps=lambda value: json.dumps(value, default=str))


@web.middleware
async def no_cache(request, handler):
    try:
        result = await handler(request)
    except web.HTTPException as error:
        result = error
    result.headers["Cache-Control"] = "no-store"
    result.headers["Referrer-Policy"] = "no-referrer"
    result.headers["X-Content-Type-Options"] = "nosniff"
    result.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return result


async def start_backend(bot):
    if not application_hold():
        return None
    intake = Intake(bot, *startup_config())
    app = web.Application(client_max_size=16 * 1024, middlewares=[no_cache])
    app.router.add_get(ROOT + "/oauth/start", intake.login)
    app.router.add_get(CALLBACK, intake.callback)
    app.router.add_get(ROOT + "/api/{operation}", intake.api)
    app.router.add_post(ROOT + "/api/{operation}", intake.api)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", int(os.getenv("PORTALBOT_BETA_OAUTH_PORT", "8786"))).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
