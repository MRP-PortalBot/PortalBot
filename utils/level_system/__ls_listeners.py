from utils.core_features.__guild import module_enabled
from utils.core_features.__branding import brand_embed
# utils/level_system/__ls_listeners.py

import discord
from discord.ext import commands
import random
import datetime

from utils.database import __database as database
from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_CHANNEL, MRP_TEST_GUILD
from utils.database.core_levels import CoreLevels
from utils.helpers.__logging_module import get_log
from utils.core_features.__common import calculate_level
from .__ls_logic import get_role_for_level

_log = get_log("level_system")
score_log = get_log("level_system.score")


class LevelSystemListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        core = getattr(self.bot, "core_database", None)
        if core:
            if not isinstance(message.author, discord.Member) or message.author.bot or message.guild.id not in BETA_TEST_CHANNELS:
                return
            if message.guild.id == MRP_TEST_GUILD and message.channel.id != MRP_TEST_CHANNEL:
                return
            repository = CoreLevels(core)
            award = await repository.award_message_xp(
                message.guild.id, message.author.id, message.channel.id,
                message.author.display_name, message.author.nick, (role.id for role in message.author.roles),
            )
            if award is not None:
                xp, new_level = award
                from .rewards import LevelRewards

                rewards = await LevelRewards.for_guild(core, message.guild)
                if rewards:
                    try:
                        await rewards.apply(message.author, xp)
                    except discord.HTTPException as error:
                        _log.warning("Level reward unavailable (HTTP %s)", error.status)
                if new_level is None:
                    return
                settings = await repository.earning_options(message.guild.id)
                destination = settings.get("announcement_channel", message.channel.id)
                if not settings["announce"] or destination != BETA_TEST_CHANNELS[message.guild.id]:
                    return
                channel = message.guild.get_channel(destination)
                if not isinstance(channel, discord.TextChannel):
                    return
                await channel.send(
                    f"🎉 {message.author.mention} reached **Level {new_level}**!",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return
        if message.guild is None or not module_enabled(message.guild.id, "levels"):
            return
        # Ignore DMs and bot messages
        if message.author.bot or message.guild is None:
            return

        try:
            # Load server config
            bot_data = database.BotData.get_or_none(
                database.BotData.server_id == str(message.guild.id)
            )
            if not bot_data:
                return

            # Respect blocked channels
            blocked_channels = bot_data.get_blocked_channels()
            if message.channel.id in blocked_channels:
                return

            cooldown_time = int(bot_data.cooldown_time or 0)
            points_per_message = int(bot_data.points_per_message or 0)
            user_id = str(message.author.id)
            username = str(message.author.name)

            # Use a timezone-naive UTC datetime for storage/comparison (consistent)
            now = datetime.datetime.utcnow()
            cooldown_delta = datetime.timedelta(seconds=cooldown_time)

            database.db.connect(reuse_if_open=True)

            # Ensure a score row exists for this user
            score, created = database.ServerScores.get_or_create(
                DiscordLongID=user_id,
                ServerID=str(message.guild.id),
                defaults={"Score": 0, "Level": 1, "Progress": 0},
            )

            # Normalize LastMessageTimestamp to a datetime
            last = score.LastMessageTimestamp
            if isinstance(last, (int, float)):
                # Older rows may store epoch seconds
                last = datetime.datetime.utcfromtimestamp(last)
            # If stored as string in some legacy case, ignore and treat as None

            # Guard against future timestamps
            if isinstance(last, datetime.datetime) and last > now:
                score_log.warning(
                    f"{username}'s timestamp was in the future. Resetting."
                )
                last = now

            # Cooldown check
            if isinstance(last, datetime.datetime) and cooldown_time > 0:
                elapsed = now - last
                if elapsed < cooldown_delta:
                    remaining = (cooldown_delta - elapsed).total_seconds()
                    score_log.debug(
                        f"{username} is on cooldown ({remaining:.2f}s left)."
                    )
                    return

            # Gain XP and recalc level
            # Ensure positive bounds; if points_per_message is 0, grant 0
            lower = max(0, points_per_message)
            upper = max(lower, points_per_message * 3)
            score_increment = random.randint(lower, upper) if upper > 0 else 0

            previous_level = score.Level
            score.Score += score_increment
            new_level, progress, next_level_score = calculate_level(score.Score)

            score_log.debug(
                f"{username} gained {score_increment} XP → Score: {score.Score}, "
                f"Level: {previous_level} → {new_level}, Next threshold: {next_level_score}"
            )

            # Persist
            score.DiscordName = username
            score.Level = new_level
            score.Progress = progress  # store progress within the current level
            score.LastMessageTimestamp = now
            score.save()

            # -------------------------------
            # Sync level role every message
            # -------------------------------
            # Collect all configured level-role IDs for this server
            all_roles = database.LeveledRoles.select().where(
                database.LeveledRoles.ServerID == str(message.guild.id)
            )
            level_role_ids = {int(entry.RoleID) for entry in all_roles if entry.RoleID}

            # Determine correct role for the member's current level
            target_role = await get_role_for_level(new_level, message.guild)

            # Find any existing level roles on the member
            member_level_roles = [
                r for r in message.author.roles if r.id in level_role_ids
            ]
            member_level_role_ids = {r.id for r in member_level_roles}

            need_role_change = (
                target_role and target_role.id not in member_level_role_ids
            ) or (not target_role and bool(member_level_roles))

            if need_role_change:
                # Remove any old level roles
                if member_level_roles:
                    try:
                        await message.author.remove_roles(
                            *member_level_roles, reason="Level role sync"
                        )
                        score_log.debug(
                            f"Removed old level roles from {username}: {[r.name for r in member_level_roles]}"
                        )
                    except discord.Forbidden:
                        score_log.warning(
                            f"Missing permissions to remove roles from {username}."
                        )
                    except discord.HTTPException as e:
                        score_log.warning(
                            f"HTTP error removing roles from {username}: {e}"
                        )

                # Assign the correct role for the current level
                if target_role:
                    try:
                        await message.author.add_roles(
                            target_role, reason="Level role sync"
                        )
                        score_log.info(
                            f"Assigned role '{target_role.name}' to {username}"
                        )
                    except discord.Forbidden:
                        score_log.warning(
                            f"Missing permissions to add role '{target_role}' to {username}."
                        )
                    except discord.HTTPException as e:
                        score_log.warning(
                            f"HTTP error adding role '{target_role}' to {username}: {e}"
                        )
                else:
                    score_log.warning(
                        f"No mapped role for Level {new_level} in {message.guild.name}"
                    )

            # Announce only on actual level-up
            if new_level > previous_level:
                if target_role:
                    try:
                        await message.channel.send(
                            f"🎉 {message.author.mention} reached **Level {new_level}** and earned the role {target_role}!"
                        )
                    except discord.Forbidden:
                        score_log.warning(
                            "Cannot send level-up message in this channel (Missing permissions)."
                        )
                else:
                    try:
                        await message.channel.send(
                            f"🎉 {message.author.mention} reached **Level {new_level}**!"
                        )
                    except discord.Forbidden:
                        score_log.warning(
                            "Cannot send level-up message in this channel (Missing permissions)."
                        )

                # Send level-up log to member_log channel if configured
                if bot_data.member_log:
                    log_channel = message.guild.get_channel(int(bot_data.member_log))
                    if log_channel:
                        embed = discord.Embed(
                            title=f"📈 {username} leveled up!",
                            description=(
                                f"**User:** {message.author.mention} (`{username}`)\n"
                                f"**New Level:** {new_level}\n"
                                f"**Assigned Role:** {target_role.mention if target_role else 'None'}\n"
                                f"**Server:** {message.guild.name}"
                            ),
                            color=discord.Color.green(),
                            timestamp=discord.utils.utcnow(),
                        )
                        embed.set_footer(text=f"User ID: {message.author.id}")
                        embed.set_thumbnail(url=message.author.display_avatar.url)
                        try:
                            await log_channel.send(embed=brand_embed(embed, message.guild.id, "levels"))
                        except discord.Forbidden:
                            score_log.warning(
                                f"Cannot send level-up embed to #{log_channel.name} (Missing permissions)."
                            )
                        except discord.HTTPException as e:
                            score_log.warning(f"HTTP error sending level-up embed: {e}")

        except Exception as e:
            _log.error(f"Error processing XP for {message.author}: {e}", exc_info=True)

        finally:
            if not database.db.is_closed():
                database.db.close()


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelSystemListener(bot))
    _log.info("📈 LevelSystemListener loaded.")
