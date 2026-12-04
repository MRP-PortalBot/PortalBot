from utils.core_features.__guild import platform_administrator
import discord
from discord.ext import commands
from discord import ui
from typing import Union, Literal

from utils.helpers.__checks import has_admin_level
from utils.core_features.__constants import EmbedColors
from utils.helpers.__logging_module import get_log
from utils.database.core_configuration import BETA_TEST_CHANNELS

_log = get_log(__name__)


class AdminCommands(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="sync")
    @has_admin_level(3)
    async def sync_command(
        self,
        ctx: commands.Context,
        action: Union[Literal["global", "all"], discord.Guild],
    ):
        try:
            if getattr(self.bot, "core_database", None):
                if (ctx.guild is None or BETA_TEST_CHANNELS.get(ctx.guild.id) != ctx.channel.id
                        or not isinstance(action, discord.Guild) or action.id not in BETA_TEST_CHANNELS):
                    return
                self.bot.tree.copy_global_to(guild=action)
                await self.bot.tree.sync(guild=action)
                await ctx.send("Beta guild commands synchronized.", allowed_mentions=discord.AllowedMentions.none())
                return
            if isinstance(action, discord.Guild):
                embed = discord.Embed(
                    color=discord.Color.gold(),
                    title="Sync",
                    description=f"Syncing slash commands for guild `{action.name}`...",
                )
                message = await ctx.send(embed=embed)

                self.bot.tree.copy_global_to(guild=action)
                await self.bot.tree.sync(guild=action)

                embed.color = discord.Color.green()
                embed.description = (
                    f"✅ Successfully synced slash commands for `{action.name}`."
                )
                await message.edit(embed=embed)
                _log.info(f"Synced commands for guild {action.id}")

            elif action in ["global", "all"]:
                view = ui.View(timeout=30)

                async def confirm(interaction: discord.Interaction):
                    if interaction.user.id != ctx.author.id or not platform_administrator(interaction.user.id):
                        await interaction.response.send_message("Permission denied.", ephemeral=True)
                        return
                    await interaction.response.edit_message(
                        embed=discord.Embed(
                            color=discord.Color.gold(),
                            title="Sync",
                            description="Syncing all commands... Please wait.",
                        ),
                        view=None,
                    )
                    try:
                        if action == "global":
                            await self.bot.tree.sync()
                        else:
                            for guild in self.bot.guilds:
                                await self.bot.tree.sync(guild=discord.Object(guild.id))

                        await interaction.followup.send(
                            embed=discord.Embed(
                                color=discord.Color.green(),
                                title="Sync Complete",
                                description=f"✅ Successfully synced `{action}` commands.",
                            )
                        )
                    except Exception as e:
                        _log.error(f"sync error: {e}", exc_info=True)
                        await interaction.followup.send(
                            embed=discord.Embed(
                                color=EmbedColors.red,
                                title="Sync Error",
                                description="Command synchronization failed.",
                            )
                        )

                async def cancel(interaction: discord.Interaction):
                    if interaction.user.id != ctx.author.id:
                        await interaction.response.send_message("Permission denied.", ephemeral=True)
                        return
                    await interaction.response.edit_message(
                        embed=discord.Embed(
                            color=EmbedColors.red,
                            title="Cancelled",
                            description="❌ Sync operation canceled.",
                        ),
                        view=None,
                    )

                view.add_item(
                    ui.Button(
                        label="Confirm",
                        style=discord.ButtonStyle.green,
                        emoji="✅",
                        custom_id="sync_confirm",
                    )
                )
                view.add_item(
                    ui.Button(
                        label="Cancel",
                        style=discord.ButtonStyle.red,
                        emoji="❌",
                        custom_id="sync_cancel",
                    )
                )

                view.children[0].callback = confirm
                view.children[1].callback = cancel

                await ctx.send(
                    embed=discord.Embed(
                        color=EmbedColors.gold,
                        title="Confirm Global Sync",
                        description="Are you sure you want to sync all commands?",
                    ),
                    view=view,
                )
        except Exception as e:
            _log.error(f"sync_command error: {e}", exc_info=True)
            await ctx.send(
                embed=discord.Embed(
                    color=EmbedColors.red,
                    title="Sync Error",
                    description="Command synchronization failed.",
                )
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminCommands(bot))
    _log.info("✅ AdminCommands cog loaded.")
