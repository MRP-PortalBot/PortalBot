"""Publish Beta commands to approved guilds and retire their global copies."""
import asyncio

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS


async def sync_beta_commands(bot):
    lock = getattr(bot, "beta_command_sync_lock", None)
    if lock is None:
        lock = bot.beta_command_sync_lock = asyncio.Lock()
    async with lock:
        registered = []
        for guild_id in BETA_TEST_CHANNELS:
            if bot.get_guild(guild_id) is None:
                raise ValueError("An approved Beta guild is unavailable for command sync.")
            guild = discord.Object(id=guild_id)
            bot.tree.copy_global_to(guild=guild)
            commands = await bot.tree.sync(guild=guild)
            registered.append({(command.name, command.type) for command in commands})
        guild_commands = set.intersection(*registered)
        removed = 0
        for command in await bot.tree.fetch_commands():
            if (command.name, command.type) in guild_commands:
                await command.delete()
                removed += 1
        return removed
