# utils/daily_questions/dq_task.py

import asyncio
import os
import pytz
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
from discord.ext import tasks, commands

from utils.admin.bot_management.__bm_logic import get_bot_data_for_server
from utils.helpers.__logging_module import get_log
from utils.core_features.__branding import apply_branding
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.database.core_questions import CoreQuestions
from .__dq_views import QuestionVoteView, create_question_embed
from .__dq_logic import (
    get_or_create_todays_question_id,
    send_daily_question_to_guilds,
    send_daily_question_repost_to_guild,
)

_log = get_log(__name__)


class DailyQuestionPoster(commands.Cog):
    """
    Runs every minute, but posts at exactly 10:00 and reposts at 18:00 America/Chicago.
    Uses a central DailyQuestionLog so only one question is chosen for the day.
    """

    def __init__(self, bot):
        self.bot = bot
        self._daily_posted_date = None
        self._daily_reposted_date = None
        self.post_question.start()
        _log.info("✅ DailyQuestionPoster task started.")

    @tasks.loop(minutes=1)
    async def post_question(self):
        try:
            core = getattr(self.bot, "core_database", None)
            if core:
                for guild_id in BETA_TEST_CHANNELS:
                    await self.post_core_question(core, guild_id)
                return
            now_cst = datetime.now(pytz.timezone("America/Chicago"))
            hour = now_cst.hour
            today = now_cst.date()

            # 10 AM — try once per minute until a daily question posts, then stop for the day.
            if hour == 10 and self._daily_posted_date != today:
                posted = await self._post_daily_question_until_success(today)
                if posted:
                    self._daily_posted_date = today

            # 6 PM — try once per minute until the daily question reposts, then stop for the day.
            if hour == 18 and self._daily_reposted_date != today:
                reposted = await self._repost_daily_question_until_success(today)
                if reposted:
                    self._daily_reposted_date = today

        except Exception as e:
            _log.error(f"Error in post_question task: {e}", exc_info=True)

    async def post_core_question(self, core, guild_id):
        settings = CoreConfiguration(core)
        config = await settings.guild(guild_id)
        if not config or not config.module_enabled("daily_questions"):
            return
        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(BETA_TEST_CHANNELS[guild_id]) if guild else None
        if not isinstance(channel, discord.TextChannel):
            return
        now = datetime.now(ZoneInfo(config.timezone))
        repository = CoreQuestions(core)
        scheduled = await repository.post_time(guild_id) or timedelta(hours=10)
        minutes = timedelta(hours=now.hour, minutes=now.minute)
        if (now.hour == 18 and os.getenv("PORTALBOT_BETA_DAILY_QUESTION_REPOSTS") == "1"
                and await self.repost_core_question(guild_id, scheduled=True)):
            return
        if not scheduled <= minutes < scheduled + timedelta(hours=1):
            return
        question = await repository.claim_post(guild_id, now.date(), now.astimezone(timezone.utc).replace(tzinfo=None))
        if not question:
            return
        embed = create_question_embed(SimpleNamespace(question=question["body"][:3900],
                                                     display_order=question["display_order"] or question["id"]))
        embed = apply_branding(embed, await settings.branding(guild_id, "daily_questions"), keep_footer=True)
        view = QuestionVoteView(self.bot, include_suggest=False)
        posted = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        await repository.confirm_post(guild_id, now.date(), question["id"], posted.id)

    async def repost_core_question(self, guild_id, *, actor=None, scheduled=False):
        core = self.bot.core_database
        settings = CoreConfiguration(core)
        config = await settings.guild(guild_id)
        route = await settings.outbound_channel(guild_id, "daily_questions.post")
        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(route) if guild and route else None
        if not config or not isinstance(channel, discord.TextChannel):
            return False
        now = datetime.now(ZoneInfo(config.timezone))
        if scheduled:
            from .__dq_logic import REPOST_MESSAGE_THRESHOLD

            original = await CoreQuestions(core).repost_source(guild_id, now.date())
            if original is None:
                return False
            messages = [message async for message in channel.history(
                after=discord.Object(id=original), limit=REPOST_MESSAGE_THRESHOLD + 1
            )]
            if len(messages) <= REPOST_MESSAGE_THRESHOLD:
                return False
        repo = CoreQuestions(core)
        question = await repo.claim_repost(guild_id, now.date(), actor)
        if question is None:
            return False
        embed = create_question_embed(SimpleNamespace(question=question["body"],
            display_order=question["display_order"] or question["id"]))
        embed = apply_branding(embed, await settings.branding(guild_id, "daily_questions"), keep_footer=True)
        posted = await channel.send(embed=embed, view=QuestionVoteView(self.bot, include_suggest=False),
                                    allowed_mentions=discord.AllowedMentions.none())
        await repo.confirm_repost(guild_id, now.date(), question["message_id"], posted.id)
        return True

    async def _post_daily_question_until_success(self, today) -> bool:
        while datetime.now(pytz.timezone("America/Chicago")).hour == 10:
            now_cst = datetime.now(pytz.timezone("America/Chicago"))
            _log.info(
                "⏰ 10 AM retry — choosing today's question and posting to guilds."
            )
            question_display_order = get_or_create_todays_question_id()
            posted = await send_daily_question_to_guilds(
                self.bot, question_display_order, now_cst
            )

            if posted:
                _log.info("✅ Daily question posted; stopping 10 AM retries.")
                return True

            _log.warning(
                "Daily question did not post; trying again in 60 seconds."
            )
            await asyncio.sleep(60)

        _log.warning(f"Daily question did not post during the 10 AM window for {today}.")
        return False

    async def _repost_daily_question_until_success(self, today) -> bool:
        while datetime.now(pytz.timezone("America/Chicago")).hour == 18:
            _log.info("⏰ 6 PM retry — reposting today's question to guilds.")
            question_display_order = get_or_create_todays_question_id()
            reposted = False

            for guild in self.bot.guilds:
                bot_data = get_bot_data_for_server(str(guild.id))
                if not bot_data:
                    _log.warning(
                        f"No BotData for guild {guild.id} — is it configured?"
                    )
                    continue

                # Only repost if we posted this question to this guild earlier today.
                if bot_data.last_question_posted == str(question_display_order):
                    reposted_to_guild = await send_daily_question_repost_to_guild(
                        self.bot, guild.id, question_display_order
                    )
                    reposted = reposted or reposted_to_guild
                else:
                    _log.debug(
                        f"⏭️ Skipping repost for {guild.name} ({guild.id}); "
                        f"last_question_posted={bot_data.last_question_posted}, "
                        f"today={question_display_order}"
                    )

            if reposted:
                _log.info("✅ Daily question reposted; stopping 6 PM retries.")
                return True

            _log.warning(
                "Daily question repost did not send; trying again in 60 seconds."
            )
            await asyncio.sleep(60)

        _log.warning(
            f"Daily question did not repost during the 6 PM window for {today}."
        )
        return False

    @post_question.before_loop
    async def before_post_question(self):
        await self.bot.wait_until_ready()
        _log.info("✅ Bot is ready. Starting post_question loop.")


async def setup(bot):
    await bot.add_cog(DailyQuestionPoster(bot))
    _log.info("✅ DailyQuestionPoster cog loaded.")
