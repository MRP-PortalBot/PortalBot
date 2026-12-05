import json
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

from utils.database import __database as database
from utils.database.__database import RealmProfile
from utils.database.core_configuration import CoreConfiguration
from utils.database.core_mrp import CoreMRP
from utils.core_features.__guild import (
    discord_administrator, legacy_realm_guild, module_enabled, platform_administrator,
)
from utils.admin_mrp.__admin_realm_management import AdminRealmManagement
from utils.admin_mrp.__operator_commands import OperatorCommands
from utils.helpers.__logging_module import get_log
from utils.realm_profiles.__rp_checkins import (
    _checkin_month_bounds,
    current_checkin_month,
    display_checkin_month,
    get_checkin_status,
    get_realm_checkin,
    post_monthly_checkin_message,
    record_realm_checkin,
    realm_profile_is_checked_in,
    user_can_checkin_realm,
)
from utils.realm_profiles.__rp_logic import (
    create_realm_channel_link_view,
    has_realm_operator_role,
    guild_realm_profiles,
    guild_realm_scope,
    guild_realm_profile,
    realm_name_autocomplete,
)
from utils.realm_profiles.__rp_views import RealmManagerPanel

_log = get_log(__name__)


def _chunk_field_lines(lines: list[str], limit: int = 1024) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in lines:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or ["None"]


def _format_op_role(realm_profile: RealmProfile) -> str:
    role_id = str(realm_profile.op_role_id or "0")
    if role_id != "0":
        return f"<@&{role_id}>"
    return f"`{realm_profile.realm_name} OP`"


async def directory_autocomplete(interaction: discord.Interaction, current: str):
    core = getattr(interaction.client, "core_database", None)
    if core:
        config = await CoreConfiguration(core).guild(interaction.guild_id) if interaction.guild_id else None
        if not config or not config.module_enabled("realm_profiles"):
            return []
        return [app_commands.Choice(name=row["name"][:100], value=str(row["id"]))
                for row in await CoreMRP(core).listings(interaction.guild_id, current)]
    if not legacy_realm_guild(interaction.guild_id) or not module_enabled(interaction.guild_id, "realm_profiles"):
        return []
    return (await realm_name_autocomplete(interaction, current))[:25]


