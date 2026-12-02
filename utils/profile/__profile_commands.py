"""Discord entry points for unified player profiles."""
import asyncio
import re
import time
from typing import Literal

import discord
import httpx
from discord import app_commands
from discord.ext import commands

from utils.core_features.__branding import brand_embed, resolve_branding
from utils.core_features.__guild import (
    discord_administrator, feature_staff, guild_member, module_enabled, platform_administrator,
)
from utils.database.__database import PortalbotProfile
from utils.database.__profile_models import GuildProfile, MinecraftConflict, MinecraftHistory, ProfileMembership, utc_now

from . import __profile_service as service
from . import __xbox_verification as xbox
from .__profile_logic import generate_profile_card, render_section_card
from .__community_card import generate_community_card
from .__profile_views import open_realm_selection_panel

VERIFICATION_SESSIONS = {}
VERIFICATION_LIMIT = 20


def display(text):
    return discord.utils.escape_markdown(text[:256])


async def guard(interaction, *, actor_id=None, guild_id=None, staff=False, sensitive=False):
    guild, actor = interaction.guild, interaction.user
    allowed = guild_member(guild, actor) and not actor.bot
    if actor_id is not None:
        allowed = allowed and actor.id == actor_id and guild.id == guild_id
    if allowed:
        allowed = module_enabled(guild.id, "profile")
    if allowed and sensitive:
        allowed = discord_administrator(guild, actor)
    elif allowed and staff:
        allowed = feature_staff(guild, actor, "profile")
    if not allowed:
        await interaction.response.send_message("This profile action is unavailable to you here.", ephemeral=True)
    return allowed


def community_details(profile):
    history = ProfileMembership.select().where(ProfileMembership.profile == profile).order_by(
        ProfileMembership.id.desc()
    ).limit(8)
    return profile.community or "No community details.", [
        f"{row.created_at:%Y-%m-%d} · {'Active' if row.active else 'Left'}" for row in history
    ]


def section_details(player, profile, section):
    if section == "Minecraft":
        tag, verified = service.association(player)
        status = "Verified" if verified else "Unverified" if tag else "Unlinked"
        paragraphs = [f"{tag} · {status}" if tag else status]
        if not xbox.enabled():
            paragraphs.append("Xbox verification is currently unavailable.")
        elif int(player.DiscordLongID) in VERIFICATION_SESSIONS:
            paragraphs.append("Verification pending. Continue in the private verification message.")
        history = MinecraftHistory.select().where(MinecraftHistory.player == player).order_by(
            MinecraftHistory.id.desc()
        ).limit(8)
        entries = [f"{row.created_at:%Y-%m-%d} · {row.action} · {row.gamertag[:64]}" for row in history]
        if entries:
            paragraphs.extend(["Recent association history", *entries])
        return paragraphs
    if section == "Community":
        community, history = community_details(profile)
        return [community, "Recent server membership", *(history or ["No history"])]
    return [
        "Members of this server can see your Discord display name, server display name, "
        "gamertag and verification status.",
        "You and authorized staff can see your community details and membership history here.",
        "Your Minecraft association history is visible only to you in the Minecraft section.",
    ]


async def show_profile_card(interaction, member, *, panel=False, section="Overview"):
    await interaction.response.defer(ephemeral=True, thinking=not panel)
    if section == "Overview":
        player = service.refresh_identity(member)
        file = await generate_profile_card(member, player, own=member.id == interaction.user.id)
    else:
        player, profile = service.refresh_member(member)
        name = profile.nickname or player.DiscordName
        accent = resolve_branding(interaction.guild_id, "profile").get("color")
        file = render_section_card(section, name, section_details(player, profile, section), accent=accent)
    view = ProfilePanel(interaction, section) if panel else None
    await interaction.edit_original_response(embed=None, attachments=[file], view=view)


