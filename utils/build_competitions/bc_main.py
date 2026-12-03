# utils/build_competitions/bc_main.py
from discord.ext import commands
from utils.helpers.__logging_module import get_log

# Import internal modules
from . import __bc_commands, __bc_tasks
from .__bc_views import VoteButton

_log = get_log(__name__)


async def setup(bot: commands.Bot):
    if getattr(bot, "core_database", None):
        await __bc_commands.setup(bot)
        return
    # Register commands and tasks just like your profile system
    bot.add_dynamic_items(VoteButton)
    await __bc_commands.setup(bot)
    await __bc_tasks.setup(bot)

    _log.info("✅ Build competition initialized (commands + tasks).")



async def teardown(bot: commands.Bot):
    bot.remove_dynamic_items(VoteButton)
