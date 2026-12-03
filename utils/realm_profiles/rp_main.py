# utils/realm_profiles/rp_main.py

from discord.ext import commands
from utils.helpers.__logging_module import get_log

# Submodules
from . import __rp_tasks, __rp_views, __rp_directory

_log = get_log(__name__)


async def setup(bot: commands.Bot):
    if getattr(bot, "core_database", None):
        _log.info("Realm publication and check-in workers are paused without approved Beta destinations.")
        return
    # Register persistent views (selects/modals)
    __rp_views.setup(bot)

    # Start monthly check-in scheduler and reaction listener
    await __rp_tasks.setup(bot)
    await __rp_directory.setup(bot)

    _log.info("✅ Realm Profile system initialized (commands, views, check-ins)")