class ProfileEdit(discord.ui.Modal):
    def __init__(self, interaction, player, profile, *, staff=False):
        super().__init__(title="Edit community details" if staff else "Edit gamertag", timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.profile = profile
        self.staff = staff
        self.version = service.association_version(player) if not staff else None
        self.entry = discord.ui.TextInput(
            label="Community details" if staff else "Unverified gamertag",
            style=discord.TextStyle.paragraph if staff else discord.TextStyle.short,
            default=profile.community if staff else service.association(player)[0][:64],
            max_length=500 if staff else 64,
            required=not staff,
        )
        self.add_item(self.entry)

    async def on_submit(self, interaction):
        if not await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id, staff=self.staff):
            return
        if self.staff:
            result = service.change_community(
                self.profile, self.actor_id, "edit", community=self.entry.value.strip(),
            )
        else:
            result = service.set_manual(self.player, self.entry.value, self.version)
            if result == "Unverified gamertag saved.":
                await cancel_verification(self.actor_id)
        await interaction.response.send_message(result, ephemeral=True)


class ConsoleProfileEdit(discord.ui.Modal, title="Edit console IDs"):
    def __init__(self, interaction, player):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.entries = {}
        for key, label in (("Playstation", "PlayStation ID"), ("Switch", "Nintendo Switch name"),
                           ("SwitchNNID", "Nintendo Switch friend code")):
            current = getattr(player, key)
            entry = discord.ui.TextInput(
                label=label, max_length=100, required=False,
                default=current[:100] if current and current != "None" else "",
            )
            self.entries[key] = entry
            self.add_item(entry)

    async def on_submit(self, interaction):
        if not await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id):
            return
        updates = {key: item.value.strip() for key, item in self.entries.items()}
        if any(value and not value.isprintable() for value in updates.values()):
            await interaction.response.send_message("Use single-line console IDs.", ephemeral=True)
            return
        PortalbotProfile.update(**{key: value or "None" for key, value in updates.items()}).where(
            PortalbotProfile.entryid == self.player.entryid
        ).execute()
        await interaction.response.send_message("Console IDs saved.", ephemeral=True)


class ConfirmProfileAction(discord.ui.View):
    def __init__(self, interaction, player, profile, action):
        super().__init__(timeout=120)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.profile = profile
        self.action = action
        self.version = service.association_version(player) if action == "unlink" else None

    async def interaction_check(self, interaction):
        return await guard(
            interaction, actor_id=self.actor_id, guild_id=self.guild_id,
            sensitive=self.action == "reset",
        )

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        if self.action == "unlink":
            result = service.unlink(self.player, self.version)
            if result == "Minecraft account unlinked.":
                await cancel_verification(self.actor_id)
        else:
            result = service.change_community(
                self.profile, self.actor_id, "reset", community=self.profile.community,
            )
        await interaction.response.edit_message(content=result, view=None)

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Canceled.", view=None)


async def cancel_verification(actor_id):
    session = VERIFICATION_SESSIONS.get(actor_id)
    if session is not None:
        session.finish()
        try:
            await session.origin.edit_original_response(
                content="Verification canceled because your Minecraft association changed.", embed=None, view=None,
            )
        except discord.HTTPException:
            pass


