"""Offline checks for the Phase 1 startup and guild boundaries."""
import datetime
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import discord
from peewee import SqliteDatabase

import main
from utils.build_competitions.__bc_logic import record_vote
from utils.core_features.__guild import discord_administrator, guild_administrator
from utils.database import __database as database


class Phase1SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_loads_extensions_and_persistent_components(self):
        bot = main.PortalBot(0)
        await bot._async_setup_hook()
        try:
            with (
                patch.object(database, "configure_database"),
                patch.object(database.db, "connect", side_effect=AssertionError("Database contacted")),
                patch.object(bot.tree, "sync", side_effect=AssertionError("Commands synchronized")),
            ):
                await bot.setup_hook()
            self.assertEqual(tuple(bot.extensions), main.EXTENSIONS)
            self.assertEqual(
                {type(view).__name__ for view in bot.persistent_views},
                {"QuestionVoteView", "QuestionSuggestionManager"},
            )
            self.assertTrue(any(pattern.fullmatch("build-vote:1:2")
                                for pattern in bot._connection._view_store._dynamic_items))
        finally:
            await bot.close()

    async def test_vote_requires_same_guild_and_season(self):
        models = [database.BuildSeason, database.BuildEntry, database.BuildVote]
        now = datetime.datetime.now()
        with SqliteDatabase(":memory:") as conn, conn.bind_ctx(models):
            conn.create_tables(models)
            season = database.BuildSeason.create(
                guild_id="123", theme="Harbor", status="voting",
                submission_start=now, submission_end=now, voting_start=now, voting_end=now,
            )
            entry = database.BuildEntry.create(season=season, user_id="9", image_urls="[]")
            actor = MagicMock(spec=discord.Member, id=8)
            actor.guild.id = 456
            interaction = SimpleNamespace(guild=actor.guild, user=actor)
            self.assertEqual(await record_vote(interaction, season.id, entry.id), "Voting is not open.")
            self.assertEqual(database.BuildVote.select().count(), 0)
            actor.guild.id = 123
            self.assertEqual(await record_vote(interaction, season.id, entry.id), "Your vote has been recorded.")
            self.assertEqual(await record_vote(interaction, season.id, entry.id), "You already cast a vote this season.")

    def test_configured_admin_cannot_pass_sensitive_check(self):
        role = MagicMock()
        role.is_default.return_value = False
        member = MagicMock(spec=discord.Member)
        member.guild.id = 123
        member.guild_permissions.administrator = False
        member.roles = [role]
        member.guild.get_role.return_value = role
        with patch("utils.core_features.__guild.guild_config", return_value=SimpleNamespace(admin_role="99")):
            self.assertTrue(guild_administrator(member.guild, member))
            self.assertFalse(discord_administrator(member.guild, member))
            self.assertFalse(guild_administrator(SimpleNamespace(id=456), member))

    def test_dev_database_cannot_fall_back_to_legacy_settings(self):
        env = {
            "PORTALBOT_ENV": "development", "PORTALBOT_APPLICATION_ID": "123",
            "database_ip": "legacy", "database_port": "3306", "database_schema": "legacy",
            "database_username": "legacy", "database_password": "test",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(database.db, "init") as init:
            with self.assertRaises(RuntimeError):
                database.configure_database(application_id=123)
            init.assert_not_called()
