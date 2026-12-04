# admin/bot_management/__bm_commands.py
import discord
from discord import app_commands
from utils.database import __database as database
from utils.helpers.__checks import has_admin_level
from utils.core_features.__guild import MODULES, guild_administrator, guild_config, module_enabled, platform_administrator
from utils.helpers.__logging_module import get_log
from utils.database.__guild_models import GuildRoleGrant
from .__bm_views import CoreGuildConfigPanel, GuildConfigPanel, WIZARD
from utils.database.core_configuration import BETA_GUILD, COASTAL_BETA_GUILD, CoreConfiguration
from utils.admin.bot_management.__bm_logic import (
    fetch_admins_by_level,
)

_log = get_log(__name__)


class PlatformCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="admin", description="Platform administration")

    @app_commands.command(name="permits", description="Inspect and manage platform permits.")
    @has_admin_level(1)
    async def permits(self, interaction: discord.Interaction):
        core = getattr(interaction.client, "core_database", None)
        if core:
            permits = await CoreConfiguration(core).permits()
            entries = "\n".join(f"P{row['tier']} · <@{row['discord_id']}>" for row in permits)
            embed = discord.Embed(title="Bot Administrators", description=entries[:4096] or "No active permits.")
            await interaction.response.send_message(embed=embed, ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())
            return
        levels = [1, 2, 3, 4]
        names = ["Moderators", "Administrators", "Bot Manager", "Owners"]
        embeds = []

        for level, label in zip(levels, names):
            admins = await fetch_admins_by_level(interaction.client, level)
            embeds.append(f"**Permit {level}: {label}**\n" + "\n".join(admins))

        embed = discord.Embed(
            title="Bot Administrators",
            description="\n\n".join(embeds)[:4096],
            color=discord.Color.green(),
        )
        embed.set_footer(text="Only Permit 4 users can modify administrator list.")
        view = PermitPanel(interaction, self) if platform_administrator(interaction.user.id, tier=4) else None
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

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
            await interaction.response.send_message(embed=embed, ephemeral=True)

        except Exception as e:
            _log.error(f"Error adding/updating {user}: {e}", exc_info=True)
            await interaction.response.send_message(
                "Failed to update user.", ephemeral=True
            )
        finally:
            if not database.db.is_closed():
                database.db.close()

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
            await interaction.response.send_message(embed=embed, ephemeral=True)

        except Exception as e:
            _log.error(f"Error removing {user}: {e}", exc_info=True)
            await interaction.response.send_message(
                "Failed to remove user.", ephemeral=True
            )
        finally:
            if not database.db.is_closed():
                database.db.close()


    @app_commands.command(name="servers", description="Inspect the servers PortalBot serves.")
    @has_admin_level(4)
    async def servers(self, interaction: discord.Interaction):
        core = getattr(interaction.client, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(interaction.guild_id)
            embed = discord.Embed(title=interaction.guild.name)
            enabled = [MODULES[module] for module in sorted(config.enabled_modules) if module in MODULES] if config else []
            embed.add_field(name="Enabled modules", value=", ".join(enabled) or "None")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        guilds = sorted(interaction.client.guilds, key=lambda guild: guild.name.casefold())
        if not guilds:
            await interaction.response.send_message("No servers are available.", ephemeral=True)
            return
        view = PlatformServerPanel(interaction, guilds)
        await interaction.response.send_message("Select a server to inspect.", view=view, ephemeral=True)


class PlatformAdminPanel(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id

    async def interaction_check(self, interaction):
        if interaction.user.id == self.actor_id and platform_administrator(self.actor_id, tier=4):
            return True
        await interaction.response.send_message("Platform permit 4 is required.", ephemeral=True)
        return False


class PlatformServerPanel(PlatformAdminPanel):
    def __init__(self, interaction, guilds):
        super().__init__(interaction)
        self.guilds = [guild.id for guild in guilds]
        self.labels = {guild.id: guild.name for guild in guilds}
        self.page = 0
        self.update_options()

    def update_options(self):
        start = self.page * 25
        self.server.options = [
            discord.SelectOption(label=self.labels[guild_id][:100], value=str(guild_id))
            for guild_id in self.guilds[start:start + 25]
        ]
        self.previous.disabled = self.page == 0
        self.following.disabled = start + 25 >= len(self.guilds)

    @discord.ui.select(placeholder="Select a server")
    async def server(self, interaction, select):
        guild = interaction.client.get_guild(int(select.values[0]))
        if guild is None:
            await interaction.response.send_message("This server is unavailable.", ephemeral=True)
            return
        config = guild_config(guild.id)
        embed = discord.Embed(title=guild.name, description=f"Server ID `{guild.id}`")
        if config:
            embed.add_field(name="Prefix", value=discord.utils.escape_markdown(config.prefix or ">"))
            embed.add_field(name="Rules channel ID", value=str(config.rule_channel or "Unassigned"))
            embed.add_field(name="Administrator role ID", value=str(config.admin_role or "Unassigned"))
        enabled = [label for key, label in MODULES.items() if module_enabled(guild.id, key)]
        embed.add_field(name="Enabled modules", value=", ".join(enabled) or "None", inline=False)
        grants = GuildRoleGrant.select().where(GuildRoleGrant.guild_id == str(guild.id))
        roles = "\n".join(f"{MODULES.get(row.module, row.module)} · `{row.role_id}`" for row in grants)
        embed.add_field(name="Delegated role IDs", value=roles[:1024] or "None", inline=False)
        await interaction.response.edit_message(content=None, embed=embed, view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.update_options()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Next")
    async def following(self, interaction, button):
        self.page = min((len(self.guilds) - 1) // 25, self.page + 1)
        self.update_options()
        await interaction.response.edit_message(view=self)


class PermitPanel(PlatformAdminPanel):
    def __init__(self, interaction, commands):
        super().__init__(interaction)
        self.commands = commands
        self.target = None
        self.edit.disabled = True

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select a user")
    async def user(self, interaction, select):
        self.target = select.values[0]
        self.edit.disabled = False
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Change Permit")
    async def edit(self, interaction, button):
        if self.target is not None:
            await interaction.response.send_modal(PermitChange(self, self.target))


class PermitChange(discord.ui.Modal, title="Change platform permit"):
    level = discord.ui.TextInput(label="Permit level", placeholder="1–4, or 0 to revoke", min_length=1, max_length=1)

    def __init__(self, panel, target):
        super().__init__()
        self.panel = panel
        self.target = target

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        if self.level.value == "0":
            await self.panel.commands.remove(interaction, self.target)
        elif self.level.value in {"1", "2", "3", "4"}:
            await self.panel.commands.add(interaction, self.target, int(self.level.value))
        else:
            await interaction.response.send_message("Enter 1–4, or 0 to revoke.", ephemeral=True)


class ConfigCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="configure", description="Bot configuration commands")

    @app_commands.command(name="guild", description="Edit guild bot configuration.")
    @app_commands.guild_only()
    async def guild(self, interaction: discord.Interaction):
        if interaction.guild_id == COASTAL_BETA_GUILD and getattr(interaction.client, "core_database", None):
            from utils.minecraft.commands import configure_module

            await configure_module(interaction)
        else:
            await self.open_panel(interaction)

    @app_commands.command(name="minecraft", description="Manage Minecraft configuration in Beta.")
    @app_commands.guild_only()
    async def minecraft(self, interaction: discord.Interaction):
        from utils.minecraft.commands import configure

        await configure(interaction)

    @app_commands.command(name="setup", description="Start or resume server setup.")
    @app_commands.guild_only()
    async def setup_server(self, interaction: discord.Interaction):
        await self.open_panel(interaction, wizard=True)

    async def open_panel(self, interaction, *, wizard=False):
        core = getattr(interaction.client, "core_database", None)
        if core:
            if interaction.guild_id != BETA_GUILD or not interaction.user.guild_permissions.administrator:
                await interaction.response.send_message("Discord Administrator permission is required in the Beta guild.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            repository = CoreConfiguration(core)
            config = await repository.guild(interaction.guild_id)
            if config is None:
                await repository.register_guild(interaction.guild_id)
                config = await repository.guild(interaction.guild_id)
            section = WIZARD[config.setup_step] if wizard and config.setup_step < len(WIZARD) else "Overview"
            panel = CoreGuildConfigPanel(interaction, repository, config, await repository.preferences(interaction.guild_id),
                                        section if section in CoreGuildConfigPanel.sections else "Overview", wizard)
            await interaction.edit_original_response(embed=panel.embed(), view=panel)
            return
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
        if wizard and view.step < len(WIZARD):
            view = GuildConfigPanel(
                interaction.guild, interaction.user.id, WIZARD[view.step], wizard=True,
            )
        await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True)

async def setup(bot: discord.Client):
    bot.tree.add_command(PlatformCommands())

    if getattr(bot, "core_database", None):
        from utils.minecraft.commands import MinecraftCommands

        guild = discord.Object(id=BETA_GUILD)
        bot.tree.add_command(ConfigCommands(), guild=guild)
        bot.tree.add_command(MinecraftCommands(), guild=guild)
        coastal = discord.Object(id=COASTAL_BETA_GUILD)
        config = ConfigCommands()
        config.remove_command("setup")
        bot.tree.add_command(config, guild=coastal)
        bot.tree.add_command(MinecraftCommands(), guild=coastal)
    else:
        bot.tree.add_command(ConfigCommands())
