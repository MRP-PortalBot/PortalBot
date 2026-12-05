"""Discord entry points for unified player profiles."""
import asyncio
import re
import time
from types import SimpleNamespace

import discord
import httpx
from discord import app_commands
from discord.ext import commands

from utils.core_features.__branding import apply_branding, brand_embed, resolve_branding
from utils.core_features.__guild import (
    discord_administrator, feature_staff, guild_member, legacy_realm_guild, module_enabled, platform_administrator,
)
from utils.database.__database import PortalbotProfile
from utils.helpers.__logging_module import get_log
from utils.database.__profile_models import GuildProfile, MinecraftConflict, MinecraftHistory, ProfileMembership, utc_now
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.database.core_mrp import CoreMRP
from utils.database.core_profiles import CoreProfiles

from . import __profile_service as service
from . import __xbox_verification as xbox
from .__profile_logic import generate_profile_card, render_section_card
from .__community_card import generate_community_card
from .__profile_views import open_realm_selection_panel

_log = get_log(__name__)
VERIFICATION_SESSIONS = {}
VERIFICATION_LIMIT = 20


def display(text):
    return discord.utils.escape_markdown(text[:256])


def core_profiles(interaction):
    core = getattr(interaction.client, "core_database", None)
    return CoreProfiles(core) if core else None


async def core_branding(interaction):
    return await CoreConfiguration(interaction.client.core_database).branding(interaction.guild_id, "profile")


async def profile_data(interaction, member, *, community=True):
    repository = core_profiles(interaction)
    if not repository:
        return service.refresh_member(member) if community else (service.refresh_identity(member), None)
    if community:
        await repository.record_membership(
            interaction.guild_id, member.id, active=True,
            display_name=member.global_name or member.name, nickname=member.nick,
        )
    else:
        await repository.refresh_identity(member.id, member.global_name or member.name)
    row = await repository.global_profile(member.id, viewer_id=interaction.user.id)
    joined, managed = None, None
    if member.id == interaction.user.id:
        mrp = CoreMRP(interaction.client.core_database)
        if community:
            joined, managed = await mrp.affiliations(interaction.guild_id, member.id)
        else:
            joined, managed = await mrp.own_global_affiliations(interaction.guild_id, member.id, interaction.user.id)
    player = SimpleNamespace(
        DiscordLongID=str(member.id), DiscordName=row["display_name"], Playstation=row.get("playstation"),
        Switch=row.get("switch_name"), SwitchNNID=row.get("switch_nnid"), Timezone=row.get("timezone"),
        RealmsJoined=joined, RealmsAdmin=managed,
        minecraft=(row["verified_gamertag"] or row.get("unverified_xbox_gamertag") or "",
                   bool(row["verified_gamertag"])),
    )
    profile = await repository.community_profile(interaction.guild_id, member.id) if community else None
    if profile:
        profile["guild_id"] = str(profile["guild_id"])
        profile["player"] = player
    return player, SimpleNamespace(**profile) if profile else None


def minecraft_association(player):
    return player.minecraft if hasattr(player, "minecraft") else service.association(player)


async def association_version(interaction, player):
    repository = core_profiles(interaction)
    if repository:
        return await repository.association_version(player.DiscordLongID)
    return service.association_version(player)


