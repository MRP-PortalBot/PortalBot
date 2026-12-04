"""Guild configuration mutations and readiness for the Discord panel."""
import json
import re
from urllib.parse import urlsplit
from pytz import all_timezones_set

import discord

from utils.core_features.__branding import BRAND_FIELDS
from utils.core_features.__guild import (
    DELEGABLE_MODULES, MODULES, discord_administrator, guild_administrator, module_available, module_enabled, module_selected,
)
from utils.database.__database import BotData, BuildConfig, db
from utils.database.__guild_models import (
    CommunityCardSettings, GuildBranding, GuildConfigAudit, GuildModule, GuildPreferences, GuildRoleGrant,
)
from utils.helpers.__logging_module import get_log
from utils.profile.__community_card import CARD_OPTIONS, DEFAULTS, safe_role

_log = get_log(__name__)

GENERAL = {
    "server_name": "Community name",
    "nickname": "Bot nickname in this server",
    "timezone": "Timezone (IANA name)",
    "server_desc": "Description",
    "server_invite": "Community invite",
    "prefix": "Prefix",
    "other_info_1_title": "Additional info title",
    "other_info_1_text": "Additional info",
    "other_info_2_title": "Second info title",
    "other_info_2_text": "Second info",
    "cooldown_time": "XP cooldown (seconds)",
    "points_per_message": "XP per message",
    "enable_weekly_audit": "Weekly level audit (true or false)",
}

CHANNELS = {
    "welcome_channel": "Welcome",
    "rule_channel": "Rules",
    "bannedlist_response_channel": "Banned list",
    "daily_question_channel": "Daily questions",
    "question_suggest_channel": "Question suggestions",
    "bot_spam_channel": "Bot commands",
    "realm_channel_response": "Realm applications",
    "monthly_checkin_channel": "Realm check-ins",
    "general_channel": "General",
    "mod_channel": "Moderation",
    "message_log": "Message log",
    "member_log": "Member log",
    "server_log": "Server log",
    "audit_channel": "Configuration audit",
    "submission_forum_id": "Build submission forum",
    "announce_channel_id": "Build announcements",
    "discussion_channel_id": "Build discussion",
    "rules_channel_id": "Build rules",
    "blocked_channels": "Channels excluded from XP",
}
ROLES = {"admin_role": "Guild administrator", "announce_role_id": "Build announcements"}
FUTURE = ("Captain features", "Minecraft Realms authentication", "Google Sheets", "Website")
REQUIRED_CHANNELS = {
    "welcome": ("welcome_channel",),
    "daily_questions": ("daily_question_channel",),
    "build": ("submission_forum_id",),
    "rules": ("rule_channel",),
    "moderation": ("bannedlist_response_channel",),
    "realm_management": ("realm_channel_response",),
}


def preferences(guild_id):
    return GuildPreferences.get_or_none(GuildPreferences.guild_id == str(guild_id))


def normalize_general(field, value):
    value = value.strip()
    if field == "timezone":
        if value not in all_timezones_set:
            raise ValueError("Enter a valid IANA timezone, such as America/Chicago.")
    if field == "nickname":
        if len(value) > 32:
            raise ValueError("Use at most 32 characters for a nickname.")
        return value or None
    if field in {"cooldown_time", "points_per_message"}:
        if not value.isdecimal() or int(value) > 1000000:
            raise ValueError("Enter a whole number from 0 to 1,000,000.")
        return int(value)
    if field == "enable_weekly_audit":
        if value.casefold() not in {"true", "false"}:
            raise ValueError("Enter true or false.")
        return value.casefold() == "true"
    if field == "server_invite" and value not in {"", "0"}:
        validate_url(value)
    limits = {"server_name": 100, "prefix": 16, "timezone": 64}
    if len(value) > limits.get(field, 1000) or (field in {"server_name", "prefix"} and not value):
        raise ValueError("That value is empty or exceeds the field limit.")
    return value


def validate_url(value):
    try:
        url = urlsplit(value)
        if (len(value) <= 2048 and url.scheme == "https" and url.hostname
                and not url.username and not url.password and not url.query
                and not url.fragment and not re.search(r"\s", value)):
            return value
    except ValueError:
        pass
    raise ValueError("Use an HTTPS URL without credentials, query parameters or a fragment.")


def normalize_brand(field, value):
    value = value.strip()
    if not value:
        return None
    if field == "color":
        if not re.fullmatch(r"#?[\da-fA-F]{6}", value, re.ASCII):
            raise ValueError("Enter a six-digit hexadecimal color, such as #5865F2.")
        return int(value.lstrip("#"), 16)
    if field in {"author_icon", "thumbnail", "footer_icon", "banner"}:
        return validate_url(value)
    if len(value) > (256 if field == "author_name" else 2048):
        raise ValueError("That text exceeds Discord's field limit.")
    return value


