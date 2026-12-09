"""Shared, resumable setup navigation for Core Beta's administrative modules."""
from dataclasses import dataclass
import json

import discord
from discord import app_commands

from utils.database.configuration_progress import ConfigurationProgress
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.community.application_settings import FORM_HELP, FORM_SETTINGS
from utils.community.guide_admin import GUIDE_SETTINGS
from utils.community.gallery_admin import GALLERY_SETTINGS
from utils.community.map_admin import CATEGORY_SETTINGS
from utils.community.website_admin import WEBSITE_STEPS
from .__bm_views import CoreGuildConfigPanel, PanelButton, PanelSelect
from .wizard_inputs import GuidedSetting, feature_inputs, open_community_tools


@dataclass(frozen=True)
class Step:
    name: str
    detail: str
    section: str = "Overview"
    field: str | None = None
    optional: bool = True
    feature: str = ""


MODULES = {
    "guild": ("Guild", None, (
        Step("Administrator roles", "Choose the guild’s administrator role for PortalBot’s records. Setup access follows Discord’s Administrator permission.", "Roles", "admin_role"),
        Step("Guild identity", "Set the name shown in PortalBot content.", "General", "server_name"),
        Step("Local timezone", "Controls time-based features unless a module has an override.", "General", "timezone"),
        Step("Command prefix", "Changes how members invoke the authorized prefix command.", "General", "prefix"),
        Step("Shared branding", "Supply defaults that modules may inherit.", "Branding", "color"),
        Step("Channels and logs", "Review route assignments in this guild.", "Channels", "audit_channel"),
        Step("Minecraft availability", "Enable this guild module after reviewing its effects.", "Modules", "minecraft"),
        Step("Bot nickname", "Set PortalBot’s server-specific nickname.", "General", "nickname"),
        Step("Bot avatar", "Set PortalBot’s server-specific avatar.", "General", "bot_avatar"),
        *(Step(label, "Review this module’s availability before enabling it.", "Modules", key)
          for key, label in (("profile", "Profiles availability"), ("levels", "Leveling availability"),
                             ("build", "Build availability"), ("daily_questions", "Questions availability"),
                             ("rules", "Rules availability"), ("welcome", "Welcome availability"))),
    )),
    "minecraft": ("Minecraft", "minecraft", (
        Step("Account authorization", "Authorize a Beta service account independently of profile verification.", field="authorize"),
        Step("Realm discovery", "Reuse exact Realm IDs and preserve inaccessible historical Realms.", field="discovery"),
        Step("Default Realm", "Choose the default connection used by live commands.", field="default_connection"),
        Step("Realm staff", "Choose eligible staff for Realm operations.", "Permissions", "minecraft"),
        Step("Status panel", "Choose a Realm and review its publication settings before activation.", field="panel"),
        Step("Leaderboard", "Configure a leaderboard for a Realm or the community.", field="leaderboard"),
        Step("Season definition", "Save the name, dates and artwork for a season.", field="season"),
        Step("Active season", "Review a season before changing active historical scope.", field="activate"),
        Step("Timeline", "Configure the daily activity report.", field="timeline"),
        Step("Realm Stories", "Configure feed delivery and filtering.", field="story"),
        Step("Realms Pro metrics", "Configure a metrics publication for an eligible Realm.", field="metrics"),
    )),
    "leveling": ("Leveling", "levels", (
        Step("Minimum XP award", "Set the lower bound for future eligible messages.", field="minimum"),
        Step("Excluded roles", "Choose roles that should not receive future XP.", field="roles"),
        Step("Level-up announcements", "Enable or pause notices in the approved Beta channel.", field="announcements"),
        Step("Excluded channels", "Messages in these channels accrue no XP.", "Channels", "blocked_channels"),
        Step("Reward staff", "Choose who can operate leveling features. Discord reward writes remain paused.", "Permissions", "levels"),
        Step("Weekly audit", "Review the preference for XP auditing.", "General", "enable_weekly_audit"),
        Step("Ranks and thresholds", "Review or edit a saved rank and its reward threshold.", field="rewards"),
        Step("Reward role delivery", "Review approved reward roles and confirm delivery separately.", field="reward_delivery"),
        Step("Maximum XP award", "Set the upper bound for future eligible messages.", field="maximum"),
        Step("XP cooldown", "Set how often an eligible member can earn XP.", field="cooldown_seconds"),
        Step("New reward binding", "Choose the role for a new rank binding.", field="add_reward"),
    )),
    "build": ("Build competitions", "build", (
        Step("Competition staff", "Delegate eligible staff for the guild-local competition.", "Permissions", "build"),
        Step("Submission forum", "Inspect the saved forum. Beta requires a separately approved destination.", "Channels", "submission_forum_id"),
        Step("Rules channel", "Select the approved test destination for rules.", "Channels", "rules_channel_id"),
        Step("Discussion channel", "Set the discussion route for the guild-local competition.", "Channels", "discussion_channel_id"),
        Step("Announcements", "Review the route and recipient role before enabling posting.", "Channels", "announce_channel_id"),
        Step("Announcement role", "Choose the intended audience for build announcements.", "Roles", "announce_role_id"),
        Step("Competition draft", "Save a season with its submission and voting windows. Activation is separate.", field="build_draft"),
        Step("Message-count eligibility", "Set a minimum message count for a local draft.", field="build_message_minimum"),
        Step("Competition activation", "Review a saved draft and its approved forum.", field="build_activate"),
    )),
    "profiles": ("Profiles", "profile", (
        Step("Profile branding", "Choose whether community cards inherit shared guild branding.", "Community Profiles", "inherit_branding"),
        Step("Card title", "Choose the title shown on the Community card.", "Community Profiles", "title"),
        Step("Visible fields", "Control what information appears in Community cards.", "Community Profiles", "visible"),
        Step("Display order", "Arrange visible Community card fields.", "Community Profiles", "ordering"),
        Step("Displayed roles", "Display eligible roles on Community cards.", "Community Profiles", "roles"),
        Step("Profile staff", "Delegate eligible staff for community profile operations.", "Permissions", "profile"),
        Step("Card accent", "Choose the accent color.", "Community Profiles", "accent"),
        Step("Card background", "Choose bundled artwork or supply a Discord image.", "Community Profiles", "background"),
        Step("Card logo", "Choose the image shown as the community logo.", "Community Profiles", "logo"),
    )),
    "questions": ("Daily Questions", "daily_questions", (
        Step("Posting channel", "Choose the approved destination for scheduled questions.", "Channels", "daily_question_channel"),
        Step("Suggestion channel", "Review the route for suggestions; Core intake may remain paused.", "Channels", "question_suggest_channel"),
        Step("Staff", "Designate eligible question operators.", "Permissions", "daily_questions"),
    )),
    "rules": ("Rules", "rules", (
        Step("Rules channel", "Select the approved destination. Publishing is a separate operation.", "Channels", "rule_channel"),
        Step("Rules staff", "Choose who may operate rules.", "Permissions", "rules"),
    )),
    "welcome": ("Welcome", "welcome", (
        Step("Welcome channel", "Choose the approved destination for join messages.", "Channels", "welcome_channel"),
        Step("Welcome color", "Choose the welcome embed color.", "Branding", "color", feature="welcome"),
    )),
    "applications": ("Applications", "applications", (
        Step("Application reviewers", "Delegate private review access.", "Permissions", "applications"),
        Step("Application forms", "Create and publish versioned form drafts.", field="community_tools"),
        *(Step(label, FORM_HELP[field] + " Changes are saved to an unpublished draft.", field=f"application:{field}")
          for field, label in FORM_SETTINGS),
    )),
    "guides": ("Guides", "guides", (
        Step("Guide staff", "Choose staff for this module.", "Permissions", "guides"),
        Step("Guide content", "Create or edit a draft and organize its pages.", field="community_tools"),
        *(Step(label, "Choose a guide and edit this setting.", field=f"guide:{field}") for field, label in GUIDE_SETTINGS.items()),
    )),
    "gallery": ("Galleries", "gallery", (
        Step("Gallery staff", "Choose staff to review submitted screenshots.", "Permissions", "gallery"),
        Step("Collection management", "Create collections and publish a browsing panel.", field="community_tools"),
        *(Step(label, "Choose a collection and edit this setting.", field=f"gallery:{field}")
          for field, label in GALLERY_SETTINGS.items()),
    )),
    "map_markers": ("Map Markers", "map_markers", (
        Step("Marker staff", "Choose staff to review locations.", "Permissions", "map_markers"),
        Step("Marker categories", "Create and edit categories and publish the directory panel.", field="community_tools"),
        *(Step(label, "Choose a category and edit this setting.", field=f"marker:{field}")
          for field, label in CATEGORY_SETTINGS.items()),
        Step("Review channel", "Choose the approved marker review destination.", field="marker:review"),
        Step("Website map links", "Set a link for a season, Realm and dimension.", field="marker:maps"),
    )),
    "website": ("Website Integration", None, (
        Step("Website approvals", "Manage approved website features and platform permissions.", field="community_tools"),
        *(Step(label, "Choose an authorized feature.", field=f"website:{key}") for key, label in WEBSITE_STEPS.items()),
    )),
    "mrp": ("Minecraft Realm Portal", "realm_profiles", (
        Step("Realm directory and operations", "Review MRP-only module availability and provisioning holds.", "Modules", "realm_profiles"),
        Step("Application responses", "Review the approved MRP response route.", "Channels", "realm_channel_response"),
        Step("Moderation reports", "Review the MRP-only banned-list destination.", "Channels", "bannedlist_response_channel"),
        Step("Moderation staff", "Delegate authorized MRP moderation operators.", "Permissions", "moderation"),
        Step("Owner check-ins", "Review the monthly check-in route and the operational hold.", "Channels", "monthly_checkin_channel"),
        Step("Provisioning", "Review approved applications and the Beta category and operator-role gate.", field="mrp_provision"),
    )),
}


