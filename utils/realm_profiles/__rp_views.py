from utils.core_features.__guild import require_module
# utils/realm_profiles/__rp_views.py

import re

import discord
from discord.ui import View, Button, Modal, TextInput, UserSelect
from utils.helpers.__logging_module import get_log
from utils.database.__database import RealmProfile
from utils.core_features.__guild import discord_administrator
from utils.realm_profiles.__rp_directory import APPLICATION_STATUSES, COMMUNITY_TYPES
from utils.realm_profiles.__rp_logic import (
    create_realm_channel_link_view,
    guild_realm_profiles,
    guild_realm_scope,
    guild_realm_profile,
    has_realm_operator_role,
    generate_realm_profile_card,
    save_image_from_url,
    _parse_world_start_date,
)

_log = get_log(__name__)


def _field_default(profile: RealmProfile, field_name: str) -> str | None:
    value = getattr(profile, field_name, None)
    if value is None:
        return None
    return str(value)


def _safe_member_count(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _channel_topic(description: object) -> str:
    text = str(description or "").strip()
    if not text:
        text = "The newest Realm on the Minecraft Realm Portal."
    return text[:1024]


def _realm_channel_name(realm_name: object, emoji: object) -> str:
    name = str(realm_name or "").strip().lower()
    name = re.sub(r"\s+", "-", name)
    emoji_text = str(emoji or "").strip()
    channel_name = f"{name}-{emoji_text}" if emoji_text else name
    return channel_name[:100]


def _realm_op_role_name(realm_name: object) -> str:
    return f"{str(realm_name or '').strip()} OP"[:100]


async def _get_realm_channel(
    interaction: discord.Interaction, profile: RealmProfile
) -> discord.TextChannel | None:
    channel_id = getattr(profile, "channel_id", None)
    if not channel_id or str(channel_id) == "0" or not interaction.guild:
        return None

    try:
        channel = interaction.guild.get_channel(int(channel_id))
    except (TypeError, ValueError):
        return None

    if channel is None:
        try:
            channel = await interaction.guild.fetch_channel(int(channel_id))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
            return None

    if not isinstance(channel, discord.TextChannel):
        return None

    return channel


async def _sync_realm_channel_topic(
    interaction: discord.Interaction, profile: RealmProfile
) -> bool:
    channel = await _get_realm_channel(interaction, profile)
    if channel is None:
        return False

    try:
        await channel.edit(topic=_channel_topic(profile.short_desc))
    except discord.HTTPException:
        return False
    return True


async def _sync_realm_channel_name(
    interaction: discord.Interaction, profile: RealmProfile
) -> bool:
    channel = await _get_realm_channel(interaction, profile)
    if channel is None:
        return False

    try:
        await channel.edit(name=_realm_channel_name(profile.realm_name, profile.emoji))
    except discord.HTTPException:
        return False
    return True


async def _sync_realm_op_role_name(
    interaction: discord.Interaction, profile: RealmProfile, old_realm_name: str
) -> bool:
    if not interaction.guild:
        return False

    role = None
    role_id = getattr(profile, "op_role_id", None)
    if role_id and str(role_id) != "0":
        try:
            role = interaction.guild.get_role(int(role_id))
        except (TypeError, ValueError):
            role = None

    if role is None:
        old_role_name = _realm_op_role_name(old_realm_name)
        role = discord.utils.get(interaction.guild.roles, name=old_role_name)

    if role is None:
        return False

    try:
        await role.edit(name=_realm_op_role_name(profile.realm_name))
    except discord.HTTPException:
        return False

    if str(getattr(profile, "op_role_id", "0") or "0") != str(role.id):
        profile.op_role_id = str(role.id)
        profile.save()

    return True


class RealmManagerPanel(View):
    def __init__(self, user: discord.User, realm_name: str):
        super().__init__(timeout=300)
        self.user = user
        self.realm_name = realm_name

        self.add_item(ViewProfileButton(label="📜 View Profile"))
        self.add_item(EditProfileSectionButton("Identity", "🪪 Identity"))
        self.add_item(EditProfileSectionButton("Descriptions", "📝 Descriptions"))
        self.add_item(EditProfileSectionButton("CurrentRealm", "⚙️ Current Realm"))
        self.add_item(EditProfileSectionButton("Addons", "🧩 Addons"))
        self.add_item(EditProfileSectionButton("Community", "👥 Community"))
        self.add_item(EditProfileSectionButton("Apply", "📨 Application settings"))
        self.add_item(EditProfileSectionButton("Admin", "🛡 Admin/Members"))
        self.add_item(EditRealmOwnerButton(label="👑 Realm Owner"))
        self.add_item(UploadLogoModalButton(label="🖼 Logo URL"))
        self.add_item(UploadBannerModalButton(label="🎏 Banner URL"))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await require_module(interaction, "realm_profiles"):
            return False
        expected_role_name = f"{self.realm_name} OP"

        if interaction.user.id != self.user.id or not has_realm_operator_role(
            interaction.user, self.realm_name
        ):
            await interaction.response.send_message(
                f"🚫 You must have the `{expected_role_name}` role to manage this realm.",
                ephemeral=True,
            )
            return False
        return True


# ---------- Buttons ----------


class ProfileSectionView(View):
    def __init__(self, user, profile, section):
        super().__init__(timeout=300)
        self.user = user
        self.profile_id = profile.entry_id
        self.realm_name = profile.realm_name
        self.section = section
        if section == "Identity":
            self.add_item(DirectoryInfoSelect("community_type", ("", *COMMUNITY_TYPES), profile))
            label = "Edit name and emoji"
        else:
            self.add_item(DirectoryInfoSelect("application_status", APPLICATION_STATUSES, profile))
            label = "Edit application instructions and invite"
        self.add_item(EditProfileSectionButton(section, label, open_modal=True))

    async def interaction_check(self, interaction):
        if not await require_module(interaction, "realm_profiles"):
            return False
        profile = guild_realm_profiles(interaction.guild).where(RealmProfile.entry_id == self.profile_id).first()
        if (interaction.user.id != self.user.id or not profile or profile.archived
                or not has_realm_operator_role(interaction.user, profile.realm_name)):
            await interaction.response.send_message(
                "You must have this realm's OP role to edit its profile.", ephemeral=True,
            )
            return False
        return True


class DirectoryInfoSelect(discord.ui.Select):
    def __init__(self, field, choices, profile):
        self.field = field
        current = getattr(profile, field, None) or ("" if field == "community_type" else "Not specified")
        super().__init__(
            placeholder="Community type" if field == "community_type" else "Application status",
            options=[discord.SelectOption(label=value or "Leave type blank", value=value or "blank",
                                          default=value == current) for value in choices],
        )

    async def callback(self, interaction):
        value = self.values[0]
        if self.field == "community_type" and value == "blank":
            value = ""
        field = getattr(RealmProfile, self.field)
        RealmProfile.update({field: value}).where(
            guild_realm_scope(interaction.guild),
            RealmProfile.entry_id == self.view.profile_id
        ).execute()
        profile = guild_realm_profiles(interaction.guild).where(RealmProfile.entry_id == self.view.profile_id).get()
        await interaction.response.edit_message(
            content="✅ Saved. The directory will refresh automatically.",
            view=ProfileSectionView(interaction.user, profile, self.view.section),
        )
        interaction.client.dispatch("realm_profile_updated")


class ViewProfileButton(Button):
    def __init__(self, label: str):
        super().__init__(style=discord.ButtonStyle.blurple, label=label)

    async def callback(self, interaction: discord.Interaction):
        try:
            await interaction.response.defer(ephemeral=True)

            _log.debug(
                f"Calling generate_realm_profile_card with user={interaction.user}, realm={self.view.realm_name}"
            )
            image_bytes, error = await generate_realm_profile_card(
                interaction, self.view.realm_name
            )

            if error:
                await interaction.followup.send(error, ephemeral=True)
                return

            profile = guild_realm_profile(interaction.guild, self.view.realm_name)
            file = discord.File(image_bytes, filename="realm_card.png")
            await interaction.followup.send(
                file=file,
                view=(
                    create_realm_channel_link_view(profile, interaction.guild_id)
                    if profile
                    else None
                ),
                ephemeral=True,
            )

        except Exception as e:
            _log.error(f"Error viewing profile: {e}", exc_info=True)
            await interaction.followup.send("Failed to load profile.", ephemeral=True)


class UploadLogoModalButton(Button):
    def __init__(self, label: str):
        super().__init__(style=discord.ButtonStyle.secondary, label=label)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            UploadImageModal("logo", self.view.realm_name)
        )