async def guard(interaction, *, actor_id=None, guild_id=None, staff=False, sensitive=False):
    guild, actor = interaction.guild, interaction.user
    allowed = guild_member(guild, actor) and not actor.bot
    if actor_id is not None:
        allowed = allowed and actor.id == actor_id and guild.id == guild_id
    if allowed:
        core = getattr(interaction.client, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(guild.id)
            allowed = bool(config and config.module_enabled("profile"))
        else:
            allowed = module_enabled(guild.id, "profile")
    if allowed and sensitive:
        allowed = discord_administrator(guild, actor)
    elif allowed and staff:
        if core:
            allowed = actor.guild_permissions.administrator or await CoreConfiguration(core).delegated_role(
                guild.id, "profile", (role.id for role in actor.roles if not role.is_default() and not role.managed),
            )
        else:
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


async def section_details(interaction, player, profile, section):
    repository = core_profiles(interaction)
    if section == "Minecraft":
        tag, verified = minecraft_association(player)
        status = "Verified" if verified else "Unverified" if tag else "Unlinked"
        paragraphs = [f"{tag} · {status}" if tag else status]
        if not xbox.enabled():
            paragraphs.append("Xbox verification is currently unavailable.")
        elif int(player.DiscordLongID) in VERIFICATION_SESSIONS:
            paragraphs.append("Verification pending. Continue in the private verification message.")
        if repository:
            history = await repository.account_history(player.DiscordLongID)
            entries = [
                f"{row['occurred_at']:%Y-%m-%d} · {row['action']} · {(row['gamertag'] or '')[:64]}" for row in history
            ]
        else:
            history = MinecraftHistory.select().where(MinecraftHistory.player == player).order_by(
                MinecraftHistory.id.desc()
            ).limit(8)
            entries = [f"{row.created_at:%Y-%m-%d} · {row.action} · {row.gamertag[:64]}" for row in history]
        if entries:
            paragraphs.extend(["Recent association history", *entries])
        return paragraphs
    if section == "Community":
        if repository:
            events = await repository.membership_history(interaction.guild_id, player.DiscordLongID)
            history = [f"{row['occurred_at']:%Y-%m-%d} · {'Active' if row['active'] else 'Left'}" for row in events]
            community = profile.community or "No community details."
        else:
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
    repository = core_profiles(interaction)
    if section == "Overview":
        player, _ = await profile_data(interaction, member, community=False)
        file = await generate_profile_card(
            member, player, own=member.id == interaction.user.id, minecraft=getattr(player, "minecraft", None),
        )
    else:
        player, profile = await profile_data(interaction, member)
        name = profile.nickname or player.DiscordName
        settings = await core_branding(interaction) if repository else resolve_branding(interaction.guild_id, "profile")
        details = await section_details(interaction, player, profile, section)
        file = render_section_card(section, name, details, accent=settings.get("color"))
    view = ProfilePanel(interaction, section) if panel else None
    await interaction.edit_original_response(embed=None, attachments=[file], view=view)


class ProfileEdit(discord.ui.Modal):
    def __init__(self, interaction, player, profile, *, staff=False, version=None):
        super().__init__(title="Edit community details" if staff else "Edit gamertag", timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.profile = profile
        self.staff = staff
        self.version = version
        self.entry = discord.ui.TextInput(
            label="Community details" if staff else "Unverified gamertag",
            style=discord.TextStyle.paragraph if staff else discord.TextStyle.short,
            default=profile.community if staff else minecraft_association(player)[0][:64],
            max_length=500 if staff else 64,
            required=not staff,
        )
        self.add_item(self.entry)

    async def on_submit(self, interaction):
        if not await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id, staff=self.staff):
            return
        repository = core_profiles(interaction)
        if self.staff:
            if repository:
                result = await repository.change_community(self.guild_id, self.player.DiscordLongID,
                    self.actor_id, "edit", community=self.entry.value.strip())
            else:
                result = service.change_community(
                    self.profile, self.actor_id, "edit", community=self.entry.value.strip(),
                )
        else:
            if repository:
                result = await repository.set_unverified_gamertag(
                    self.player.DiscordLongID, self.entry.value, expected_version=self.version)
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
        repository = core_profiles(interaction)
        if repository:
            await repository.set_console_ids(self.player.DiscordLongID, playstation=updates["Playstation"],
                switch_name=updates["Switch"], switch_nnid=updates["SwitchNNID"])
        else:
            PortalbotProfile.update(**{key: value or "None" for key, value in updates.items()}).where(
                PortalbotProfile.entryid == self.player.entryid
            ).execute()
        await interaction.response.send_message("Console IDs saved.", ephemeral=True)


class ConfirmProfileAction(discord.ui.View):
    def __init__(self, interaction, player, profile, action, *, version=None):
        super().__init__(timeout=120)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.profile = profile
        self.action = action
        self.version = version

    async def interaction_check(self, interaction):
        return await guard(
            interaction, actor_id=self.actor_id, guild_id=self.guild_id,
            sensitive=self.action in {"reset", "restore"},
        )

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        repository = core_profiles(interaction)
        if self.action == "unlink":
            if repository:
                result = await repository.unlink(self.player.DiscordLongID, self.version)
            else:
                result = service.unlink(self.player, self.version)
            if result == "Minecraft account unlinked.":
                await cancel_verification(self.actor_id)
        elif repository:
            result = await repository.change_community(
                self.guild_id, self.player.DiscordLongID, self.actor_id, self.action,
                community=self.profile.community or "", expected_reset=self.profile.reset_at,
            )
        elif self.action == "reset":
            result = service.change_community(
                self.profile, self.actor_id, "reset", community=self.profile.community,
            )
        else:
            result = service.change_community(
                self.profile, self.actor_id, "restore", expected_reset=self.profile.reset_at,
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
    def __init__(self, interaction, player, version, branding=None):
        super().__init__(timeout=780)
        self.origin = interaction
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.player = player
        self.version = version
        self.branding = branding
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
        embed = discord.Embed(title=title, description=description)
        if self.branding is not None:
            return apply_branding(embed, self.branding)
        return brand_embed(embed, self.guild_id, "profile")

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
        repository = core_profiles(interaction)
        if await association_version(interaction, self.player) != self.version:
            message = "Your association changed. Start verification again."
        elif repository:
            linked = await repository.record_authenticated_xbox(self.player.DiscordLongID, *identity, self.version)
            message = ("Minecraft account verified." if linked else
                       "This account could not be linked. It may already belong to another PortalBot profile.")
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
        if core_profiles(interaction) or section != "Community" or not legacy_realm_guild(self.guild_id):
            self.remove_item(self.realms)
        if section != "Minecraft" or not xbox.enabled():
            self.remove_item(self.verify)

    async def interaction_check(self, interaction):
        return await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id)

    @discord.ui.select(placeholder="Profile section")
    async def sections(self, interaction, select):
        await show_profile_card(interaction, interaction.user, panel=True, section=select.values[0])

    @discord.ui.button(label="Manage Realm Affiliations")
    async def realms(self, interaction, button):
        if not legacy_realm_guild(interaction.guild_id):
            await interaction.response.send_message("Realm affiliations are unavailable here.", ephemeral=True)
            return
        service.refresh_member(interaction.user)
        await open_realm_selection_panel(interaction.client, interaction)

    @discord.ui.button(label="Edit gamertag")
    async def edit(self, interaction, button):
        player, profile = await profile_data(interaction, interaction.user)
        if minecraft_association(player)[1]:
            await interaction.response.send_message(
                "A verified account can only be replaced by fresh verification.", ephemeral=True,
            )
            return
        version = await association_version(interaction, player)
        await interaction.response.send_modal(ProfileEdit(interaction, player, profile, version=version))

    @discord.ui.button(label="Edit console IDs")
    async def consoles(self, interaction, button):
        player, _ = await profile_data(interaction, interaction.user, community=False)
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
        player, _ = await profile_data(interaction, interaction.user)
        branding = await core_branding(interaction) if core_profiles(interaction) else None
        session = XboxVerification(interaction, player, await association_version(interaction, player), branding)
        if interaction.user.id in VERIFICATION_SESSIONS or len(VERIFICATION_SESSIONS) >= VERIFICATION_LIMIT:
            session.stop()
            await interaction.response.send_message("Verification is busy or already in progress.", ephemeral=True)
            return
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
        player, profile = await profile_data(interaction, interaction.user)
        if not minecraft_association(player)[0]:
            await interaction.response.send_message("There is no Minecraft account to unlink.", ephemeral=True)
            return
        version = await association_version(interaction, player)
        await interaction.response.send_message(
            "Remove your Minecraft association across all participating servers?",
            view=ConfirmProfileAction(interaction, player, profile, "unlink", version=version), ephemeral=True,
        )


async def show_display_card(interaction, member, card, *, new_message=False):
    await interaction.response.defer(ephemeral=True, thinking=new_message)
    repository = core_profiles(interaction)
    own = member.id == interaction.user.id
    if card == "Global":
        player, _ = await profile_data(interaction, member, community=False)
        file = await generate_profile_card(member, player, own=own, minecraft=getattr(player, "minecraft", None))
    else:
        player, profile = await profile_data(interaction, member)
        try:
            if repository:
                config = await CoreConfiguration(interaction.client.core_database).guild(interaction.guild_id)
                score = await repository.card_score(interaction.guild_id, member.id) if config.module_enabled("levels") else None
                rewards = ()
                if score is not None:
                    from utils.database.core_levels import CoreLevels

                    rewards = await CoreLevels(interaction.client.core_database).reward_bindings(interaction.guild_id)
                realm_stats = None
                if config.module_enabled("minecraft"):
                    from utils.minecraft.commands import profile_playtime

                    realm_stats = await profile_playtime(interaction, member.id)
                file = await generate_community_card(member, profile, own=own, realm_stats=realm_stats, core_rewards=rewards, core_data=(
                    await repository.card_settings(interaction.guild_id), await core_branding(interaction),
                    player.minecraft, score,
                ))
            else:
                file = await generate_community_card(member, profile, own=own)
        except (OSError, ValueError, discord.HTTPException):
            _log.warning("Community card rendering failed for guild %s", interaction.guild_id, exc_info=True)
            if not repository and not module_enabled(interaction.guild_id, "profile"):
                await interaction.edit_original_response(content="The profile is unavailable here.", attachments=[], view=None)
                return
            card = "Global"
            if repository:
                player, _ = await profile_data(interaction, member, community=False)
            file = await generate_profile_card(member, player, own=own, minecraft=getattr(player, "minecraft", None))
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
        if interaction.user.id != member_id:
            self.remove_item(self.manage)

    async def interaction_check(self, interaction):
        return await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id)

    @discord.ui.button(label="Manage Profile")
    async def manage(self, interaction, button):
        if interaction.user.id == self.member_id:
            await show_profile_card(interaction, interaction.user, panel=True)

    @discord.ui.button(label="Switch Profile")
    async def switch(self, interaction, button):
        member = (interaction.user if interaction.user.id == self.member_id
                  else interaction.guild.get_member(self.member_id))
        if not guild_member(interaction.guild, member) or member.bot:
            await interaction.response.send_message("This member is unavailable in this server.", ephemeral=True)
            return
        await show_display_card(interaction, member, self.destination)
        self.stop()


