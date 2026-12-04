"""Guild configuration and authorization sourced from Discord and BotData."""
import os

import discord

from utils.database import __database as database
from utils.database.__guild_models import GuildModule, GuildPreferences, GuildRoleGrant


def guild_config(guild_id):
    if guild_id is None:
        return None
    return database.BotData.get_or_none(database.BotData.server_id == str(guild_id))


MODULES = {
    "daily_questions": "Daily questions", "build": "Build competitions",
    "levels": "Leveling", "profile": "Player profiles", "realm_profiles": "Realm profiles",
    "realm_management": "Legacy realm management", "rules": "Rules",
    "moderation": "Legacy banned list", "welcome": "Welcome messages",
    "minecraft": "Minecraft integration",
}
DELEGABLE_MODULES = {"profile", "daily_questions", "build", "rules", "levels", "moderation"}
COMMAND_MODULES = {
    "questions": "daily_questions", "build": "build", "levels": "levels",
    "profile": "profile", "rules": "rules",
}


def module_available(guild_id, module):
    return (
        guild_id is not None and module in MODULES and module != "minecraft"
        and (module not in {"moderation", "realm_management", "realm_profiles"} or legacy_realm_guild(guild_id))
    )


def module_selected(guild_id, module):
    if not module_available(guild_id, module):
        return False
    config = guild_config(guild_id)
    if config is None:
        return False
    if module == "daily_questions":
        return bool(config.daily_question_enabled)
    row = GuildModule.get_or_none(
        (GuildModule.guild_id == str(guild_id)) & (GuildModule.module == module)
    )
    if row:
        return row.enabled
    preferences = GuildPreferences.get_or_none(GuildPreferences.guild_id == str(guild_id))
    return preferences is None or preferences.legacy_defaults


def module_enabled(guild_id, module):
    if not module_selected(guild_id, module):
        return False
    prefs = GuildPreferences.get_or_none(GuildPreferences.guild_id == str(guild_id))
    return prefs is None or prefs.legacy_defaults or prefs.setup_step >= 6


async def require_module(interaction, module):
    if getattr(interaction.client, "core_database", None):
        enabled = await interaction.client.core_module_enabled(interaction.guild_id, module)
    else:
        enabled = module_enabled(interaction.guild_id, module)
    if enabled:
        return True
    await interaction.response.send_message("This feature is disabled or unavailable here.", ephemeral=True)
    return False


def feature_staff(guild, member, module):
    if module not in DELEGABLE_MODULES or not guild_member(guild, member) or not module_enabled(guild.id, module):
        return False
    if guild_administrator(guild, member):
        return True
    roles = [str(role.id) for role in member.roles if not role.is_default() and not role.managed]
    return GuildRoleGrant.select().where(
        (GuildRoleGrant.guild_id == str(guild.id))
        & (GuildRoleGrant.module == module)
        & GuildRoleGrant.role_id.in_(roles)
    ).exists()


def guild_member(guild, member):
    return isinstance(member, discord.Member) and guild is not None and member.guild.id == guild.id


def discord_administrator(guild, member):
    return guild_member(guild, member) and member.guild_permissions.administrator


def guild_administrator(guild, member):
    if not guild_member(guild, member):
        return False
    if discord_administrator(guild, member):
        return True
    config = guild_config(guild.id)
    role_id = str(config.admin_role or "") if config else ""
    role = guild.get_role(int(role_id)) if role_id.isdecimal() else None
    return role is not None and not role.is_default() and role in member.roles


def delegated_permission(guild, member, permission):
    if not guild_member(guild, member):
        return False
    return database.GuildStaffPermission.select().where(
        (database.GuildStaffPermission.guild_id == str(guild.id))
        & (database.GuildStaffPermission.member_id == str(member.id))
        & (database.GuildStaffPermission.permission == permission)
    ).exists()


def platform_administrator(user_id, *, tier=3):
    return database.Administrators.select().where(
        (database.Administrators.TierLevel >= tier)
        & (database.Administrators.discordID == str(user_id))
    ).exists()



def legacy_realm_guild(guild_id):
    """Legacy realm applications and moderation lack an owner column."""
    return guild_id is not None and str(guild_id) == os.getenv("PORTALBOT_LEGACY_REALM_GUILD_ID")


def legacy_moderator(interaction):
    return (
        legacy_realm_guild(interaction.guild_id)
        and guild_member(interaction.guild, interaction.user)
        and (feature_staff(interaction.guild, interaction.user, "moderation")
             or any(role.name == "Realm OP" and not role.is_default() for role in interaction.user.roles))
    )
