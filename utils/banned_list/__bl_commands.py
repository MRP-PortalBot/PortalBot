from utils.core_features.__guild import legacy_moderator, module_enabled
# utils/banned_list/__bl_commands.py

import discord
import datetime
from typing import Literal, get_args
from discord import app_commands, ui
from discord.ext import commands
from utils.database import __database as database
from utils.database.core_configuration import BETA_GUILD, CoreConfiguration
from utils.database.core_mrp import CoreMRP
from utils.helpers.__logging_module import get_log
from utils.admin.bot_management.__bm_logic import (
    get_bot_data_for_server,
)
from utils.helpers.__pagination import PaginatorView

from .__bl_logic import create_ban_embed, entry_to_user_data_dict
from .__bl_views import return_banishblacklistform_modal

_log = get_log(__name__)


async def moderation_allowed(interaction):
    core = getattr(interaction.client, "core_database", None)
    if not core:
        return module_enabled(interaction.guild_id, "moderation") and legacy_moderator(interaction)
    if interaction.guild_id != BETA_GUILD or not await interaction.client.core_module_enabled(BETA_GUILD, "moderation"):
        return False
    actor = interaction.user
    return actor.guild_permissions.administrator or await CoreConfiguration(core).delegated_role(
        BETA_GUILD, "moderation", (role.id for role in actor.roles if not role.managed and not role.is_default()),
    )