class StaffProfilePanel(discord.ui.View):
    def __init__(self, interaction, commands, member_id):
        super().__init__(timeout=300)
        self.commands = commands
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.member_id = member_id
        if not discord_administrator(interaction.guild, interaction.user):
            self.remove_item(self.reset)
            self.remove_item(self.restore)

    async def interaction_check(self, interaction):
        return await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id, staff=True)

    @discord.ui.button(label="Edit Details")
    async def edit(self, interaction, button):
        await self.commands.staff_edit(interaction, interaction.guild.get_member(self.member_id))

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger)
    async def reset(self, interaction, button):
        await self.commands.staff_reset(interaction, interaction.guild.get_member(self.member_id))

    @discord.ui.button(label="Restore")
    async def restore(self, interaction, button):
        await self.commands.staff_restore(interaction, interaction.guild.get_member(self.member_id))


class ConflictEvidence(discord.ui.Modal, title="Close ownership conflict"):
    evidence = discord.ui.TextInput(label="Evidence reference", min_length=3, max_length=80)

    def __init__(self, panel, decision):
        super().__init__()
        self.panel = panel
        self.decision = decision
        self.case = panel.case

    async def on_submit(self, interaction):
        if await self.panel.interaction_check(interaction):
            await self.panel.commands.conflict_close(interaction, self.case, self.decision, self.evidence.value)