def valid_channel(guild, field, channel_id):
    if not channel_id or not str(channel_id).isdecimal():
        return None
    channel = guild.get_channel(int(channel_id))
    channel_type = discord.ForumChannel if field == "submission_forum_id" else discord.TextChannel
    if not isinstance(channel, channel_type) or channel.guild.id != guild.id or guild.me is None:
        return None
    if field == "blocked_channels":
        return channel
    perms = channel.permissions_for(guild.me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        return None
    if field in {"daily_question_channel", "rule_channel", "monthly_checkin_channel"} and not perms.read_message_history:
        return None
    if field in {"daily_question_channel", "monthly_checkin_channel"} and not perms.add_reactions:
        return None
    if field == "submission_forum_id" and not (perms.attach_files and perms.send_messages_in_threads):
        return None
    if field == "audit_channel":
        if any(channel.permissions_for(role).view_channel and not role.permissions.administrator
               for role in guild.roles if not (role.is_bot_managed() and role in guild.me.roles)):
            return None
        if any(isinstance(target, discord.Member) and target != guild.me
               and overwrite.view_channel is True and not target.guild_permissions.administrator
               for target, overwrite in channel.overwrites.items()):
            return None
    return channel


def valid_role(guild, role_id):
    role = guild.get_role(int(role_id)) if str(role_id).isdecimal() else None
    return role if role and role.guild.id == guild.id and not role.is_default() and not role.managed else None


def notification_role(guild, role_id):
    role = valid_role(guild, role_id)
    if not role or not guild.me or not guild.me.guild_permissions.manage_roles or guild.me.top_role <= role:
        return None
    config = BotData.get_or_none(BotData.server_id == str(guild.id))
    if config and str(role.id) == config.admin_role:
        return None
    permissions = role.permissions
    if any((permissions.administrator, permissions.manage_roles, permissions.manage_guild,
            permissions.manage_channels, permissions.moderate_members, permissions.kick_members,
            permissions.ban_members, permissions.manage_webhooks, permissions.manage_messages)):
        return None
    return role


def channel_value(guild, config, field):
    if field == "audit_channel":
        row = preferences(guild.id)
        return row.audit_channel if row else None
    if field in {"submission_forum_id", "announce_channel_id", "discussion_channel_id", "rules_channel_id", "announce_role_id"}:
        row = BuildConfig.get_or_none(BuildConfig.guild_id == str(guild.id))
        return getattr(row, field, None)
    return getattr(config, field, None)


def readiness(guild, config, module):
    if not module_available(guild.id, module):
        return "Unavailable", []
    if not module_selected(guild.id, module):
        return "Disabled", []
    missing = [CHANNELS[field] for field in REQUIRED_CHANNELS.get(module, ())
               if not valid_channel(guild, field, channel_value(guild, config, field))]
    if missing:
        return "Setup required", missing
    return ("Operational" if module_enabled(guild.id, module) else "Ready to activate"), []


def audit_value(category, field, value):
    if value is None:
        return None
    # Freeform content can contain pasted credentials. Persist its change, never its text.
    if category == "branding" and field.rsplit(".", 1)[-1] != "color":
        return "[configured]" if value else "[empty]"
    if category == "community profiles" and field in {"title", "background", "logo"}:
        return "[configured]" if value else "[empty]"
    if category == "general" and field not in {"timezone", "cooldown_time", "points_per_message", "enable_weekly_audit"}:
        return "[configured]" if value else "[empty]"
    if category == "permissions" or field == "blocked_channels":
        return value
    return json.dumps(value)


def update_setting(interaction, category, field, value, *, feature=""):
    guild, actor = interaction.guild, interaction.user
    if not guild_administrator(guild, actor):
        raise PermissionError("Guild administrator permission is required.")
    gid = str(guild.id)
    if (field == "admin_role" or (value is None and (category == "branding" or field == "nickname"))) and not discord_administrator(guild, actor):
        raise PermissionError("Discord Administrator permission is required for this change.")

    with db.atomic():
        query = BotData.select().where(BotData.server_id == gid)
        if hasattr(db, "for_update") and db.for_update:
            query = query.for_update()
        config = query.get_or_none()
        if config is None:
            raise ValueError("Guild settings are unavailable.")
        previous = write_setting(guild, config, category, field, value, feature)
        if previous == value:
            return False
        audit_property = f"{feature}.{field}" if feature else field
        GuildConfigAudit.create(
            guild_id=gid, actor_id=str(actor.id), category=category, property=audit_property,
            previous=audit_value(category, audit_property, previous),
            current=audit_value(category, audit_property, value),
        )
    return True


def write_setting(guild, config, category, field, value, feature):
    gid = str(guild.id)
    if category == "general" and field in GENERAL:
        if field in {"nickname", "timezone"}:
            row, _ = GuildPreferences.get_or_create(
                guild_id=gid, defaults={"legacy_defaults": True, "setup_step": 6}
            )
        else:
            row = config
    elif category == "branding" and field in BRAND_FIELDS and (not feature or feature in {*MODULES, "utility"}):
        row, _ = GuildBranding.get_or_create(guild_id=gid, feature=feature)
    elif category == "community profiles" and field in CARD_OPTIONS:
        if field == "roles" and any(
            not safe_role(guild, guild.get_role(int(role_id))) for role_id in json.loads(value)
        ):
            raise ValueError("Select regular roles belonging to this server. Administrative and managed roles are excluded.")
        row, _ = CommunityCardSettings.get_or_create(guild_id=gid, defaults=DEFAULTS)
    elif category == "channels" and field in CHANNELS:
        if field == "audit_channel":
            row, _ = GuildPreferences.get_or_create(
                guild_id=gid, defaults={"legacy_defaults": True, "setup_step": 6}
            )
        elif field in {"submission_forum_id", "announce_channel_id", "discussion_channel_id", "rules_channel_id"}:
            row, _ = BuildConfig.get_or_create(guild_id=gid)
        else:
            row = config
        if field == "blocked_channels":
            if any(not valid_channel(guild, field, value_id) for value_id in json.loads(value)):
                raise ValueError("Choose channels belonging to this server.")
        elif value and value != "0" and not valid_channel(guild, field, value):
            raise ValueError("Choose a valid channel with the required bot access.")
    elif category == "roles" and field in ROLES:
        if value and value != "0" and not valid_role(guild, value):
            raise ValueError("Choose an unmanaged role from this server.")
        row = config
        if field == "announce_role_id":
            row, _ = BuildConfig.get_or_create(guild_id=gid)
            if value and not notification_role(guild, value):
                raise ValueError("Choose a role the bot can assign without granting administrative access.")
    elif category == "modules" and field in MODULES and module_available(guild.id, field):
        previous = module_selected(guild.id, field)
        if field == "daily_questions":
            config.daily_question_enabled = value
            config.save(only=[BotData.daily_question_enabled])
        else:
            row, _ = GuildModule.get_or_create(guild_id=gid, module=field, defaults={"enabled": value})
            row.enabled = value
            row.save(only=[GuildModule.enabled])
        return previous
    elif category == "permissions" and field in DELEGABLE_MODULES and module_available(guild.id, field):
        roles = json.loads(value)
        if any(not valid_role(guild, role) for role in roles):
            raise ValueError("Choose unmanaged roles belonging to this server.")
        scope = (GuildRoleGrant.guild_id == gid) & (GuildRoleGrant.module == field)
        previous = json.dumps(sorted(r.role_id for r in GuildRoleGrant.select().where(scope)))
        GuildRoleGrant.delete().where(scope).execute()
        if roles:
            GuildRoleGrant.insert_many([{"guild_id": gid, "module": field, "role_id": role} for role in roles]).execute()
        return previous
    elif category == "setup" and field == "setup_step":
        row = preferences(gid)
        if row is None or row.setup_step >= 6 or value != row.setup_step + 1:
            raise ValueError("This setup step has already changed; reopen the panel.")
        if value == 6:
            missing = [MODULES[m] for m in MODULES if readiness(guild, config, m)[1]]
            if missing:
                raise ValueError("Resolve required assignments for " + ", ".join(missing) + ".")
    else:
        raise ValueError("This setting is unavailable.")

    previous = getattr(row, field)
    if previous != value:
        setattr(row, field, value)
        row.save(only=[getattr(type(row), field)])
    return previous


def reset_feature_branding(interaction, feature):
    if not discord_administrator(interaction.guild, interaction.user):
        raise PermissionError("Discord Administrator permission is required for this reset.")
    with db.atomic():
        changed = [
            update_setting(interaction, "branding", field, None, feature=feature)
            for field in BRAND_FIELDS
        ]
    return any(changed)


async def notify_audit(interaction, category, field):
    row = preferences(interaction.guild_id)
    if not row:
        return
    channel = valid_channel(interaction.guild, "audit_channel", row.audit_channel)
    if channel:
        try:
            await channel.send(
                f"PortalBot setting changed by <@{interaction.user.id}> · {category} / {field}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            _log.warning("Guild configuration audit delivery failed for guild %s", interaction.guild_id)
