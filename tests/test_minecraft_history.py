"""Regression checks for historical Realm activity and Beta command scoping."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
import unittest

import discord

from utils.admin.bot_management.__bm_commands import setup
from utils.admin.bot_management.__bm_views import CoreGuildConfigPanel
from utils.admin.bot_management.configuration_wizard import Dashboard, MODULES, ModuleOverview
from utils.database.core_configuration import BETA_GUILD, COASTAL_BETA_GUILD, BETA_MINECRAFT_CHANNELS, GuildConfig
from utils.database.core_minecraft import CoreMinecraft
from utils.minecraft.activity_credit import credited_totals
from utils.minecraft.commands import reconcile_activity
from utils.minecraft.daily_timeline import aggregate, render


class MinecraftTests(unittest.IsolatedAsyncioTestCase):
    async def test_beta_registration(self):
        client = discord.Client(intents=discord.Intents.none())
        tree = discord.app_commands.CommandTree(client)
        await setup(SimpleNamespace(core_database=True, tree=tree))
        guild = discord.Object(id=BETA_GUILD)
        configure = tree.get_command("configure", guild=guild)
        self.assertIsInstance(configure, discord.app_commands.Command)
        self.assertEqual(configure.parameters, [])
        minecraft = tree.get_command("minecraft", guild=guild)
        self.assertEqual({command.name for command in minecraft.commands}, {"status", "players", "timeline", "leaderboard", "panel", "refresh"})
        coastal = discord.Object(id=COASTAL_BETA_GUILD)
        self.assertEqual(tree.get_command("configure", guild=coastal).parameters, [])
        actor = SimpleNamespace(user=SimpleNamespace(id=23))
        for guild_id, is_mrp in ((BETA_GUILD, True), (COASTAL_BETA_GUILD, False)):
            dashboard = Dashboard(actor, GuildConfig(guild_id, "UTC", 6, None, frozenset(), is_mrp), {}, {})
            self.assertEqual({item.label for item in dashboard.children},
                             {label for key, (label, _, _) in MODULES.items() if key != "website" and (key != "mrp" or is_mrp)})
            overview = ModuleOverview(dashboard, "minecraft")
            self.assertEqual({item.label for item in overview.children}, {"Wizard", "Manage Settings", "Back to modules"})
        self.assertIsNone(tree.get_command("mrp", guild=coastal))
        self.assertEqual(BETA_MINECRAFT_CHANNELS[COASTAL_BETA_GUILD], 1578497285409480907)
        for registered in (minecraft, tree.get_command("configure", guild=coastal)):
            self.assertEqual(registered.to_dict(tree)["name"], registered.name)
        self.assertIsNone(tree.get_command("minecraft"))
        self.assertEqual(discord.__version__, "2.7.1")

    async def test_coastal_uses_the_existing_full_core_panel(self):
        config = GuildConfig(COASTAL_BETA_GUILD, "America/Chicago", 0, None, frozenset({"minecraft"}), False)
        interaction = SimpleNamespace(
            guild=SimpleNamespace(name="Coastal Craft", id=COASTAL_BETA_GUILD),
            user=SimpleNamespace(id=23, guild_permissions=discord.Permissions(administrator=True)),
            guild_id=COASTAL_BETA_GUILD,
            edit_original_response=None,
        )
        panel = CoreGuildConfigPanel(interaction, None, config, {}, "Modules", True, field="minecraft")
        self.assertEqual(tuple(option.value for option in panel.children[0].options), CoreGuildConfigPanel.sections)
        self.assertTrue(next(option.default for option in panel.children[1].options if option.value == "minecraft"))
        self.assertIn("Disable", [getattr(item, "label", None) for item in panel.children])
        self.assertTrue(await panel.interaction_check(interaction))
        self.assertFalse(config.module_enabled("profile"))

    def test_module_is_opt_in_and_guild_scoped(self):
        self.assertFalse(GuildConfig(BETA_GUILD, "UTC", 6, None, frozenset(), False).module_enabled("minecraft"))
        self.assertEqual(CoreMinecraft(None, COASTAL_BETA_GUILD).guild_id, COASTAL_BETA_GUILD)
        with self.assertRaises(PermissionError):
            CoreMinecraft(None, BETA_GUILD + 1)

    def test_combined_realms_and_outage_gaps(self):
        current = datetime(2026, 12, 4, 12)

        def stamp(seconds):
            return current + timedelta(seconds=seconds)

        intervals = [
            dict(connection_id=10, xuid=42, started_at=current, ended_at=stamp(60)),
            dict(connection_id=11, xuid=42, started_at=stamp(30), ended_at=stamp(90)),
        ]
        samples = [
            dict(connection_id=10, observed_at=current, online_xuids='["42"]'),
            dict(connection_id=10, observed_at=stamp(30), online_xuids='[]'),
            dict(connection_id=12, observed_at=current, online_xuids='["43"]'),
            dict(connection_id=12, observed_at=stamp(300), online_xuids='["43"]'),
            dict(connection_id=15, observed_at=current, online_xuids='["44"]'),
            dict(connection_id=15, observed_at=stamp(15), online_xuids='{"outcome":"incomplete","online":["44"]}'),
            dict(connection_id=15, observed_at=stamp(30), online_xuids='["44"]'),
        ]
        activity = reconcile_activity(intervals, samples)
        self.assertEqual(credited_totals(activity), {"42": 60})
        day = date(2026, 12, 4)
        groups, _, seconds = aggregate(activity, day)
        self.assertEqual(seconds, 60)
        png = render(day, groups, {"42": "Player"}, community_title="Beta")
        self.assertTrue(png.startswith(b"\x89PNG"))


    async def test_collection_counts_only_explicitly_online_players(self):
        from unittest.mock import patch
        from datetime import timezone

        class Store:
            async def transaction(self, operation):
                return operation(object())

        inputs = [(True, False), (True, None)]
        for flags in inputs:
            with patch("utils.database.core_minecraft.rows", side_effect=[
                    [{"id": 1}], [], [], [], [], [],
            ]) as execute:
                players = [SimpleNamespace(xuid=str(index), online=online, name=None)
                           for index, online in enumerate(flags, 100)]
                repo = CoreMinecraft(Store(), COASTAL_BETA_GUILD)
                await repo.collection_result({"id": 1, "auth_ref": "test"}, "success",
                                             datetime(2026, 12, 4, tzinfo=timezone.utc), players)
                args = [call.args[2] for call in execute.call_args_list if "INSERT IGNORE INTO realm_presence" in call.args[1]]
                self.assertEqual(len(args), 1)
                import json
                expected = ["100"] if flags[-1] is False else {"outcome": "incomplete", "online": ["100"]}
                self.assertEqual(json.loads(args[0][-1]), expected)
