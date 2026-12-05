"""Explicitly approved, confirmed and bounded Core Beta Tatsu import."""
import asyncio
import os

from tatsu.wrapper import ApiWrapper

from utils.database.core_configuration import BETA_GUILD, CoreConfiguration
from utils.database.core_levels import CoreLevels
from utils.database.core_mrp import CoreMRP
from utils.minecraft.admin import ConfirmOperation


class CoreTatsuImport:
    running = asyncio.Lock()

    def __init__(self, interaction):
        self.guild_id, self.actor = interaction.guild_id, interaction.user.id
        self.database = interaction.client.core_database

    async def eligible(self, interaction):
        return (interaction.guild_id == self.guild_id == BETA_GUILD and interaction.user.id == self.actor
                and interaction.permissions.administrator
                and await CoreConfiguration(self.database).permit_tier(self.actor) >= 3
                and await CoreMRP(self.database).owns_binding(self.guild_id)
                and await interaction.client.core_module_enabled(self.guild_id, "levels"))

    def configured(self):
        return os.getenv("PORTALBOT_BETA_TATSU_IMPORT") == "1" and bool(os.getenv("tatsu_api_key"))

    async def open(self, interaction):
        if not await self.eligible(interaction):
            await interaction.response.send_message("MRP Discord Administrator and platform P3+ access are required.", ephemeral=True)
        elif not self.configured():
            await interaction.response.send_message(
                "Tatsu import is held until the Beta Tatsu credential and opt-in are approved.", ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "Import Tatsu XP for current eligible MRP members? This preserves current XP and records import history.",
                view=ConfirmOperation(interaction, self.apply), ephemeral=True,
            )

    async def apply(self, interaction):
        await interaction.response.defer()
        if not self.configured() or not await self.eligible(interaction):
            await interaction.edit_original_response(content="Tatsu import is no longer authorized.", view=None)
            return
        if self.running.locked():
            await interaction.edit_original_response(content="A Tatsu import is already running.", view=None)
            return
        async with self.running:
            api = ApiWrapper(os.environ["tatsu_api_key"])
            repository = CoreLevels(self.database)
            imported = skipped = unavailable = 0
            for member in interaction.guild.members:
                if member.bot:
                    continue
                if not self.configured() or not await self.eligible(interaction):
                    await interaction.edit_original_response(content=f"Import stopped after permission changed. Updated {imported}.", view=None)
                    return
                try:
                    async with asyncio.timeout(10):
                        result = await api.get_member_ranking(self.guild_id, member.id)
                    score = int(result.score)
                    if not 0 <= score < 2**31:
                        raise ValueError("Tatsu score is out of range.")
                except Exception:
                    unavailable += 1
                else:
                    changed = await repository.import_tatsu_score(self.guild_id, self.actor, member.id,
                                                                  member.display_name, score)
                    imported += changed
                    skipped += not changed
                await asyncio.sleep(1.2)
            await interaction.edit_original_response(
                content=f"Tatsu import · {imported} updated, {skipped} unchanged, {unavailable} unavailable.", view=None,
            )

