from utils.core_features.__guild import require_module
# utils/profile/__profile_views.py

import discord
from discord.ui import Button
from utils.helpers.__logging_module import get_log
from utils.database import __database as database
from utils.core_features.__common import get_profile_record
from utils.core_features.__guild import legacy_realm_guild
from utils.realm_profiles.__rp_logic import guild_realm_profiles

_log = get_log(__name__)


class RealmSelection(discord.ui.Select):
    def __init__(self, bot, user_id: int, guild, field: str, label: str, placeholder: str):
        self.bot = bot
        self.user_id = user_id
        self.field = field  # Either 'RealmsJoined' or 'RealmsAdmin'

        # Fetch active realms
        active_realms = (
            guild_realm_profiles(guild)
            .where(database.RealmProfile.archived == False)
            .order_by(database.RealmProfile.realm_name)
        )
        active_names = [realm.realm_name for realm in active_realms]

        # Fetch user profile
        profile = get_profile_record(self.bot, str(user_id))
        existing = []
        if profile:
            current_value = getattr(profile, self.field, "None")
            if current_value and current_value != "None":
                existing = [r.strip() for r in current_value.split(",")]

        # Build options
        options = [
            discord.SelectOption(
                label=name,
                value=name,
                default=name in existing,
            )
            for name in active_names
        ]

        super().__init__(
            placeholder=placeholder,
            min_values=0,
            max_values=len(options),
            options=options,
            custom_id=f"profile_set_realms_{field.lower()}",
            row=0 if field == "RealmsJoined" else 1,
        )

    async def callback(self, interaction: discord.Interaction):
        if not await require_module(interaction, "profile"):
            return
        if not legacy_realm_guild(interaction.guild_id) or interaction.user.id != self.user_id:
            await interaction.response.send_message("This profile belongs to another member.", ephemeral=True)
            return
        try:
            profile = get_profile_record(self.bot, str(self.user_id))
            if not profile:
                await interaction.response.send_message(
                    "Profile not found.", ephemeral=True
                )
                return

            setattr(
                profile, self.field, ", ".join(self.values) if self.values else "None"
            )
            profile.save(only=[getattr(database.PortalbotProfile, self.field)])

            _log.info(
                f"{self.field} updated for {interaction.user.display_name}: {getattr(profile, self.field)}"
            )
            await interaction.response.send_message(
                f"✅ Your {self.field} realms have been updated!", ephemeral=True
            )
        except Exception as e:
            _log.error("Error in realm selection callback", exc_info=True)
            await interaction.response.send_message(
                "An error occurred while updating realms.", ephemeral=True
            )


class RealmSelectionView(discord.ui.View):
    def __init__(self, bot, user_id: int, guild):
        super().__init__(timeout=None)

        # Label above OP Realms dropdown
        self.add_item(
            Button(
                label="OP Realms",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=0,
            )
        )

        op_dropdown = RealmSelection(
            bot,
            user_id,
            guild,
            field="RealmsAdmin",
            label="OP Realms",
            placeholder="Select realms you are an OP in...",
        )
        op_dropdown.row = 1
        self.add_item(op_dropdown)

        # Label above Member Realms dropdown
        self.add_item(
            Button(
                label="Member Realms",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=2,
            )
        )

        member_dropdown = RealmSelection(
            bot,
            user_id,
            guild,
            field="RealmsJoined",
            label="Member Realms",
            placeholder="Select realms you are a member of...",
        )
        member_dropdown.row = 3
        self.add_item(member_dropdown)


async def open_realm_selection_panel(bot, interaction):
    if not legacy_realm_guild(interaction.guild_id):
        await interaction.response.send_message("Realm information is unavailable in this server.", ephemeral=True)
        return
    await interaction.response.send_message(
        embed=discord.Embed(
            title="Select Your Realms",
            description=(
                "**🏰 Realms you are a member of:**\nUse the second dropdown to select realms you’ve joined.\n\n"
                "**🛡️ Realms you are an OP in:**\nUse the first dropdown below to select realms where you're an operator."
            ),
            color=discord.Color.blurple(),
        ),
        view=RealmSelectionView(bot, interaction.user.id, interaction.guild),
        ephemeral=True,
    )
