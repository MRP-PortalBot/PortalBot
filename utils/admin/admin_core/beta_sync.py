"""Publish Beta commands to approved guilds and retire their global copies."""
import asyncio

import discord

from utils.database.core_configuration import BETA_GUILD, BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, MRP_TEST_CHANNEL, MRP_TEST_GUILD


async def sync_beta_commands(bot):
    lock = getattr(bot, "beta_command_sync_lock", None)
    if lock is None:
        lock = bot.beta_command_sync_lock = asyncio.Lock()
    async with lock:
        registered = {}
        for guild_id in BETA_TEST_CHANNELS:
            connected = bot.get_guild(guild_id)
            if connected is None:
                continue
            if guild_id == MRP_TEST_GUILD:
                channel = connected.get_channel(MRP_TEST_CHANNEL)
                if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
                    continue
            guild = discord.Object(id=guild_id)
            bot.tree.copy_global_to(guild=guild)
            commands = await bot.tree.sync(guild=guild)
            registered[guild_id] = {(command.name, command.type) for command in commands}
        if not {BETA_GUILD, COASTAL_BETA_GUILD} <= registered.keys():
            return 0
        guild_commands = set.intersection(*registered.values())
        removed = 0
        for command in await bot.tree.fetch_commands():
            if (command.name, command.type) in guild_commands:
                await command.delete()
                removed += 1
        return removed
