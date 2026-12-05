import discord
from discord.ext import commands

from utils.helpers.__logging_module import get_log
from utils.database import __database as database
from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_CHANNEL, MRP_TEST_GUILD, CoreConfiguration
# Use the normalized creator/repair function we added earlier
from utils.admin.bot_management.__bm_logic import _ensure_botdata_for_guild

_log = get_log(__name__)


class BotManagementListeners(commands.Cog):
    """Event listeners for bot-management lifecycle tasks."""
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        """Initialize newly joined guilds and send their first setup prompt."""
        core = getattr(self.bot, "core_database", None)
        if core:
            if guild.id in BETA_TEST_CHANNELS:
                await CoreConfiguration(core).register_guild(guild.id)
                if guild.id == MRP_TEST_GUILD:
                    await self.sync_mrp_test(guild)
            return
        _log.info(f"Joined guild {guild.name} ({guild.id}); ensuring BotData.")
        with database.db.connection_context():
            created = _ensure_botdata_for_guild(self.bot, guild)
        if not created or guild.me is None:
            return

        channels = [guild.system_channel, *guild.text_channels]
        seen = set()
        for channel in channels:
            if channel is None or channel.id in seen:
                continue
            seen.add(channel.id)
            permissions = channel.permissions_for(guild.me)
            if not (permissions.view_channel and permissions.send_messages):
                continue
            try:
                await channel.send(
                    "Thanks for adding PortalBot. Server administrators can run "
                    "`/configure setup` to get started.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.Forbidden:
                continue
            except discord.HTTPException:
                _log.warning("Could not send the setup welcome in guild %s", guild.id)
            return

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        if (getattr(self.bot, "core_database", None) and channel.id == MRP_TEST_CHANNEL
                and channel.guild.id == MRP_TEST_GUILD):
            await self.sync_mrp_test(channel.guild)

    async def sync_mrp_test(self, guild):
        channel = guild.get_channel(MRP_TEST_CHANNEL)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            _log.warning("MRP Beta command sync is waiting for the approved test channel.")
            return
        from utils.admin.admin_core.beta_sync import sync_beta_commands

        try:
            await sync_beta_commands(self.bot)
            _log.info("MRP Beta commands synced for the approved test channel.")
        except (discord.HTTPException, discord.app_commands.AppCommandError) as error:
            _log.warning("MRP Beta command sync failed (%s)", type(error).__name__)

    # Optional: log leaves or clean up if you store per-guild caches
    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        _log.info(f"Removed from guild {guild.name} ({guild.id}).")
        # Usually you DO NOT delete DB rows automatically. If you want to, do it here.


async def setup(bot: commands.Bot):
    await bot.add_cog(BotManagementListeners(bot))