class BannedListCommands(commands.GroupCog, name="banned-list"):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="report", description="Add a person to the banned list.")
    @app_commands.describe(
        discord_id="The Discord ID of the user to banish",
        gamertag="The gamertag of the user to banish",
        originating_realm="The realm the user is being banned from",
        ban_type="The type of ban that was applied",
    )
    @app_commands.check(moderation_allowed)
    async def banish_user(
        self,
        interaction: discord.Interaction,
        discord_id: str,
        gamertag: str,
        originating_realm: str,
        ban_type: Literal["Temporary", "Permanent"],
    ):
        if getattr(self.bot, "core_database", None):
            await interaction.response.send_message("Reports require an approved Beta moderation destination.", ephemeral=True)
            return
        found_user = await self.fetch_user(interaction, discord_id)
        if not found_user:
            return

        view = return_banishblacklistform_modal(
            self.bot, found_user, gamertag, originating_realm, ban_type,
            actor_id=interaction.user.id,
        )
        await interaction.response.send_modal(view)

    @app_commands.command(name="search", description="Search the banned list.")
    @app_commands.describe(search_term="The term to search for in the banned list")
    @app_commands.check(moderation_allowed)
    async def search(self, interaction: discord.Interaction, *, search_term: str):
        core = getattr(self.bot, "core_database", None)
        if core:
            results = await CoreMRP(core).moderation_search(interaction.guild_id, search_term)
            lines = [" · ".join(str(part) for part in (f"#{row['id']}", row["subject_discord_name"],
                     row["gamertag_raw"], row["banned_from"], row["ban_type"]) if part) for row in results]
            text = discord.utils.escape_markdown("\n".join(lines)[:1850])[:1950]
            await interaction.response.send_message(text or "No records found.", ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())
            return
        database_fields = [
            database.MRP_Blacklist_Data.DiscUsername,
            database.MRP_Blacklist_Data.DiscID,
            database.MRP_Blacklist_Data.Gamertag,
            database.MRP_Blacklist_Data.BannedFrom,
            database.MRP_Blacklist_Data.KnownAlts,
            database.MRP_Blacklist_Data.ReasonforBan,
            database.MRP_Blacklist_Data.DateofIncident,
            database.MRP_Blacklist_Data.TypeofBan,
            database.MRP_Blacklist_Data.DatetheBanEnds,
            database.MRP_Blacklist_Data.entryid,
            database.MRP_Blacklist_Data.BanReporter,
        ]

        results = []
        for field in database_fields:
            query = database.MRP_Blacklist_Data.select().where(
                field.contains(search_term)
            )
            if query.exists():
                results.extend(query)

        if not results:
            embed = discord.Embed(
                title="Bannedlist Search",
                description=f"Requested by: {interaction.user.mention}",
                color=discord.Color.green(),
            )
            embed.add_field(
                name="No Results!", value=f"No results found for '{search_term}'"
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        async def populate_page(embed: discord.Embed, page: int):
            entry = results[page - 1]
            user_data = entry_to_user_data_dict(entry)
            return create_ban_embed(entry.entryid, interaction, user_data, {})

        results[:] = list({entry.entryid: entry for entry in results}.values())
        embed = await populate_page(discord.Embed(), 1)
        embed.set_footer(text=f"Page 1 of {len(results)}")
        view = BannedListResults(interaction, embed, populate_page, results, self)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    async def edit(
        self,
        interaction: discord.Interaction,
        entry_id: int,
        modify: Literal[
            "Ban Reporter",
            "Discord Username",
            "Discord ID",
            "Gamertag",
            "Realm Banned from",
            "Known Alts",
            "Ban Reason",
            "Date of Incident",
            "Type of Ban",
            "Ban End Date",
        ],
        new_value: str,
    ):
        query = database.MRP_Blacklist_Data.get_or_none(
            database.MRP_Blacklist_Data.entryid == entry_id
        )

        if not query:
            await interaction.response.send_message(
                "Invalid Entry ID. Please check the ID and try again.", ephemeral=True
            )
            return

        field_mapping = {
            "Ban Reporter": "BanReporter",
            "Discord Username": "DiscUsername",
            "Discord ID": "DiscID",
            "Gamertag": "Gamertag",
            "Realm Banned from": "BannedFrom",
            "Known Alts": "KnownAlts",
            "Ban Reason": "ReasonforBan",
            "Date of Incident": "DateofIncident",
            "Type of Ban": "TypeofBan",
            "Ban End Date": "DatetheBanEnds",
        }

        if modify in ["Date of Incident", "Ban End Date"]:
            try:
                datetime.datetime.strptime(new_value, "%d-%m-%Y")
            except ValueError:
                await interaction.response.send_message(
                    "Invalid date format. Use DD-MM-YYYY.", ephemeral=True
                )
                return

        old_value = getattr(query, field_mapping[modify])
        setattr(query, field_mapping[modify], new_value)
        query.save(only=[getattr(database.MRP_Blacklist_Data, field_mapping[modify])])

        # Log the update to the configured banned list channel
        bot_data = get_bot_data_for_server(interaction.guild.id)
        log_channel = interaction.guild.get_channel(int(bot_data.bannedlist_response_channel)) if bot_data else None

        log_embed = discord.Embed(
            title="✏️ Blacklist Entry Updated",
            description=f"{interaction.user.mention} updated **{modify}** on Entry ID `{entry_id}`.",
            color=discord.Color.orange(),
        )
        log_embed.add_field(name="Old Value", value=f"`{str(old_value)[:1000]}`", inline=True)
        log_embed.add_field(name="New Value", value=f"`{new_value[:1000]}`", inline=True)
        log_embed.set_footer(
            text=f"Updated by {interaction.user.display_name}",
            icon_url=interaction.user.display_avatar.url,
        )

        if log_channel:
            try:
                await log_channel.send(embed=log_embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                _log.warning("Could not post banned-list change audit for entry %s", entry_id)

        await interaction.response.send_message(
            f"✅ Updated **{modify}** from **{old_value}** to **{new_value}** for Entry ID: `{entry_id}`.",
            ephemeral=True,
        )

    async def fetch_user(self, interaction: discord.Interaction, discord_id: str):
        try:
            return await self.bot.fetch_user(discord_id)
        except discord.NotFound:
            await interaction.response.send_message(
                "Invalid Discord ID!", ephemeral=True
            )
            return None
        except Exception as e:
            _log.error(f"fetch_user error: {e}", exc_info=True)
            await interaction.response.send_message(
                "Error fetching user.", ephemeral=True
            )
            return None


class BannedListResults(PaginatorView):
    def __init__(self, interaction, embed, populate_page, results, commands):
        super().__init__(interaction, embed, populate_page, len(results), timeout=300)
        self.results = results
        self.commands = commands
        self.permission_check = lambda i: module_enabled(i.guild_id, "moderation") and legacy_moderator(i)

    @ui.button(label="Edit Record")
    async def edit(self, interaction, button):
        entry = self.results[self.page - 1]
        await interaction.response.send_message(
            f"Select a field on entry #{entry.entryid}.",
            view=BannedListFields(self, entry.entryid), ephemeral=True,
        )


class BannedListFields(ui.View):
    def __init__(self, results, entry_id):
        super().__init__(timeout=120)
        self.results = results
        self.entry_id = entry_id
        self.field.options = [
            discord.SelectOption(label=label)
            for label in get_args(BannedListCommands.edit.__annotations__["modify"])
        ]

    async def interaction_check(self, interaction):
        return await self.results.interaction_check(interaction)

    @ui.select(placeholder="Field to edit")
    async def field(self, interaction, select):
        await interaction.response.send_modal(BannedListValue(self, select.values[0]))


class BannedListValue(ui.Modal, title="Edit banned-list record"):
    value = ui.TextInput(label="New value", style=discord.TextStyle.paragraph, max_length=900)

    def __init__(self, fields, label):
        super().__init__()
        self.fields = fields
        self.label = label

    async def on_submit(self, interaction):
        if await self.fields.interaction_check(interaction):
            await self.fields.results.commands.edit(interaction, self.fields.entry_id, self.label, self.value.value)


async def setup(bot):
    return BannedListCommands(bot)
    _log.info("✅ BannedListCommands cog loaded.")
