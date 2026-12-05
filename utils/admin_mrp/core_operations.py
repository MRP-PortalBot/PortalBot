"""Approved Beta MRP provisioning and monthly owner reminders."""
from datetime import datetime
import logging
import os
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

from utils.database.core_configuration import BETA_GUILD, CoreConfiguration
from utils.database.core_mrp import CoreMRP
from utils.minecraft.admin import ConfirmOperation, PagedSelection

log = logging.getLogger(__name__)


def approved_category(guild):
    value = os.getenv("PORTALBOT_BETA_MRP_PROVISION_CATEGORY", "")
    if (guild.id != BETA_GUILD or os.getenv("PORTALBOT_BETA_MRP_OPERATOR_PROVISION") != "1"
            or not value.isdecimal() or not guild.me or not guild.me.guild_permissions.manage_roles):
        return None
    category = guild.get_channel(int(value))
    if isinstance(category, discord.CategoryChannel) and category.permissions_for(guild.me).manage_channels:
        return category
    return None


async def staff(interaction):
    core = interaction.client.core_database
    return (interaction.guild_id == BETA_GUILD and interaction.permissions.administrator
            and await CoreConfiguration(core).permit_tier(interaction.user.id) >= 3
            and await interaction.client.core_module_enabled(BETA_GUILD, "realm_profiles")
            and await CoreMRP(core).owns_binding(BETA_GUILD))


class ProvisionConfirm(ConfirmOperation):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor) and await staff(interaction):
            return True
        await interaction.response.send_message("MRP provisioning requires Administrator and P3+.", ephemeral=True)
        return False


class ProvisionSelection(PagedSelection):
    interaction_check = ProvisionConfirm.interaction_check


async def open_provision(interaction):
    if not await staff(interaction):
        await interaction.response.send_message("MRP provisioning requires Administrator and P3+.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    category = approved_category(interaction.guild)
    if category is None:
        await interaction.edit_original_response(content="Provisioning awaits an approved Beta category and explicit operator-role creation approval.")
        return
    repo = CoreMRP(interaction.client.core_database)
    candidates = await repo.applications(BETA_GUILD)
    entries = [(row["name"], row) for row in candidates if row["status"] in {"approved", "accepted"}
               and row["applicant_id"] and row["listing_id"] is None]
    if not entries:
        await interaction.edit_original_response(content="There are no approved applications awaiting provisioning.")
        return

    async def select(selected, candidate):
        identifier = candidate["id"]

        async def confirm(confirmed):
            await confirmed.response.defer()
            current = approved_category(confirmed.guild)
            if current is None or current.id != category.id:
                raise ValueError("The approved category changed. Reopen provisioning.")
            role = channel = None
            reason = f"PortalBot Beta approved Realm application {identifier}"
            try:
                owner = await confirmed.guild.fetch_member(candidate["applicant_id"])
                bot = confirmed.guild.me
                if owner.bot or owner == confirmed.guild.owner or owner.top_role >= bot.top_role:
                    raise ValueError("The applicant is outside PortalBot's assignable role hierarchy.")
                application = await repo.provision(BETA_GUILD, confirmed.user.id, identifier,
                                                  expected_applicant=owner.id)
                role = await confirmed.guild.create_role(
                    name=f'{application["name"][:97]} OP', permissions=discord.Permissions.none(),
                    color=discord.Color.blue(), mentionable=True, reason=reason,
                )
                if role >= bot.top_role or role.managed or role.permissions.value:
                    raise ValueError("Discord returned an operator role that cannot be safely assigned.")
                channel = await current.create_text_channel(
                    f'realm-{identifier}', topic=application["name"],
                    overwrites={
                        confirmed.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                        role: discord.PermissionOverwrite(
                            view_channel=True, send_messages=True, read_message_history=True,
                            manage_channels=True, manage_webhooks=True, manage_messages=True,
                        ),
                        bot: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                         read_message_history=True, manage_channels=True),
                    },
                    reason=reason,
                )
                await owner.add_roles(role, reason=reason)
                await repo.provision(BETA_GUILD, confirmed.user.id, identifier, channel_id=channel.id, role_id=role.id,
                                     expected_applicant=owner.id)
            except (discord.HTTPException, ValueError, PermissionError) as error:
                log.exception("Beta Realm application %s needs reconciliation (role=%s, channel=%s)",
                              identifier, getattr(role, "id", None), getattr(channel, "id", None))
                notice = str(error) if isinstance(error, (ValueError, PermissionError)) and role is None else (
                    "Discord could not confirm provisioning. Check the Beta audit log before retrying."
                )
                await confirmed.edit_original_response(content=notice, view=None)
                return
            await confirmed.edit_original_response(
                content=f"Realm listing provisioned in {channel.mention} with operator role {role.mention}.",
                view=None, allowed_mentions=discord.AllowedMentions.none(),
            )

        await selected.response.edit_message(
            content=f"Create a private Realm channel under {category.mention} and assign its operator role to the applicant?",
            view=ProvisionConfirm(selected, confirm),
        )

    await interaction.edit_original_response(content="Choose an approved application.",
                                             view=ProvisionSelection(interaction, entries, select))


class CoreOwnerReminders(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.remind.start()

    def cog_unload(self):
        self.remind.cancel()

    @tasks.loop(minutes=15)
    async def remind(self):
        if os.getenv("PORTALBOT_BETA_MRP_OWNER_REMINDERS") != "1":
            return
        try:
            core = self.bot.core_database
            settings = CoreConfiguration(core)
            config = await settings.guild(BETA_GUILD)
            if not config or not await self.bot.core_module_enabled(BETA_GUILD, "realm_profiles"):
                return
            route = await settings.outbound_channel(BETA_GUILD, "realm_directory.checkin")
            guild = self.bot.get_guild(BETA_GUILD)
            channel = guild.get_channel(route) if guild and route else None
            if not isinstance(channel, discord.TextChannel):
                return
            month = datetime.now(ZoneInfo(config.timezone)).date().replace(day=1)
            if await CoreMRP(core).claim_monthly_checkin(BETA_GUILD, channel.id, month):
                await channel.send(f"Realm owner check-ins for {month:%B %Y} are open. "
                                   "Use `/mrp directory owner-checkin` to check in privately.",
                                   allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("Beta owner reminder failed")

    @remind.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()