class XboxVerification(discord.ui.View):
    def __init__(self, interaction, player):
        super().__init__(timeout=780)
        self.origin = interaction
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.version = service.association_version(player)
        self.task = None
        self.identity = None
        self.confirm_until = 0
        self.confirm.disabled = True

    def finish(self):
        if VERIFICATION_SESSIONS.get(self.actor_id) is self:
            del VERIFICATION_SESSIONS[self.actor_id]
        self.identity = None
        self.stop()
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()

    async def on_timeout(self):
        self.finish()

    async def interaction_check(self, interaction):
        if not await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id):
            return False
        if xbox.enabled() and VERIFICATION_SESSIONS.get(self.actor_id) is self:
            return True
        await interaction.response.send_message("This verification is no longer active.", ephemeral=True)
        return False

    def embed(self, title, description):
        return brand_embed(discord.Embed(title=title, description=description), self.guild_id, "profile")

    async def run(self, interaction):
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
                uri, code, device_code, expires, interval = xbox.check_challenge(await xbox.begin(client))
                deadline = time.monotonic() + min(expires, 690)
                await interaction.edit_original_response(
                    embed=self.embed(
                        "Verification pending",
                        f"Open [Microsoft sign-in]({uri}) and enter **`{code}`**. "
                        "Only enter this code if you started verification. Check that Microsoft "
                        "shows Portalbot Beta, then return here to confirm your gamertag.",
                    ),
                    view=self,
                )
                access = await xbox.access_token(client, device_code, deadline, interval)
                try:
                    self.identity = await xbox.xbox_identity(client, access)
                finally:
                    del access, device_code, code
            self.confirm_until = time.monotonic() + 60
            self.confirm.disabled = False
            await interaction.edit_original_response(
                embed=self.embed(
                    "Confirm Minecraft account",
                    f"Xbox returned **{display(self.identity[1])}**. Confirm within one minute "
                    "to save this account or replace your current association.",
                ),
                view=self,
            )
            await asyncio.sleep(60)
            message = "The confirmation expired. Start verification again."
        except xbox.PilotError as error:
            message = str(error)
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            message = "Microsoft or Xbox could not complete verification. Try again later."
        except discord.HTTPException:
            return
        finally:
            self.finish()
        try:
            await interaction.edit_original_response(content=message, embed=None, view=None)
        except discord.HTTPException:
            pass

    @discord.ui.button(label="Confirm link", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        identity = self.identity
        if identity is None or time.monotonic() >= self.confirm_until:
            self.finish()
            await interaction.response.edit_message(content="Verification expired.", embed=None, view=None)
            return
        self.finish()
        if service.association_version(self.player) != self.version:
            message = "Your association changed. Start verification again."
        elif service._record_authenticated_xbox(self.player, *identity, self.version):
            message = "Minecraft account verified."
        else:
            message = "This account could not be linked. It may already belong to another PortalBot profile."
        await interaction.response.edit_message(content=message, embed=None, view=None)

    @discord.ui.button(label="Cancel")
    async def cancel(self, interaction, button):
        self.finish()
        await interaction.response.edit_message(content="Verification canceled.", embed=None, view=None)


class ProfilePanel(discord.ui.View):
    def __init__(self, interaction, section="Overview"):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.section = section
        self.sections.options = [
            discord.SelectOption(label=name, default=name == section)
            for name in ("Overview", "Minecraft", "Community", "Privacy")
        ]
        if section != "Minecraft":
            self.remove_item(self.edit)
            self.remove_item(self.unlink)
            self.remove_item(self.consoles)
        if section != "Minecraft" or not xbox.enabled():
            self.remove_item(self.verify)

    async def interaction_check(self, interaction):
        return await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id)

    @discord.ui.select(placeholder="Profile section")
    async def sections(self, interaction, select):
        await show_profile_card(interaction, interaction.user, panel=True, section=select.values[0])

    @discord.ui.button(label="Edit gamertag")
    async def edit(self, interaction, button):
        player, profile = service.refresh_member(interaction.user)
        if service.association(player)[1]:
            await interaction.response.send_message(
                "A verified account can only be replaced by fresh verification.", ephemeral=True,
            )
            return
        await interaction.response.send_modal(ProfileEdit(interaction, player, profile))

    @discord.ui.button(label="Edit console IDs")
    async def consoles(self, interaction, button):
        player = service.refresh_identity(interaction.user)
        await interaction.response.send_modal(ConsoleProfileEdit(interaction, player))

    @discord.ui.button(label="Verify Minecraft Account", style=discord.ButtonStyle.primary)
    async def verify(self, interaction, button):
        if not xbox.enabled():
            await interaction.response.send_message("Verification is unavailable here.", ephemeral=True)
            return
        if interaction.user.id in VERIFICATION_SESSIONS:
            await interaction.response.send_message("You already have a verification in progress.", ephemeral=True)
            return
        if len(VERIFICATION_SESSIONS) >= VERIFICATION_LIMIT:
            await interaction.response.send_message("Verification is busy. Try again shortly.", ephemeral=True)
            return
        player, _ = service.refresh_member(interaction.user)
        session = XboxVerification(interaction, player)
        VERIFICATION_SESSIONS[interaction.user.id] = session
        try:
            await interaction.response.send_message(
                embed=session.embed("Verification pending", "Requesting a Microsoft sign-in code…"),
                view=session, ephemeral=True,
            )
        except BaseException:
            session.finish()
            raise
        if VERIFICATION_SESSIONS.get(interaction.user.id) is session:
            session.task = asyncio.create_task(session.run(interaction))

    @discord.ui.button(label="Unlink", style=discord.ButtonStyle.danger)
    async def unlink(self, interaction, button):
        player, profile = service.refresh_member(interaction.user)
        if not service.association(player)[0]:
            await interaction.response.send_message("There is no Minecraft account to unlink.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Remove your Minecraft association across all participating servers?",
            view=ConfirmProfileAction(interaction, player, profile, "unlink"), ephemeral=True,
        )