def authorized(interaction, guild_id=None, actor=None):
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and (guild_id is None or guild_id == interaction.guild_id)
            and (actor is None or actor == interaction.user.id)
            and interaction.permissions.administrator)


async def require_admin(interaction, guild_id=None, actor=None):
    if authorized(interaction, guild_id, actor):
        return True
    await interaction.response.send_message("Discord Administrator permission is required in this Beta guild.", ephemeral=True)
    return False


async def load_guild(interaction):
    repository = CoreConfiguration(interaction.client.core_database)
    config = await repository.guild(interaction.guild_id)
    if config is None:
        await repository.register_guild(interaction.guild_id)
        config = await repository.guild(interaction.guild_id)
    return repository, config


def state_for(config, module, progress):
    flag = MODULES[module][1]
    if module == "mrp" and not config.is_mrp:
        return "Paused · MRP guild only"
    if flag and config.module_enabled(flag):
        return "Active"
    if progress:
        done = json.loads(progress["completed"])
        if len(set(done) | set(json.loads(progress["skipped"]))) == len(MODULES[module][2]):
            return "Ready"
        if done or progress["current_step"]:
            return "Setup in Progress"
    if flag and flag not in config.enabled_modules:
        return "Disabled"
    return "Setup Required"


class Dashboard(discord.ui.View):
    def __init__(self, interaction, config, progress, readiness):
        super().__init__(timeout=300)
        self.guild_id, self.actor = config.guild_id, interaction.user.id
        self.config, self.progress, self.readiness = config, progress, readiness
        self.modules = [key for key in MODULES if (key != "mrp" or config.is_mrp) and (key != "website" or "website" in readiness)]
        for index, module in enumerate(self.modules):
            async def choose(clicked, selected=module):
                view = ModuleOverview(self, selected)
                await clicked.response.edit_message(content=None, embed=view.embed(), view=view)

            self.add_item(PanelButton(MODULES[module][0], choose, row=index // 5))

    async def interaction_check(self, interaction):
        return await require_admin(interaction, self.guild_id, self.actor)

    def status(self, module):
        return self.readiness.get(module) or state_for(self.config, module, self.progress.get(module))

    def embed(self):
        embed = discord.Embed(title="PortalBot configuration", description="Choose a module to see its settings and status.")
        for module in self.modules:
            embed.add_field(name=MODULES[module][0], value=self.status(module), inline=False)
        return embed


class ModuleOverview(discord.ui.View):
    def __init__(self, dashboard, module):
        super().__init__(timeout=300)
        self.dashboard = dashboard
        self.module = module

    async def interaction_check(self, interaction):
        return await self.dashboard.interaction_check(interaction)

    def embed(self):
        name, _, steps = MODULES[self.module]
        embed = discord.Embed(title=f"{name} configuration")
        embed.add_field(name="Status", value=self.dashboard.status(self.module), inline=False)
        progress = self.dashboard.progress.get(self.module)
        if progress:
            reviewed = len(json.loads(progress["completed"]))
            skipped = len(json.loads(progress["skipped"]))
            embed.add_field(name="Wizard progress", value=f"{reviewed} reviewed · {skipped} skipped · {len(steps)} steps",
                            inline=False)
        embed.add_field(name="Settings covered", value=", ".join(step.name for step in steps), inline=False)
        return embed

    @discord.ui.button(label="Wizard", style=discord.ButtonStyle.primary)
    async def wizard(self, interaction, button):
        await open_wizard(interaction, self.module)

    @discord.ui.button(label="Manage Settings")
    async def manage(self, interaction, button):
        await open_module(interaction, self.module)

    @discord.ui.button(label="Back to modules")
    async def back(self, interaction, button):
        await interaction.response.defer()
        dashboard = await load_dashboard(interaction)
        await interaction.edit_original_response(content=None, embed=dashboard.embed(), view=dashboard)


async def load_dashboard(interaction):
    repository, config = await load_guild(interaction)
    records = await repository.database.fetch("""SELECT module,current_step,completed,skipped FROM configuration_progress
        WHERE guild_id=%s AND entity_id=0 AND wizard_version=1""", (config.guild_id,))
    readiness = {}
    authorized_site = await repository.database.fetch("""SELECT 1 FROM website_integrations
        WHERE guild_id=%s AND approved_at IS NOT NULL AND revoked_at IS NULL LIMIT 1""", (config.guild_id,))
    if authorized_site or await repository.permit_tier(interaction.user.id) >= 3:
        readiness["website"] = "Paused · Beta test destination required"
    if config.setup_step >= 6:
        readiness["guild"] = "Ready"
    if config.module_enabled("minecraft"):
        from utils.database.core_minecraft import CoreMinecraft

        minecraft = CoreMinecraft(repository.database, config.guild_id)
        runtime = getattr(interaction.client, "minecraft_runtime", None)
        if not runtime or not runtime.enabled:
            readiness["minecraft"] = "Paused · live provider unavailable"
        elif not await minecraft.authorized_connections():
            readiness["minecraft"] = "Needs Attention · authorize a Realm"
    if config.module_enabled("daily_questions") and not await repository.outbound_channel(config.guild_id, "daily_questions.post"):
        readiness["questions"] = "Needs Attention · assign posting channel"
    if config.module_enabled("build"):
        from utils.build_competitions.core_operations import approved_forum

        if not approved_forum(interaction.guild):
            readiness["build"] = "Paused · approved forum required"
    return Dashboard(interaction, config, {row["module"]: row for row in records}, readiness)


@app_commands.guild_only()
async def show_dashboard(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    view = await load_dashboard(interaction)
    await interaction.edit_original_response(embed=view.embed(), view=view)


class Wizard(discord.ui.View):
    def __init__(self, interaction, config, progress, state, module):
        super().__init__(timeout=300)
        self.guild_id, self.actor = config.guild_id, interaction.user.id
        self.progress, self.state, self.module = progress, state, module
        self.name, _, self.steps = MODULES[module]
        self.index = min(state["current_step"], len(self.steps))
        targets = [(str(index), step.name) for index, step in enumerate(self.steps)]
        if len(targets) > 24:
            start = max(0, min(self.index - 12, len(targets) - 24))
            targets = targets[start:start + 24]
        self.add_item(PanelSelect(self, targets + [(str(len(self.steps)), "Review")],
                                  "Jump to step", self.jump, selected=str(self.index)))
        self.back.disabled = self.index == 0
        self.next.disabled = self.index == len(self.steps)
        self.skip.disabled = self.next.disabled or not self.steps[self.index].optional
        if not self.next.disabled:
            self.remove_item(self.complete)

    async def interaction_check(self, interaction):
        return await require_admin(interaction, self.guild_id, self.actor)

    async def embed(self, interaction, repository, config):
        if self.index == len(self.steps):
            completed, skipped = map(lambda key: set(json.loads(self.state[key])), ("completed", "skipped"))
            lines = [f"{step.name} · {'Reviewed' if index in completed else 'Skipped' if index in skipped else 'Pending'}"
                     for index, step in enumerate(self.steps)]
            flag = MODULES[self.module][1]
            if flag:
                editor = GuidedSetting(interaction, repository, config, {}, self,
                                       Step("Module availability", "", "Modules", flag))
                enabled = flag in config.enabled_modules
                self.add_item(PanelButton("Review pause" if enabled else "Review activation", editor.toggle, row=3))
                lines.append(f"\nModule switch · {'Enabled' if enabled else 'Disabled'}")
            lines.append(f"\nComplete saves your progress and opens {self.name} Manage Settings. Unreviewed steps keep their current values.")
            return discord.Embed(title=f"{self.name} setup · Review", description="\n".join(lines))
        step = self.steps[self.index]
        embed = discord.Embed(title=f"{self.name} setup · {step.name}", description=step.detail)
        if step.section == "Overview":
            value = await feature_inputs(self, interaction, repository, step.field)
        else:
            prefs = await repository.preferences(config.guild_id)
            panel = GuidedSetting(interaction, repository, config, prefs, self, step)
            value = await panel.attach(interaction)
        embed.add_field(name="Current value", value=discord.utils.escape_mentions(str(value)[:1000])
                        if value is not None else "Default / not set", inline=False)
        return embed

    async def move(self, interaction, destination, mark=None):
        await interaction.response.defer()
        try:
            state = await self.progress.move(self.actor, self.state, destination, mark=mark)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error), view=None)
            return
        repository, config = await load_guild(interaction)
        view = Wizard(interaction, config, self.progress, state, self.module)
        await interaction.edit_original_response(embed=await view.embed(interaction, repository, config), view=view)

    async def jump(self, interaction, target):
        await self.move(interaction, int(target))

    @discord.ui.button(label="Back", row=1)
    async def back(self, interaction, button):
        await self.move(interaction, self.index - 1)

    @discord.ui.button(label="Next", row=1)
    async def next(self, interaction, button):
        await self.move(interaction, self.index + 1, mark="completed")

    @discord.ui.button(label="Skip", row=1)
    async def skip(self, interaction, button):
        await self.move(interaction, self.index + 1, mark="skipped")

    async def finish_review(self, interaction, *, finish_guild=None):
        await interaction.response.defer()
        try:
            await self.progress.move(self.actor, self.state, len(self.steps), mark="finish")
            if finish_guild is not None:
                await finish_guild.finish_setup(self.guild_id, self.actor)
        except ValueError as error:
            await interaction.edit_original_response(content=str(error), embed=None, view=None)
            return
        await open_module(interaction, self.module, notice=f"{self.name} setup completed.")

    @discord.ui.button(label="Complete", style=discord.ButtonStyle.success, row=4)
    async def complete(self, interaction, button):
        from utils.minecraft.admin import ConfirmOperation

        if self.index != len(self.steps):
            await interaction.response.send_message("Open the Review page first.", ephemeral=True)
            return
        if self.module != "guild":
            await self.finish_review(interaction)
            return
        repository, config = await load_guild(interaction)
        if config.setup_step >= 6:
            await self.finish_review(interaction)
            return
        selected = sorted(config.enabled_modules)
        async def finish(confirmed):
            current = await self.progress.load(self.actor)
            if current["edit_revision"] != self.state["edit_revision"]:
                raise ValueError("Setup changed. Reopen the review.")
            refreshed = await repository.guild(self.guild_id)
            if refreshed.enabled_modules != config.enabled_modules:
                raise ValueError("Module availability changed. Reopen the review.")
            await self.finish_review(confirmed, finish_guild=repository)

        await interaction.response.send_message(
            "Complete guild setup? Previously selected modules become available under their current permission "
            "and publication rules. Selected modules: " + (", ".join(selected) or "none") + ".",
            view=ConfirmOperation(interaction, finish), ephemeral=True,
        )

    @discord.ui.button(label="Overview", row=1)
    async def overview(self, interaction, button):
        await interaction.response.defer()
        dashboard = await load_dashboard(interaction)
        view = ModuleOverview(dashboard, self.module) if self.module in dashboard.modules else dashboard
        await interaction.edit_original_response(content=None, embed=view.embed(), view=view)

    @discord.ui.button(label="Exit", row=1)
    async def exit(self, interaction, button):
        await interaction.response.edit_message(content="Progress saved. Open the module’s Wizard from /configure to resume.", embed=None, view=None)


async def open_wizard(interaction, module):
    if not await require_admin(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    repository, config = await load_guild(interaction)
    if module == "mrp" and not config.is_mrp:
        await interaction.edit_original_response(content="MRP configuration is available only in the MRP guild.")
        return
    progress = ConfigurationProgress(repository.database, config.guild_id, module)
    state = await progress.load(interaction.user.id)
    view = Wizard(interaction, config, progress, state, module)
    await interaction.edit_original_response(embed=await view.embed(interaction, repository, config), view=view)


async def open_module(interaction, module, *, notice=None):
    if not await require_admin(interaction):
        return
    if module in {"applications", "guides", "gallery", "map_markers", "website"}:
        await open_community_tools(interaction, module, notice=notice)
        return
    if module == "minecraft":
        from utils.minecraft.commands import configure

        await configure(interaction, notice=notice)
        return
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True, thinking=True)
    if module == "leveling":
        from utils.level_system.configuration import LevelingOptions
        from utils.database.core_levels import CoreLevels

        settings = await CoreLevels(interaction.client.core_database).earning_options(interaction.guild_id)
        await interaction.edit_original_response(
            content=(f"{notice}\n" if notice else "") + f'XP range {settings["minimum"]}–{settings["maximum"]} · {settings["cooldown_seconds"]}s cooldown. '
                    "Discord role delivery requires approved roles and separate activation.",
            view=LevelingOptions(interaction, settings),
        )
        return
    repository, config = await load_guild(interaction)
    if module == "mrp" and not config.is_mrp:
        await interaction.edit_original_response(content="MRP configuration is available only in the MRP guild.")
        return
    prefs = await repository.preferences(config.guild_id)
    section = "Overview" if module == "guild" else MODULES[module][2][0].section
    feature = "welcome" if module == "welcome" and section == "Branding" else ""
    scope = None
    if module != "guild":
        scope = {"Overview": None}
        for item in MODULES[module][2]:
            if item.field is None:
                scope[item.section] = None
            elif item.section not in scope:
                scope[item.section] = {item.field}
            elif scope[item.section] is not None:
                scope[item.section].add(item.field)
    panel = CoreGuildConfigPanel(interaction, repository, config, prefs, section, False, feature=feature, scope=scope)
    if module in {"build", "questions", "mrp"}:
        async def operations(clicked):
            if module == "mrp":
                from utils.admin_mrp.core_operations import open_provision

                await open_provision(clicked)
                return
            if module == "build":
                from utils.build_competitions.core_operations import BuildSetup

                view = BuildSetup(clicked)
                if not await view.interaction_check(clicked):
                    return
                message = "Create drafts or review competition activation and announcements."
            else:
                from utils.daily_questions.core_configuration import QuestionTools

                view = QuestionTools(clicked)
                if not await view.interaction_check(clicked):
                    return
                message = "Review the question bank, suggestions and posting options."
            await clicked.response.edit_message(content=message, embed=None, view=view)

        label = {"build": "Competition operations", "questions": "Question operations", "mrp": "Review provisioning"}[module]
        panel.add_item(PanelButton(label, operations))
    await interaction.edit_original_response(content=notice, embed=panel.embed(), view=panel)


def configuration_command():
    return app_commands.Command(name="configure", description="Open the PortalBot configuration dashboard.",
                                callback=show_dashboard)
