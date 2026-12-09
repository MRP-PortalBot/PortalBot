"""Website controls in the existing configuration dashboard."""
import json
from io import BytesIO

import discord

from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, CoreConfiguration
from utils.minecraft.admin import ConfirmOperation, PagedSelection, ScopedAdminView
from .guide_admin import GuideInput, add_button
from .website import FEATURES, WebsiteIntegration, decode, destination, targets

WEBSITE_STEPS = {
    "selection": "Publication and intake selection",
    "activation": "Feature activation",
    "preview": "Synchronization preview",
    "history": "History and errors",
    "sync": "Manual synchronization and retries",
}


def service(interaction):
    return WebsiteIntegration(interaction.client.core_database, interaction.guild_id)


async def file_response(interaction, name, data):
    with discord.File(BytesIO(json.dumps(data, default=str, ensure_ascii=False, indent=2).encode()), name) as file:
        await interaction.edit_original_response(attachments=[file])


async def open_website(interaction, *, step=None, notice=None):
    store = service(interaction)
    records = await store.approved_features()
    platform = await CoreConfiguration(store.db).permit_tier(interaction.user.id) >= 3
    view = ScopedAdminView(interaction)
    if not records and not platform:
        await interaction.edit_original_response(content="Website integration requires platform approval.")
        return

    async def choose(clicked, feature):
        if step:
            await feature_action(clicked, feature, step)
        else:
            await feature_menu(clicked, feature)

    async def features(clicked):
        options = [(key.replace("_", " ").title(), key) for key in records]
        await clicked.response.edit_message(content="Choose an authorized website feature.", embed=None,
                                             view=PagedSelection(clicked, options, choose))
    if records:
        add_button(view, "Authorized features", features)
    if platform and not step:
        add_button(view, "Platform approvals", platform_menu)
    if step and records:
        await interaction.edit_original_response(content="Choose a website feature.",
            view=PagedSelection(interaction, [(key.replace("_", " ").title(), key) for key in records], choose), embed=None)
    else:
        status = "\n".join(f"{key.replace('_', ' ').title()} · {'Enabled' if row['enabled'] else 'Paused'}"
                           for key, row in records.items())
        await interaction.edit_original_response(content=notice, view=view,
            embed=discord.Embed(title="Website Integration", description=status or "No authorized features."))


async def feature_menu(interaction, feature):
    approved = await service(interaction).authorized(feature)
    view = ScopedAdminView(interaction)
    for action, label in WEBSITE_STEPS.items():
        if feature == "applications" and action in {"sync", "history"}:
            continue
        async def choose(clicked, action=action):
            await feature_action(clicked, feature, action)
        add_button(view, label, choose)
    state = decode(approved["sync_state"])
    embed = discord.Embed(title=feature.replace("_", " ").title(), description=approved["public_base_url"])
    embed.add_field(name="Availability", value="Enabled" if approved["enabled"] else "Paused")
    if state.get("error"):
        embed.add_field(name="Last error", value=state["error"][:1000], inline=False)
    if state.get("retry_at"):
        embed.add_field(name="Next retry", value=state["retry_at"])
    await interaction.response.edit_message(content=None, view=view, embed=embed)


async def feature_action(interaction, feature, action):
    store = service(interaction)
    try:
        approval = await store.authorized(feature)
    except PermissionError as error:
        await interaction.response.send_message(str(error), ephemeral=True)
        return
    if action == "selection":
        await interaction.response.defer(ephemeral=True, thinking=True)
        await selection_editor(interaction, feature)
    elif action in {"activation", "sync"}:
        if feature == "applications" and action == "sync":
            await interaction.response.send_message("Website applications use secure intake.", ephemeral=True)
            return
        enabled = not approval["enabled"]
        async def confirm(clicked):
            await clicked.response.defer(ephemeral=True, thinking=True)
            try:
                if action == "sync":
                    message = await store.sync(feature, actor=clicked.user.id)
                else:
                    await store.configure(clicked.user.id, feature, enabled=enabled)
                    message = "Website feature enabled." if enabled else "Website feature paused."
            except (ValueError, PermissionError) as error:
                message = str(error)
            await clicked.edit_original_response(content=message, embed=None, view=None)
        message = "Run synchronization now against the approved Beta destination?" if action == "sync" else (
            "Enable this authorized website feature?" if enabled else "Pause this website feature?")
        await interaction.response.edit_message(content=message, view=ConfirmOperation(interaction, confirm))
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if action == "preview":
            try:
                await file_response(interaction, f"{feature}-website-preview.json", await store.preview(feature))
            except (ValueError, PermissionError) as error:
                await interaction.edit_original_response(content=str(error))
        else:
            records = await store.db.fetch("""SELECT action,current_value,occurred_at FROM audit_events WHERE guild_id=%s
                AND category='website' AND target_key=%s ORDER BY id DESC LIMIT 100""", (store.guild, feature))
            await file_response(interaction, f"{feature}-website-history.json", records)


