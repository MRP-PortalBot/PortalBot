"""Approval and routing for registered MRP Realm channels."""
import json

import discord
from discord import app_commands

from utils.database.core_beta import rows
from utils.database.core_configuration import (
    BETA_GUILD, BETA_TEST_CHANNELS, MRP_OWNER_FILTER, MRP_OWNER_PARAMS, MRP_TEST_CHANNEL, MRP_TEST_GUILD, snowflake,
)
from utils.database.core_mrp import CoreMRP
from .applications import Applications, document
from .forms import KEY

REALMS = f"""SELECT l.id,l.name,l.owner_discord_id,o.role_id,o.channel_id,o.application_route
    FROM realm_listings l JOIN mrp_guild mg ON mg.guild_id=l.guild_id AND mg.singleton=1
    JOIN realm_listing_operators o ON o.guild_id=l.guild_id AND o.listing_id=l.id
    WHERE {MRP_OWNER_FILTER} AND l.archived=0"""


async def realm_channel(interaction):
    if interaction.guild_id == MRP_TEST_GUILD:
        return interaction.channel_id == MRP_TEST_CHANNEL
    if interaction.guild_id != BETA_GUILD:
        return False
    from utils.admin_mrp.core_operations import approved_category
    category = approved_category(interaction.guild)
    return bool(category and getattr(interaction.channel, "category_id", None) == category.id
                and await CoreMRP(interaction.client.core_database).operator_channel(interaction.guild_id, interaction.channel_id))


async def channel_route(interaction):
    if not await realm_channel(interaction):
        return None
    entries = await interaction.client.core_database.fetch(
        REALMS + " AND o.channel_id=%s", (*MRP_OWNER_PARAMS, interaction.channel_id))
    return json.loads(entries[0]["application_route"] or "{}") if len(entries) == 1 else None


def authorize_start(conn, channel_id, guild, form):
    found = rows(conn, REALMS + " AND o.channel_id=%s FOR UPDATE", (*MRP_OWNER_PARAMS, channel_id))
    route = json.loads(found[0]["application_route"] or "{}") if len(found) == 1 else {}
    if (route.get("mode"), route.get("guild"), route.get("form"), route.get("approved")) != ("linked", guild, form, True):
        raise ValueError("The Realm application connection changed.")


class RealmApplications(app_commands.Group, name="realm-applications", description="Manage Realm application routing"):
    @app_commands.command(name="route", description="Set the application route for this registered Realm channel.")
    @app_commands.choices(mode=[app_commands.Choice(name=mode.title(), value=mode)
                                for mode in ("linked", "instructions", "closed", "disconnect")])
    async def route(self, interaction: discord.Interaction, mode: str, message: str = "",
                    community: str = "", form: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await realm_channel(interaction):
            await interaction.edit_original_response(content="Use the approved MRP Realm channel.")
            return
        database = interaction.client.core_database
        role_ids = {role.id for role in getattr(interaction.user, "roles", ())}
        try:
            target = {"mode": mode, "message": message[:1500]}
            if mode == "linked":
                guild = snowflake(community)
                if guild == MRP_TEST_GUILD or guild not in BETA_TEST_CHANNELS or not KEY.fullmatch(form):
                    raise ValueError("Choose an approved destination community and valid form key.")
                if not interaction.client.get_guild(guild):
                    raise ValueError("PortalBot is unavailable in the destination community.")
                target.update(guild=guild, form=form, approved=False, source_channel=interaction.channel_id)
            def save(conn):
                found = rows(conn, REALMS + " AND o.channel_id=%s FOR UPDATE",
                             (*MRP_OWNER_PARAMS, interaction.channel_id))
                if len(found) != 1:
                    raise ValueError("This channel must be registered to exactly one active Realm.")
                listing = found[0]
                if listing["owner_discord_id"] != interaction.user.id and listing["role_id"] not in role_ids:
                    raise ValueError("This Realm's operator authorization is required.")
                rows(conn, "UPDATE realm_listing_operators SET application_route=%s WHERE listing_id=%s AND channel_id=%s",
                     (None if mode == "disconnect" else document(target), listing["id"], interaction.channel_id))
                Applications(database, interaction.guild_id).audit(conn, interaction.user.id, "realm_route", listing["id"])
                return listing["id"]
            listing = await database.transaction(save)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        notice = f"Destination administrator approval is required for Realm listing #{listing}." if mode == "linked" else "Realm route updated."
        await interaction.edit_original_response(content=notice)

    @app_commands.command(name="authorize", description="Approve or disconnect a Realm link to this community.")
    async def authorize(self, interaction: discord.Interaction, listing: str, form: str, disconnect: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (interaction.guild_id not in BETA_TEST_CHANNELS or interaction.guild_id == MRP_TEST_GUILD
                or not interaction.permissions.administrator):
            await interaction.edit_original_response(content="Destination community administrator access is required.")
            return
        repository = Applications(interaction.client.core_database, interaction.guild_id)
        try:
            identifier = snowflake(listing)
            def save(conn):
                found = rows(conn, REALMS + " AND l.id=%s FOR UPDATE", (*MRP_OWNER_PARAMS, identifier))
                route = json.loads(found[0]["application_route"] or "{}") if found else {}
                if (route.get("guild") != interaction.guild_id or route.get("form") != form
                        or route.get("source_channel") != found[0]["channel_id"]):
                    raise ValueError("No matching connection request for this community and form.")
                if not disconnect:
                    repository.lock(conn)
                    if not rows(conn, "SELECT version FROM application_forms WHERE guild_id=%s AND published_key=%s",
                                (interaction.guild_id, form)):
                        raise ValueError("Publish the form before authorizing the connection.")
                    route.update(approved=True, approved_by=interaction.user.id)
                rows(conn, "UPDATE realm_listing_operators SET application_route=%s WHERE listing_id=%s AND channel_id=%s",
                     (None if disconnect else document(route), identifier, found[0]["channel_id"]))
                repository.audit(conn, interaction.user.id, "realm_disconnect" if disconnect else "realm_authorize", identifier)
            await repository.db.transaction(save)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        await interaction.edit_original_response(content="Realm connection updated.")
