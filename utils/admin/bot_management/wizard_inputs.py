"""Single-setting controls used by the resumable Beta setup views."""
import json

import discord

from .__bm_views import CoreGuildConfigPanel, PanelButton, PanelSelect, SettingModal


class GuidedSetting(CoreGuildConfigPanel):
    def __init__(self, interaction, repository, config, prefs, wizard, step, *, current=None):
        super().__init__(interaction, repository, config, prefs, step.section, False,
                         field=step.field, feature=step.feature, current=current,
                         scope={step.section: {step.field}},
                         edit_guard=(wizard.module, 0, wizard.state["edit_revision"]))
        self.parent_wizard = wizard
        self.step = step

    async def attach(self, interaction):
        current = await self.load_value(self.section, self.field, self.feature, self.prefs)
        editor = GuidedSetting(interaction, self.repo, self.config, self.prefs, self.parent_wizard,
                               self.step, current=current)
        wizard = self.parent_wizard
        for item in list(editor.children):
            if isinstance(item, PanelSelect) or getattr(item, "label", None) in {
                "Open Guild Setup", "Preview community card", "Reset feature branding",
            }:
                continue
            editor.remove_item(item)
            wizard.add_item(item)
        if self.field == "submission_forum_id":
            from utils.build_competitions.core_operations import approved_forum

            async def save_forum(clicked):
                forum = approved_forum(clicked.guild)
                if forum is None:
                    await clicked.response.send_message("A Beta forum and its Discord permissions need approval.",
                                                        ephemeral=True)
                    return
                await editor.save(clicked, forum.id)
            wizard.add_item(PanelButton("Save approved forum", save_forum, row=3))
        if self.section not in {"Channels", "Modules", "Roles", "Permissions"} and self.field not in {
            "bot_avatar", "visible", "roles", "ordering", "enable_weekly_audit", "inherit_branding",
        }:
            wizard.add_item(PanelButton("Edit this setting", editor.open_input, row=3))
        value = editor.current()
        if self.section == "Permissions":
            names = []
            for identifier in json.loads(value or "[]"):
                role = self.guild.get_role(int(identifier))
                names.append(role.name if role else f"Unavailable role ({identifier})")
            return ", ".join(names) or "No staff roles selected"
        if self.section == "Roles" and value:
            role = self.guild.get_role(int(value))
            return role.name if role else f"Unavailable role ({value})"
        return value

    async def open_input(self, interaction):
        value = self.current()
        if self.field in {"color", "accent"} and value is not None:
            value = f"#{value:06X}"
        elif self.field == "enable_weekly_audit":
            value = "true" if value else "false"
        elif self.field == "inherit_branding":
            value = "yes" if value else "no"
        elif self.field == "ordering" and value:
            value = ", ".join(json.loads(value))
        await interaction.response.send_modal(SettingModal(self, self.fields[self.field], value))

    async def redraw(self, interaction, section, *, status=None, **kwargs):
        if not interaction.response.is_done():
            await interaction.response.defer()
        old = self.parent_wizard
        config = await self.repo.guild(self.config.guild_id)
        wizard = type(old)(interaction, config, old.progress, old.state, old.module)
        embed = await wizard.embed(interaction, self.repo, config)
        await interaction.edit_original_response(content=status, embed=embed, view=wizard)