class RealmProfileCommands(app_commands.Group, name="directory", description="Realm directory"):
    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot

    @app_commands.command(name="view", description="View a Realm Profile")
    @app_commands.autocomplete(realm=directory_autocomplete)
    async def view(self, interaction: discord.Interaction, realm: str = None):
        """View the Realm card, with an embed fallback."""
        core = getattr(self.bot, "core_database", None)
        if core:
            await self.view_core(interaction, realm, core)
            return
        if not legacy_realm_guild(interaction.guild_id) or not module_enabled(interaction.guild_id, "realm_profiles"):
            await deny(interaction)
            return
        if realm:
            realm_profile = guild_realm_profile(interaction.guild, realm)
        else:
            realm_profile = guild_realm_profiles(interaction.guild).where(
                RealmProfile.channel_id == str(interaction.channel_id), RealmProfile.archived == False,
            ).first()
            if realm_profile is None:
                realm_profile = guild_realm_profile(interaction.guild, getattr(interaction.channel, "name", ""))
        realm_name = realm_profile.realm_name if realm_profile else realm or "this channel"

        if not realm_profile:
            await interaction.response.send_message(
                f"No active profile found for realm '{realm_name}'", ephemeral=True
            )
            return

        try:
            await interaction.response.defer(ephemeral=True)

            from utils.realm_profiles.__rp_logic import generate_realm_profile_card

            image_bytes, error = await generate_realm_profile_card(interaction, realm_name)

            if error:
                await interaction.followup.send(error, ephemeral=True)
            else:
                file = discord.File(image_bytes, filename="realm_profile_card.png")
                await interaction.followup.send(
                    file=file,
                    view=DirectoryCard(interaction, self, realm_profile),
                    ephemeral=True,
                )

        except Exception as e:
            _log.error(
                f"Error generating realm card for {realm_name}: {e}", exc_info=True
            )
            from utils.realm_profiles.__rp_logic import create_realm_embed

            embed = create_realm_embed(realm_profile)
            await interaction.followup.send(
                embed=embed,
                view=DirectoryCard(interaction, self, realm_profile),
                ephemeral=True,
            )

    async def view_core(self, interaction, realm, core):
        config = await CoreConfiguration(core).guild(interaction.guild_id) if interaction.guild_id else None
        if not config or not config.module_enabled("realm_profiles"):
            await deny(interaction)
            return
        repository = CoreMRP(core)
        if realm and realm.isascii() and realm.isdecimal() and 0 < int(realm) < 2**64:
            listing = await repository.listing(interaction.guild_id, int(realm))
        elif realm:
            candidates = await repository.listings(interaction.guild_id, realm)
            matches = [row for row in candidates if row["name"].casefold() == realm.casefold()]
            listing = matches[0] if len(matches) == 1 else None
        else:
            listing = None
        if not listing or listing.get("archived"):
            await interaction.response.send_message("Choose an active Realm listing.", ephemeral=True)
            return
        details = json.loads(listing["details"])
        embed = discord.Embed(
            title=f"{listing['emoji'] or ''} {listing['name']}".strip()[:256],
            description=(details.get("long_desc") or details.get("short_desc") or "")[:4096],
        )
        await interaction.response.send_message(embed=embed, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="apply", description="Apply to list your Realm in the directory.")
    async def apply(self, interaction: discord.Interaction):
        if getattr(self.bot, "core_database", None):
            await interaction.response.send_message("Application submission is paused until a Beta review destination is configured.", ephemeral=True)
            return
        if legacy_realm_guild(interaction.guild_id) and module_enabled(interaction.guild_id, "realm_management"):
            await AdminRealmManagement.apply_for_realm.callback(AdminRealmManagement(self.bot), interaction)
        else:
            await deny(interaction)

    @app_commands.command(name="manage", description="Review and manage Realm directory listings.")
    async def manage(self, interaction: discord.Interaction):
        core = getattr(self.bot, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(interaction.guild_id)
            if not config or not config.module_enabled("realm_management") or not (
                discord_administrator(interaction.guild, interaction.user)
                or await CoreConfiguration(core).permit_tier(interaction.user.id) >= 3
            ):
                await deny(interaction)
                return
            applications = await CoreMRP(core).applications(interaction.guild_id)
            counts = {}
            for row in applications:
                counts[row["status"]] = counts.get(row["status"], 0) + 1
            summary = "\n".join(f"{discord.utils.escape_markdown(str(status))} · {count}" for status, count in sorted(counts.items()))
            recent = "\n".join(f"#{row['id']} · {discord.utils.escape_markdown(row['name'])}" for row in applications[:10])
            embed = discord.Embed(title="Realm applications", description=summary or "No applications.")
            if recent:
                embed.add_field(name="Recent applications", value=recent[:1024], inline=False)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        if not (legacy_realm_guild(interaction.guild_id) and
                (directory_admin(interaction) or discord_administrator(interaction.guild, interaction.user))):
            await deny(interaction)
            return
        await interaction.response.send_message(
            pending_applications(interaction), view=DirectoryManagement(interaction, self), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="checkins", description="Manage monthly Realm check-ins.")
    async def checkins(self, interaction: discord.Interaction):
        core = getattr(self.bot, "core_database", None)
        if core:
            config = await CoreConfiguration(core).guild(interaction.guild_id)
            if not config or not config.module_enabled("realm_profiles") or not discord_administrator(interaction.guild, interaction.user):
                await deny(interaction)
                return
            month = datetime.now(ZoneInfo(config.timezone)).date().replace(day=1)
            checkins = await CoreMRP(core).checkins(interaction.guild_id, month)
            description = "\n".join(
                f"{discord.utils.escape_markdown(row['name'])} · {'Checked in' if row['checked_in_at'] else 'Pending'}"
                for row in checkins
            )
            await interaction.response.send_message(
                embed=discord.Embed(title=f"Realm check-ins · {month:%B %Y}", description=description[:4096] or "No active listings."),
                ephemeral=True,
            )
            return
        if not checkin_admin(interaction):
            await deny(interaction)
            return
        panel = CheckinManagement(interaction, self)
        await self.checkin_status(interaction, panel=panel)

    @app_commands.command(name="owner-checkin", description="Privately record a monthly check-in for a Realm you own.")
    async def owner_checkin(self, interaction: discord.Interaction):
        from utils.minecraft.admin import ConfirmOperation, PagedSelection

        core = getattr(self.bot, "core_database", None)
        if not core or not await self.bot.core_module_enabled(interaction.guild_id, "realm_profiles"):
            await deny(interaction)
            return
        repo = CoreMRP(core)
        await interaction.response.defer(ephemeral=True, thinking=True)
        listings = await repo.owned_checkin_listings(interaction.guild_id, interaction.user.id)
        if not listings:
            await interaction.edit_original_response(content="No active Realm listings belong to your Discord account.")
            return

        class OwnerConfirm(ConfirmOperation):
            async def interaction_check(self, clicked):
                if (clicked.guild_id, clicked.user.id) == (self.guild_id, self.actor):
                    if await clicked.client.core_module_enabled(clicked.guild_id, "realm_profiles"):
                        return True
                await clicked.response.send_message("This check-in is unavailable.", ephemeral=True)
                return False

        class OwnerSelector(PagedSelection):
            interaction_check = OwnerConfirm.interaction_check

        async def choose(selected, listing):
            async def confirm(confirmed):
                await confirmed.response.defer()
                config = await CoreConfiguration(core).guild(confirmed.guild_id)
                month = datetime.now(ZoneInfo(config.timezone)).date().replace(day=1)
                try:
                    recorded = await repo.owner_checkin(confirmed.guild_id, confirmed.user.id,
                                                        confirmed.user.display_name, listing["id"], month)
                except PermissionError as error:
                    await confirmed.edit_original_response(content=str(error), view=None)
                    return
                status = "Check-in recorded." if recorded else "This Realm is already checked in for the month."
                await confirmed.edit_original_response(content=status, view=None)
            await selected.response.edit_message(content="Record this Realm's monthly check-in?",
                                                 view=OwnerConfirm(selected, confirm))

        await interaction.edit_original_response(content="Choose an active Realm listing you own.",
                                                 view=OwnerSelector(interaction, [(row["name"], row) for row in listings], choose))

    async def open_realm_panel(self, interaction: discord.Interaction, realm_name: str):
        realm_profile = guild_realm_profile(interaction.guild, realm_name)
        if not realm_profile:
            await interaction.response.send_message(
                f"No active profile found for realm '{realm_name}'", ephemeral=True
            )
            return

        if not has_realm_operator_role(interaction.user, realm_name):
            await interaction.response.send_message(
                f"🚫 You must have the `{realm_name} OP` role to manage this realm.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"🔧 Opening management panel for `{realm_name}`.",
            view=RealmManagerPanel(interaction.user, realm_name),
            ephemeral=True,
        )

    async def assign_owner(
        self,
        interaction: discord.Interaction,
        realm_name: str,
        owner: discord.Member,
    ):
        realm_profile = guild_realm_profile(interaction.guild, realm_name)
        if not realm_profile:
            await interaction.response.send_message(
                f"No active profile found for realm '{realm_name}'", ephemeral=True
            )
            return

        realm_profile.discord_name = owner.name
        realm_profile.discord_id = str(owner.id)
        realm_profile.save(only=[RealmProfile.discord_name, RealmProfile.discord_id])

        await interaction.response.send_message(
            f"✅ Realm owner for **{realm_name}** set to "
            f"`{owner.name}` (`{owner.id}`).",
            ephemeral=True,
        )

    async def checkin(self, interaction: discord.Interaction, realm_name: str):
        realm_profile = guild_realm_profile(interaction.guild, realm_name)
        if not realm_profile:
            await interaction.response.send_message(
                f"No active profile found for realm '{realm_name}'", ephemeral=True
            )
            return

        if not user_can_checkin_realm(interaction.user, realm_profile):
            await interaction.response.send_message(
                f"🚫 You must have the `{realm_name} OP` role to check in this realm.",
                ephemeral=True,
            )
            return

        existing = get_realm_checkin(realm_profile, interaction.guild_id)
        if existing:
            await interaction.response.send_message(
                f"✅ **{realm_name}** is already checked in for "
                f"{display_checkin_month()} "
                f"(last checked in on {existing.checked_in_at:%Y-%m-%d} UTC).",
                ephemeral=True,
            )
            return

        record_realm_checkin(
            realm_profile,
            interaction.guild,
            interaction.user,
            method="slash",
        )

        await interaction.response.send_message(
            f"✅ **{realm_name}** has been checked in for {display_checkin_month()}.",
            ephemeral=True,
        )

    async def checkin_status(
        self,
        interaction: discord.Interaction,
        include_archived: bool = False,
        panel=None,
    ):
        checkin_month = current_checkin_month()
        checked_in, missing = get_checkin_status(
            interaction.guild,
            include_archived=include_archived,
            checkin_month=checkin_month,
        )
        query = guild_realm_profiles(interaction.guild).order_by(RealmProfile.realm_name)
        if not include_archived:
            query = query.where(RealmProfile.archived == False)

        embed = discord.Embed(
            title=f"Realm Check-In Summary — {display_checkin_month(checkin_month)}",
            color=discord.Color.green() if not missing else discord.Color.orange(),
        )
        embed.description = (
            f"Checked in: **{len(checked_in)}**\n"
            f"Missing: **{len(missing)}**\n"
            f"Total shown: **{len(checked_in) + len(missing)}**"
        )

        detail_lines: list[str] = []
        for realm_profile in query:
            checkin = get_realm_checkin(
                realm_profile,
                interaction.guild_id,
                checkin_month,
            )
            checked = realm_profile_is_checked_in(realm_profile, checkin_month)
            status = "Checked in" if checked else "Missing"
            op_role = _format_op_role(realm_profile)
            last_seen = (
                f"{realm_profile.last_checkin_at:%Y-%m-%d} UTC"
                if realm_profile.last_checkin_at
                else "Never"
            )
            actor = checkin.checked_in_by_name if checkin else "None"
            method = checkin.method if checkin else "None"
            archived = " archived" if realm_profile.archived else ""
            detail_lines.append(
                f"{realm_profile.emoji} **{realm_profile.realm_name}**{archived}: "
                f"{status}\n"
                f"OP: {op_role} | Last: {last_seen} | By: {actor} | Method: {method}"
            )

        chunks = _chunk_field_lines(detail_lines)
        start = 0
        if panel:
            panel.page_count = (len(chunks) + 3) // 4
            panel.page = min(panel.page, panel.page_count - 1)
            panel.previous.disabled = panel.page == 0
            panel.following.disabled = panel.page + 1 == panel.page_count
            start = panel.page * 4
            embed.set_footer(text=f"Page {panel.page + 1} of {panel.page_count}")
        for index, chunk in enumerate(chunks[start:start + 4], start=1):
            field_name = "Realm Details" if index == 1 else f"Realm Details {index}"
            embed.add_field(name=field_name, value=chunk, inline=False)

        if panel and interaction.type is discord.InteractionType.component:
            await interaction.response.edit_message(embed=embed, view=panel)
        else:
            await interaction.response.send_message(embed=embed, view=panel, ephemeral=True)

    async def reset_checkins(self, interaction: discord.Interaction, checkin_month):
        start, end = _checkin_month_bounds(checkin_month)
        with database.db.atomic():
            deleted = (
                database.RealmCheckIn.delete()
                .where(
                    (database.RealmCheckIn.guild_id == str(interaction.guild_id))
                    & (database.RealmCheckIn.checkin_month == checkin_month)
                )
                .execute()
            )
            RealmProfile.update(checkin=False, last_checkin_at=None).where(
                guild_realm_scope(interaction.guild), RealmProfile.last_checkin_at >= start, RealmProfile.last_checkin_at < end,
            ).execute()
        await interaction.response.send_message(
            f"✅ Reset {deleted} realm check-in record(s) for "
            f"{display_checkin_month(checkin_month)}.",
            ephemeral=True,
        )

    async def post_checkin(self, interaction: discord.Interaction, force: bool = False):
        if not interaction.guild:
            await interaction.response.send_message(
                "This command must be used in a server.", ephemeral=True
            )
            return

        bot_data = database.BotData.get_or_none(
            database.BotData.server_id == str(interaction.guild.id)
        )
        if not bot_data:
            await interaction.response.send_message(
                "❌ BotData not found for this server.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        messages = await post_monthly_checkin_message(
            interaction.guild,
            bot_data,
            force=force,
        )
        if messages is None:
            await interaction.followup.send(
                "ℹ️ This month's check-in message has already been posted. "
                "Choose Force Post to post another one.",
                ephemeral=True,
            )
            return

        channel_mention = messages[0].channel.mention
        message_count = len(messages)
        await interaction.followup.send(
            f"✅ Posted {message_count} monthly realm check-in message(s) in "
            f"{channel_mention}.",
            ephemeral=True,
        )


async def deny(interaction):
    await interaction.response.send_message("This Realm directory action is unavailable to you.", ephemeral=True)


def checkin_admin(interaction):
    return (legacy_realm_guild(interaction.guild_id) and module_enabled(interaction.guild_id, "realm_profiles")
            and discord_administrator(interaction.guild, interaction.user))


def directory_admin(interaction):
    return (legacy_realm_guild(interaction.guild_id) and module_enabled(interaction.guild_id, "realm_management")
            and platform_administrator(interaction.user.id))


class DirectoryPanel(discord.ui.View):
    def __init__(self, interaction, commands):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.commands = commands

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.actor_id and interaction.guild_id == self.guild_id
                and legacy_realm_guild(self.guild_id)):
            return True
        await deny(interaction)
        return False


