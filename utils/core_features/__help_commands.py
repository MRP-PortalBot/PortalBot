"""Help derived from the application commands registered for this server."""

import discord
from discord import app_commands
from discord.utils import maybe_coroutine

from utils.core_features.__branding import apply_branding, brand_embed
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.core_features.__guild import (
    COMMAND_MODULES, discord_administrator, feature_staff, guild_administrator,
    legacy_realm_guild, module_enabled, platform_administrator,
)


async def command_available(interaction, command):
    root = command.root_parent or command
    if interaction.guild is None and root.guild_only:
        return False
    module = COMMAND_MODULES.get(root.name)
    name = command.qualified_name
    core = getattr(interaction.client, "core_database", None)
    if core:
        if interaction.guild_id not in BETA_TEST_CHANNELS:
            return False
        repository = CoreConfiguration(core)
        community = {"apply": "applications", "applications": "applications",
                     "application-review": "applications", "guide": "guides",
                     "gallery": "gallery", "map": "map_markers"}
        module = community.get(root.name, module)
        if root.name == "application-review" or name == "gallery manage":
            from utils.community.content import staff

            if not await staff(interaction, module):
                return False
        if root.name == "mrp":
            if name != "mrp directory view":
                return False
            module = "realm_profiles"
        if module and not await interaction.client.core_module_enabled(interaction.guild_id, module):
            return False
        staff_only = {"configure", "build"}
        if root.name in staff_only and not discord_administrator(interaction.guild, interaction.user):
            return False
        for check in command.checks:
            if not await maybe_coroutine(check, interaction):
                return False
        return True
    if root.name == "mrp":
        if not legacy_realm_guild(interaction.guild_id):
            return False
        if name.startswith("mrp directory ") and name != "mrp directory manage":
            module = "realm_management" if name.endswith(" apply") else "realm_profiles"
        elif name == "mrp levels import":
            module = "levels"
    if module and not module_enabled(interaction.guild_id, module):
        return False
    guild, user = interaction.guild, interaction.user
    if root.name == "configure" and not guild_administrator(guild, user):
        return False
    if name == "profile staff view" and not feature_staff(guild, user, "profile"):
        return False
    if name == "profile conflicts" and not platform_administrator(user.id):
        return False
    if name in {"mrp levels import", "mrp directory checkins"} and not discord_administrator(guild, user):
        return False
    if name == "mrp directory manage" and not (
        (module_enabled(guild.id, "realm_management") and platform_administrator(user.id))
        or discord_administrator(guild, user)
    ):
        return False
    if name == "build manage" and not (user.guild_permissions.manage_guild or feature_staff(guild, user, "build")):
        return False
    if name in {"levels manage", "questions manage", "rules manage"}:
        tier = 3 if root.name == "levels" else 2
        if not (feature_staff(guild, user, module) or platform_administrator(user.id, tier=tier)):
            return False
    for check in command.checks:
        if not await maybe_coroutine(check, interaction):
            return False
    return True


async def help_categories(interaction, search):
    tree = interaction.client.tree
    commands = list(tree.walk_commands())
    if interaction.guild:
        commands.extend(tree.walk_commands(guild=interaction.guild))
    categories = {}
    for command in commands:
        if not isinstance(command, app_commands.Command):
            continue
        name = command.qualified_name
        if search and search not in f"/{name} {command.description}".casefold():
            continue
        try:
            allowed = await command_available(interaction, command)
        except app_commands.CheckFailure:
            allowed = False
        if allowed:
            category = (command.root_parent or command).name
            if category == "help":
                category = "general"
            categories.setdefault(category, {})[name] = command.description
    return categories


class HelpPanel(discord.ui.View):
    def __init__(self, interaction, categories, search):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.categories = categories
        self.search = search
        self.selected = next(iter(sorted(categories)), None)
        self.refresh()

    def refresh(self):
        self.category.options = [
            discord.SelectOption(label=name.replace("-", " ").title(), value=name, default=name == self.selected)
            for name in sorted(self.categories)
        ]
        if not self.category.options:
            self.remove_item(self.category)

    async def embed(self, interaction):
        if self.selected:
            entries = self.categories[self.selected]
            description = "\n".join(f"**/{name}** · {entries[name]}" for name in sorted(entries))
        else:
            description = "No available commands match your search."
        embed = discord.Embed(title="PortalBot Help", description=description)
        core = getattr(interaction.client, "core_database", None)
        if core:
            return apply_branding(embed, await CoreConfiguration(core).branding(self.guild_id, "utility"))
        return brand_embed(embed, self.guild_id, "utility")

    @discord.ui.select(placeholder="Browse command categories")
    async def category(self, interaction, select):
        if interaction.user.id != self.actor_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message("Open your own help panel to browse commands.", ephemeral=True)
            return
        self.categories = await help_categories(interaction, self.search)
        selected = select.values[0]
        self.selected = selected if selected in self.categories else next(iter(sorted(self.categories)), None)
        self.refresh()
        await interaction.response.edit_message(embed=await self.embed(interaction), view=self)


@app_commands.command(name="help", description="Browse or search the commands you can use.")
@app_commands.describe(search="Search command names and descriptions")
async def help_command(interaction: discord.Interaction, search: str | None = None):
    await interaction.response.defer(ephemeral=True)
    term = (search or "").strip().casefold()
    panel = HelpPanel(interaction, await help_categories(interaction, term), term)
    await interaction.edit_original_response(embed=await panel.embed(interaction), view=panel)
