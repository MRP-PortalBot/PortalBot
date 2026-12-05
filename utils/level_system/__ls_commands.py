# utils/level_system/__ls_commands.py

import discord
from discord.ext import commands
from discord import app_commands, Embed, Color, File

import asyncio
from types import SimpleNamespace

from utils.database import __database as database
from utils.database.core_configuration import CoreConfiguration
from utils.database.core_levels import CoreLevels
from utils.database.core_profiles import CoreProfiles
from utils.core_features.__guild import discord_administrator, feature_staff, platform_administrator, module_enabled, legacy_realm_guild
from utils.helpers.__logging_module import get_log
from utils.admin.bot_management.__guild_settings import notification_role
from utils.database.__guild_models import GuildRoleGrant
from utils.core_features.__common import calculate_level
from .__ls_logic import (
    create_and_order_roles,
    sync_tatsu_score_for_user,
    get_role_for_level,
    get_tatsu_score,
    score_required_for_level,
)

from .__ls_views import LeaderboardView

_log = get_log(__name__)


class LevelSystemCommands(commands.GroupCog, name="levels"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="manage", description="Configure and reconcile level roles.")
    @app_commands.guild_only()
    async def manage(self, interaction: discord.Interaction):
        if getattr(self.bot, "core_database", None):
            from .configuration import LevelingOptions

            if not interaction.permissions.administrator or not await self.bot.core_module_enabled(interaction.guild_id, "levels"):
                await interaction.response.send_message("Administrator and an enabled leveling module are required.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            settings = await CoreLevels(self.bot.core_database).earning_options(interaction.guild_id)
            await interaction.edit_original_response(content="Manage leveling and reward roles.",
                                                     view=LevelingOptions(interaction, settings))
            return
        if not can_manage_levels(interaction):
            await interaction.response.send_message("Leveling staff access is required.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Manage level rewards and member roles.", view=LevelManagement(interaction, self), ephemeral=True,
        )

    async def setup_roles(self, interaction: discord.Interaction):
        """Creates roles from the level chart and inserts them into the database."""
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message(
                "This command must be used in a server.", ephemeral=True
            )
            return

        _log.info(
            f"{interaction.user} initiated level role setup in {guild.name} ({guild.id})"
        )

        try:
            await create_and_order_roles(guild)
            await interaction.response.send_message(
                "✅ Leveled roles have been set up."
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ I don't have permission to manage roles.", ephemeral=True
            )
        except discord.HTTPException as e:
            await interaction.response.send_message(
                f"❌ Error setting up roles: {e}", ephemeral=True
            )
        except Exception as e:
            await interaction.response.send_message(
                "❌ An unexpected error occurred.", ephemeral=True
            )
            _log.exception(f"Unexpected error during setup in {guild.name}: {e}")

    async def sync_tatsu_scores(self, interaction: discord.Interaction):
        """Fetch and update Tatsu XP only for users with outdated scores."""
        await interaction.response.defer(ephemeral=True)

        if not legacy_realm_guild(interaction.guild_id):
            await interaction.followup.send(
                "This command is restricted to the MRP guild.", ephemeral=True
            )
            return

        members = [m for m in interaction.guild.members if not m.bot]
        _log.info(
            f"Starting Tatsu sync (only outdated) for {len(members)} members in {interaction.guild.name}"
        )

        updated = 0
        skipped = 0
        failed = 0

        for index, member in enumerate(members, start=1):
            try:
                # Get local XP from ServerScores
                local_entry = database.ServerScores.get_or_none(
                    (database.ServerScores.ServerID == str(interaction.guild.id))
                    & (database.ServerScores.DiscordLongID == str(member.id))
                )
                local_xp = (
                    int(local_entry.Score) if local_entry and local_entry.Score else 0
                )

                # Get current Tatsu XP via API
                result = await get_tatsu_score(member.id, member.guild.id)
                current_xp = int(result.score) if result else 0
                _log.debug(
                    f"Fetching Tatsu score for user {result.user_id} in server {local_entry.ServerID}.Tatsu Score is:{current_xp}, Portalbot scor is:{local_xp}"
                )

                # Compare and update if different
                if current_xp != local_xp:
                    await sync_tatsu_score_for_user(
                        self.bot,
                        guild_id=member.guild.id,
                        user_id=member.id,
                        user_name=member.name,
                    )
                    updated += 1
                else:
                    skipped += 1

            except Exception as e:
                _log.warning(f"Tatsu sync failed for {member.name}: {e}", exc_info=True)
                failed += 1

            await asyncio.sleep(1.2)  # Respect Tatsu API rate limits

            if index % 10 == 0:
                _log.info(f"Tatsu sync progress: {index}/{len(members)}")

        await interaction.followup.send(
            f"✅ Tatsu sync completed.\nUpdated: **{updated}**\nSkipped (already up to date): **{skipped}**\nFailed: **{failed}**",
            ephemeral=True,
        )

    @app_commands.command(
        name="leaderboard",
        description="View the top XP earners in this server (paginated).",
    )
    async def leaderboard(self, interaction: discord.Interaction):
        core = getattr(self.bot, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(interaction.guild_id)
            if not config or not config.module_enabled("levels"):
                await interaction.response.send_message("Leveling is unavailable here.", ephemeral=True)
                return
        await interaction.response.defer()

        if core:
            entries = [SimpleNamespace(DiscordName=row["display_name"], DiscordLongID=row["discord_id"],
                       Level=row["level"], Score=row["xp"])
                       for row in await CoreLevels(core).leaderboard(interaction.guild_id)]
        else:
            entries = list(database.ServerScores.select()
                           .where(database.ServerScores.ServerID == str(interaction.guild.id))
                           .order_by(database.ServerScores.Score.desc()))
        if not entries:
            await interaction.followup.send("No users with XP found for this server.")
            return

        view = LeaderboardView(interaction, self, entries)
        view.update_buttons()

        await interaction.followup.send(embed=view.get_embed(), view=view)

    async def rank(self, interaction: discord.Interaction, user: discord.Member = None):
        await interaction.response.defer(ephemeral=True, thinking=True)

        target = user or interaction.user
        core = getattr(self.bot, "core_database", None)
        if core:
            score = await CoreProfiles(core).card_score(interaction.guild_id, target.id)
            if not score:
                await interaction.followup.send(f"{target.display_name} has no XP recorded.")
                return
            current_score, rank = score["xp"], score["rank"]
            current_level = calculate_level(current_score)[0]
        else:
            score_entry = database.ServerScores.get_or_none(
                (database.ServerScores.DiscordLongID == str(target.id))
                & (database.ServerScores.ServerID == str(interaction.guild.id))
            )
            if not score_entry:
                await interaction.followup.send(f"{target.display_name} has no XP recorded.")
                return
            all_scores = (
                database.ServerScores.select()
                .where(database.ServerScores.ServerID == str(interaction.guild.id))
                .order_by(database.ServerScores.Score.desc())
            )
            rank = 1
            for entry in all_scores:
                if entry.DiscordLongID == str(target.id):
                    break
                rank += 1
            current_level, current_score = score_entry.Level, score_entry.Score

        _, _, next_level_score = calculate_level(current_score)
        to_next = next_level_score - current_score

        embed = discord.Embed(
            title=f"📊 {target.display_name}'s Level Stats", color=discord.Color.blue()
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="Level", value=str(current_level))
        embed.add_field(name="XP", value=str(current_score))
        embed.add_field(name="Rank", value=f"#{rank}")
        if core:
            bindings = await CoreLevels(core).reward_bindings(interaction.guild_id)
            eligible = [row for row in bindings if row["threshold"] <= current_level and row["role_name"]]
            if eligible:
                rank_name = max(eligible, key=lambda row: (row["threshold"], row["role_id"]))["role_name"]
                embed.add_field(name="Level title", value=rank_name[:1024])
        embed.add_field(name="XP to Next Level", value=str(to_next))

        await interaction.followup.send(embed=embed)

    async def audit_roles(self, interaction: discord.Interaction):
        guild = interaction.guild

        bot_data = database.BotData.get_or_none(
            database.BotData.server_id == str(guild.id)
        )
        if not bot_data or not bot_data.member_log:
            await interaction.response.send_message(
                "⚠️ No member log channel configured in BotData.", ephemeral=True
            )
            return

        log_channel = guild.get_channel(int(bot_data.member_log))
        if not log_channel:
            await interaction.response.send_message(
                "⚠️ Could not find the configured log channel.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        level_roles = database.LeveledRoles.select().where(
            database.LeveledRoles.ServerID == str(guild.id)
        )
        level_role_ids = {int(role.RoleID) for role in level_roles if role.RoleID}

        updated_count = 0

        for member in guild.members:
            if member.bot:
                continue

            score = database.ServerScores.get_or_none(
                (database.ServerScores.DiscordLongID == str(member.id))
                & (database.ServerScores.ServerID == str(guild.id))
            )
            if not score:
                continue

            # ✅ Ensure level is correct
            new_level, progress, next_level_score = calculate_level(score.Score)
            if score.Level != new_level or score.Progress != progress:
                score.Level = new_level
                score.Progress = progress
                score.save()

            # Determine correct role based on updated level
            correct_role = await get_role_for_level(score.Level, guild)
            current_roles = [r for r in member.roles if r.id in level_role_ids]

            needs_fix = False

            # Remove incorrect roles
            to_remove = [
                r
                for r in current_roles
                if correct_role is None or r.id != correct_role.id
            ]
            if to_remove:
                await member.remove_roles(*to_remove)
                needs_fix = True

            # Add correct role if not already assigned
            if correct_role and correct_role not in member.roles:
                await member.add_roles(correct_role)
                needs_fix = True

            if needs_fix:
                updated_count += 1
                embed = discord.Embed(
                    title="🔧 Leveled Role Adjusted",
                    description=(
                        f"**User:** {member.mention} (`{member.name}`)\n"
                        f"**Level:** {score.Level}\n"
                        f"**Assigned Role:** {correct_role.mention if correct_role else '❌ None'}"
                    ),
                    color=discord.Color.orange(),
                    timestamp=discord.utils.utcnow(),
                )
                embed.set_footer(text=f"User ID: {member.id}")
                embed.set_thumbnail(url=member.display_avatar.url)

                try:
                    await log_channel.send(embed=embed)
                except discord.Forbidden:
                    _log.warning(f"Cannot send audit log to #{log_channel.name}")

        await interaction.followup.send(
            f"✅ Audit complete. {updated_count} member(s) had level roles fixed."
        )

    async def list_roles(self, interaction: discord.Interaction):
        if getattr(self.bot, "core_database", None):
            await interaction.response.send_message("No level reward roles are authorized in Beta.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)

        roles = (
            database.LeveledRoles.select()
            .where(database.LeveledRoles.ServerID == str(interaction.guild.id))
            .order_by(database.LeveledRoles.LevelThreshold.asc())
        )

        if not roles:
            await interaction.followup.send(
                "⚠️ No level roles are configured for this server."
            )
            return

        embed = discord.Embed(
            title="🏅 Activity Role Rewards for Minecraft Realm Portal",
            description="Chat to earn 💬 Server Score to be awarded with these roles!",
            color=discord.Color.gold(),
        )
        embed.set_thumbnail(
            url=(
                interaction.guild.icon.url
                if interaction.guild.icon
                else discord.Embed.Empty
            )
        )

        lines = []
        for i, role_entry in enumerate(roles, start=1):
            level = int(role_entry.LevelThreshold)
            score = score_required_for_level(level)
            role = interaction.guild.get_role(int(role_entry.RoleID))
            if role:
                lines.append(f"[{level}] {role.mention} ({score})")

        embed.description += "\n" + "\n".join(lines)

        await interaction.followup.send(embed=embed)


def can_manage_levels(interaction):
    return feature_staff(interaction.guild, interaction.user, "levels") or platform_administrator(interaction.user.id)


class LevelManagement(discord.ui.View):
    def __init__(self, interaction, commands):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.commands = commands
        if not discord_administrator(interaction.guild, interaction.user):
            self.remove_item(self.configure)

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.actor_id and interaction.guild_id == self.guild_id
                and module_enabled(self.guild_id, "levels") and can_manage_levels(interaction)):
            return True
        await interaction.response.send_message("Leveling staff access is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Set Up Level Roles")
    async def setup_roles(self, interaction, button):
        await self.commands.setup_roles(interaction)

    @discord.ui.button(label="Reconcile Member Roles")
    async def audit_roles(self, interaction, button):
        await self.commands.audit_roles(interaction)

    @discord.ui.button(label="View Rewards")
    async def rewards(self, interaction, button):
        await self.commands.list_roles(interaction)


    @discord.ui.button(label="Configure Reward Role")
    async def configure(self, interaction, button):
        if not discord_administrator(interaction.guild, interaction.user):
            await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
            return
        await interaction.response.send_modal(RewardRole(self))


class RewardRole(discord.ui.Modal, title="Configure a level reward"):
    level = discord.ui.TextInput(label="Existing reward level", max_length=3)
    role = discord.ui.Label(text="Reward role", component=discord.ui.RoleSelect(required=True))

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        guild = interaction.guild
        if not discord_administrator(guild, interaction.user):
            await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
            return
        text = self.level.value.strip()
        selected = self.role.component.values
        role = notification_role(guild, selected[0].id) if selected else None
        if role is None or (interaction.user.id != guild.owner_id and role >= interaction.user.top_role):
            await interaction.response.send_message("Choose a reward role below your role and PortalBot's role.", ephemeral=True)
            return
        if not text.isdecimal():
            await interaction.response.send_message("Enter an existing level number.", ephemeral=True)
            return
        if GuildRoleGrant.select().where(GuildRoleGrant.guild_id == str(guild.id),
                                         GuildRoleGrant.role_id == str(role.id)).exists():
            await interaction.response.send_message("Delegated staff roles cannot be level rewards.", ephemeral=True)
            return
        model = database.LeveledRoles
        scoped = (model.ServerID == str(guild.id))
        with database.db.atomic():
            row = model.get_or_none(scoped, model.LevelThreshold == int(text))
            duplicate = model.select().where(scoped, model.RoleID == str(role.id), model.LevelThreshold != int(text)).exists()
            if row and not duplicate:
                row.RoleID = str(role.id)
                row.RoleName = role.name
                row.save(only=[model.RoleID, model.RoleName])
        if row is None or duplicate:
            await interaction.response.send_message("Choose an existing level and a role unused by another level.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Saved the reward for level {row.LevelThreshold}. Use reconciliation to update current members.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelSystemCommands(bot))
    _log.info("🛠️ LevelSystemCommands slash group loaded.")
