"""Guild registration for Minecraft Realm Portal commands."""

import os

import discord
from discord import app_commands

from utils.banned_list.__bl_commands import BannedListCommands
from utils.core_features.__guild import discord_administrator, legacy_realm_guild, module_enabled
from utils.database.core_configuration import BETA_GUILD
from utils.database.core_mrp import CoreMRP
from utils.helpers.__checks import has_admin_level
from utils.realm_profiles.__rp_commands import RealmProfileCommands
from utils.level_system.__ls_commands import LevelSystemCommands


class MRPGroup(app_commands.Group):
    async def interaction_check(self, interaction):
        core = getattr(interaction.client, "core_database", None)
        if core:
            if interaction.guild_id == BETA_GUILD and await CoreMRP(core).owns_binding(interaction.guild_id):
                return True
        elif legacy_realm_guild(interaction.guild_id):
            return True
        await interaction.response.send_message("This command is only available in the Minecraft Realm Portal.", ephemeral=True)
        return False

    @app_commands.command(name="nickname", description="Append a realm channel's suffix to a nickname.")
    @has_admin_level(1)
    async def nickname(self, interaction: discord.Interaction, user: discord.Member, channel: discord.TextChannel):
        core = getattr(interaction.client, "core_database", None)
        guild = interaction.guild
        bot_member = guild.me
        if (user.guild.id != guild.id or channel.guild.id != guild.id or bot_member is None
                or not bot_member.guild_permissions.manage_nicknames or user.id == guild.owner_id
                or bot_member.top_role <= user.top_role):
            await interaction.response.send_message("PortalBot cannot change this member's nickname.", ephemeral=True)
            return
        emoji = channel.name.rsplit("-", 1)[-1]
        if core:
            from .core_operations import approved_category

            category = approved_category(guild)
            listing = await CoreMRP(core).operator_channel(guild.id, channel.id)
            if (category is None or channel.category_id != category.id or not listing
                    or not await interaction.client.core_module_enabled(guild.id, "realm_profiles")
                    or not guild.get_role(listing["role_id"]) or not listing["emoji"]):
                await interaction.response.send_message("An approved Beta operator channel with a Realm emoji is required.", ephemeral=True)
                return
            emoji = listing["emoji"]
        try:
            await user.edit(nick=f"{user.display_name[:max(0, 31-len(emoji))]} {emoji}"[:32])
        except discord.HTTPException:
            await interaction.response.send_message("Discord rejected the nickname change.", ephemeral=True)
            return
        await interaction.response.send_message(f"Changed {user.mention}'s nickname.", allowed_mentions=discord.AllowedMentions.none())


class MRPLevels(app_commands.Group, name="levels", description="Minecraft Realm Portal leveling"):
    @app_commands.command(name="import", description="Import Tatsu scores for this server.")
    async def import_tatsu(self, interaction: discord.Interaction):
        if getattr(interaction.client, "core_database", None):
            from utils.level_system.core_tatsu import CoreTatsuImport

            await CoreTatsuImport(interaction).open(interaction)
            return
        if not can_import(interaction):
            await interaction.response.send_message("Discord Administrator and an enabled leveling module are required.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Import Tatsu scores for all eligible members of this server?",
            view=ConfirmImport(interaction), ephemeral=True,
        )


def can_import(interaction):
    return (legacy_realm_guild(interaction.guild_id) and discord_administrator(interaction.guild, interaction.user)
            and module_enabled(interaction.guild_id, "levels"))


class ConfirmImport(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=60)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id

    @discord.ui.button(label="Import Scores", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.guild_id != self.guild_id or interaction.user.id != self.actor_id or not can_import(interaction):
            await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
            return
        cog = interaction.client.get_cog(LevelSystemCommands.__cog_name__)
        if cog is None or getattr(cog, "import_running", False):
            await interaction.response.send_message("The Tatsu import is busy or unavailable.", ephemeral=True)
            return
        cog.import_running = True
        self.stop()
        try:
            await cog.sync_tatsu_scores(interaction)
        finally:
            cog.import_running = False


def mrp_guild(bot):
    if getattr(bot, "core_database", None):
        return discord.Object(id=BETA_GUILD)
    value = os.getenv("PORTALBOT_LEGACY_REALM_GUILD_ID", "")
    return discord.Object(id=int(value)) if value.isdecimal() and int(value) > 0 else None


async def setup(bot):
    guild = mrp_guild(bot)
    if guild is None:
        return
    root = MRPGroup(name="mrp", description="Minecraft Realm Portal")
    root.add_command(MRPLevels())
    root.add_command(RealmProfileCommands(bot))
    root.add_command(BannedListCommands(bot).__cog_app_commands_group__)
    if getattr(bot, "core_database", None):
        from .core_operations import CoreOwnerReminders, open_provision

        @root.command(name="provision", description="Provision a Realm from an approved application.")
        async def provision(interaction: discord.Interaction):
            await open_provision(interaction)

        await bot.add_cog(CoreOwnerReminders(bot))
    bot.tree.add_command(root, guild=guild)


async def teardown(bot):
    guild = mrp_guild(bot)
    if guild is not None:
        bot.tree.remove_command("mrp", guild=guild)
