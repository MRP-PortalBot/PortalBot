"""
Copyright (C) Minecraft Realm Portal - All Rights Reserved
 * Permission is granted to use this application as a code reference for educational purposes.
 * Written by Minecraft Realm Portal, Development Team. August 2023
"""

__author__ = "M.R.P Bot Development"

import logging
import os
import time

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from pygit2 import Repository, GIT_DESCRIBE_TAGS

from utils.database import __database as database
from utils.database.core_beta import CoreBetaDatabase, CORE_SCHEMA
from utils.database.core_configuration import BETA_CHANNEL, BETA_GUILD, COASTAL_BETA_GUILD, CoreConfiguration
from utils.admin.bot_management.__bm_logic import get_bot_data_for_server
from utils.core_features.__constants import DEFAULT_PREFIX
from utils.core_features.__guild import COMMAND_MODULES, platform_administrator, require_module, module_enabled
from utils.helpers.__logging_module import get_log

# Centralized error handlers (new)
from utils.core_features.__errors import (
    on_app_command_error_,
    on_command_error_,
)

# Setup logging
logger = logging.getLogger("discord")
logger.setLevel(logging.INFO)

_log = get_log(__name__)
EXTENSIONS = (
    "utils.admin.bot_management.__bm_bootstrap",
    "utils.admin.bot_management.__bm_listeners",
    "utils.admin.admin_core.admin_main",
    "utils.admin.bot_management.bm_main",
    "utils.build_competitions.bc_main",
    "utils.core_features.cf_main",
    "utils.daily_questions.dq_main",
    "utils.events.events_main",
    "utils.level_system.ls_main",
    "utils.profile.profile_main",
    "utils.realm_profiles.rp_main",
    "utils.rules.rules_main",
    "utils.admin_mrp.commands",
)


class PBCommandTree(app_commands.CommandTree):
    def __init__(self, bot):
        super().__init__(bot)
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        module = COMMAND_MODULES.get((interaction.data or {}).get("name"))
        core = self.bot.core_database
        if core:
            root = (interaction.data or {}).get("name")
            options = (interaction.data or {}).get("options") or []
            coastal_allowed = interaction.guild_id == COASTAL_BETA_GUILD and (
                root == "minecraft" or root == "configure" and options
                and options[0]["name"] in {"guild", "minecraft"}
            )
            if (interaction.guild_id != BETA_GUILD and not coastal_allowed) or (
                module and not await self.bot.core_module_enabled(interaction.guild_id, module)
            ):
                if interaction.type is discord.InteractionType.autocomplete:
                    await interaction.response.autocomplete([])
                else:
                    await interaction.response.send_message("This feature is unavailable here.", ephemeral=True)
                return False
            module = None
        if module:
            if interaction.type is discord.InteractionType.autocomplete:
                if not module_enabled(interaction.guild_id, module):
                    await interaction.response.autocomplete([])
                    return False
            elif not await require_module(interaction, module):
                return False
        if interaction.user.display_avatar == interaction.user.default_avatar:
            # Keep your existing UX for avatar requirement
            try:
                await interaction.response.send_message(
                    "Due to a Discord limitation, you must have an avatar set to use this command.",
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass
            _log.warning(f"User {interaction.user} cannot use commands due to missing avatar.")
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        _log.error(f"App command error: {error}")
        await on_app_command_error_(self.bot, interaction, error)


class PortalBot(commands.Bot):
    def __init__(self, uptime: float):
        super().__init__(
            command_prefix=self.get_prefix,
            intents=discord.Intents.all(),
            tree_cls=PBCommandTree,
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="over the Portal! | /help",
            ),
        )
        self.help_command = None
        self._start_time = uptime
        self.core_database = None
        self.minecraft_runtime = None
        _log.info("PortalBot instance created.")

    async def get_prefix(self, message: discord.Message):
        if message.guild and self.core_database is None:
            bot_data = get_bot_data_for_server(message.guild.id)
            if bot_data and bot_data.prefix:
                return commands.when_mentioned_or(bot_data.prefix)(self, message)
        return commands.when_mentioned_or(DEFAULT_PREFIX)(self, message)

    async def on_ready(self):
        # Heavy lifting happens in the bot-management bootstrap Cog's on_ready.
        _log.info("PortalBot is ready.")

    async def on_command_error(self, ctx: commands.Context, error: Exception):
        if self.core_database and (
            ctx.guild is None or (ctx.guild.id, ctx.channel.id) != (BETA_GUILD, BETA_CHANNEL)
        ):
            return
        await on_command_error_(self, ctx, error)

    async def process_commands(self, message: discord.Message):
        if self.core_database and (
            message.guild is None or (message.guild.id, message.channel.id) != (BETA_GUILD, BETA_CHANNEL)
        ):
            return
        await super().process_commands(message)

    async def on_command(self, ctx: commands.Context):
        # Keep your deprecation redirect for legacy prefix commands
        bypass = {"sync"}
        if ctx.command and ctx.command.name in bypass:
            return
        if ctx.command:
            try:
                await ctx.reply(
                    f"❌ The command `{ctx.command.name}` is deprecated. Please use the slash command `/{ctx.command.name}` instead."
                )
            except discord.HTTPException:
                pass

    async def setup_hook(self) -> None:
        if os.getenv("PORTALBOT_CORE_BETA") == "1" or os.getenv("dev_database_schema") == CORE_SCHEMA:
            self.core_database = CoreBetaDatabase.from_environment(os.environ, self.application_id)
            await self.core_database.start()
            _log.info("Core Beta database validated.")
            from utils.minecraft.runtime import MinecraftRuntime

            self.minecraft_runtime = MinecraftRuntime(self)
        else:
            database.configure_database(application_id=self.application_id)
        for extension in EXTENSIONS:
            await self.load_extension(extension)
        if self.minecraft_runtime:
            self.minecraft_runtime.start()
        _log.info("Application extensions loaded.")

    async def core_module_enabled(self, guild_id, module):
        if guild_id != BETA_GUILD and (guild_id, module) != (COASTAL_BETA_GUILD, "minecraft"):
            return False
        config = await CoreConfiguration(self.core_database).guild(guild_id)
        return bool(config and config.module_enabled(module))

    async def is_owner(self, user: discord.User):
        if self.core_database:
            return await CoreConfiguration(self.core_database).permit_tier(user.id) >= 3
        return platform_administrator(user.id) or await super().is_owner(user)

    async def close(self):
        try:
            if self.minecraft_runtime:
                await self.minecraft_runtime.close()
            await super().close()
        finally:
            if self.core_database:
                await self.core_database.close()

    @property
    def version(self):
        try:
            repo = Repository(".")
            current_commit = repo.head
            current_branch = repo.head.shorthand

            if current_branch == "HEAD":
                current_tag = repo.describe(
                    committish=current_commit, describe_strategy=GIT_DESCRIBE_TAGS
                )
                version = f"{current_tag} (stable)"
            else:
                version = "development"
            version += f" | {str(current_commit.target)[:7]}"
            _log.info(f"Bot version: {version}")
            return version
        except Exception as e:
            _log.error(f"Error retrieving bot version: {e}")
            return "Unknown"

    @property
    def author(self):
        return __author__

    @property
    def start_time(self):
        return self._start_time


if __name__ == "__main__":
    load_dotenv()
    token = os.getenv("token")
    if not token:
        raise SystemExit("Bot token is required.")
    PortalBot(time.time()).run(token)