async def show_display_card(interaction, member, card):
    await interaction.response.defer(ephemeral=True)
    if card == "Global":
        player = service.refresh_identity(member)
        file = await generate_profile_card(member, player, own=member.id == interaction.user.id)
    else:
        _, profile = service.refresh_member(member)
        file = await generate_community_card(member, profile, own=member.id == interaction.user.id)
    await interaction.edit_original_response(
        attachments=[file], view=ProfileCardSwitch(interaction, member.id, card),
    )


class ProfileCardSwitch(discord.ui.View):
    def __init__(self, interaction, member_id, card):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.member_id = member_id
        self.destination = "Community" if card == "Global" else "Global"
        self.switch.label = f"{self.destination} Profile"

    async def interaction_check(self, interaction):
        return await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id)

    @discord.ui.button(label="Switch Profile")
    async def switch(self, interaction, button):
        member = (interaction.user if interaction.user.id == self.member_id
                  else interaction.guild.get_member(self.member_id))
        if not guild_member(interaction.guild, member) or member.bot:
            await interaction.response.send_message("This member is unavailable in this server.", ephemeral=True)
            return
        await show_display_card(interaction, member, self.destination)
        self.stop()


@app_commands.guild_only()
class ProfileCommands(commands.GroupCog, name="profile"):
    staff = app_commands.Group(name="staff", description="Manage profiles in this server")
    conflicts = app_commands.Group(name="conflicts", description="Platform account conflict review")

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="me", description="Open personal profile management")
    async def me(self, interaction: discord.Interaction):
        if await guard(interaction):
            await show_profile_card(interaction, interaction.user, panel=True)

    @app_commands.command(name="manage", description="Manage your personal information and Minecraft account")
    async def manage(self, interaction: discord.Interaction):
        if await guard(interaction):
            await show_profile_card(interaction, interaction.user, panel=True)

    @app_commands.command(name="global", description="Show a Minecraft Realm Portal profile card")
    async def global_card(self, interaction: discord.Interaction, member: discord.Member = None):
        await self.show_member_card(interaction, member, "Global")

    @app_commands.command(name="community", description="Show a profile card for this community")
    async def community_card(self, interaction: discord.Interaction, member: discord.Member = None):
        await self.show_member_card(interaction, member, "Community")

    @app_commands.command(name="member", description="Show a member's permitted profile information")
    async def member_card(
        self, interaction: discord.Interaction, member: discord.Member,
        card: Literal["Community", "Global"] = "Community",
    ):
        await self.show_member_card(interaction, member, card)

    async def show_member_card(self, interaction, member, card):
        member = member or interaction.user
        if not await guard(interaction) or not await self.member_target(interaction, member):
            return
        await show_display_card(interaction, member, card)

    @app_commands.command(name="view", description="View a member's basic player profile")
    async def view(self, interaction: discord.Interaction, member: discord.Member = None):
        await self.show_member_card(interaction, member, "Global")

    async def member_target(self, interaction, member):
        if guild_member(interaction.guild, member) and not member.bot:
            return True
        await interaction.response.send_message("Choose a member of this server.", ephemeral=True)
        return False

    @staff.command(name="view", description="View community details and membership in this server")
    async def staff_view(self, interaction: discord.Interaction, member: discord.User):
        if not await guard(interaction, staff=True):
            return
        current = member if guild_member(interaction.guild, member) else interaction.guild.get_member(member.id)
        if current and not current.bot:
            _, profile = service.refresh_member(current)
        else:
            profile = GuildProfile.get_or_none(
                (GuildProfile.guild_id == str(interaction.guild_id)) & (GuildProfile.active == False)
                & (GuildProfile.player.in_(
                    PortalbotProfile.select(PortalbotProfile.entryid).where(
                        PortalbotProfile.DiscordLongID == str(member.id)
                    )
                ))
            )
            if profile is None:
                await interaction.response.send_message("No profile history in this server.", ephemeral=True)
                return
        community, history = community_details(profile)
        embed = discord.Embed(title="Profile · Community", description=discord.utils.escape_markdown(community))
        embed.add_field(name="Recent server membership", value="\n".join(history) or "No history", inline=False)
        await interaction.response.send_message(
            embed=brand_embed(embed, interaction.guild_id, "profile"), ephemeral=True,
        )

    @staff.command(name="edit", description="Edit community details in this server")
    async def staff_edit(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, staff=True) and await self.member_target(interaction, member):
            player, profile = service.refresh_member(member)
            await interaction.response.send_modal(ProfileEdit(interaction, player, profile, staff=True))

    @staff.command(name="reset", description="Reset a member's community profile in this server")
    async def staff_reset(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, sensitive=True) and await self.member_target(interaction, member):
            player, profile = service.refresh_member(member)
            await interaction.response.send_message(
                "Reset this member's community details in this server? They can be restored for seven days.",
                view=ConfirmProfileAction(interaction, player, profile, "reset"), ephemeral=True,
            )

    @staff.command(name="restore", description="Restore a recent community profile reset")
    async def staff_restore(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, sensitive=True) and await self.member_target(interaction, member):
            _, profile = service.refresh_member(member)
            result = service.change_community(profile, interaction.user.id, "restore", expected_reset=profile.reset_at)
            await interaction.response.send_message(result, ephemeral=True)

    async def conflict_access(self, interaction):
        if not await guard(interaction):
            return False
        if platform_administrator(interaction.user.id):
            return True
        await interaction.response.send_message("Platform administrator access required.", ephemeral=True)
        return False

    @conflicts.command(name="list", description="List pending Xbox ownership conflicts")
    async def conflict_list(self, interaction: discord.Interaction):
        if not await self.conflict_access(interaction):
            return
        rows = MinecraftConflict.select().where(MinecraftConflict.reviewed_at.is_null()).order_by(
            MinecraftConflict.id
        ).limit(10)
        result = [
            f"Case #{row.id} · claimant {row.claimant.DiscordLongID} · incumbent {row.incumbent.DiscordLongID}"
            for row in rows
        ]
        await interaction.response.send_message("\n".join(result) or "No pending conflicts.", ephemeral=True)

    @conflicts.command(name="close", description="Record an ownership review and close a conflict")
    async def conflict_close(
        self, interaction: discord.Interaction, case: int,
        decision: Literal["Incumbent confirmed", "Insufficient evidence", "Voluntarily unlinked"],
        evidence_reference: str,
    ):
        if not await self.conflict_access(interaction):
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,79}", evidence_reference):
            await interaction.response.send_message("Enter a restricted ownership-review case reference.", ephemeral=True)
            return
        result = service.review_conflict(case, interaction.user.id, decision, evidence_reference)
        await interaction.response.send_message(result, ephemeral=True)

    @app_commands.command(name="set_realm", description="Update your legacy realm memberships")
    async def set_realm(self, interaction: discord.Interaction):
        if await guard(interaction):
            service.refresh_member(interaction.user)
            await open_realm_selection_panel(self.bot, interaction)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if not member.bot and module_enabled(member.guild.id, "profile"):
            service.refresh_member(member)

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        if not payload.user.bot:
            service.leave_member(payload.guild_id, payload.user.id)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.nick != after.nick and not after.bot and module_enabled(after.guild.id, "profile"):
            service.refresh_member(after)

    @commands.Cog.listener()
    async def on_user_update(self, before, after):
        if (before.global_name, before.name) != (after.global_name, after.name) and not after.bot:
            service.sync_global_name(after)


async def setup(bot: commands.Bot):
    await bot.add_cog(ProfileCommands(bot))
