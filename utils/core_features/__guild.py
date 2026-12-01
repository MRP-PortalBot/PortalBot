"""Guild configuration and authorization sourced from Discord and BotData."""
import os

import discord

from utils.database import __database as database


def guild_config(guild_id):
    if guild_id is None:
        return None
    return database.BotData.get_or_none(database.BotData.server_id == str(guild_id))


def module_enabled(guild_id, module):
    if module != "daily_questions":
        return False
    config = guild_config(guild_id)
    return bool(config and config.daily_question_enabled)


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
        and any(role.name == "Realm OP" and not role.is_default() for role in interaction.user.roles)
    )
