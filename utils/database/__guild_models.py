"""Typed configuration stored alongside legacy BotData assignments."""
from datetime import datetime, timezone

from peewee import BooleanField, CharField, DateTimeField, IntegerField, TextField

from .__database import BaseModel


class GuildPreferences(BaseModel):
    guild_id = CharField(20, primary_key=True)
    timezone = CharField(64, default="UTC")
    nickname = CharField(32, null=True)
    audit_channel = CharField(20, null=True)
    setup_step = IntegerField(default=0)
    legacy_defaults = BooleanField(default=False)


class GuildBranding(BaseModel):
    guild_id = CharField(20)
    feature = CharField(40, default="")
    author_name = CharField(256, null=True)
    author_icon = TextField(null=True)
    color = IntegerField(null=True)
    thumbnail = TextField(null=True)
    footer_text = TextField(null=True)
    footer_icon = TextField(null=True)
    banner = TextField(null=True)

    class Meta:
        indexes = ((("guild_id", "feature"), True),)


class GuildModule(BaseModel):
    guild_id = CharField(20)
    module = CharField(40)
    enabled = BooleanField()

    class Meta:
        indexes = ((("guild_id", "module"), True),)


class GuildRoleGrant(BaseModel):
    guild_id = CharField(20)
    module = CharField(40)
    role_id = CharField(20)

    class Meta:
        indexes = ((("guild_id", "module", "role_id"), True),)


class GuildConfigAudit(BaseModel):
    guild_id = CharField(20, index=True)
    actor_id = CharField(20)
    category = CharField(40)
    property = CharField(80)
    previous = TextField(null=True)
    current = TextField(null=True)
    created_at = DateTimeField(default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class CommunityCardSettings(BaseModel):
    guild_id = CharField(20, primary_key=True)
    inherit_branding = BooleanField(default=True)
    title = CharField(64, null=True)
    accent = IntegerField(null=True)
    background = TextField(null=True)
    logo = TextField(null=True)
    visible = TextField(default="[]")
    ordering = TextField(default="[]")
    roles = TextField(default="[]")


PHASE2_MODELS = (GuildPreferences, GuildBranding, GuildModule, GuildRoleGrant, GuildConfigAudit)
