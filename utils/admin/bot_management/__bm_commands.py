# admin/bot_management/__bm_commands.py
import discord
import io
from discord import app_commands
from utils.database import __database as database
from utils.helpers.__checks import has_admin_level
from utils.core_features.__guild import guild_administrator, guild_config
from utils.helpers.__logging_module import get_log
from .__bm_views import GuildConfigPanel
from utils.admin.bot_management.__bm_logic import (
    fetch_admins_by_level,
)

_log = get_log(__name__)


class PermitCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="permit", description="Manage bot permits")

    @app_commands.command(name="list", description="List all permit levels.")
    @has_admin_level(1)
    async def list(self, interaction: discord.Interaction):
        levels = [1, 2, 3, 4]
        names = ["Moderators", "Administrators", "Bot Manager", "Owners"]
        embeds = []

        for level, label in zip(levels, names):
            admins = await fetch_admins_by_level(interaction.client, level)
            embeds.append(f"**Permit {level}: {label}**\n" + "\n".join(admins))

        embed = discord.Embed(
            title="Bot Administrators",
            description="\n\n".join(embeds),
            color=discord.Color.green(),
        )
        embed.set_footer(text="Only Permit 4 users can modify administrator list.")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="add", description="Add a bot administrator.")
    @app_commands.describe(user="User to add", level="Permit level (1–4)")
    @has_admin_level(4)
    async def add(
        self, interaction: discord.Interaction, user: discord.User, level: int
    ):
        if level not in (1, 2, 3, 4):
            await interaction.response.send_message(
                "Permit level must be 1–4.", ephemeral=True
            )
            return

        database.db.connect(reuse_if_open=True)
        try:
            query = database.Administrators.get_or_none(
                database.Administrators.discordID == str(user.id)
            )
            if query:
                query.TierLevel = level
                query.discord_name = user.name
                query.save()
                msg = f"{user.name}'s permit level updated to `{level}`."
            else:
                database.Administrators.create(
                    discordID=str(user.id), discord_name=user.name, TierLevel=level
                )
                msg = f"{user.name} added with permit level `{level}`."

            embed = discord.Embed(
                title="✅ User Updated", description=msg, color=discord.Color.gold()
            )
            await interaction.response.send_message(embed=embed)

        except Exception as e:
            _log.error(f"Error adding/updating {user}: {e}", exc_info=True)
            await interaction.response.send_message(
                "Failed to update user.", ephemeral=True
            )
        finally:
            if not database.db.is_closed():
                database.db.close()

    @app_commands.command(name="remove", description="Remove a bot administrator.")
    @app_commands.describe(user="User to remove")
    @has_admin_level(4)
    async def remove(self, interaction: discord.Interaction, user: discord.User):
        database.db.connect(reuse_if_open=True)
        try:
            query = database.Administrators.get_or_none(
                database.Administrators.discordID == str(user.id)
            )
            if query:
                query.delete_instance()
                msg = f"{user.name} has been removed."
                color = discord.Color.green()
            else:
                msg = f"No record found for {user.name}."
                color = discord.Color.red()

            embed = discord.Embed(
                title="🔧 Removal Result", description=msg, color=color
            )
            await interaction.response.send_message(embed=embed)

        except Exception as e:
            _log.error(f"Error removing {user}: {e}", exc_info=True)
            await interaction.response.send_message(
                "Failed to remove user.", ephemeral=True
            )
        finally:
            if not database.db.is_closed():
                database.db.close()


class ConfigCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="configure", description="Bot configuration commands")

    @app_commands.command(name="bot_data", description="Edit server bot configuration.")
    @app_commands.guild_only()
    async def bot_data(self, interaction: discord.Interaction):
        if not guild_administrator(interaction.guild, interaction.user):
            await interaction.response.send_message("Guild administrator permission is required.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        bot_data = guild_config(interaction.guild_id)
        if not bot_data:
            await interaction.followup.send(
                "❌ BotData not found for this server.", ephemeral=True
            )
            return

        view = GuildConfigPanel(interaction.guild, interaction.user.id)
        await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True)

    @app_commands.command(
        name="listguilds", description="List all guilds by ID and name."
    )
    @has_admin_level(4)
    async def list_guilds(self, interaction: discord.Interaction):
        # Use the client to access guilds (fix for AttributeError)
        guilds = sorted(interaction.client.guilds, key=lambda g: g.name.casefold())

        if not guilds:
            await interaction.response.send_message("No guilds found.", ephemeral=True)
            return

        # Build lines once
        lines = [f"`{g.id}` - {g.name}" for g in guilds]
        joined = "\n".join(lines)

        # Discord embed description hard limit is 4096 chars. Fall back to a file if too long.
        if len(joined) <= 4000:
            embed = discord.Embed(
                title="📋 Guilds I'm In",
                description=joined,
                color=discord.Color.blue(),
            )
            embed.set_footer(text=f"Total: {len(guilds)} guilds")
            await interaction.response.send_message(embed=embed, ephemeral=True)
        else:
            # Send as a text file to avoid message limits
            raw_lines = [f"{g.id} - {g.name}" for g in guilds]
            data = "\n".join(raw_lines).encode("utf-8")
            file = discord.File(fp=io.BytesIO(data), filename="guilds.txt")
            await interaction.response.send_message(
                content=f"Total: {len(guilds)} guilds", file=file, ephemeral=True
            )


async def setup(bot: discord.Client):
    bot.tree.add_command(PermitCommands())
    bot.tree.add_command(ConfigCommands())