class UploadBannerModalButton(Button):
    def __init__(self, label: str):
        super().__init__(style=discord.ButtonStyle.secondary, label=label)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            UploadImageModal("banner", self.view.realm_name)
        )


class EditProfileSectionButton(Button):
    def __init__(self, section: str, label: str, open_modal: bool = False):
        super().__init__(style=discord.ButtonStyle.secondary, label=label)
        self.section = section
        self.open_modal = open_modal

    async def callback(self, interaction: discord.Interaction):
        profile = guild_realm_profile(interaction.guild, self.view.realm_name)
        if not profile:
            await interaction.response.send_message(
                f"⚠️ Realm profile `{self.view.realm_name}` was not found.",
                ephemeral=True,
            )
            return

        if self.section in ("Identity", "Apply") and not self.open_modal:
            title = "Identity" if self.section == "Identity" else "Application settings"
            await interaction.response.send_message(
                f"**{title}** — selections save immediately. Use the button to edit the text fields.",
                view=ProfileSectionView(interaction.user, profile, self.section),
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            RealmProfileEditModal(self.section, self.view.realm_name, profile)
        )


class EditRealmOwnerButton(Button):
    def __init__(self, label: str):
        super().__init__(style=discord.ButtonStyle.danger, label=label)

    async def callback(self, interaction: discord.Interaction):
        if not discord_administrator(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "🚫 Only admins can edit the stored realm owner.",
                ephemeral=True,
            )
            return

        profile = guild_realm_profile(interaction.guild, self.view.realm_name)
        if not profile:
            await interaction.response.send_message(
                f"⚠️ Realm profile `{self.view.realm_name}` was not found.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"Select the stored realm owner for **{self.view.realm_name}**.",
            view=RealmOwnerSelectView(interaction.user, self.view.realm_name),
            ephemeral=True,
        )


