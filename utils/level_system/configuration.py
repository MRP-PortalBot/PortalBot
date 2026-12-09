"""Core Beta controls for prospective leveling and reward definitions."""
import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS
from utils.database.core_levels import CoreLevels
from utils.minecraft.admin import AdminForm, ConfirmOperation, ScopedAdminView


class LevelingOptions(ScopedAdminView):
    def __init__(self, interaction, settings):
        super().__init__(interaction)
        self.repository = CoreLevels(interaction.client.core_database)
        self.settings = settings
        self.roles.default_values = [role for identifier in settings.get("excluded_roles", ())
                                     if (role := interaction.guild.get_role(int(identifier))) is not None][:25]
        self.announcements.label = "Pause level-up announcements" if settings["announce"] else "Enable level-up announcements"

    @discord.ui.button(label="XP amounts and cooldown")
    async def amounts(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Future XP awards", [
            ("Minimum XP", True, str(self.settings["minimum"])),
            ("Maximum XP", True, str(self.settings["maximum"])),
            ("Cooldown seconds", True, str(self.settings["cooldown_seconds"])),
        ], self.save_amounts))

    async def save_amounts(self, interaction, lower, upper, wait):
        try:
            lower, upper, wait = map(int, (lower, upper, wait))
        except ValueError:
            raise ValueError("Enter whole numbers for XP and cooldown seconds.") from None
        if not 0 <= lower <= upper <= 3000000 or not 0 <= wait <= 1000000:
            raise ValueError("XP must be 0–3,000,000, with minimum at or below maximum. Cooldown must be 0–1,000,000 seconds.")
        await self.review(interaction, f"Activate {lower}–{upper} XP per eligible message with a {wait}s cooldown?",
                          minimum=lower, maximum=upper, cooldown_seconds=wait)

    @discord.ui.select(cls=discord.ui.RoleSelect, min_values=0, max_values=25,
                       placeholder="Choose excluded roles", row=1)
    async def roles(self, interaction, select):
        identifiers = sorted({str(role.id) for role in select.values
                              if interaction.guild.get_role(role.id) and not role.is_default()})
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.review(interaction, f"Exclude the {len(identifiers)} selected roles from future XP?",
                          excluded_roles=identifiers)

    @discord.ui.button(label="Level-up announcements")
    async def announcements(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = BETA_TEST_CHANNELS[self.guild_id]
        enabled = not self.settings["announce"]
        await self.review(interaction, f'{"Enable" if enabled else "Pause"} notices in <#{channel}>?',
                          announce=enabled, announcement_channel=channel)

    async def review(self, interaction, message, **changes):
        async def activate(confirmed):
            await confirmed.response.defer()
            if await self.repository.earning_options(self.guild_id) != self.settings:
                raise ValueError("Leveling settings changed. Reopen the review.")
            await self.repository.update_earning(self.guild_id, self.actor, **changes)
            await confirmed.edit_original_response(content="Leveling settings applied to future activity.", view=None)

        await interaction.edit_original_response(content=message, view=ConfirmOperation(interaction, activate),
                                                 allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Paste reward list", row=4)
    async def paste_rewards(self, interaction, button):
        import io
        from .bulk_rewards import RewardBulkModal, current_rewards_csv

        bindings = await self.repository.reward_bindings(self.guild_id)
        text = current_rewards_csv(interaction.guild, bindings)
        if len(text.encode("utf-16-le")) // 2 > 4000:
            file = discord.File(io.BytesIO(text.encode("utf-8")), "current-reward-roles.csv")
            try:
                await interaction.response.send_message(
                    "The current list is too long for the paste field. Edit this CSV and use Upload rewards CSV.",
                    file=file, ephemeral=True,
                )
            finally:
                file.close()
            return
        await interaction.response.send_modal(RewardBulkModal(self, upload=False, current=text))

    @discord.ui.button(label="Upload rewards CSV", row=4)
    async def upload_rewards(self, interaction, button):
        from .bulk_rewards import RewardBulkModal

        await interaction.response.send_modal(RewardBulkModal(self, upload=True))

    @discord.ui.button(label="Download default CSV", row=4)
    async def download_template(self, interaction, button):
        from .bulk_rewards import DEFAULT_REWARDS_CSV

        file = discord.File(DEFAULT_REWARDS_CSV)
        try:
            await interaction.response.send_message(
                "Minecraft Realm Portal’s 80 default reward roles. Edit the role and XP columns, then use Upload rewards CSV.",
                file=file, ephemeral=True,
            )
        finally:
            file.close()

    @discord.ui.button(label="Use default list", row=4)
    async def use_default_rewards(self, interaction, button):
        from .bulk_rewards import DEFAULT_REWARDS_CSV, RewardBulkModal, parse_rewards

        await interaction.response.defer(ephemeral=True, thinking=True)
        entries = parse_rewards(DEFAULT_REWARDS_CSV.read_text(encoding="utf-8"))
        await RewardBulkModal.preview_entries(interaction, entries)

    @discord.ui.button(label="Auto rainbow colors", row=4)
    async def rainbow(self, interaction, button):
        from .bulk_rewards import reapply_reward_colors, reward_edit_locks
        import asyncio

        await interaction.response.defer(ephemeral=True, thinking=True)
        current = await self.repository.earning_options(self.guild_id)
        enabled = not current.get("reward_rainbow", False)

        async def apply(confirmed):
            await confirmed.response.defer()
            async with reward_edit_locks.setdefault(self.guild_id, asyncio.Lock()):
                latest = await self.repository.earning_options(self.guild_id)
                if bool(latest.get("reward_rainbow")) == enabled:
                    raise ValueError("The rainbow setting changed. Reopen the settings.")
                await self.repository.update_earning(self.guild_id, self.actor, reward_rainbow=enabled)
                result = await reapply_reward_colors(confirmed, self.repository)
            await confirmed.edit_original_response(content=f"Auto rainbow {'enabled' if enabled else 'paused'}.{result}", view=None)

        action = "Enable automatic rainbow and recolor approved reward roles now?" if enabled else "Pause automatic rainbow colors?"
        await interaction.edit_original_response(content=action, view=ConfirmOperation(interaction, apply))

    async def save_reward(self, interaction, *args, **kwargs):
        from .bulk_rewards import reapply_reward_colors, reward_edit_locks
        import asyncio

        async with reward_edit_locks.setdefault(self.guild_id, asyncio.Lock()):
            await self.repository.update_reward_binding(self.guild_id, self.actor, *args, **kwargs)
            return await reapply_reward_colors(interaction, self.repository)

    @discord.ui.button(label="Current reward roles")
    async def rewards(self, interaction, button):
        from utils.minecraft.admin import PagedSelection

        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await self.repository.reward_bindings(self.guild_id)
        if not rows:
            await interaction.edit_original_response(content="No reward bindings are stored. Use Add reward binding.")
            return
        async def select(chosen, row):
            async def save(submitted, threshold, name, operation):
                if operation not in {"edit", "remove"}:
                    raise ValueError("Choose edit or remove.")
                async def confirm(confirmed):
                    await confirmed.response.defer()
                    result = await self.save_reward(confirmed, row["role_id"],
                                                                int(threshold), name, previous=row, remove=operation=="remove")
                    await confirmed.edit_original_response(content=f"Reward definition updated.{result}", view=None)
                await submitted.edit_original_response(content="Confirm the reward definition change?",
                                                       view=ConfirmOperation(submitted, confirm))
            await chosen.response.send_modal(AdminForm(self, "Edit reward definition", [
                ("Reward level", True, str(row["threshold"])), ("Rank name", True, row["role_name"] or "Rank"),
                ("edit or remove", True, "edit"),
            ], save))
        entries = [(f'{row["xp"]:,} XP · {row["role_name"] or "Reward"}', row) for row in rows]
        await interaction.edit_original_response(content="Current reward roles and XP thresholds. Select a role to edit or remove its binding.",
                                                 view=PagedSelection(interaction, entries, select))

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Add reward binding for a role", row=2)
    async def add_reward(self, interaction, select):
        from utils.profile.__community_card import safe_role

        role = interaction.guild.get_role(select.values[0].id)
        if role is None or not safe_role(interaction.guild, role) or role >= interaction.guild.me.top_role or (
                interaction.user.id != interaction.guild.owner_id and role >= interaction.user.top_role):
            await interaction.response.send_message("Choose a regular role below your role and PortalBot's role.", ephemeral=True)
            return
        async def save(submitted, threshold, name):
            level = int(threshold)
            async def confirm(confirmed):
                await confirmed.response.defer()
                result = await self.save_reward(confirmed, role.id, level, name)
                await confirmed.edit_original_response(content=f"Reward definition saved.{result}", view=None)
            await submitted.edit_original_response(content=f"Add reward definition for level {level}?",
                                                   view=ConfirmOperation(submitted, confirm))
        await interaction.response.send_modal(AdminForm(self, "New reward definition", [
            ("Reward level", True, None), ("Rank name", True, role.name[:100]),
        ], save))

    @discord.ui.button(label="Reward delivery", row=3)
    async def reward_delivery(self, interaction, button):
        from .rewards import approved_reward_roles

        await interaction.response.defer(ephemeral=True, thinking=True)
        enabled = not self.settings.get("reward_delivery", False)
        if enabled and not approved_reward_roles(self.guild_id):
            await interaction.edit_original_response(content="Reward delivery is held. No Beta reward roles are approved for this server.")
            return
        await self.review(interaction, ("Enable approved reward delivery on future level-ups and configured audits?"
                                        if enabled else "Pause automatic Discord role changes?"),
                          reward_delivery=enabled)

    @discord.ui.button(label="Preview reconciliation", row=3)
    async def reconcile(self, interaction, button):
        from .rewards import LevelRewards

        await interaction.response.defer(ephemeral=True, thinking=True)
        service = await LevelRewards.for_guild(interaction.client.core_database, interaction.guild)
        if service is None:
            await interaction.edit_original_response(content="Reward delivery is paused or approved assignable roles are unavailable.")
            return
        count, _ = await service.reconcile()
        if not count:
            await interaction.edit_original_response(content="No current members need role changes.")
            return

        async def apply(confirmed):
            await confirmed.response.defer()
            current = await LevelRewards.for_guild(confirmed.client.core_database, confirmed.guild)
            if current is None:
                raise ValueError("Reward delivery is no longer available.")
            changed, failures = await current.reconcile(apply=True)
            await confirmed.edit_original_response(content=f"Reconciled {changed} members; {failures} were blocked by Discord.", view=None)

        await interaction.edit_original_response(content=f"{count} members need a change to approved reward roles.",
                                                 view=ConfirmOperation(interaction, apply))
