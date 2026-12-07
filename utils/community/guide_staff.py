"""Guide completion reporting, filters and audited staff overrides."""
from collections import defaultdict
import csv
from io import BytesIO, StringIO
import json

import discord
from discord import app_commands

from utils.database.core_configuration import CoreConfiguration, snowflake
from utils.minecraft.admin import ConfirmOperation, PagedSelection
from .content import staff
from .guide_admin import GuideInput, add_button
from .guide_views import available, repository, season_matches
from .guides import completion_state, decode, visible


async def guide_staff(interaction):
    return await available(interaction) and await staff(interaction, "guides")


class StaffSelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor) and await guide_staff(interaction):
            return True
        await interaction.response.send_message("Guide staff access is required.", ephemeral=True)
        return False


async def history(store, key):
    versions = [record for record in await store.versions() if record["guide_key"] == key]
    records = await store.db.fetch("""SELECT id,guide_version,answer,outcome,discord_id,display_name
        FROM guide_acknowledgements WHERE guild_id=%s AND guide_key=%s
        AND discord_id IS NOT NULL AND outcome IN ('progress','acknowledged','bookmark','reset')
        ORDER BY id""", (store.guild, key))
    by_member = defaultdict(list)
    for event in records:
        by_member[event["discord_id"]].append(event)
    return versions, by_member


async def roster(interaction, record, *, member=None, role=None, status="", include_departed=True):
    store = repository(interaction)
    versions, evidence = await history(store, record["guide_key"])
    data = decode(record)
    if not interaction.guild.chunked:
        await interaction.guild.chunk()
    reviewers = set(await CoreConfiguration(store.db).role_grants(store.guild, "guides"))
    members = {item.id: item for item in interaction.guild.members if not item.bot}
    identifiers = [member] if member else set(members) | (evidence.keys() if include_departed else set())
    result = []
    for identifier in identifiers:
        profile = members.get(identifier)
        role_ids = {item.id for item in profile.roles} if profile else set()
        if role and role not in role_ids:
            continue
        trail = evidence.get(identifier, ())
        if not profile and (not include_departed or not trail):
            continue
        if profile and not trail and not visible(data, member=True, roles=role_ids,
                                               staff=profile.guild_permissions.administrator or bool(reviewers & role_ids)):
            continue
        complete, units, bookmark = completion_state(record, versions, trail)
        state = "complete" if complete else "in_progress" if units or bookmark is not None else "pending"
        if status and status != state:
            continue
        name = profile.display_name if profile else trail[-1]["display_name"] or str(identifier)
        result.append({"id": identifier, "name": name, "status": state, "profile": profile})
    return sorted(result, key=lambda item: (item["name"].casefold(), item["id"]))


async def dashboard(interaction, *, season=None, key="", member=None, role=None, status=""):
    if not await guide_staff(interaction):
        await interaction.edit_original_response(content="Guide staff access is required.")
        return
    store = repository(interaction)
    seasons = await store.seasons()
    scope = next((item["id"] for item in seasons if item["status"] == "active"), None) if season is None else season
    options = []
    for record in await store.active(key or None):
        data = decode(record)
        if data.get("completion") not in {"guide", "page", "section"}:
            continue
        in_scope = (key or season_matches(data, scope)) if season is None else scope == "all" or data.get("season") == scope
        if in_scope:
            options.append(record)
    if key and options:
        record = options[0]
        try:
            results = await roster(interaction, record, member=member, role=role, status=status)
        except discord.DiscordException:
            await interaction.edit_original_response(content="The Discord member list is unavailable.")
            return
        await show_report(interaction, record, results)
        return

    async def pick(clicked, record):
        await clicked.response.defer()
        await dashboard(clicked, season=season, key=record["guide_key"], member=member, role=role, status=status)

    async def seasons_menu(clicked):
        if not await guide_staff(clicked):
            await clicked.response.send_message("Guide staff access is required.", ephemeral=True)
            return
        async def choose(selected, identifier):
            await selected.response.defer()
            await dashboard(selected, season=identifier, member=member, role=role, status=status)
        items = [("Active season and permanent guides", None), ("All seasons", "all")]
        items += [(item["name"], item["id"]) for item in seasons]
        await clicked.response.edit_message(content="Choose a reporting season.", embed=None,
                                             view=StaffSelection(clicked, items, choose))

    view = StaffSelection(interaction, [(record["title"] or record["guide_key"], record) for record in options],
                          pick) if options else discord.ui.View(timeout=180)
    add_button(view, "Filter season", seasons_menu, row=2)
    await interaction.edit_original_response(content="Choose a guide to view its completion dashboard." if options
                                             else "There are no matching guides that require acknowledgment.",
                                             embed=None, view=view)


