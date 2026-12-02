"""Transactional operations for player profiles."""
import re
from datetime import timedelta

from peewee import IntegrityError

from utils.database.__database import PortalbotProfile, db
from utils.database.__guild_models import GuildConfigAudit
from utils.database.__profile_models import (
    GuildProfile, MinecraftConflict, MinecraftHistory, ProfileMembership, VerifiedMinecraft, utc_now,
)

RECOVERY_WINDOW = timedelta(days=7)


def refresh_identity(user):
    name = user.global_name or user.name
    player, _ = PortalbotProfile.get_or_create(
        DiscordLongID=str(user.id), defaults={"DiscordName": name},
    )
    if player.DiscordName != name:
        PortalbotProfile.update(DiscordName=name).where(PortalbotProfile.entryid == player.entryid).execute()
        player.DiscordName = name
    return player


def sync_global_name(user):
    PortalbotProfile.update(DiscordName=user.global_name or user.name).where(
        PortalbotProfile.DiscordLongID == str(user.id)
    ).execute()


def lock_player(player):
    PortalbotProfile.update(DiscordName=PortalbotProfile.DiscordName).where(
        PortalbotProfile.entryid == player.entryid
    ).execute()


def refresh_member(member):
    player = refresh_identity(member)
    with db.atomic():
        lock_player(player)
        profile, created = GuildProfile.get_or_create(
            player=player, guild_id=str(member.guild.id), defaults={"nickname": member.nick},
        )
        if created or not profile.active:
            ProfileMembership.create(profile=profile, active=True)
        GuildProfile.update(nickname=member.nick, active=True).where(
            GuildProfile.id == profile.id
        ).execute()
        profile.nickname = member.nick
        profile.active = True
        return player, profile


def leave_member(guild_id, user_id):
    player = PortalbotProfile.get_or_none(DiscordLongID=str(user_id))
    if player is None:
        return
    with db.atomic():
        lock_player(player)
        profile = GuildProfile.get_or_none(player=player, guild_id=str(guild_id), active=True)
        if profile:
            GuildProfile.update(active=False).where(GuildProfile.id == profile.id).execute()
            ProfileMembership.create(profile=profile, active=False)


def association(player):
    verified = VerifiedMinecraft.get_or_none(player=player)
    if verified:
        return verified.gamertag, True
    manual = player.XBOX.strip()
    return (manual if manual.casefold() != "none" else ""), False


def association_version(player):
    latest = MinecraftHistory.select(MinecraftHistory.id).where(
        MinecraftHistory.player == player
    ).order_by(MinecraftHistory.id.desc()).first()
    return latest.id if latest else None


def set_manual(player, gamertag, expected_version):
    gamertag = gamertag.strip()
    if not re.fullmatch(r"[\w ]{1,32}(?:#[0-9]{1,6})?", gamertag) or gamertag.casefold() == "none":
        return "Enter a gamertag using letters, numbers, spaces, or an Xbox suffix."
    with db.atomic():
        lock_player(player)
        if association_version(player) != expected_version:
            return "The association changed. Reopen your profile and try again."
        if VerifiedMinecraft.select().where(VerifiedMinecraft.player == player).exists():
            return "A verified account can only be replaced by fresh verification."
        PortalbotProfile.update(XBOX=gamertag).where(PortalbotProfile.entryid == player.entryid).execute()
        MinecraftHistory.create(player=player, action="Manual entry", gamertag=gamertag)
    return "Unverified gamertag saved."


def unlink(player, expected_version):
    with db.atomic():
        lock_player(player)
        player = PortalbotProfile.get_by_id(player.entryid)
        if association_version(player) != expected_version:
            return "The association changed. Reopen your profile and try again."
        gamertag, verified = association(player)
        if not gamertag:
            return "There is no Minecraft account to unlink."
        account = VerifiedMinecraft.get_by_id(player.entryid) if verified else None
        MinecraftHistory.create(
            player=player, action="Unlinked", gamertag=gamertag, xuid=account.xuid if account else None,
        )
        VerifiedMinecraft.delete().where(VerifiedMinecraft.player == player).execute()
        PortalbotProfile.update(XBOX="None").where(PortalbotProfile.entryid == player.entryid).execute()
    return "Minecraft account unlinked."


