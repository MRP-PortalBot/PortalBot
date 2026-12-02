"""Beta player device-code and Xbox identity verification."""
import asyncio
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
import time
from urllib.parse import urlsplit

import httpx

BETA_CLIENT_ID = "ee098284-b20d-4c37-96e2-b9e1bafd53fb"
AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
USER_AUTH = "https://user.auth.xboxlive.com/user/authenticate"
XSTS_AUTH = "https://xsts.auth.xboxlive.com/xsts/authorize"
XBOX_HEADERS = {"x-xbl-contract-version": "1", "Accept": "application/json"}


class PilotError(Exception):
    pass


def checked_json(response, stage):
    if response.status_code != 200:
        raise PilotError(f"{stage} returned HTTP {response.status_code}.")
    data = response.json()
    if not isinstance(data, dict):
        raise PilotError(f"{stage} returned an unexpected response.")
    return data


def retry_delay(header):
    if not header:
        return 0
    if header.isdecimal():
        return int(header)
    try:
        retry_at = parsedate_to_datetime(header)
        return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


def enabled():
    return os.environ.get("PORTALBOT_ENV") == "development"


async def begin(client):
    return checked_json(await client.post(AUTHORITY + "/devicecode", data={
        "client_id": BETA_CLIENT_ID, "scope": "XboxLive.signin",
    }), "Microsoft device authorization")


def check_challenge(challenge):
    verification = urlsplit(challenge["verification_uri"])
    user_code = challenge["user_code"]
    device_code = challenge["device_code"]
    expires, interval = challenge["expires_in"], challenge.get("interval", 5)
    if (
        verification.scheme != "https"
        or verification.netloc not in {"microsoft.com", "www.microsoft.com", "login.microsoftonline.com"}
        or verification.path not in {"/devicelogin", "/link", "/common/oauth2/deviceauth"}
        or verification.query or verification.fragment
        or not re.fullmatch(r"[A-Za-z0-9-]{4,24}", user_code)
        or not isinstance(device_code, str) or not device_code
        or type(expires) is not int or not 0 < expires <= 1800
        or type(interval) is not int or not 0 < interval <= 1800
    ):
        raise PilotError("Microsoft returned an unexpected device challenge.")
    return verification.geturl(), user_code, device_code, expires, interval


async def access_token(client, device_code, deadline, interval, *, clock=time.monotonic, sleep=asyncio.sleep):
    while clock() + interval < deadline:
        await sleep(interval)
        if clock() >= deadline:
            break
        response = await client.post(AUTHORITY + "/token", data={
            "client_id": BETA_CLIENT_ID,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
        })
        if clock() >= deadline:
            break
        if response.status_code == 429:
            interval = max(interval + 5, retry_delay(response.headers.get("Retry-After")))
            continue
        data = response.json() if response.status_code in {200, 400} else {}
        error = data.get("error")
        if response.status_code == 400 and error == "authorization_pending":
            continue
        if response.status_code == 400 and error == "slow_down":
            interval = max(interval + 5, retry_delay(response.headers.get("Retry-After")))
            continue
        if response.status_code != 200:
            if error in {"expired_token", "authorization_declined", "access_denied"}:
                raise PilotError("Microsoft sign-in expired or was declined.")
            raise PilotError(f"Microsoft token request returned HTTP {response.status_code}.")
        if (
            str(data.get("token_type", "")).lower() != "bearer"
            or "xboxlive.signin" not in str(data.get("scope", "")).lower().split()
            or not isinstance(data.get("access_token"), str) or not data["access_token"]
        ):
            raise PilotError("Microsoft did not return a usable Xbox sign-in token.")
        return data["access_token"]
    raise PilotError("The device code expired. Start a fresh pilot to try again.")


def xbox_claim(data):
    claims = data["DisplayClaims"]["xui"]
    expiry = datetime.fromisoformat(data["NotAfter"].replace("Z", "+00:00"))
    if (
        not isinstance(claims, list) or len(claims) != 1
        or not isinstance(claims[0].get("uhs"), str) or not claims[0]["uhs"]
        or expiry.tzinfo is None or expiry <= datetime.now(timezone.utc)
    ):
        raise PilotError("Xbox returned an unexpected or expired identity response.")
    return claims[0]


async def xbox_identity(client, access):
    user = checked_json(await client.post(USER_AUTH, headers=XBOX_HEADERS, json={
        "RelyingParty": "http://auth.xboxlive.com", "TokenType": "JWT",
        "Properties": {"AuthMethod": "RPS", "SiteName": "user.auth.xboxlive.com", "RpsTicket": "d=" + access},
    }), "Xbox user-token exchange")
    user_claim = xbox_claim(user)
    token = user.get("Token")
    if not isinstance(token, str) or not token:
        raise PilotError("Xbox did not return a user token.")
    xsts = checked_json(await client.post(XSTS_AUTH, headers=XBOX_HEADERS, json={
        "RelyingParty": "http://xboxlive.com", "TokenType": "JWT",
        "Properties": {"UserTokens": [token], "SandboxId": "RETAIL"},
    }), "Xbox XSTS exchange")
    claim = xbox_claim(xsts)
    if claim["uhs"] != user_claim["uhs"]:
        raise PilotError("The Xbox identity did not match the user-token exchange.")
    xuid, tag = claim.get("xid"), claim.get("gtg")
    if (
        not isinstance(xuid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", xuid)
        or int(xuid) >= 2**64
        or not isinstance(tag, str) or not tag.strip() or len(tag) > 64 or not tag.isprintable()
    ):
        raise PilotError("Xbox did not return a usable gamertag and canonical XUID.")
    return xuid, tag
