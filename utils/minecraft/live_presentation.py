"""Captain Realm status and aggregate metrics formatting for Beta guilds."""
from datetime import datetime, timezone, timedelta
import json
from types import SimpleNamespace

import discord

from .daily_timeline import fallback


def safe_name(value, limit=1000):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)[:limit]))


def stamp(value):
    return value.replace(tzinfo=timezone.utc) if value else None


class ObservedDurations:
    def __init__(self, estimates):
        self.estimates = estimates

    def authoritative(self, view):
        return view.activity_available

    def duration(self, player, now, *, reliable):
        seconds = self.estimates.get(player.xuid) if reliable else None
        if seconds is None:
            return "Duration unavailable"
        minutes = int(seconds // 60)
        hours, minutes = divmod(minutes, 60)
        return "Online for " + (f"{hours}h {minutes}m" if hours else f"{minutes}m")


async def stored_panel(repo, guild, selected, community):
    from .commands import resolve_player_names

    now = datetime.now(timezone.utc)
    identifier = selected["id"]
    snapshot = await repo.status(identifier)
    health = await repo.realm_health(identifier)
    activity_stamp = stamp(snapshot["observed_at"]) if snapshot else None
    status_stamp = stamp(health["updated_at"]) if health else None
    activity_ok = bool(activity_stamp and snapshot["outcome"] == "success"
                       and timedelta(0) <= now - activity_stamp <= timedelta(seconds=45))
    state = str(health["state"]).upper() if health else ""
    status_ok = bool(status_stamp and state in {"OPEN", "CLOSED"}
                     and timedelta(0) <= now - status_stamp <= timedelta(seconds=45))
    xuids = tuple(dict.fromkeys(map(str, json.loads(snapshot["online_xuids"])))) if activity_stamp else ()
    names = await resolve_player_names(repo, guild, xuids, identifier) if activity_ok else {}
    players = tuple(SimpleNamespace(xuid=x, online=True,
                    name=names.get(x, {}).get("discord") or names.get(x, {}).get("gamertag") or fallback(x))
                    for x in xuids)
    estimates = await repo.current_online_estimates(identifier, snapshot) if activity_ok else {}
    view = SimpleNamespace(
        realm=SimpleNamespace(data=SimpleNamespace(name=(health or {}).get("name") or selected["label"],
                                                  state=state), observed_at=status_stamp),
        realm_available=status_ok,
        activity=SimpleNamespace(data=SimpleNamespace(players=players), observed_at=activity_stamp) if activity_stamp else None,
        activity_available=activity_ok,
    )
    return panel_embed(view, ObservedDurations(estimates), 15, community=community, now=now)


def panel_embed(view, sessions, interval, *, community, now=None, storage_ok=True):
    now = now or datetime.now(timezone.utc)
    realm = view.realm.data if view.realm else None
    state = realm.state if realm and view.realm_available else None
    label, colour = {"OPEN": ("🟢 ONLINE", 0x2ECC71), "CLOSED": ("🔴 OFFLINE", 0xE74C3C)}.get(
        state, ("🟡 UNAVAILABLE", 0xF1C40F))
    embed = discord.Embed(title=f"🏴‍☠️ {community} | Realm Status"[:256], colour=colour)
    embed.add_field(name="Realm", value=safe_name(realm.name) if realm else "Unavailable", inline=False)
    embed.add_field(name="Status", value=label)
    available = view.activity_available and view.activity is not None
    players = view.activity.data.players if available else ()
    online = [p for p in players if p.online is True]
    unknown = any(p.online is None for p in players)
    count = str(len(online)) if available and not unknown else (f"At least {len(online)} (incomplete)" if available else "Unknown")
    embed.add_field(name="Players Online", value=count)
    reliable = storage_ok and sessions.authoritative(view)
    lines = []
    named = [p for p in online if p.name]
    for player in named[:20]:
        lines.append(f"{safe_name(player.name, 40)} — {sessions.duration(player, now.timestamp(), reliable=reliable)}")
    unnamed = len(online) - len(named)
    if unnamed:
        lines.append(f"Player names unavailable for {unnamed} player(s) — Duration unavailable")
    if not available or unknown:
        lines.append("Player activity unavailable or incomplete")
    elif not online:
        lines.append("No players online")
    if len(named) > 20:
        lines.append("Additional players omitted")
    # Discord fields cap at 1024 characters. Never include private IDs.
    content = "\n".join(lines)
    if len(content) > 1024:
        content = content[:990].rsplit("\n", 1)[0] + "\nAdditional players omitted"
    embed.add_field(name="Current Players", value=content, inline=False)
    observed = []
    for name, snapshot in (("Status", view.realm), ("Activity", view.activity)):
        observed.append(f"{name}: <t:{int(snapshot.observed_at.timestamp())}:T>" if snapshot and snapshot.observed_at else f"{name}: unavailable")
    embed.add_field(name="Last successful observations", value=" • ".join(observed), inline=False)
    stale = not view.realm_available or not view.activity_available
    embed.set_footer(text=("Stale / unavailable • " if stale else "") + f"Auto-refresh: {interval} seconds • Durations are observed estimates")
    return embed


def metrics_embed(snapshot, available, interval, *, community):
    data = snapshot.data if snapshot is not None and available else None
    online = data.online if data else None
    label, colour = {True: ("🟢 ONLINE", 0x2ECC71), False: ("🔴 OFFLINE", 0xE74C3C)}.get(
        online, ("🟡 UNAVAILABLE", 0xF1C40F))
    embed = discord.Embed(title=f"📊 {community} | Live Server Metrics"[:256], colour=colour)
    embed.add_field(name="Server", value=label, inline=False)
    fields = (("CPU Usage", "server.cpu", "%"), ("Memory Usage", "server.memory", "%"),
              ("Tick Time", "server.tick-time", " ms"), ("Players Online", "server.players", ""))
    for title, key, unit in fields:
        value = data.values.get(key) if data and online else None
        rendered = (f"{int(value)}" if key == "server.players" else f"{value:.2f}{unit}") if value is not None else "Unavailable"
        embed.add_field(name=title, value=rendered, inline=True)
    observed = f"<t:{int(snapshot.observed_at.timestamp())}:T>" if snapshot else "Unavailable"
    embed.add_field(name="Last successful reading", value=observed, inline=False)
    embed.set_footer(text=f"Realms Pro telemetry • Refresh: {interval}s • " +
                     ("Aggregate server metrics" if available else "Readings unavailable; retrying with backoff"))
    return embed


