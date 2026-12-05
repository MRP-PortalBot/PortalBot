import os
import asyncio
from datetime import datetime
import discord
from discord.ext import commands

from utils.helpers.__logging_module import get_log
from utils.core_features.__constants import ConsoleColors
from utils.admin.bot_management.__bm_logic import initialize_db
from utils.admin.bot_management.__bm_logic import get_bot_data_for_server
from utils.database.core_configuration import BETA_GUILD, BETA_TEST_CHANNELS

_log = get_log(__name__)
BETA_GITHUB_LOG_CHANNEL = 791795341153927181


class BotManagementBootstrap(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ran_ready_once = False

    @commands.Cog.listener()
    async def on_ready(self):
        # Prevent running twice on reconnects.
        if self._ran_ready_once:
            return
        self._ran_ready_once = True
        now = datetime.now()
        if getattr(self.bot, "core_database", None):
            git_version = await self._git_version()
            self._print_banner(now, git_version, database_source="Core Beta")
            await self._notify_beta_ready(git_version)
            await self._sync_beta_commands()
            _log.info("Core Beta bootstrap complete.")
            return

        _log.info(f"Bot ready at {now}. Running bootstrap...")

        # initialize_db manages its own Peewee connection state. Wrapping it in
        # connection_context() can make Peewee pop an already-cleared context.
        initialize_db(self.bot)

        # Git version banner (best-effort).
        git_version = await self._git_version()
        self._print_banner(now, git_version)

        # Post to github-log in your PB test server.
        await self._notify_github_log()

        _log.info("Bootstrap complete.")

    async def _sync_beta_commands(self):
        synced = set()
        for guild_id in BETA_TEST_CHANNELS:
            guild = discord.Object(id=guild_id)
            if self.bot.get_guild(guild_id) is None:
                continue
            try:
                self.bot.tree.copy_global_to(guild=guild)
                await self.bot.tree.sync(guild=guild)
                synced.add(guild_id)
            except (discord.HTTPException, discord.app_commands.AppCommandError) as error:
                _log.warning("Beta command sync failed for guild %s (%s)", guild_id, type(error).__name__)
        if synced != BETA_TEST_CHANNELS.keys():
            return
        try:
            for command in await self.bot.tree.fetch_commands():
                if command.name == "View Player Profile" and command.type == discord.AppCommandType.user:
                    await command.delete()
                    _log.info("Retired duplicate global View Player Profile registration removed from Beta.")
                elif command.name == "configure" and any(option.name in {"server", "guild", "minecraft"} and not option.options for option in command.options):
                    await command.delete()
                    _log.info("Retired global /configure server registration removed from Beta.")
        except discord.HTTPException as error:
            _log.warning("Retired global Beta command cleanup failed (HTTP %s)", error.status)

    async def _git_version(self) -> str:
        try:
            proc = await asyncio.create_subprocess_shell(
                "git describe --always",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            return stdout.decode().strip() if proc.returncode == 0 else "ERROR"
        except Exception as e:
            _log.error(f"Error fetching Git version: {e}", exc_info=True)
            return "ERROR"

    def _print_banner(self, now: datetime, git_version: str, *, database_source=None):
        db_src = database_source or ("External" if not os.getenv("USEREAL") else "localhost")
        db_color = ConsoleColors.FAIL if db_src == "localhost" else ConsoleColors.OKGREEN
        db_warning = (
            f"{ConsoleColors.WARNING}WARNING: Not recommended to use SQLite.{ConsoleColors.ENDC}"
            if db_src == "localhost"
            else ""
        )
        database_message = (
            f"{db_color}Selected Database: {db_src}{ConsoleColors.ENDC}\n{db_warning}"
        )

        print(f"""
      _____           _        _ ____        _   
     |  __ \\         | |      | |  _ \\      | |  
     | |__) |__  _ __| |_ __ _| | |_) | ___ | |_ 
     |  ___/ _ \\| '__| __/ _  | |  _ < / _ \\| __|
     | |  | (_) | |  | || (_| | | |_) | (_) | |_ 
     |_|   \\___/|_|   \\__\\__,_|_|____/ \\___/ \\__|

    Bot Account: {self.bot.user.name} | {self.bot.user.id}
    {ConsoleColors.OKCYAN}Discord API Version: {discord.__version__}{ConsoleColors.ENDC}
    {ConsoleColors.WARNING}PortalBot Version: {git_version}{ConsoleColors.ENDC}
    {database_message}

    {ConsoleColors.OKCYAN}Current Time: {now}{ConsoleColors.ENDC}
    {ConsoleColors.OKGREEN}Initialization complete: Cogs, libraries, and views have successfully been loaded.{ConsoleColors.ENDC}
    ==================================================
    {ConsoleColors.WARNING}Statistics{ConsoleColors.ENDC}
    Guilds: {len(self.bot.guilds)}
    Members: {len(self.bot.users)}
    """, flush=True)

    async def _notify_beta_ready(self, git_version: str):
        guild = self.bot.get_guild(BETA_GUILD)
        channel = guild.get_channel(BETA_GITHUB_LOG_CHANNEL) if guild else None
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != BETA_GUILD:
            _log.warning("Approved Beta ready channel is unavailable.")
            return
        try:
            await channel.send(
                f"PortalBot Beta is ready on Core Beta (version `{git_version}`).",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as error:
            _log.warning("Beta ready notification failed (HTTP %s).", error.status)
        else:
            _log.info("Beta ready notification sent to the approved test channel.")

    async def _notify_github_log(self):
        bot_data = get_bot_data_for_server(448488274562908170)
        test_id = int(getattr(bot_data, "pb_test_server_id", "448488274562908170"))
        pb_guild = self.bot.get_guild(test_id)

        if not pb_guild:
            _log.error(f"Guild with ID {test_id} not found.")
            return

        github_channel = discord.utils.get(pb_guild.channels, name="github-log")
        if github_channel:
            await github_channel.send("Github Synced, and bot is restarted")
            _log.info("Sync message sent to 'github-log'.")
        else:
            _log.error("'github-log' channel not found in PB guild.")


async def setup(bot: commands.Bot):
    await bot.add_cog(BotManagementBootstrap(bot))
