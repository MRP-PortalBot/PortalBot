"""Bulk leveling reward definitions with preview and separately gated Discord creation."""
import asyncio
import csv
import io
import os

import discord

from utils.database.core_levels import CoreLevels
from utils.minecraft.admin import ConfirmOperation
from .rewards import safe_reward_role


def parse_rewards(text):
    try:
        rows = [row for row in csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
                if any(value.strip() for value in row)]
    except csv.Error as error:
        raise ValueError("Check the CSV quoting and columns.") from error
    if rows and [cell.strip().casefold() for cell in rows[0]] == ["role", "xp"]:
        rows.pop(0)
    if not 1 <= len(rows) <= 25:
        raise ValueError("Enter 1–25 rewards in role,xp format.")
    entries = []
    names = set()
    for number, row in enumerate(rows, 1):
        if len(row) != 2:
            raise ValueError(f"Row {number} needs a role name and XP.")
        name, value = [cell.strip() for cell in row]
        if not 1 <= len(name) <= 100 or not name.isprintable() or not value.isascii() or not value.isdecimal() or len(value) > 10:
            raise ValueError(f"Row {number} needs a printable role name and whole-number XP.")
        xp = int(value)
        if not 1 <= xp < 2**31 or name.casefold() in names:
            raise ValueError(f"Row {number} has invalid XP or repeats a role name.")
        names.add(name.casefold())
        entries.append((name, xp))
    return entries


def creation_approved(guild_id):
    return str(guild_id) in {value.strip() for value in os.getenv("PORTALBOT_BETA_LEVEL_ROLE_CREATION_GUILDS", "").split(",")}


class RewardBulkModal(discord.ui.Modal, title="Import leveling rewards"):
    locks = {}

    def __init__(self, parent, *, upload):
        super().__init__()
        self.parent = parent
        self.upload = upload
        if upload:
            self.source = discord.ui.FileUpload(min_values=1, max_values=1)
            self.add_item(discord.ui.Label(text="Rewards CSV", component=self.source,
                                           description="UTF-8 CSV with columns role,xp. Maximum 25 rewards."))
        else:
            self.source = discord.ui.TextInput(label="One role,xp pair per line", style=discord.TextStyle.paragraph,
                                               placeholder="Scout,100\nBuilder,450", max_length=4000)
            self.add_item(self.source)

    def plan(self, interaction, entries):
        guild = interaction.guild
        if not guild.me or not guild.me.guild_permissions.manage_roles:
            raise ValueError("PortalBot needs Manage Roles to validate reward roles.")
        result = []
        for name, xp in entries:
            matches = [role for role in guild.roles if role.name.casefold() == name.casefold()]
            if len(matches) > 1:
                raise ValueError(f"{name} matches more than one Discord role. Rename the duplicate roles first.")
            role = matches[0] if matches else None
            if role and (not safe_reward_role(guild, role) or (
                    interaction.user.id != guild.owner_id and role >= interaction.user.top_role)):
                raise ValueError(f"{name} is outside the assignable reward role hierarchy.")
            result.append((name, xp, role.id if role else None))
        return result

    async def on_submit(self, interaction):
        if not await self.parent.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.upload:
                attachment = self.source.values[0]
                if not attachment.filename.lower().endswith(".csv") or not 0 < attachment.size <= 32768:
                    raise ValueError("Upload a CSV file no larger than 32 KB.")
                async with asyncio.timeout(8):
                    text = (await attachment.read()).decode("utf-8-sig")
            else:
                text = self.source.value
            entries = parse_rewards(text)
            plan = self.plan(interaction, entries)
        except (UnicodeError, ValueError, TimeoutError, discord.HTTPException) as error:
            message = str(error) if isinstance(error, ValueError) and not isinstance(error, UnicodeError) else "The UTF-8 CSV could not be read."
            await interaction.edit_original_response(content=message)
            return
        repo = CoreLevels(interaction.client.core_database)
        baseline = await repo.reward_bindings(interaction.guild_id)
        missing = any(role is None for _, _, role in plan)

        async def apply(confirmed):
            await confirmed.response.defer()
            guild_id = confirmed.guild_id
            async with self.locks.setdefault(guild_id, asyncio.Lock()):
                if await repo.reward_bindings(guild_id) != baseline or self.plan(confirmed, entries) != plan:
                    raise ValueError("Roles or reward bindings changed. Preview the list again.")
                if missing and not creation_approved(guild_id):
                    raise ValueError("Creating reward roles requires Beta approval for this guild.")
                resolved = []
                try:
                    for name, xp, role in plan:
                        if role is None:
                            created = await confirmed.guild.create_role(name=name, permissions=discord.Permissions.none(),
                                reason=f"PortalBot approved leveling CSV by {confirmed.user.id}")
                            role = created.id
                        resolved.append((role, name, xp))
                except discord.HTTPException:
                    await confirmed.edit_original_response(
                        content="Discord stopped role creation. Review the server roles, then upload again to reuse any roles already created.",
                        view=None)
                    return
                count = await repo.add_reward_batch(guild_id, confirmed.user.id, resolved)
                await confirmed.edit_original_response(
                    content=f"Saved {count} reward bindings. Role assignment requires separate delivery approval.", view=None)

        description = "\n".join(f"{discord.utils.escape_markdown(name)} · {xp:,} XP · {'Existing role' if role else 'Create role'}"
                                 for name, xp, role in plan)
        held = missing and not creation_approved(interaction.guild_id)
        embed = discord.Embed(title="Review leveling rewards", description=description[:4096])
        if held:
            embed.set_footer(text="Role creation awaits Beta approval for this guild.")
        await interaction.edit_original_response(embed=embed,
            view=None if held else ConfirmOperation(interaction, apply), allowed_mentions=discord.AllowedMentions.none())
