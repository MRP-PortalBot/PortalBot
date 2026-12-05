"""Bulk leveling reward definitions with preview and separately gated Discord creation."""
import asyncio
import csv
from colorsys import hsv_to_rgb
import io
import os
from pathlib import Path

DEFAULT_REWARDS_CSV = Path(__file__).with_name("minecraft-realm-portal-rewards.csv")
MAX_REWARDS = 80

import discord

from utils.database.core_levels import CoreLevels
from utils.minecraft.admin import ConfirmOperation
from .rewards import approved_reward_roles, safe_reward_role


def parse_rewards(text):
    try:
        rows = [row for row in csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
                if any(value.strip() for value in row)]
    except csv.Error as error:
        raise ValueError("Check the CSV quoting and columns.") from error
    if rows and [cell.strip().casefold() for cell in rows[0]] == ["role", "xp"]:
        rows.pop(0)
    if not 1 <= len(rows) <= MAX_REWARDS:
        raise ValueError(f"Enter 1–{MAX_REWARDS} rewards in role,xp format.")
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


reward_edit_locks = {}


def gradient_plan(plan):
    unique = {}
    for name, xp, role in sorted(plan, key=lambda row: (row[1], row[0].casefold(), row[2] or 0)):
        unique.setdefault(role if role is not None else name, (name, xp, role))
    return list(unique.values())


def rainbow_colors(plan):
    colors = {}
    ordered = gradient_plan(plan)
    for index, (name, _, role) in enumerate(ordered):
        hue = 0.78 * index / max(1, len(ordered) - 1)
        rgb = (round(channel * 255) for channel in hsv_to_rgb(hue, 0.8, 0.95))
        colors[role if role is not None else name] = discord.Color.from_rgb(*rgb)
    return colors


async def reapply_reward_colors(interaction, repo):
    guild = interaction.guild
    settings = await repo.earning_options(guild.id)
    if not settings.get("reward_rainbow"):
        return ""
    records = await repo.reward_bindings(guild.id)
    plan = [(row["role_name"] or str(row["role_id"]), row["xp"], row["role_id"]) for row in records]
    colors = rainbow_colors(plan)
    approved = approved_reward_roles(guild.id)
    if creation_approved(guild.id):
        approved.update(settings.get("created_reward_roles", ()))
    conflicts = await repo.delegated_reward_conflicts(guild.id)
    changed = skipped = 0
    for role_id, color in colors.items():
        role = guild.get_role(role_id)
        if (role_id not in approved or role_id in conflicts or not safe_reward_role(guild, role)
                or interaction.user.id != guild.owner_id and role >= interaction.user.top_role):
            skipped += 1
            continue
        if role.color != color:
            try:
                await role.edit(color=color, reason=f"PortalBot reward gradient by {interaction.user.id}")
            except discord.HTTPException:
                skipped += 1
            else:
                changed += 1
    return f" Rainbow updated {changed} roles; {skipped} roles were unavailable or unapproved."


def current_rewards_csv(guild, bindings):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["role", "xp"])
    seen = set()
    for row in bindings:
        if row["role_id"] in seen:
            continue
        seen.add(row["role_id"])
        role = guild.get_role(row["role_id"])
        writer.writerow([role.name if role else row["role_name"] or str(row["role_id"]), row["xp"]])
    return output.getvalue()


async def deletable_reward_roles(interaction, repo, unused, settings):
    guild = interaction.guild
    approved = approved_reward_roles(guild.id)
    if creation_approved(guild.id):
        approved.update(settings.get("created_reward_roles", ()))
    conflicts = await repo.reward_deletion_conflicts(guild.id)
    result = []
    for role_id in unused:
        role = guild.get_role(role_id)
        if (role_id in approved and role_id not in conflicts and safe_reward_role(guild, role)
                and (interaction.user.id == guild.owner_id or role < interaction.user.top_role)):
            result.append(role)
    return result