def _record_authenticated_xbox(player, xuid, gamertag, expected_version):
    """Internal persistence boundary for a future trusted, single-use Xbox callback."""
    if not isinstance(xuid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", xuid) or int(xuid) >= 2**64:
        raise ValueError("Invalid Xbox identity.")
    if not isinstance(gamertag, str) or not gamertag.strip() or len(gamertag) > 64:
        raise ValueError("Invalid Xbox gamertag.")
    with db.atomic():
        lock_player(player)
        player = PortalbotProfile.get_by_id(player.entryid)
        if association_version(player) != expected_version:
            return False
        prior = VerifiedMinecraft.get_or_none(player=player)
        try:
            with db.atomic():
                if prior:
                    VerifiedMinecraft.update(xuid=xuid, gamertag=gamertag).where(
                        VerifiedMinecraft.player == player
                    ).execute()
                else:
                    VerifiedMinecraft.create(player=player, xuid=xuid, gamertag=gamertag)
        except IntegrityError:
            incumbent = VerifiedMinecraft.get_or_none(xuid=xuid)
            if incumbent is None or incumbent.player_id == player.entryid:
                raise
            MinecraftConflict.create(claimant=player, incumbent=incumbent.player, xuid=xuid)
            return False
        old_tag = prior.gamertag if prior else player.XBOX
        if old_tag and old_tag.casefold() != "none":
            MinecraftHistory.create(
                player=player, action="Replaced", gamertag=old_tag, xuid=prior.xuid if prior else None,
            )
        PortalbotProfile.update(XBOX="None").where(PortalbotProfile.entryid == player.entryid).execute()
        MinecraftHistory.create(player=player, action="Verified", gamertag=gamertag, xuid=xuid)
    return True


def change_community(profile, actor_id, action, *, community="", expected_reset=None):
    with db.atomic():
        lock_player(profile.player)
        current = GuildProfile.get_by_id(profile.id)
        if action == "edit":
            changes = {"community": community}
        elif action == "reset":
            if current.community != community:
                return "The community details changed. Review them before resetting."
            if current.reset_at and utc_now() - current.reset_at < RECOVERY_WINDOW:
                return "A reset is already recoverable. Restore it before resetting again."
            if not current.community:
                return "The community profile is already empty."
            changes = {"community": "", "reset_community": current.community, "reset_at": utc_now()}
        elif action == "restore":
            if current.reset_at is None or utc_now() - current.reset_at >= RECOVERY_WINDOW:
                return "There is no reset within the seven-day recovery window."
            if current.community or current.reset_at != expected_reset:
                return "The profile changed since the reset. Review it before restoring."
            changes = {"community": current.reset_community, "reset_community": None, "reset_at": None}
        else:
            raise ValueError("Unknown community operation.")
        GuildProfile.update(**changes).where(GuildProfile.id == profile.id).execute()
        GuildConfigAudit.create(
            guild_id=current.guild_id, actor_id=str(actor_id), category="profile",
            property=f"community.{action}", previous=str(current.player.DiscordLongID),
            current="configured" if changes["community"] else "empty",
        )
    return "Community profile updated."


def review_conflict(case, actor_id, decision, evidence_reference):
    with db.atomic():
        row = MinecraftConflict.get_or_none(id=case, reviewed_at=None)
        if row is None:
            return "There is no pending conflict with that case number."
        if decision == "Voluntarily unlinked":
            lock_player(row.incumbent)
            if VerifiedMinecraft.select().where(VerifiedMinecraft.xuid == row.xuid).exists():
                return "The account still has an active association."
        updated = MinecraftConflict.update(
            reviewed_by=str(actor_id), reviewed_at=utc_now(), decision=decision,
            evidence_reference=evidence_reference,
        ).where((MinecraftConflict.id == case) & MinecraftConflict.reviewed_at.is_null()).execute()
    return "Ownership review recorded." if updated else "This case was already reviewed."