class DirectoryCard(DirectoryPanel):
    def __init__(self, interaction, commands, realm):
        super().__init__(interaction, commands)
        self.realm_id = realm.entry_id
        link = create_realm_channel_link_view(realm, self.guild_id)
        if link:
            button = link.children[0]
            link.remove_item(button)
            self.add_item(button)
        if not has_realm_operator_role(interaction.user, realm.realm_name):
            self.remove_item(self.edit)
        if not user_can_checkin_realm(interaction.user, realm):
            self.remove_item(self.checkin)
        if operator_role(interaction, realm) is None:
            self.remove_item(self.operators)

    def realm(self, interaction):
        return guild_realm_profiles(interaction.guild).where(
            RealmProfile.entry_id == self.realm_id, RealmProfile.archived == False,
        ).first()

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if module_enabled(self.guild_id, "realm_profiles") and self.realm(interaction):
            return True
        await deny(interaction)
        return False

    @discord.ui.button(label="Edit Profile")
    async def edit(self, interaction, button):
        await self.commands.open_realm_panel(interaction, self.realm(interaction).realm_name)

    @discord.ui.button(label="Check In")
    async def checkin(self, interaction, button):
        await self.commands.checkin(interaction, self.realm(interaction).realm_name)

    @discord.ui.button(label="Manage Operators")
    async def operators(self, interaction, button):
        if operator_role(interaction, self.realm(interaction)) is None:
            await deny(interaction)
            return
        await interaction.response.send_message(
            "Select a member, then add or remove this Realm's operator role.",
            view=RealmOperators(interaction, self), ephemeral=True,
        )