async def show_report(interaction, record, results):
    complete = sum(item["status"] == "complete" for item in results)
    progress = sum(item["status"] == "in_progress" for item in results)
    deadline = decode(record).get("deadline")
    report = f"{complete} completed · {progress} in progress · {len(results) - complete - progress} pending"
    if deadline:
        report += f"\nDeadline {deadline} UTC"

    async def choose(clicked, member):
        await member_report(clicked, record, member)

    view = StaffSelection(interaction, [(f'{item["name"]} · {item["status"].replace("_", " ")}', item)
                                        for item in results], choose) if results else discord.ui.View(timeout=180)

    async def remind(clicked):
        if not await guide_staff(clicked):
            await clicked.response.send_message("Guide staff access is required.", ephemeral=True)
            return
        from .guide_delivery import delivery_enabled, remind_members
        if not delivery_enabled(clicked.guild_id):
            await clicked.response.send_message("Guide reminders are on hold for this Beta guild.", ephemeral=True)
            return
        candidates = [item["profile"] for item in results if item["profile"] and item["status"] != "complete"]
        async def confirm(confirmed):
            await confirmed.response.defer(ephemeral=True, thinking=True)
            sent = await remind_members(confirmed.client, confirmed.guild, record, candidates, actor=confirmed.user.id)
            await confirmed.edit_original_response(content=f"Sent {sent} reminders.", embed=None, view=None)
        class StaffConfirmation(ConfirmOperation):
            async def interaction_check(self, check):
                if (check.guild_id, check.user.id) == (self.guild_id, self.actor) and await guide_staff(check):
                    return True
                await check.response.send_message("Guide staff access is required.", ephemeral=True)
                return False
        await clicked.response.edit_message(content=f"Send reminders to up to {len(candidates)} eligible members?",
                                            view=StaffConfirmation(clicked, confirm))

    async def csv_download(clicked):
        if not await guide_staff(clicked):
            await clicked.response.send_message("Guide staff access is required.", ephemeral=True)
            return
        await clicked.response.defer(ephemeral=True, thinking=True)
        await export_csv(clicked)

    add_button(view, "Export completion CSV", csv_download, row=2)
    if results:
        add_button(view, "Remind filtered members", remind, row=2)
    await interaction.edit_original_response(content=report, view=view if view.children else None,
        embed=discord.Embed(title=f'{record["title"]} · Completion'), allowed_mentions=discord.AllowedMentions.none())


async def member_report(interaction, record, member):
    view = StaffSelection(interaction, [("View completion evidence", "history")],
                          lambda clicked, _: evidence_file(clicked, record, member))
    for label, event in (("Record acknowledgment", "manual_acknowledge"), ("Reset progress", "reset")):
        async def action(clicked, label=label, event=event):
            async def save(submitted, reason):
                _, new = await repository(submitted).track(record, member["id"], member["name"], event,
                                                           actor=submitted.user.id, reason=reason)
                if new and member["profile"]:
                    from .guide_delivery import after_completion
                    await after_completion(submitted.client, member["profile"], record)
                await submitted.edit_original_response(content="Guide completion record updated and audited.")
            await clicked.response.send_modal(GuideInput(view, label, [("Reason", "", 500, True)], save))
        add_button(view, label, action, row=2)
    await interaction.response.edit_message(content=f'{member["name"]} · {member["status"].replace("_", " ")}',
                                             embed=None, view=view, allowed_mentions=discord.AllowedMentions.none())


async def evidence_file(interaction, record, member):
    store = repository(interaction)
    records = await store.db.fetch("""SELECT guide_version,answer,outcome,submitted_at,source_key FROM guide_acknowledgements
        WHERE guild_id=%s AND guide_key=%s AND discord_id=%s ORDER BY id""",
        (store.guild, record["guide_key"], member["id"]))
    with discord.File(BytesIO(json.dumps(records, default=str, indent=2).encode()), "guide-completion-history.json") as file:
        await interaction.response.send_message(file=file, ephemeral=True)


async def export_csv(interaction):
    store = repository(interaction)
    records = await store.db.fetch("""SELECT g.guide_key,g.title,a.guide_version,a.discord_id,a.display_name,a.submitted_at
        FROM guide_acknowledgements a JOIN community_guides g ON g.guild_id=a.guild_id AND g.guide_key=a.guide_key
          AND g.version=a.guide_version WHERE a.guild_id=%s AND a.outcome='acknowledged'
        ORDER BY g.guide_key,a.guide_version,a.submitted_at,a.id""", (store.guild,))
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=("guide_key", "title", "guide_version", "discord_id", "display_name", "submitted_at"))
    writer.writeheader()
    for record in records:
        writer.writerow({field: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                         else value for field, value in record.items()})
    with discord.File(BytesIO(output.getvalue().encode("utf-8-sig")), "guide-completion.csv") as file:
        await interaction.edit_original_response(attachments=[file])


@app_commands.choices(status=[app_commands.Choice(name="Completed", value="complete"),
                             app_commands.Choice(name="In progress", value="in_progress"),
                             app_commands.Choice(name="Pending", value="pending")])
@app_commands.describe(season="Community season ID, or all", guide_key="Filter by guide key",
                       member_id="Discord ID for a departed community member")
async def guide_completion(interaction: discord.Interaction, season: str = "", guide_key: str = "",
                           member: discord.Member | None = None, role: discord.Role | None = None, status: str = "",
                           member_id: str = ""):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        season = "all" if season == "all" else snowflake(season) if season else None
        identifier = member.id if member else snowflake(member_id) if member_id else None
    except ValueError:
        await interaction.edit_original_response(content="Enter a valid season or Discord member ID.")
        return
    await dashboard(interaction, season=season, key=guide_key, member=identifier, role=role.id if role else None, status=status)
