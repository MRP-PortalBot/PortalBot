"""Focused Phase 2 checks using a temporary, isolated schema."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import discord
from peewee import SqliteDatabase

from utils.admin.bot_management import __guild_settings as settings
from utils.core_features import __guild as guilds
from utils.core_features.__branding import resolve_branding
from utils.database.__database import BotData
from utils.database.__guild_models import (
    GuildBranding, GuildConfigAudit, GuildPreferences, GuildRoleGrant, PHASE2_MODELS,
)


class GuildConfigurationTests(unittest.TestCase):
    def setUp(self):
        connection = SqliteDatabase(":memory:")
        self.enterContext(connection)
        self.enterContext(connection.bind_ctx((BotData, *PHASE2_MODELS)))
        self.enterContext(patch.object(settings, "db", connection))
        connection.create_tables((BotData, *PHASE2_MODELS))
        self.guild = MagicMock(spec=discord.Guild, id=1, name="Beta")
        self.actor = MagicMock(spec=discord.Member, id=10)
        self.actor.guild = self.guild
        self.actor.guild_permissions = discord.Permissions(administrator=True)
        self.actor.roles = []
        self.context = SimpleNamespace(guild=self.guild, user=self.actor)
        BotData.create(server_id="1", server_name="Original", daily_question_enabled=False)
        BotData.create(server_id="2", server_name="Other")
        GuildPreferences.create(guild_id="1")

    def test_isolated_save_and_redacted_audit(self):
        settings.update_setting(self.context, "general", "server_name", "Beta community")
        self.assertEqual(guilds.guild_config(1).server_name, "Beta community")
        self.assertEqual(guilds.guild_config(2).server_name, "Other")
        row = GuildConfigAudit.get()
        self.assertEqual((row.guild_id, row.actor_id, row.property), ("1", "10", "server_name"))
        self.assertNotIn("Beta community", row.current)
        self.assertFalse(settings.update_setting(self.context, "general", "server_name", "Beta community"))
        self.assertEqual(GuildConfigAudit.select().count(), 1)

    def test_branding_independent_inheritance_and_reset(self):
        GuildBranding.create(guild_id="1", author_name="Guild", color=1, thumbnail="https://example.org/1.png")
        GuildBranding.create(guild_id="1", feature="build", color=2)
        GuildBranding.create(guild_id="2", author_name="Private")
        self.assertEqual(resolve_branding(1, "build", {"banner": "default"}), {
            "author_name": "Guild", "color": 2, "thumbnail": "https://example.org/1.png", "banner": "default",
        })
        self.assertTrue(settings.reset_feature_branding(self.context, "build"))
        self.assertEqual(resolve_branding(1, "build")["color"], 1)

    def test_new_and_legacy_defaults_and_toggle_retains_settings(self):
        self.assertFalse(guilds.module_enabled(1, "build"))
        self.assertTrue(guilds.module_enabled(2, "build"))
        settings.update_setting(self.context, "modules", "build", True)
        self.assertTrue(guilds.module_selected(1, "build"))
        self.assertFalse(guilds.module_enabled(1, "build"))
        settings.update_setting(self.context, "branding", "color", 2, feature="build")
        settings.update_setting(self.context, "modules", "build", False)
        self.assertFalse(guilds.module_enabled(1, "build"))
        settings.update_setting(self.context, "modules", "build", True)
        self.assertEqual(resolve_branding(1, "build")["color"], 2)

    def test_delegation_cannot_assign_administrator_or_edit_settings(self):
        self.actor.guild_permissions = discord.Permissions.none()
        role = MagicMock(spec=discord.Role, id=50, managed=False)
        role.is_default.return_value = False
        self.actor.roles = [role]
        GuildRoleGrant.create(guild_id="1", module="rules", role_id="50")
        GuildRoleGrant.create(guild_id="2", module="levels", role_id="50")
        self.assertFalse(guilds.feature_staff(self.guild, self.actor, "rules"))
        self.actor.guild_permissions = discord.Permissions(administrator=True)
        GuildPreferences.update(setup_step=6).where(GuildPreferences.guild_id == "1").execute()
        settings.update_setting(self.context, "modules", "rules", True)
        self.actor.guild_permissions = discord.Permissions.none()
        self.assertTrue(guilds.feature_staff(self.guild, self.actor, "rules"))
        self.assertFalse(guilds.feature_staff(self.guild, self.actor, "levels"))
        with self.assertRaises(PermissionError):
            settings.update_setting(self.context, "roles", "admin_role", "50")

    def test_wizard_resumes_and_validates_enabled_assignments(self):
        for step in range(1, 6):
            settings.update_setting(self.context, "setup", "setup_step", step)
        self.assertEqual(settings.preferences(1).setup_step, 5)
        settings.update_setting(self.context, "modules", "daily_questions", True)
        self.assertTrue(guilds.module_selected(1, "daily_questions"))
        self.assertFalse(guilds.module_enabled(1, "daily_questions"))
        with self.assertRaisesRegex(ValueError, "Daily questions"):
            settings.update_setting(self.context, "setup", "setup_step", 6)
        settings.update_setting(self.context, "modules", "daily_questions", False)
        settings.update_setting(self.context, "modules", "levels", True)
        self.assertFalse(guilds.module_enabled(1, "levels"))
        settings.update_setting(self.context, "setup", "setup_step", 6)
        self.assertEqual(settings.preferences(1).setup_step, 6)
        self.assertTrue(guilds.module_enabled(1, "levels"))
        self.assertIsNone(settings.preferences(2))