def operator_role(interaction, realm):
    if (realm is None or not legacy_realm_guild(interaction.guild_id)
            or not module_enabled(interaction.guild_id, "realm_management")):
        return None
    roles = interaction.user.roles
    if not (any(role.name == "Realm OP" for role in roles) or platform_administrator(interaction.user.id, tier=1)):
        return None
    role_id = str(realm.op_role_id or "")
    role = interaction.guild.get_role(int(role_id)) if role_id.isdecimal() and int(role_id) else None
    if role is None:
        role = discord.utils.get(interaction.guild.roles, name=f"{realm.realm_name} OP")
    bot_member = interaction.guild.me
    if (role is None or role not in roles or role.name == "Realm OP" or role.id == 683430456490065959
            or role.managed or role.is_default() or role.permissions.administrator or role.permissions.manage_roles
            or role.permissions.manage_guild or bot_member is None
            or not bot_member.guild_permissions.manage_roles or role >= bot_member.top_role):
        return None
    return role


class RealmOperators(DirectoryPanel):
    def __init__(self, interaction, card):
        super().__init__(interaction, card.commands)
        self.card = card
        self.member_id = None

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Choose a member")
    async def member(self, interaction, select):
        self.member_id = select.values[0].id
        await interaction.response.defer()

    @discord.ui.button(label="Add Operator")
    async def add(self, interaction, button):
        await self.change(interaction, "add")

    @discord.ui.button(label="Remove Operator")
    async def remove(self, interaction, button):
        await self.change(interaction, "remove")

    async def change(self, interaction, action):
        role = operator_role(interaction, self.card.realm(interaction))
        target = interaction.guild.get_member(self.member_id) if self.member_id else None
        if (role is None or target is None or target.id == interaction.guild.owner_id
                or target.top_role >= interaction.guild.me.top_role):
            await deny(interaction)
            return
        await OperatorCommands.manage_operators.callback(
            OperatorCommands(interaction.client), interaction, action, target, role=role,
        )