# ---------- Selects ----------


class RealmOwnerSelectView(View):
    def __init__(self, user: discord.User, realm_name: str):
        super().__init__(timeout=120)
        self.user = user
        self.realm_name = realm_name
        self.add_item(RealmOwnerUserSelect())

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await require_module(interaction, "realm_profiles"):
            return False
        if interaction.user.id != self.user.id or not discord_administrator(interaction.guild, interaction.user):
            await interaction.response.send_message(
                "🚫 Only the admin who opened this selector can use it.",
                ephemeral=True,
            )
            return False
        return True


class RealmOwnerUserSelect(UserSelect):
    def __init__(self):
        super().__init__(
            placeholder="Select the realm owner...",
            min_values=1,
            max_values=1,
        )

    async def callback(self, interaction: discord.Interaction):
        profile = guild_realm_profile(interaction.guild, self.view.realm_name)
        if not profile:
            await interaction.response.send_message(
                f"⚠️ Realm profile `{self.view.realm_name}` was not found.",
                ephemeral=True,
            )
            return

        owner = self.values[0]
        owner_name = owner.name
        profile.discord_name = owner_name
        profile.discord_id = str(owner.id)
        profile.save()

        await interaction.response.send_message(
            f"✅ Realm owner for **{self.view.realm_name}** set to {owner.mention}.",
            view=RealmManagerPanel(interaction.user, self.view.realm_name),
            ephemeral=True,
        )


