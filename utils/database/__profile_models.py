"""Guild profile records and global Minecraft association records."""
from datetime import datetime, timezone

from peewee import BooleanField, CharField, DateTimeField, ForeignKeyField, TextField

from .__database import BaseModel, PortalbotProfile


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class GuildProfile(BaseModel):
    player = ForeignKeyField(PortalbotProfile)
    guild_id = CharField(20)
    nickname = CharField(32, null=True)
    active = BooleanField(default=True)
    community = TextField(default="")
    reset_community = TextField(null=True)
    reset_at = DateTimeField(null=True)

    class Meta:
        indexes = ((("player", "guild_id"), True),)


class ProfileMembership(BaseModel):
    profile = ForeignKeyField(GuildProfile)
    active = BooleanField()
    created_at = DateTimeField(default=utc_now)


class VerifiedMinecraft(BaseModel):
    player = ForeignKeyField(PortalbotProfile, primary_key=True)
    xuid = CharField(20, unique=True)
    gamertag = CharField(64)


class MinecraftHistory(BaseModel):
    player = ForeignKeyField(PortalbotProfile)
    action = CharField(20)
    gamertag = TextField()
    xuid = CharField(20, null=True)
    created_at = DateTimeField(default=utc_now)


class MinecraftConflict(BaseModel):
    claimant = ForeignKeyField(PortalbotProfile)
    incumbent = ForeignKeyField(PortalbotProfile)
    xuid = CharField(20)
    created_at = DateTimeField(default=utc_now)
    reviewed_by = CharField(20, null=True)
    reviewed_at = DateTimeField(null=True)
    evidence_reference = CharField(160, null=True)
    decision = CharField(30, null=True)


PHASE3_MODELS = (
    GuildProfile, ProfileMembership, VerifiedMinecraft, MinecraftHistory, MinecraftConflict,
)