class CheckinManagement(DirectoryPanel):
    def __init__(self, interaction, commands):
        super().__init__(interaction, commands)
        self.include_archived = False
        self.page = 0
        self.page_count = 1

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if checkin_admin(interaction):
            return True
        await deny(interaction)
        return False

    @discord.ui.button(label="Include Archived")
    async def archived(self, interaction, button):
        self.include_archived = not self.include_archived
        self.page = 0
        button.label = "Hide Archived" if self.include_archived else "Include Archived"
        await self.commands.checkin_status(interaction, self.include_archived, panel=self)

    @discord.ui.button(label="Post Announcement")
    async def announce(self, interaction, button):
        await self.commands.post_checkin(interaction)

    @discord.ui.button(label="Force Post")
    async def force(self, interaction, button):
        await self.commands.post_checkin(interaction, force=True)

    @discord.ui.button(label="Previous", row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        await self.commands.checkin_status(interaction, self.include_archived, panel=self)

    @discord.ui.button(label="Next", row=1)
    async def following(self, interaction, button):
        self.page = min(self.page_count - 1, self.page + 1)
        await self.commands.checkin_status(interaction, self.include_archived, panel=self)

    @discord.ui.button(label="Reset Current Month", style=discord.ButtonStyle.danger)
    async def reset(self, interaction, button):
        month = current_checkin_month()
        await interaction.response.send_message(
            f"Reset check-ins for {display_checkin_month(month)}?",
            view=ConfirmMonthReset(interaction, self.commands, month), ephemeral=True,
        )


class ConfirmMonthReset(DirectoryPanel):
    def __init__(self, interaction, commands, month):
        super().__init__(interaction, commands)
        self.month = month

    @discord.ui.button(label="Confirm Reset", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not checkin_admin(interaction) or current_checkin_month() != self.month:
            await deny(interaction)
            return
        self.stop()
        await self.commands.reset_checkins(interaction, self.month)


def pending_applications(interaction):
    if not directory_admin(interaction):
        return "Select a directory action."
    apps = database.RealmApplications
    rows = apps.select().where(apps.approval == False).order_by(apps.entry_id).limit(12)
    lines = [f"#{row.entry_id} · {row.realm_name[:100]} · {row.discord_name[:45]}" for row in rows]
    return "Pending applications\n" + ("\n".join(lines) or "None.")


class DirectoryManagement(DirectoryPanel):
    def __init__(self, interaction, commands):
        super().__init__(interaction, commands)
        if not directory_admin(interaction):
            for item in (self.approve, self.archive, self.sync_ids):
                self.remove_item(item)
        if not discord_administrator(interaction.guild, interaction.user):
            self.remove_item(self.assign)

    @discord.ui.button(label="Approve Application")
    async def approve(self, interaction, button):
        if directory_admin(interaction):
            await interaction.response.send_modal(DirectoryAction(self, "Approve Application", "Application number"))
        else:
            await deny(interaction)

    @discord.ui.button(label="Archive Listing", style=discord.ButtonStyle.danger)
    async def archive(self, interaction, button):
        if directory_admin(interaction):
            await interaction.response.send_modal(DirectoryAction(self, "Archive Listing", "Realm name"))
        else:
            await deny(interaction)

    @discord.ui.button(label="Sync Channel and Role IDs")
    async def sync_ids(self, interaction, button):
        if directory_admin(interaction):
            cog = AdminRealmManagement(interaction.client)
            await cog.sync_realm_ids.callback(cog, interaction)
        else:
            await deny(interaction)

    @discord.ui.button(label="Assign Owner")
    async def assign(self, interaction, button):
        if checkin_admin(interaction):
            await interaction.response.send_modal(DirectoryAction(self, "Assign Owner", "Realm name"))
        else:
            await deny(interaction)


class DirectoryAction(discord.ui.Modal):
    def __init__(self, panel, action, label):
        super().__init__(title=action)
        self.panel = panel
        self.action = action
        self.target = discord.ui.TextInput(label=label, max_length=100)
        self.add_item(self.target)
        if action == "Assign Owner":
            self.owner = discord.ui.TextInput(label="New owner's Discord ID", max_length=22)
            self.add_item(self.owner)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        target = self.target.value.strip()
        if self.action == "Assign Owner":
            owner_id = self.owner.value.strip()
            owner = interaction.guild.get_member(int(owner_id)) if owner_id.isdecimal() else None
            if not checkin_admin(interaction) or owner is None:
                await deny(interaction)
                return
            await self.panel.commands.assign_owner(interaction, target, owner)
            return
        if not directory_admin(interaction):
            await deny(interaction)
            return
        if self.action == "Approve Application":
            if not target.isdecimal() or len(target) > 10:
                await interaction.response.send_message("Enter a valid application number.", ephemeral=True)
                return
            cog = AdminRealmManagement(interaction.client)
            await cog.approve_realm.callback(cog, interaction, int(target))
            return
        if guild_realm_profile(interaction.guild, target) is None:
            await interaction.response.send_message("Active Realm listing not found.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Archive {discord.utils.escape_markdown(target)}?",
            view=ConfirmArchive(interaction, self.panel.commands, target), ephemeral=True,
        )


class ConfirmArchive(DirectoryPanel):
    def __init__(self, interaction, commands, target):
        super().__init__(interaction, commands)
        self.target = target

    @discord.ui.button(label="Confirm Archive", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not directory_admin(interaction) or guild_realm_profile(interaction.guild, self.target) is None:
            await deny(interaction)
            return
        self.stop()
        cog = AdminRealmManagement(interaction.client)
        await cog.archive_realm.callback(cog, interaction, self.target)
