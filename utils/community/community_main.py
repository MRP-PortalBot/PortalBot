"""Register Phase 6 commands only in the approved Core Beta guilds."""
import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS
from . import application_commands, application_admin, resources


async def submit_message(interaction: discord.Interaction, message: discord.Message):
    if (message.author.id != interaction.user.id or message.guild is None or message.guild.id != interaction.guild_id
            or not await resources.enabled(interaction, "gallery")):
        await interaction.response.send_message("Submit your own screenshots from this guild.", ephemeral=True)
        return
    await interaction.response.send_modal(resources.ResourceModal(interaction, "gallery", source=message))


def roots():
    return [
        app_commands.Command(name="apply", description="Start a private community application.", callback=application_commands.apply),
        app_commands.Command(name="applications", description="View and resume your applications.", callback=application_commands.applications),
        app_commands.Command(name="application-review", description="Review submitted community applications.", callback=application_admin.review),
        app_commands.Command(name="guide", description="Browse published community guides.", callback=resources.guide),
        resources.Gallery(),
        resources.CommunityMap(),
        app_commands.ContextMenu(name="Submit to Gallery", callback=submit_message),
    ]


async def setup(bot):
    if not getattr(bot, "core_database", None):
        return
    for guild_id in BETA_TEST_CHANNELS:
        for command in roots():
            bot.tree.add_command(command, guild=discord.Object(id=guild_id))
