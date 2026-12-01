# admin/bot_management/__bm_commands.py
import discord
import json
import io
from discord import app_commands
from utils.database import __database as database
from utils.helpers.__checks import has_admin_level
from utils.core_features.__guild import discord_administrator, guild_administrator, guild_config
from utils.helpers.__logging_module import get_log
from .__bm_views import BotConfigSectionSelectView
from utils.admin.bot_management.__bm_logic import (
    get_bot_data_for_server,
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

        bot_data_dict = {
            field.name: getattr(bot_data, field.name)
            for field in bot_data._meta.sorted_fields
        }

        view = BotConfigSectionSelectView(bot_data_dict, self._wrap_update(interaction.guild_id, interaction.user.id))
        await interaction.followup.send("Edit config:", view=view, ephemeral=True)

    def _wrap_update(self, guild_id: int, actor_id: int):
        async def update_callback(interaction: discord.Interaction, field_name: str, value):
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True, thinking=True)
            guild = interaction.guild
            if (interaction.guild_id != guild_id or interaction.user.id != actor_id
                    or not guild_administrator(guild, interaction.user)):
                await interaction.followup.send("Guild administrator permission is required.", ephemeral=True)
                return

            bot_data = guild_config(guild_id)
            if bot_data is None:
                await interaction.followup.send("Guild settings are unavailable.", ephemeral=True)
                return
            try:
                if field_name == "admin_role":
                    role = guild.get_role(int(value))
                    if not discord_administrator(guild, interaction.user) or role is None or role.is_default():
                        raise ValueError
                elif field_name == "blocked_channels":
                    if any(guild.get_channel(int(item)) is None for item in json.loads(value)):
                        raise ValueError
                elif field_name in {
                    "welcome_channel", "rule_channel", "bannedlist_response_channel",
                    "daily_question_channel", "question_suggest_channel", "bot_spam_channel",
                    "realm_channel_response", "general_channel", "mod_channel", "message_log",
                    "member_log", "voice_log", "server_log", "profile_channel",
                }:
                    if not isinstance(guild.get_channel(int(value)), discord.TextChannel):
                        raise ValueError
                elif field_name in {"daily_question_enabled", "enable_weekly_audit"}:
                    if value.casefold() not in {"true", "false", "1", "0"}:
                        raise ValueError
                    value = value.casefold() in {"true", "1"}
                elif field_name in {"cooldown_time", "points_per_message"}:
                    value = int(value)
                    if value < 0:
                        raise ValueError
                elif field_name not in {
                    "server_name", "server_desc", "server_invite", "prefix",
                    "other_info_1_title", "other_info_1_text", "other_info_2_title", "other_info_2_text",
                }:
                    raise ValueError
                database.BotData.update({field_name: value}).where(
                    database.BotData.server_id == str(guild_id)
                ).execute()
            except (ValueError, TypeError):
                await interaction.followup.send("That setting or value is invalid for this guild.", ephemeral=True)
                return
            await interaction.followup.send("Bot settings updated.", ephemeral=True)

        return update_callback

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
