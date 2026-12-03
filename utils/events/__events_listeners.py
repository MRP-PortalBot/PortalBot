from utils.core_features.__guild import module_enabled
import discord
from utils.core_features.__branding import apply_branding, brand_embed
from utils.database.core_configuration import CoreConfiguration
from discord.ext import commands
from utils.admin.bot_management.__bm_logic import get_bot_data_for_server
from utils.helpers.__logging_module import get_log

_log = get_log(__name__)


class MemberJoinListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        guild = member.guild
        core = getattr(self.bot, "core_database", None)
        if core:
            if not member.bot and await self.bot.core_module_enabled(guild.id, "welcome"):
                repo = CoreConfiguration(core)
                channel_id = await repo.outbound_channel(guild.id, "welcome")
                channel = guild.get_channel(channel_id) if channel_id else None
                if isinstance(channel, discord.TextChannel):
                    embed = discord.Embed(title=f"Welcome to {guild.name}!",
                                          description=f"Welcome, {member.mention}!", color=0xB10D9F)
                    embed = apply_branding(embed, await repo.branding(guild.id, "welcome"))
                    await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        elif module_enabled(guild.id, "welcome"):
            await self.send_welcome_message(member)

    async def send_welcome_message(self, member: discord.Member):
        try:
            guild = member.guild
            guild_id = str(guild.id)
            bot_data = get_bot_data_for_server(guild_id)

            if not bot_data:
                _log.warning(f"No cached bot data found for guild {guild_id}")
                return

            welcome_channel_id = bot_data.welcome_channel
            if not welcome_channel_id:
                _log.warning(
                    f"No welcome message channel configured for guild {guild_id}"
                )
                return

            channel = guild.get_channel(int(welcome_channel_id))
            if not channel:
                _log.warning(
                    f"Channel with ID {welcome_channel_id} not found in guild {guild_id}"
                )
                return

            count = guild.member_count
            embed = discord.Embed(
                title=f"Welcome to {guild.name}!",
                description=f"**{member.mention}** is the **{count}** member!",
                color=0xB10D9F,
            )
            embed.add_field(
                name="Getting Started",
                value="Feel free to introduce yourself and check out the community!",
                inline=False,
            )

            if member.avatar:
                embed.set_thumbnail(url=member.avatar.url)
            if guild.icon:
                embed.set_footer(
                    text=f"Welcome to {guild.name}!", icon_url=guild.icon.url
                )

            await channel.send(embed=brand_embed(embed, guild.id, "welcome"))
            _log.info(f"Sent welcome message to {member.name} in guild {guild.name}.")

        except Exception as e:
            _log.error(
                f"Error sending welcome message to {member.name}: {e}", exc_info=True
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(MemberJoinListener(bot))
    _log.info("✅ MemberJoinListener loaded.")