class ConflictPanel(discord.ui.View):
    def __init__(self, interaction, commands, rows):
        super().__init__(timeout=300)
        self.commands = commands
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.case = rows[0].id
        self.cases.options = [
            discord.SelectOption(label=f"Case #{row.id}", value=str(row.id), default=row.id == self.case)
            for row in rows
        ]

    async def interaction_check(self, interaction):
        if not await guard(interaction, actor_id=self.actor_id, guild_id=self.guild_id):
            return False
        return await self.commands.conflict_access(interaction)

    @discord.ui.select(placeholder="Select a conflict")
    async def cases(self, interaction, select):
        self.case = int(select.values[0])
        for option in select.options:
            option.default = int(option.value) == self.case
        await interaction.response.edit_message(view=self)

    @discord.ui.select(placeholder="Record a decision", options=[
        discord.SelectOption(label=decision)
        for decision in ("Incumbent confirmed", "Insufficient evidence", "Voluntarily unlinked")
    ])
    async def decision(self, interaction, select):
        await interaction.response.send_modal(ConflictEvidence(self, select.values[0]))


@app_commands.guild_only()
class ProfileCommands(commands.GroupCog, name="profile"):
    staff = app_commands.Group(name="staff", description="Manage profiles in this server")

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="manage", description="Manage your personal information and Minecraft account")
    async def manage(self, interaction: discord.Interaction):
        if await guard(interaction):
            await show_profile_card(interaction, interaction.user, panel=True)

    async def show_member_card(self, interaction, member, card):
        member = member or interaction.user
        if not await guard(interaction) or not await self.member_target(interaction, member):
            return
        await show_display_card(interaction, member, card)

    @app_commands.command(name="view", description="View a player profile in this server")
    async def view(self, interaction: discord.Interaction, member: discord.Member = None):
        await self.show_member_card(interaction, member, "Community")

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
        repository = core_profiles(interaction)
        if repository:
            if current and not current.bot:
                _, profile = await profile_data(interaction, current)
            else:
                row = await repository.community_profile(interaction.guild_id, member.id)
                profile = SimpleNamespace(**row) if row and not row["active"] else None
            if profile is None:
                await interaction.response.send_message("No profile history in this server.", ephemeral=True)
                return
        elif current and not current.bot:
            _, profile = await profile_data(interaction, current)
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
        if repository:
            details = await section_details(interaction, SimpleNamespace(DiscordLongID=member.id), profile, "Community")
            community, history = details[0], details[2:]
        else:
            community, history = community_details(profile)
        embed = discord.Embed(title="Profile · Community", description=discord.utils.escape_markdown(community))
        embed.add_field(name="Recent server membership", value="\n".join(history) or "No history", inline=False)
        await interaction.response.send_message(
            embed=(apply_branding(embed, await core_branding(interaction)) if repository
                   else brand_embed(embed, interaction.guild_id, "profile")),
            view=StaffProfilePanel(interaction, self, current.id) if current and not current.bot else None,
            ephemeral=True,
        )

    async def staff_edit(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, staff=True) and await self.member_target(interaction, member):
            player, profile = await profile_data(interaction, member)
            await interaction.response.send_modal(ProfileEdit(interaction, player, profile, staff=True))

    async def staff_reset(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, sensitive=True) and await self.member_target(interaction, member):
            player, profile = await profile_data(interaction, member)
            await interaction.response.send_message(
                "Reset this member's community details in this server? They can be restored for seven days.",
                view=ConfirmProfileAction(interaction, player, profile, "reset"), ephemeral=True,
            )

    async def staff_restore(self, interaction: discord.Interaction, member: discord.Member):
        if await guard(interaction, sensitive=True) and await self.member_target(interaction, member):
            player, profile = await profile_data(interaction, member)
            await interaction.response.send_message(
                "Restore this member's most recently reset community details?",
                view=ConfirmProfileAction(interaction, player, profile, "restore"), ephemeral=True,
            )

    async def conflict_access(self, interaction):
        if not await guard(interaction):
            return False
        core = getattr(interaction.client, "core_database", None)
        permitted = (await CoreConfiguration(core).permit_tier(interaction.user.id) >= 3 if core
                     else platform_administrator(interaction.user.id))
        if permitted:
            return True
        await interaction.response.send_message("Platform administrator access required.", ephemeral=True)
        return False

    @app_commands.command(name="conflicts", description="Review pending Xbox ownership conflicts")
    async def conflict_list(self, interaction: discord.Interaction):
        if not await self.conflict_access(interaction):
            return
        repository = core_profiles(interaction)
        if repository:
            rows = [SimpleNamespace(**row) for row in await repository.pending_conflicts()]
            result = [f"Case #{row.id} · claimant {row.claimant_id} · incumbent {row.incumbent_id}" for row in rows]
        else:
            rows = list(MinecraftConflict.select().where(MinecraftConflict.reviewed_at.is_null()).order_by(
                MinecraftConflict.id
            ).limit(10))
            result = [
                f"Case #{row.id} · claimant {row.claimant.DiscordLongID} · incumbent {row.incumbent.DiscordLongID}"
                for row in rows
            ]
        await interaction.response.send_message(
            "\n".join(result) or "No pending conflicts.",
            view=ConflictPanel(interaction, self, list(rows)) if result else None, ephemeral=True,
        )

    async def conflict_close(
        self, interaction: discord.Interaction, case: int,
        decision: str,
        evidence_reference: str,
    ):
        if not await self.conflict_access(interaction):
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,79}", evidence_reference):
            await interaction.response.send_message("Enter a restricted ownership-review case reference.", ephemeral=True)
            return
        repository = core_profiles(interaction)
        result = (await repository.review_conflict(case, interaction.user.id, decision, evidence_reference)
                  if repository else service.review_conflict(case, interaction.user.id, decision, evidence_reference))
        await interaction.response.send_message(result, ephemeral=True)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if not member.bot:
            await self.refresh_member_event(member)

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        if not payload.user.bot:
            core = getattr(self.bot, "core_database", None)
            if core:
                await CoreProfiles(core).record_membership(payload.guild_id, payload.user.id, active=False)
            else:
                service.leave_member(payload.guild_id, payload.user.id)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.nick != after.nick and not after.bot:
            await self.refresh_member_event(after)

    @commands.Cog.listener()
    async def on_user_update(self, before, after):
        if (before.global_name, before.name) != (after.global_name, after.name) and not after.bot:
            core = getattr(self.bot, "core_database", None)
            if core:
                repository = CoreConfiguration(core)
                for guild_id in BETA_TEST_CHANNELS:
                    guild = self.bot.get_guild(guild_id)
                    config = await repository.guild(guild_id) if guild and guild.get_member(after.id) else None
                    if config and config.module_enabled("profile"):
                        await CoreProfiles(core).sync_display_name(after.id, after.global_name or after.name)
                        break
            else:
                service.sync_global_name(after)

    async def refresh_member_event(self, member):
        core = getattr(self.bot, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(member.guild.id)
            if config and config.module_enabled("profile"):
                await CoreProfiles(core).record_membership(
                    member.guild.id, member.id, active=True,
                    display_name=member.global_name or member.name, nickname=member.nick,
                )
        elif module_enabled(member.guild.id, "profile"):
            service.refresh_member(member)


async def setup(bot: commands.Bot):
    cog = ProfileCommands(bot)
    await bot.add_cog(cog)

    @app_commands.context_menu(name="View Player Profile")
    @app_commands.guild_only()
    async def view_player_profile(interaction: discord.Interaction, member: discord.Member):
        await cog.show_member_card(interaction, member, "Community")

    if getattr(bot, "core_database", None):
        bot.tree.add_command(view_player_profile, guilds=[discord.Object(id=guild_id) for guild_id in BETA_TEST_CHANNELS])
    else:
        bot.tree.add_command(view_player_profile)


async def teardown(bot):
    if getattr(bot, "core_database", None):
        for guild_id in BETA_TEST_CHANNELS:
            bot.tree.remove_command("View Player Profile", guild=discord.Object(id=guild_id),
                                    type=discord.AppCommandType.user)
    else:
        bot.tree.remove_command("View Player Profile", type=discord.AppCommandType.user)
