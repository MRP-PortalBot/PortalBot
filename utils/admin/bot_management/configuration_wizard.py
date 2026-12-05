"""Shared, resumable setup navigation for Core Beta's administrative modules."""
from dataclasses import dataclass
import json

import discord
from discord import app_commands

from utils.database.configuration_progress import ConfigurationProgress
from utils.database.core_configuration import BETA_GUILD, BETA_TEST_CHANNELS, CoreConfiguration
from .__bm_views import CoreGuildConfigPanel, PanelButton, PanelSelect


@dataclass(frozen=True)
class Step:
    name: str
    detail: str
    section: str = "Overview"
    field: str | None = None
    optional: bool = True


MODULES = {
    "guild": ("Guild", None, (
        Step("Administrator roles", "Review who can configure the guild and which roles receive operational access.", "Roles"),
        Step("Guild identity", "Set the name shown in PortalBot content.", "General", "server_name"),
        Step("Local timezone", "Controls time-based features unless a module has an override.", "General", "timezone"),
        Step("Command prefix", "Changes how members invoke the authorized prefix command.", "General", "prefix"),
        Step("Shared branding", "Supply defaults that modules may inherit.", "Branding"),
        Step("Channels and logs", "Review route assignments in this guild.", "Channels"),
        Step("Module availability", "Choose which modules to make available after reviewing their effects.", "Modules"),
    )),
    "minecraft": ("Minecraft", "minecraft", (
        Step("Account authorization", "Authorize a Beta Realm service account independently of personal profile verification."),
        Step("Realm discovery", "Reuse records with exact IDs and preserve inaccessible historical Realms."),
        Step("Default Realm and seasons", "Select a default and preserve all associations when starting a season."),
        Step("Collection and staff", "Review authorized connections, observation health and delegated access."),
        Step("Status and timeline", "Choose settings and confirm work in an approved Beta destination."),
        Step("Leaderboards and Stories", "Review scopes, filtering and archive-only historical imports."),
    )),
    "leveling": ("Leveling", "levels", (
        Step("XP amounts and cooldown", "Configure the future minimum and maximum XP and the message cooldown."),
        Step("Excluded roles", "Choose roles that should not receive XP."),
        Step("Announcements", "Confirm level-up notice delivery in the approved Beta channel."),
        Step("Excluded channels", "Messages in these channels accrue no XP.", "Channels", "blocked_channels"),
        Step("Reward staff", "Choose who can operate leveling features. Discord reward writes remain paused.", "Permissions", "levels"),
        Step("Weekly audit", "Review the preference for XP auditing.", "General", "enable_weekly_audit"),
        Step("Ranks and thresholds", "Set rank names and bind a role to each level threshold."),
        Step("Reward role delivery", "Review approved reward roles and confirm delivery separately."),
    )),
    "build": ("Build competitions", "build", (
        Step("Competition staff", "Delegate eligible staff for the guild-local competition.", "Permissions", "build"),
        Step("Submission forum", "Inspect the saved forum. Beta requires a separately approved destination.", "Channels", "submission_forum_id"),
        Step("Rules channel", "Select the approved test destination for rules.", "Channels", "rules_channel_id"),
        Step("Discussion channel", "Set the discussion route for the guild-local competition.", "Channels", "discussion_channel_id"),
        Step("Announcements", "Review the route and recipient role before enabling posting.", "Channels", "announce_channel_id"),
        Step("Announcement role", "Choose the intended audience for build announcements.", "Roles", "announce_role_id"),
    )),
    "profiles": ("Profiles", "profile", (
        Step("Profile branding", "Choose whether community cards inherit shared guild branding.", "Community Profiles", "inherit_branding"),
        Step("Title and artwork", "Choose the visual identity of the Community card.", "Community Profiles"),
        Step("Visible fields", "Control what information appears in Community cards.", "Community Profiles", "visible"),
        Step("Display order", "Arrange visible Community card fields.", "Community Profiles", "ordering"),
        Step("Displayed roles", "Display eligible roles on Community cards.", "Community Profiles", "roles"),
        Step("Profile staff", "Delegate eligible staff for community profile operations.", "Permissions", "profile"),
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
        Step("Welcome appearance", "Review the welcome feature's embed branding.", "Branding"),
    )),
    "mrp": ("Minecraft Realm Portal", "realm_profiles", (
        Step("Realm directory and operations", "Review MRP-only module availability and provisioning holds.", "Modules"),
        Step("Application responses", "Review the approved MRP response route.", "Channels", "realm_channel_response"),
        Step("Moderation reports", "Review the MRP-only banned-list destination.", "Channels", "bannedlist_response_channel"),
        Step("Moderation staff", "Delegate authorized MRP moderation operators.", "Permissions", "moderation"),
        Step("Owner check-ins", "Review the monthly check-in route and the operational hold.", "Channels", "monthly_checkin_channel"),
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
        self.selected = "guild"
        self.config, self.progress, self.readiness = config, progress, readiness
        choices = [(key, value[0]) for key, value in MODULES.items() if key != "mrp" or config.is_mrp]
        self.add_item(PanelSelect(self, choices, "Choose a module", self.choose, selected=self.selected))

    async def interaction_check(self, interaction):
        return await require_admin(interaction, self.guild_id, self.actor)

    def embed(self):
        embed = discord.Embed(title="PortalBot setup", description="Choose a module to set up, resume, or review.")
        for key, (name, _, _) in MODULES.items():
            if key != "mrp" or self.config.is_mrp:
                value = self.readiness.get(key) or state_for(self.config, key, self.progress.get(key))
                embed.add_field(name=name, value=value)
        return embed

    async def choose(self, interaction, value):
        self.selected = value
        for item in self.children:
            if isinstance(item, PanelSelect):
                for option in item.options:
                    option.default = option.value == value
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Setup / Resume", style=discord.ButtonStyle.primary, row=1)
    async def start(self, interaction, button):
        await open_wizard(interaction, self.selected)

    @discord.ui.button(label="View", row=1)
    async def inspect(self, interaction, button):
        await open_module(interaction, self.selected)


async def show_dashboard(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    repository, config = await load_guild(interaction)
    records = await repository.database.fetch("""SELECT module,current_step,completed,skipped FROM configuration_progress
        WHERE guild_id=%s AND entity_id=0 AND wizard_version=1""", (config.guild_id,))
    readiness = {}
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
    view = Dashboard(interaction, config, {row["module"]: row for row in records}, readiness)
    await interaction.edit_original_response(embed=view.embed(), view=view)


class Wizard(discord.ui.View):
    def __init__(self, interaction, config, progress, state, module):
        super().__init__(timeout=300)
        self.guild_id, self.actor = config.guild_id, interaction.user.id
        self.progress, self.state, self.module = progress, state, module
        self.name, _, self.steps = MODULES[module]
        self.index = min(state["current_step"], len(self.steps))
        self.add_item(PanelSelect(self, [(str(index), step.name) for index, step in enumerate(self.steps)]
                                  + [(str(len(self.steps)), "Review")],
                                  "Jump to step", self.jump, selected=str(self.index)))
        self.back.disabled = self.index == 0
        self.next.disabled = self.index == len(self.steps)
        self.skip.disabled = self.next.disabled or not self.steps[self.index].optional
        self.edit.disabled = self.next.disabled
        self.complete.disabled = self.module != "guild" or not self.next.disabled or config.setup_step >= 6

    async def interaction_check(self, interaction):
        return await require_admin(interaction, self.guild_id, self.actor)

    async def embed(self, interaction, repository, config):
        if self.index == len(self.steps):
            completed, skipped = map(lambda key: set(json.loads(self.state[key])), ("completed", "skipped"))
            lines = [f"{step.name} · {'Reviewed' if index in completed else 'Skipped' if index in skipped else 'Pending'}"
                     for index, step in enumerate(self.steps)]
            return discord.Embed(title=f"{self.name} setup · Review", description="\n".join(lines))
        step = self.steps[self.index]
        embed = discord.Embed(title=f"{self.name} setup · {step.name}", description=step.detail)
        if step.field:
            panel = CoreGuildConfigPanel(interaction, repository, config, {}, step.section, False, field=step.field)
            value = await panel.load_value(step.section, step.field, "", await repository.preferences(config.guild_id))
            embed.add_field(name="Saved value", value=discord.utils.escape_mentions(str(value)[:1000]) if value is not None else "Default / not set")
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

    @discord.ui.button(label="Edit setting", style=discord.ButtonStyle.primary, row=1)
    async def edit(self, interaction, button):
        await open_module(interaction, self.module, step=self.steps[self.index],
                          guard=(self.module, 0, self.state["edit_revision"]))

    @discord.ui.button(label="Next", row=1)
    async def next(self, interaction, button):
        await self.move(interaction, self.index + 1, mark="completed")

    @discord.ui.button(label="Skip", row=1)
    async def skip(self, interaction, button):
        await self.move(interaction, self.index + 1, mark="skipped")

    @discord.ui.button(label="Finish guild setup", style=discord.ButtonStyle.success, row=2)
    async def complete(self, interaction, button):
        from utils.minecraft.admin import ConfirmOperation

        if self.module != "guild" or self.index != len(self.steps):
            await interaction.response.send_message("Open the Guild review first.", ephemeral=True)
            return
        repository, config = await load_guild(interaction)
        selected = sorted(config.enabled_modules)
        async def finish(confirmed):
            current = await self.progress.load(self.actor)
            if current["edit_revision"] != self.state["edit_revision"]:
                raise ValueError("Setup changed. Reopen the review.")
            refreshed = await repository.guild(self.guild_id)
            if refreshed.enabled_modules != config.enabled_modules:
                raise ValueError("Module availability changed. Reopen the review.")
            await repository.finish_setup(self.guild_id, self.actor)
            await confirmed.response.edit_message(content="Guild setup completed.", view=None)

        await interaction.response.send_message(
            "Complete guild setup? Previously selected modules become available under their current permission "
            "and publication rules. Selected modules: " + (", ".join(selected) or "none") + ".",
            view=ConfirmOperation(interaction, finish), ephemeral=True,
        )

    @discord.ui.button(label="Exit", row=1)
    async def exit(self, interaction, button):
        await interaction.response.edit_message(content="Progress saved. Open Setup to resume.", embed=None, view=None)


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


async def open_module(interaction, module, *, step=None, guard=None):
    if not await require_admin(interaction):
        return
    if module == "minecraft":
        from utils.minecraft.commands import configure

        await configure(interaction)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if module == "leveling" and (step is None or step.section == "Overview"):
        from utils.level_system.configuration import LevelingOptions
        from utils.database.core_levels import CoreLevels

        settings = await CoreLevels(interaction.client.core_database).earning_options(interaction.guild_id)
        await interaction.edit_original_response(
            content=f'XP range {settings["minimum"]}–{settings["maximum"]} · {settings["cooldown_seconds"]}s cooldown. '
                    "Discord role delivery requires approved roles and separate activation.",
            view=LevelingOptions(interaction, settings),
        )
        return
    repository, config = await load_guild(interaction)
    if module == "mrp" and not config.is_mrp:
        await interaction.edit_original_response(content="MRP configuration is available only in the MRP guild.")
        return
    prefs = await repository.preferences(config.guild_id)
    section = step.section if step else ("Overview" if module == "guild" else MODULES[module][2][0].section)
    field = step.field if step else None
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
    panel = CoreGuildConfigPanel(interaction, repository, config, prefs, section, False, field=field,
                                feature=feature, edit_guard=guard, scope=scope)
    if field:
        panel.value = await panel.load_value(section, field, feature, prefs)
    if step is None and module in {"build", "questions", "mrp"}:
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
    await interaction.edit_original_response(embed=panel.embed(), view=panel)


def configuration_group(guild_id):
    root = app_commands.Group(name="configure", description="PortalBot configuration", guild_only=True)
    root.command(name="setup", description="Review modules and continue setup")(show_dashboard)

    def add_group(module, label):
        group = app_commands.Group(name=module, description=f"Configure {label}", parent=root)
        @group.command(name="setup", description=f"Set up {label}")
        async def setup(interaction: discord.Interaction):
            await open_wizard(interaction, module)

        @group.command(name="view", description=f"View {label} settings")
        async def view(interaction: discord.Interaction):
            await open_module(interaction, module)

    for module, (label, _, _) in MODULES.items():
        if module != "mrp" or guild_id == BETA_GUILD:
            add_group(module, label)
    return root