async def feature_inputs(wizard, interaction, repository, field):
    if field and field.startswith("website:"):
        from utils.community.website_admin import open_website, service

        key = field.split(":", 1)[1]
        async def edit(clicked):
            await clicked.response.defer(ephemeral=True, thinking=True)
            await open_website(clicked, step=key)
        wizard.add_item(PanelButton("Open website setting", edit, row=3))
        approvals = await service(interaction).approved_features()
        return "\n".join(f"{name.replace('_', ' ').title()} · {'Enabled' if item['enabled'] else 'Paused'}"
                         for name, item in approvals.items()) or None
    if field and field.startswith("marker:"):
        from utils.community.map_admin import setting_step
        from utils.community.map_markers import categories
        from utils.community.map_views import repository as marker_repository

        key = field.split(":", 1)[1]
        async def edit(clicked):
            await setting_step(clicked, key)
        wizard.add_item(PanelButton("Edit marker setting", edit, row=3))
        config = await marker_repository(interaction).config()
        if key in {"review", "maps"}:
            return config.get(key)
        return "\n".join(f'{item.get("name", identifier)} · {item.get(key, "Default")}'
                         for identifier, item in categories(config).items())
    if field and field.startswith("gallery:"):
        from utils.community.gallery_admin import setup_setting
        from utils.community.gallery_views import repository as gallery_repository
        from utils.community.galleries import settings

        key = field.split(":", 1)[1]
        async def edit(clicked):
            await setup_setting(clicked, key)
        wizard.add_item(PanelButton("Edit collection setting", edit, row=3))
        return "\n".join(f'{item["title"] or item["season_name"]} · {item.get(key, settings(item).get(key))}'
                         for item in await gallery_repository(interaction).collections()) or None
    if field and field.startswith("guide:"):
        from utils.community.guide_admin import latest_guides, setup_setting
        from utils.community.guide_views import repository as guide_repository
        from utils.community.guides import decode

        key = field.split(":", 1)[1]
        async def edit(clicked):
            await setup_setting(clicked, key)
        wizard.add_item(PanelButton("Edit guide setting", edit, row=3))
        return "\n".join(f'{record["title"]} · {record["title"] if key == "title" else decode(record).get(key)}'
                         for record in latest_guides(await guide_repository(interaction).versions())) or None
    if field and field.startswith("application:"):
        from utils.community.application_commands import repo
        from utils.community.application_settings import FORM_SETTINGS, choose_setting_form, setting_value

        key = field.split(":", 1)[1]
        async def edit(clicked):
            await choose_setting_form(clicked, key, dict(FORM_SETTINGS)[key])
        wizard.add_item(PanelButton("Edit setting", edit, row=3))
        current = {}
        for row in await repo(interaction).forms(published=False):
            form = json.loads(row["definition"])
            current.setdefault(row["form_key"], (form["name"], setting_value(interaction.guild, key, form.get(key))))
        return "\n".join(f"{name} · {value}" for name, value in current.values()) or None
    if field == "community_tools":
        async def open_tools(clicked):
            await open_community_tools(clicked, wizard.module)
        wizard.add_item(PanelButton("Open module tools", open_tools, row=3))
        return "Current drafts and approvals are available in module tools."
    if wizard.module == "leveling":
        return await leveling_input(wizard, interaction, repository, field)
    if wizard.module == "minecraft":
        return await minecraft_input(wizard, interaction, repository, field)
    if wizard.module == "build":
        from utils.build_competitions.core_operations import BuildSetup

        view = BuildSetup(interaction)
        action = {"build_draft": view.draft, "build_activate": view.activate,
                  "build_message_minimum": view.message_minimum}[field]
        async def open_action(clicked):
            await action.callback(clicked)
        wizard.add_item(PanelButton(action.label, open_action, row=3))
        seasons = await view.repository.local_seasons(wizard.guild_id)
        if field == "build_message_minimum":
            return ", ".join(f'{row["theme"]} · {row["min_server_messages"]} messages'
                             for row in seasons[:8] if row["status"] == "draft") or "No local drafts"
        return ", ".join(f'{row["theme"]} ({row["status"]})' for row in seasons[:8]) or "No saved seasons"
    if wizard.module == "mrp":
        from utils.admin_mrp.core_operations import approved_category, open_provision

        category = approved_category(interaction.guild)
        wizard.add_item(PanelButton("Review provisioning", open_provision, row=3))
        return category.mention if category else "Paused · category and operator-role creation approval required"
    raise ValueError("Unknown guided setting.")


