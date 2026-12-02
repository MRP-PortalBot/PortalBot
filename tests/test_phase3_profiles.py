import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from peewee import IntegrityError, SqliteDatabase

from utils.database.__database import PortalbotProfile
from utils.database.__guild_models import GuildConfigAudit
from utils.database.__profile_models import (
    PHASE3_MODELS, GuildProfile, MinecraftConflict, MinecraftHistory, ProfileMembership, VerifiedMinecraft,
    utc_now,
)
from utils.profile import __profile_service as service


def member(user_id, guild_id, nickname=None):
    return SimpleNamespace(
        id=user_id, guild=SimpleNamespace(id=guild_id), nick=nickname, global_name="Player", name="player",
    )


class Phase3Profiles(unittest.TestCase):
    def setUp(self):
        db = SqliteDatabase(":memory:", pragmas={"foreign_keys": 1})
        models = (PortalbotProfile, GuildConfigAudit, *PHASE3_MODELS)
        self.enterContext(db.bind_ctx(models))
        self.enterContext(db.connection_context())
        self.enterContext(patch.object(service, "db", db))
        db.create_tables(models)

    def test_guild_membership_and_identity_are_independent(self):
        player, one = service.refresh_member(member(10, 20, "First server"))
        second_player, two = service.refresh_member(member(10, 30))
        self.assertEqual(player.entryid, second_player.entryid)
        with self.assertRaises(IntegrityError):
            PortalbotProfile.create(DiscordLongID="10", DiscordName="Duplicate")
        service.leave_member(20, 10)
        service.leave_member(20, 10)
        self.assertFalse(GuildProfile.get_by_id(one.id).active)
        self.assertTrue(GuildProfile.get_by_id(two.id).active)
        updated_member = member(10, 20, "New nickname")
        updated_member.global_name = "New name"
        service.sync_global_name(updated_member)
        updated_player, rejoined = service.refresh_member(updated_member)
        self.assertEqual((updated_player.DiscordName, rejoined.nickname), ("New name", "New nickname"))
        self.assertEqual(one.id, rejoined.id)
        self.assertEqual(ProfileMembership.select().where(ProfileMembership.profile == one).count(), 3)

    def test_account_conflict_and_stale_replacement_preserve_ownership(self):
        one, _ = service.refresh_member(member(11, 20))
        two, _ = service.refresh_member(member(12, 20))
        service.set_manual(one, "My Tag", None)
        version = service.association_version(one)
        self.assertTrue(service._record_authenticated_xbox(one, "100", "Trusted", version))
        with self.assertRaises(IntegrityError):
            VerifiedMinecraft.create(player=two, xuid="100", gamertag="Duplicate")
        with self.assertRaises(IntegrityError):
            VerifiedMinecraft.create(player=one, xuid="200", gamertag="Duplicate")
        self.assertFalse(service._record_authenticated_xbox(two, "100", "Trusted", None))
        case = MinecraftConflict.get()
        self.assertEqual(case.incumbent_id, one.entryid)
        self.assertIn("still", service.review_conflict(case.id, 5, "Voluntarily unlinked", "case-1"))
        self.assertFalse(service._record_authenticated_xbox(one, "200", "New", version))
        current = service.association_version(one)
        self.assertFalse(service.unlink(one, version).endswith("unlinked."))
        self.assertIn("fresh verification", service.set_manual(one, "Changed", current))
        self.assertTrue(service._record_authenticated_xbox(one, "200", "New", current))
        self.assertEqual(service.association(one), ("New", True))
        self.assertEqual(service.unlink(one, service.association_version(one)), "Minecraft account unlinked.")
        self.assertEqual(service.association(PortalbotProfile.get_by_id(one.entryid)), ("", False))
        self.assertEqual(MinecraftHistory.select().where(MinecraftHistory.player == one).count(), 6)

    def test_reset_and_restore_are_scoped_and_audited(self):
        player, one = service.refresh_member(member(10, 20))
        _, two = service.refresh_member(member(10, 30))
        service.set_manual(player, "Manual", None)
        service.change_community(one, 99, "edit", community="First")
        service.change_community(two, 99, "edit", community="Second")
        self.assertIn("changed", service.change_community(one, 99, "reset", community="Old"))
        service.change_community(one, 99, "reset", community="First")
        reset = GuildProfile.get_by_id(one.id)
        self.assertEqual(reset.community, "")
        self.assertEqual(GuildProfile.get_by_id(two.id).community, "Second")
        self.assertEqual(PortalbotProfile.get_by_id(player.entryid).XBOX, "Manual")
        self.assertEqual(GuildConfigAudit.select().where(GuildConfigAudit.property == "community.reset").count(), 1)
        service.change_community(one, 99, "restore", expected_reset=reset.reset_at)
        self.assertEqual(GuildProfile.get_by_id(one.id).community, "First")
        service.change_community(one, 99, "reset", community="First")
        expired = utc_now() - timedelta(days=8)
        GuildProfile.update(reset_at=expired).where(GuildProfile.id == one.id).execute()
        self.assertIn("seven-day", service.change_community(one, 99, "restore", expected_reset=expired))
