"""Register Phase 6 commands only in the approved Core Beta guilds."""
import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS
from . import application_commands, application_admin, resources
from .application_delivery import on_join, resume_onboarding
from .application_realms import RealmApplications
from .application_settings import ApplicationPanelButton
from .guide_delivery import reminder_loop
from .guide_staff import guide_completion
from .guide_views import GuidePanelButton, guide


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
        RealmApplications(),
        app_commands.Command(name="guide", description="Browse published community guides.", callback=guide),
        app_commands.Command(name="guide-completion", description="Review community guide completion.", callback=guide_completion),
        resources.Gallery(),
        resources.CommunityMap(),
        app_commands.ContextMenu(name="Submit to Gallery", callback=submit_message),
    ]


async def setup(bot):
    if not getattr(bot, "core_database", None):
        return
    bot.add_dynamic_items(ApplicationPanelButton, GuidePanelButton)
    bot.guide_reminders = reminder_loop(bot)
    bot.guide_reminders.start()

    async def application_member_join(member):
        await on_join(bot, member)

    async def application_ready():
        await resume_onboarding(bot)

    bot.add_listener(application_member_join, "on_member_join")
    bot.add_listener(application_ready, "on_ready")
    for guild_id in BETA_TEST_CHANNELS:
        for command in roots():
            bot.tree.add_command(command, guild=discord.Object(id=guild_id))


async def teardown(bot):
    if reminder := getattr(bot, "guide_reminders", None):
        reminder.cancel()