async def leveling_input(wizard, interaction, repository, field):
    from utils.level_system.configuration import LevelingOptions
    from utils.database.core_levels import CoreLevels
    from utils.minecraft.admin import AdminForm

    levels = CoreLevels(repository.database)
    settings = await levels.earning_options(wizard.guild_id)
    view = LevelingOptions(interaction, settings)
    if field in {"minimum", "maximum", "cooldown_seconds"}:
        async def open_input(clicked):
            async def review(submitted, raw):
                new = settings | {field: int(raw)}
                await view.save_amounts(submitted, new["minimum"], new["maximum"], new["cooldown_seconds"])
            await clicked.response.send_modal(AdminForm(view, "Future XP", [
                (wizard.steps[wizard.index].name, True, str(settings[field])),
            ], review))
        wizard.add_item(PanelButton("Edit this setting", open_input, row=3))
        return settings[field]
    action = getattr(view, field)
    if isinstance(action, discord.ui.RoleSelect):
        view.remove_item(action)
        action.row = 2
        if field == "roles":
            action.default_values = [role for identifier in settings.get("excluded_roles", ())
                                     if (role := interaction.guild.get_role(int(identifier))) is not None][:25]
        wizard.add_item(action)
    else:
        async def edit(clicked):
            await action.callback(clicked)
        wizard.add_item(PanelButton(action.label, edit, row=3))
    if field == "rewards":
        for bulk in (view.paste_rewards, view.upload_rewards, view.rainbow, view.download_template, view.use_default_rewards):
            async def submit(clicked, action=bulk):
                await action.callback(clicked)
            wizard.add_item(PanelButton(bulk.label, submit, row=4 if bulk is view.use_default_rewards else 3))
    if field in {"rewards", "add_reward"}:
        bindings = await levels.reward_bindings(wizard.guild_id)
        return ", ".join(f'{row["role_name"] or row["role_id"]} · {row["xp"]:,} XP' for row in bindings[:10]) or "No reward bindings"
    if field == "roles":
        return ", ".join(f"<@&{identifier}>" for identifier in settings.get("excluded_roles", ())) or "None"
    return "Enabled" if settings.get("announce" if field == "announcements" else field) else "Paused"


async def minecraft_input(wizard, interaction, repository, field):
    from utils.database.core_minecraft import CoreMinecraft
    from utils.minecraft.admin import MinecraftAdminView
    from utils.minecraft.publication_settings import PUBLICATION_TYPES

    realm = CoreMinecraft(repository.database, wizard.guild_id)
    view = MinecraftAdminView(interaction)
    if field in PUBLICATION_TYPES:
        async def edit(clicked):
            await MinecraftAdminView.publication(view, clicked, None, kind=field)
        wizard.add_item(PanelButton("Choose publication scope", edit, row=3))
        configs = [row for row in await realm.publication_configs() if row["kind"] == field]
        enabled = sum(bool(row["details"].get("enabled")) for row in configs)
        drafts = sum("pending_configuration" in row["details"] for row in configs)
        return f"{enabled} active · {drafts} drafts"
    action = getattr(view, field)
    async def edit(clicked):
        await action.callback(clicked)
    wizard.add_item(PanelButton(action.label, edit, row=3))
    if field == "authorize":
        value = await realm.authorized_connections()
        return f"{len(value)} authorized Realm connections"
    if field in {"default_connection", "discovery"}:
        connections = await realm.connections()
        if field == "default_connection":
            return next((row["label"] for row in connections if row["is_default"]), "No default Realm")
        return ", ".join(row["label"] for row in connections[:10]) or "No connected Realms"
    active = await realm.season()
    return active["name"] if active else "No active season"


async def open_community_tools(interaction, module):
    from utils.community.application_admin import ApplicationAdmin
    from utils.community.guide_admin import GuideAdmin
    from utils.community.gallery_admin import CollectionAdmin
    from utils.community.map_admin import MapSettings
    from utils.community.website_admin import open_website

    await interaction.response.defer(ephemeral=True, thinking=True)
    if module == "website":
        await open_website(interaction)
        return
    view = {"applications": ApplicationAdmin, "guides": GuideAdmin, "gallery": CollectionAdmin, "map_markers": MapSettings}[module](interaction)
    await interaction.edit_original_response(content=None, embed=discord.Embed(title={
        "applications": "Applications", "guides": "Guides", "gallery": "Galleries", "map_markers": "Map Markers",
    }[module]), view=view)
