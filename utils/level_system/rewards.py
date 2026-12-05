"""Approved Core Beta Discord reward projection and reconciliation."""
import json
import os
from uuid import uuid4

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.database.core_levels import CoreLevels


def approved_reward_roles(guild_id):
    try:
        configured = json.loads(os.getenv("PORTALBOT_BETA_LEVEL_REWARD_ROLES", "{}")).get(str(guild_id), [])
        return {int(role_id) for role_id in configured} if isinstance(configured, list) else set()
    except (ValueError, TypeError, AttributeError):
        return set()


def safe_reward_role(guild, role):
    if not role or role.guild.id != guild.id or role.managed or role.is_default() or not guild.me:
        return False
    permissions = role.permissions
    return (guild.me.guild_permissions.manage_roles and role < guild.me.top_role
            and not any((permissions.administrator, permissions.manage_guild, permissions.manage_roles,
                         permissions.manage_channels, permissions.manage_webhooks, permissions.manage_messages,
                         permissions.moderate_members, permissions.ban_members, permissions.kick_members)))


class LevelRewards:
    def __init__(self, database, guild, roles, mappings):
        self.repository = CoreLevels(database)
        self.guild = guild
        self.roles = roles
        self.mappings = mappings

    @classmethod
    async def for_guild(cls, database, guild):
        if not guild or guild.id not in BETA_TEST_CHANNELS:
            return None
        settings = CoreConfiguration(database)
        config = await settings.guild(guild.id)
        if not config or not config.module_enabled("levels"):
            return None
        repo = CoreLevels(database)
        options = await repo.earning_options(guild.id)
        if not options.get("reward_delivery"):
            return None
        roles = {}
        for role_id in approved_reward_roles(guild.id):
            role = guild.get_role(role_id)
            if safe_reward_role(guild, role):
                roles[role_id] = role
        grants = await repo.delegated_reward_conflicts(guild.id)
        roles = {role_id: role for role_id, role in roles.items() if role_id not in grants}
        if not roles:
            return None
        mappings = [row for row in await repo.reward_bindings(guild.id) if row["role_id"] in roles]
        return cls(database, guild, roles, mappings)

    def changes(self, member, level):
        eligible = [(mapping["threshold"], mapping["role_id"]) for mapping in self.mappings
                    if mapping["threshold"] <= level]
        desired = max(eligible)[1] if eligible else None
        owned = {role.id for role in member.roles if role.id in self.roles}
        return self.roles.get(desired) if desired not in owned else None, [
            self.roles[role_id] for role_id in sorted(owned) if role_id != desired
        ]

    async def apply(self, member, level):
        if member.guild.id != self.guild.id or member.bot or member == self.guild.owner:
            return False
        addition, removals = self.changes(member, level)
        if addition:
            await member.add_roles(addition, reason="PortalBot Beta level rewards")
            await self.repository.record_reward(self.guild.id, member.id, addition.id, uuid4().hex)
        if removals:
            await member.remove_roles(*removals, reason="PortalBot Beta level reward reconciliation")
        return bool(addition or removals)

    async def reconcile(self, *, apply=False):
        changed, failures = 0, 0
        for row in await self.repository.leaderboard(self.guild.id):
            member = self.guild.get_member(row["discord_id"])
            if not member or member.bot or member == self.guild.owner:
                continue
            addition, removals = self.changes(member, row["level"])
            if not (addition or removals):
                continue
            if apply:
                try:
                    changed += await self.apply(member, row["level"])
                except discord.HTTPException:
                    failures += 1
            else:
                changed += 1
        return changed, failures