async def selection_editor(interaction, feature):
    store = service(interaction)
    approval = await store.authorized(feature)
    selected = set(decode(approval["website_settings"]).get("selected", []))
    options = await store.choices(feature)
    known = {identifier for _, identifier in options}
    options += [(f"Unavailable selection {identifier}", identifier) for identifier in sorted(selected - known, key=str)]

    async def toggle(clicked, identifier):
        await clicked.response.defer()
        try:
            await store.configure(clicked.user.id, feature, toggle=identifier)
            await selection_editor(clicked, feature)
        except PermissionError as error:
            await clicked.edit_original_response(content=str(error), view=None)
    await interaction.edit_original_response(
        content="Choose an item to include or exclude. Only eligible public content is synchronized." if options
                else "There are no items available for this feature.",
        view=PagedSelection(interaction, [(f"{'Included' if identifier in selected else 'Excluded'} · {name}", identifier)
                                          for name, identifier in options], toggle) if options else None)


class PlatformScope(ScopedAdminView):
    async def interaction_check(self, interaction):
        if not await ScopedAdminView.interaction_check(self, interaction):
            return False
        if await CoreConfiguration(interaction.client.core_database).permit_tier(interaction.user.id) >= 3:
            return True
        await interaction.response.send_message("Platform administrator access is required.", ephemeral=True)
        return False


class PlatformConfirmation(ConfirmOperation):
    async def interaction_check(self, interaction):
        return await PlatformScope.interaction_check(self, interaction)


async def platform_menu(interaction):
    view = PlatformScope(interaction)
    if not await view.interaction_check(interaction):
        return
    async def choose(clicked, guild):
        async def feature_menu(selected, feature):
            store = WebsiteIntegration(selected.client.core_database, guild)
            scope = PlatformScope(selected)
            current = (await store.approved_features()).get(feature) or {}
            async def edit(request):
                choices = []
                for reference, target in targets().items():
                    try:
                        validated = destination(reference, target.get("url"))
                    except (ValueError, AttributeError):
                        continue
                    choices.append((f'{"Current · " if reference == current.get("integration_ref") else ""}{validated["url"]}', reference))
                async def save(submitted, reference):
                    await submitted.response.defer()
                    try:
                        await store.platform(submitted.user.id, feature, "authorize", reference, targets().get(reference, {}).get("url", "").rstrip("/"))
                    except (ValueError, PermissionError) as error:
                        await submitted.edit_original_response(content=str(error))
                        return
                    await submitted.edit_original_response(content="Feature authorized in paused state.")
                if not choices:
                    await request.response.send_message("No approved Beta destinations are configured on the host.", ephemeral=True)
                    return
                await request.response.edit_message(content="Choose the approved Beta website. Authorization saves it in a paused state.",
                                                    view=PagedSelection(request, choices, save))
            add_button(scope, "Authorize or edit destination", edit)
            for operation in ("suspend", "revoke"):
                async def decide(request, operation=operation):
                    async def confirm(submitted):
                        await submitted.response.defer()
                        try:
                            await store.platform(submitted.user.id, feature, operation)
                        except PermissionError as error:
                            await submitted.edit_original_response(content=str(error), view=None)
                            return
                        await submitted.edit_original_response(content=f"Website feature {operation}d.", view=None)
                    await request.response.edit_message(content=f"Confirm {operation} for this website feature?",
                                                         view=PlatformConfirmation(request, confirm))
                add_button(scope, operation.title(), decide)
            await selected.response.edit_message(content=f"Manage {feature} authorization for guild {guild}.", view=scope)
        options = [(feature.replace("_", " ").title(), feature) for feature in FEATURES
                   if feature != "applications" or guild == COASTAL_BETA_GUILD]
        await clicked.response.edit_message(content="Choose a feature to authorize or suspend.",
                                             view=PagedSelection(clicked, options, feature_menu))
    options = [(interaction.client.get_guild(guild).name if interaction.client.get_guild(guild) else str(guild), guild)
               for guild in BETA_TEST_CHANNELS]
    await interaction.response.edit_message(content="Choose the approved Beta community.",
                                             view=PagedSelection(interaction, options, choose))
