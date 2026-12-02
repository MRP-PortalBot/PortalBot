# utils/core_features/cf_main.py

import discord
from discord import app_commands
from discord.ext import commands

from . import __help_commands, __utility_commands
from utils.helpers.__logging_module import get_log

_log = get_log(__name__)


class CoreFeatures(commands.GroupCog, name="core"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot


async def setup(bot: commands.Bot):
    bot.tree.add_command(__help_commands.help_command)
    utility = __utility_commands.UtilityCommands(bot)
    bot.tree.add_command(utility)

    @app_commands.context_menu(name="Remind Me")
    async def remind_me(interaction: discord.Interaction, message: discord.Message):
        await interaction.response.send_modal(__utility_commands.ReminderDuration(utility, interaction, message))

    bot.tree.add_command(remind_me)

    _log.info("✅ CoreFeatures groups registered: help, rules, utility.")


async def teardown(bot: commands.Bot):
    bot.tree.remove_command("Remind Me", type=discord.AppCommandType.message)
    utility = bot.tree.remove_command("utility")
    if utility is not None:
        utility.cog_unload()
    bot.tree.remove_command("help")
