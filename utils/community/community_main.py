"""Register Phase 6 commands only in the approved Core Beta guilds."""
import logging

import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS
from . import application_commands, application_admin
from .application_delivery import on_join, resume_onboarding, review_post_worker
from .application_maintenance import application_maintenance
from .application_realms import RealmApplications
from .application_settings import ApplicationPanelButton
from .application_review_controls import ReviewPostButton
from .guide_delivery import reminder_loop
from .guide_staff import guide_completion
from .guide_views import GuidePanelButton, guide
from .gallery_delivery import gallery_worker
from .gallery_views import Gallery, GalleryPanel, forum_submission_button, submit_message
from .map_views import CommunityMap, MapPanel
from .website import sync_worker
from .website_applications import start_backend

log = logging.getLogger(__name__)


def roots():
    return [
        app_commands.Command(name="apply", description="Start a private community application.", callback=application_commands.apply),
        app_commands.Command(name="applications", description="View and resume your applications.", callback=application_commands.applications),
        app_commands.Command(name="application-review", description="Review submitted community applications.", callback=application_admin.review),
        RealmApplications(),
        app_commands.Command(name="guide", description="Browse published community guides.", callback=guide),
        app_commands.Command(name="guide-completion", description="Review community guide completion.", callback=guide_completion),
        Gallery(),
        CommunityMap(),
        app_commands.ContextMenu(name="Submit to Gallery", callback=submit_message),
    ]


async def setup(bot):
    if not getattr(bot, "core_database", None):
        return
    bot.add_dynamic_items(ApplicationPanelButton, ReviewPostButton, GuidePanelButton, GalleryPanel, MapPanel)
    log.info("Phase 6 persistent controls registered: application, guide, gallery, map.")
    bot.application_maintenance = application_maintenance(bot)
    bot.application_maintenance.start()
    bot.application_review_posts = review_post_worker(bot)
    bot.application_review_posts.start()
    bot.guide_reminders = reminder_loop(bot)
    bot.guide_reminders.start()
    bot.gallery_publications = gallery_worker(bot)
    bot.gallery_publications.start()
    bot.website_sync = sync_worker(bot)
    bot.website_sync.start()
    try:
        bot.website_intake = await start_backend(bot)
    except (ValueError, OSError) as error:
        log.warning("Coastal website intake could not start (%s)", type(error).__name__)

    async def application_member_join(member):
        await on_join(bot, member)

    async def application_ready():
        await resume_onboarding(bot)

    async def gallery_forum_message(message):
        await forum_submission_button(bot, message)

    bot.add_listener(application_member_join, "on_member_join")
    bot.add_listener(application_ready, "on_ready")
    bot.add_listener(gallery_forum_message, "on_message")
    for guild_id in BETA_TEST_CHANNELS:
        for command in roots():
            bot.tree.add_command(command, guild=discord.Object(id=guild_id))


async def teardown(bot):
    if review_posts := getattr(bot, "application_review_posts", None):
        review_posts.cancel()
    if maintenance := getattr(bot, "application_maintenance", None):
        maintenance.cancel()
    if reminder := getattr(bot, "guide_reminders", None):
        reminder.cancel()
    if gallery := getattr(bot, "gallery_publications", None):
        gallery.cancel()
    if worker := getattr(bot, "website_sync", None):
        worker.cancel()
    if intake := getattr(bot, "website_intake", None):
        await intake.cleanup()