class RewardImportPreview(ConfirmOperation):
    def __init__(self, interaction, plan, apply, *, enabled, unused, deletable):
        super().__init__(interaction, self.apply)
        self.plan = gradient_plan(plan)
        self.colors = rainbow_colors(plan)
        self.save = apply
        self.use_rainbow = enabled
        self.hold = False
        self.unused = unused
        self.deletable = deletable
        self.delete_unused = False
        self.toggle_unused.disabled = not deletable
        self.rainbow.label = "Rainbow colors: On" if enabled else "Rainbow colors: Off"

    def embed(self):
        lines = []
        for name, xp, role in sorted(self.plan, key=lambda row: (row[1], row[0].casefold())):
            action = "Existing role" if role else "Create role"
            if self.use_rainbow:
                action += f" · `{self.colors[role if role is not None else name]}`"
            lines.append(f"{discord.utils.escape_markdown(name)} · {xp:,} XP · {action}")
        count = len(lines)
        shown = lines[:20]
        if count > len(shown):
            shown.append(f"Showing the first {len(shown)} of {count} roles. Download the full preview to review every row.")
        embed = discord.Embed(title="Review leveling rewards", description="\n".join(shown))
        if self.unused:
            display = ", ".join(discord.utils.escape_markdown(name) for _, name in self.unused)
            embed.add_field(name=f"Removed from reward list · {len(self.unused)}", value=display[:1000], inline=False)
            if self.delete_unused:
                route = ", ".join(discord.utils.escape_markdown(role.name) for role in self.deletable)
                embed.add_field(name=f"Delete from Discord · {len(self.deletable)}",
                                value=(route[:900] + "\nDeletion also removes these roles from members."), inline=False)
            else:
                embed.add_field(name="Unused Discord roles", value=f"Keep all · {len(self.deletable)} eligible for deletion", inline=False)
        if self.hold:
            embed.set_footer(text="Role creation awaits Beta approval for this guild.")
        return embed

    @discord.ui.button(label="Download full preview")
    async def download(self, interaction, button):
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["role", "xp", "action", "planned_color"])
        for name, xp, role in self.plan:
            color = self.colors[role if role is not None else name] if self.use_rainbow else ""
            safe_name = "'" + name if name.startswith(("=", "+", "-", "@")) else name
            writer.writerow([safe_name, xp, "Existing role" if role else "Create role", color])
        deletion_ids = {role.id for role in self.deletable} if self.delete_unused else set()
        for role_id, name in self.unused:
            safe_name = "'" + name if name.startswith(("=", "+", "-", "@")) else name
            writer.writerow([safe_name, "", "Delete Discord role" if role_id in deletion_ids else "Remove reward binding", ""])
        file = discord.File(io.BytesIO(output.getvalue().encode("utf-8")), "reward-import-preview.csv")
        try:
            await interaction.response.send_message(file=file, ephemeral=True)
        finally:
            file.close()

    async def apply(self, interaction):
        await self.save(interaction, self.use_rainbow, self.colors if self.use_rainbow else {}, self.delete_unused)

    @discord.ui.button(label="Unused Discord roles: Keep")
    async def toggle_unused(self, interaction, button):
        self.delete_unused = not self.delete_unused
        button.label = "Unused Discord roles: Delete approved" if self.delete_unused else "Unused Discord roles: Keep"
        button.style = discord.ButtonStyle.danger if self.delete_unused else discord.ButtonStyle.secondary
        await interaction.response.edit_message(embed=self.embed(), view=self,
                                                 allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Rainbow colors: Off")
    async def rainbow(self, interaction, button):
        self.use_rainbow = not self.use_rainbow
        button.label = "Rainbow colors: On" if self.use_rainbow else "Rainbow colors: Off"
        await interaction.response.edit_message(embed=self.embed(), view=self,
                                                 allowed_mentions=discord.AllowedMentions.none())


class RewardBulkModal(discord.ui.Modal, title="Import leveling rewards"):

    def __init__(self, parent, *, upload, current=None):
        super().__init__()
        self.parent = parent
        self.upload = upload
        if upload:
            self.source = discord.ui.FileUpload(min_values=1, max_values=1)
            self.add_item(discord.ui.Label(text="Rewards CSV", component=self.source,
                                           description=f"UTF-8 CSV with columns role,xp. Maximum {MAX_REWARDS} rewards."))
        else:
            self.source = discord.ui.TextInput(label="One role,xp pair per line", style=discord.TextStyle.paragraph,
                                               placeholder="Scout,100\nBuilder,450", max_length=4000, default=current)
            self.add_item(self.source)

    @staticmethod
    def plan(interaction, entries):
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
        except (UnicodeError, ValueError, TimeoutError, discord.HTTPException) as error:
            message = str(error) if isinstance(error, ValueError) and not isinstance(error, UnicodeError) else "The UTF-8 CSV could not be read."
            await interaction.edit_original_response(content=message)
            return
        await self.preview_entries(interaction, entries)

    @staticmethod
    async def preview_entries(interaction, entries):
        try:
            plan = RewardBulkModal.plan(interaction, entries)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        repo = CoreLevels(interaction.client.core_database)
        baseline = await repo.reward_bindings(interaction.guild_id)
        missing = any(role is None for _, _, role in plan)

        current_policy = await repo.earning_options(interaction.guild_id)
        previous_rainbow = bool(current_policy.get("reward_rainbow"))
        reused = {role for _, _, role in plan if role is not None}
        old = {row["role_id"]: row for row in baseline}
        unused = {role_id: (getattr(interaction.guild.get_role(role_id), "name", None)
                            or row["role_name"] or str(role_id))
                  for role_id, row in old.items() if role_id not in reused}
        deletable = await deletable_reward_roles(interaction, repo, unused, current_policy)

        async def apply(confirmed, rainbow, colors, delete_unused):
            await confirmed.response.defer()
            guild_id = confirmed.guild_id
            async with reward_edit_locks.setdefault(guild_id, asyncio.Lock()):
                if await repo.reward_bindings(guild_id) != baseline or RewardBulkModal.plan(confirmed, entries) != plan:
                    raise ValueError("Roles or reward bindings changed. Preview the list again.")
                if missing and not creation_approved(guild_id):
                    raise ValueError("Creating reward roles requires Beta approval for this guild.")
                current = await repo.earning_options(guild_id)
                if bool(current.get("reward_rainbow")) != previous_rainbow:
                    raise ValueError("Rainbow settings changed. Preview the list again.")
                to_delete = []
                if delete_unused:
                    to_delete = await deletable_reward_roles(confirmed, repo, unused, current)
                    if {role.id for role in to_delete} != {role.id for role in deletable}:
                        raise ValueError("Role deletion eligibility changed. Preview the list again.")
                resolved = []
                created_roles = []
                try:
                    for name, xp, role in plan:
                        if role is None:
                            created = await confirmed.guild.create_role(name=name, permissions=discord.Permissions.none(),
                                color=colors.get(name, discord.Color.default()), reason=f"PortalBot approved leveling CSV by {confirmed.user.id}")
                            role = created.id
                            created_roles.append(role)
                        rank_name = old.get(role, {}).get("role_name") or name
                        resolved.append((role, rank_name, xp))
                except discord.HTTPException:
                    await confirmed.edit_original_response(
                        content="Discord stopped role creation. Review the server roles, then upload again to reuse any roles already created.",
                        view=None)
                    return
                count = await repo.replace_reward_list(guild_id, confirmed.user.id, resolved, previous=baseline,
                                                       rainbow=rainbow, created_roles=created_roles)
                deleted = failed = 0
                for role in to_delete:
                    try:
                        await role.delete(reason=f"PortalBot confirmed unused leveling reward cleanup by {confirmed.user.id}")
                    except discord.HTTPException:
                        failed += 1
                    else:
                        deleted += 1
                deletion = f" Deleted {deleted} Discord roles; {failed} could not be deleted." if delete_unused else ""
                result = await reapply_reward_colors(confirmed, repo)
                await confirmed.edit_original_response(
                    content=f"Saved {count} reward bindings and removed {len(unused)} unused roles from the list.{deletion}{result}",
                    embed=None, view=None)

        held = missing and not creation_approved(interaction.guild_id)
        preview = RewardImportPreview(interaction, plan, apply, enabled=previous_rainbow,
                                     unused=list(unused.items()), deletable=deletable)
        embed = preview.embed()
        if held:
            preview.confirm.disabled = True
            preview.hold = True
            embed.set_footer(text="Role creation awaits Beta approval for this guild.")
        await interaction.edit_original_response(embed=embed,
            view=preview, allowed_mentions=discord.AllowedMentions.none())