# ---------- Modal ----------


class RealmProfileEditModal(Modal):
    SECTIONS = {
        "Identity": {
            "title": "Edit Realm Identity",
            "fields": [
                ("realm_name", "Realm Name", discord.TextStyle.short, True),
                ("emoji", "Emoji", discord.TextStyle.short, True),
            ],
        },
        "Descriptions": {
            "title": "Edit Descriptions",
            "fields": [
                ("short_desc", "Short Desc (also updates channel)", discord.TextStyle.long, True),
                ("long_desc", "Long Description", discord.TextStyle.long, True),
            ],
        },
        "CurrentRealm": {
            "title": "Edit Current Realm Facts",
            "fields": [
                ("gamemode", "Game Mode", discord.TextStyle.short, True),
                ("pvp", "PvP", discord.TextStyle.short, True),
                ("percent_player_sleep", "One Player Sleep", discord.TextStyle.short, True),
                ("world_start_date", "World Start Date (YYYY-MM-DD)", discord.TextStyle.short, True),
                ("play_style", "Play Style", discord.TextStyle.short, True),
            ],
        },
        "Community": {
            "title": "Edit Community Facts",
            "fields": [
                ("member_count", "Member Count", discord.TextStyle.short, True),
                ("community_age", "Community Age", discord.TextStyle.short, True),
                ("reset_schedule", "How Often Do Resets Occur?", discord.TextStyle.short, True),
                ("foreseeable_future", "Foreseeable Future", discord.TextStyle.long, True),
            ],
        },
        "Addons": {
            "title": "Edit Realm Addons",
            "fields": [
                ("realm_addons", "Realm Addons", discord.TextStyle.long, True),
            ],
        },
        "Apply": {
            "title": "Application settings",
            "fields": [
                ("application_process", "How to Apply", discord.TextStyle.long, True),
                ("portal_invite", "Portal Invite", discord.TextStyle.short, False),
            ],
        },
        "Admin": {
            "title": "Edit Admin/Members",
            "fields": [
                ("admin_team", "Admin Team", discord.TextStyle.long, True),
                ("members", "Members", discord.TextStyle.long, False),
            ],
        },
    }

    def __init__(self, section: str, realm_name: str, profile: RealmProfile):
        section_config = self.SECTIONS[section]
        super().__init__(title=section_config["title"])
        self.section = section
        self.realm_name = realm_name
        self.inputs: dict[str, TextInput] = {}

        for field_name, label, style, required in section_config["fields"]:
            text_input = TextInput(
                label=label,
                style=style,
                required=required,
                default=_field_default(profile, field_name),
                placeholder=(
                    "Changing this also updates the realm channel description."
                    if field_name == "short_desc"
                    else None
                ),
                max_length=4000 if style == discord.TextStyle.long else 250,
            )
            self.inputs[field_name] = text_input
            self.add_item(text_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_module(interaction, "realm_profiles"):
            return
        if not has_realm_operator_role(interaction.user, self.realm_name):
            await interaction.response.send_message("Realm operator permission is required.", ephemeral=True)
            return
        profile = guild_realm_profile(interaction.guild, self.realm_name)
        if not profile:
            await interaction.response.send_message(
                f"⚠️ Realm profile `{self.realm_name}` was not found.",
                ephemeral=True,
            )
            return

        updates: dict[str, object] = {}
        for field_name, text_input in self.inputs.items():
            value = str(text_input.value).strip()
            if field_name == "member_count":
                member_count = _safe_member_count(value)
                if member_count is None:
                    await interaction.response.send_message(
                        "Member Count must be a whole number.",
                        ephemeral=True,
                    )
                    return
                updates[field_name] = member_count
            elif field_name == "world_start_date":
                world_start_date = _parse_world_start_date(value)
                if world_start_date is None:
                    await interaction.response.send_message(
                        "World Start Date must be a date, preferably `YYYY-MM-DD`.",
                        ephemeral=True,
                    )
                    return
                updates[field_name] = world_start_date
            else:
                updates[field_name] = value

        await interaction.response.defer(ephemeral=True)
        old_realm_name = profile.realm_name
        for field_name, value in updates.items():
            setattr(profile, field_name, value)
        profile.save()

        channel_synced = False
        interaction.client.dispatch("realm_profile_updated")
        if "short_desc" in updates:
            channel_synced = await _sync_realm_channel_topic(interaction, profile)

        channel_name_synced = False
        if "realm_name" in updates or "emoji" in updates:
            channel_name_synced = await _sync_realm_channel_name(interaction, profile)

        role_name_synced = False
        if "realm_name" in updates:
            role_name_synced = await _sync_realm_op_role_name(
                interaction, profile, old_realm_name
            )

        if "realm_name" in updates:
            self.realm_name = str(updates["realm_name"])

        message = f"✅ Updated **{old_realm_name}**."
        if old_realm_name != self.realm_name:
            message = f"✅ Updated **{old_realm_name}** and renamed it to **{self.realm_name}**."
        if "short_desc" in updates:
            if channel_synced:
                message += "\n✅ Realm channel description updated."
            else:
                message += "\n⚠️ Profile saved, but I could not update the realm channel description."
        if "realm_name" in updates or "emoji" in updates:
            if channel_name_synced:
                message += "\n✅ Realm channel name updated."
            else:
                message += "\n⚠️ Profile saved, but I could not update the realm channel name."
        if "realm_name" in updates:
            if role_name_synced:
                message += "\n✅ Realm OP role name updated."
            else:
                message += "\n⚠️ Profile saved, but I could not update the realm OP role name."

        await interaction.followup.send(
            message,
            view=RealmManagerPanel(interaction.user, self.realm_name),
            ephemeral=True,
        )


class UploadImageModal(Modal):
    def __init__(self, image_type: str, realm_name: str):
        title = f"Upload {image_type.capitalize()} URL"
        super().__init__(title=title)
        self.image_type = image_type
        self.realm_name = realm_name

        self.url = TextInput(
            label=f"{image_type.capitalize()} Image URL",
            placeholder="Paste a valid image URL...",
            required=True,
        )
        self.add_item(self.url)

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_module(interaction, "realm_profiles"):
            return
        if not has_realm_operator_role(interaction.user, self.realm_name):
            await interaction.response.send_message("Realm operator permission is required.", ephemeral=True)
            return
        image_url = self.url.value.strip()
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            # Validate and save the image
            profile = guild_realm_profile(interaction.guild, self.realm_name)
            if not profile:
                await interaction.followup.send("Realm profile was not found.", ephemeral=True)
                return
            save_path = f"./data/images/realms/{self.image_type}s/{interaction.guild_id}_{profile.entry_id}_{self.image_type}.png"
            if not save_image_from_url(image_url, save_path):
                await interaction.followup.send(
                    "❌ Failed to upload the image. Make sure the URL points to a valid image.",
                    ephemeral=True,
                )
                return

            profile = guild_realm_profile(interaction.guild, self.realm_name)
            if not profile:
                await interaction.followup.send(
                    f"⚠️ Realm profile `{self.realm_name}` was not found.",
                    ephemeral=True,
                )
                return

            if self.image_type == "logo":
                profile.logo_url = save_path
            else:
                profile.banner_url = save_path
            profile.save()

            await interaction.followup.send(
                f"✅ {self.image_type.capitalize()} image updated for **{self.realm_name}**.",
                ephemeral=True,
            )
        except Exception as e:
            _log.error(f"Image upload failed for {self.realm_name}: {e}")
            await interaction.followup.send(
                "❌ Failed to upload the image. Make sure the URL points to a valid image.",
                ephemeral=True,
            )


def setup(bot):
    pass  # no persistent views needed right now
