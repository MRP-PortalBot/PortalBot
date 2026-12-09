import discord
from discord import app_commands
from utils.database import __database as database
from utils.core_features.__guild import feature_staff, guild_member, module_enabled, platform_administrator
from utils.core_features.__branding import apply_branding, brand_embed
from utils.database.core_configuration import CoreConfiguration
from utils.database.core_rules import CoreRules
from utils.helpers.__logging_module import get_log

from .__rules_logic import update_rule_embed

_log = get_log(__name__)

def core_database(interaction):
    return getattr(interaction.client, "core_database", None)


async def available(interaction):
    if interaction.guild_id is None:
        return False
    core = core_database(interaction)
    if core:
        config = await CoreConfiguration(core).guild(interaction.guild_id)
        return bool(config and config.module_enabled("rules"))
    return module_enabled(interaction.guild_id, "rules")


async def rules_for(interaction):
    if not await available(interaction):
        return []
    core = core_database(interaction)
    if core:
        return await CoreRules(core).list(interaction.guild_id)
    return list(database.Rule.select().where(database.Rule.guild_id == str(interaction.guild_id))
                .order_by(database.Rule.category, database.Rule.number))


class RulesCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="rules", description="Manage or view server rules")

    @app_commands.command(
        name="show", description="Show a specific rule by category and number."
    )
    @app_commands.describe(
        category="Category of the rule", number="Number of the rule in that category"
    )
    async def show_rule(
        self, interaction: discord.Interaction, category: str, number: int
    ):
        try:
            rule = next((rule for rule in await rules_for(interaction)
                         if rule.category.casefold() == category.casefold() and rule.number == number), None)
            if not rule:
                await interaction.response.send_message(
                    "Rule not found.", ephemeral=True
                )
                return

            embed = discord.Embed(
                title=f"📜 Rule {rule.number} - {rule.category}",
                description=rule.text,
                color=discord.Color.blurple(),
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)

        except Exception as e:
            _log.error(f"Error fetching rule {category} #{number}: {e}", exc_info=True)
            await interaction.response.send_message(
                "An error occurred while retrieving the rule.", ephemeral=True
            )

    @show_rule.autocomplete("category")
    async def autocomplete_category(
        self, interaction: discord.Interaction, current: str
    ):
        try:
            choices = list(dict.fromkeys(
                r.category
                for r in await rules_for(interaction)
                if r.category.lower().startswith(current.lower())
            ))
            return [app_commands.Choice(name=cat, value=cat) for cat in choices[:25]]

        except Exception as e:
            _log.error(f"Autocomplete category failed: {e}", exc_info=True)
            return []

    @show_rule.autocomplete("number")
    async def autocomplete_rule_number(
        self, interaction: discord.Interaction, current: int
    ):
        try:
            category = interaction.namespace.category
            return [
                app_commands.Choice(name=f"Rule #{r.number}", value=r.number)
                for r in await rules_for(interaction)
                if r.category == category and (str(r.number).startswith(str(current)) or current == 0)
            ][:25]

        except Exception as e:
            _log.error(f"Autocomplete rule number failed: {e}", exc_info=True)
            return []

    @app_commands.command(name="view", description="Browse this server's rules.")
    @app_commands.guild_only()
    async def view(self, interaction: discord.Interaction):
        panel = await RulesPanel.open(interaction, self, staff=False)
        await interaction.response.send_message(embed=panel.embed(), view=panel, ephemeral=True)

    @app_commands.command(name="manage", description="Add, edit, remove, and preview server rules.")
    @app_commands.guild_only()
    async def manage(self, interaction: discord.Interaction):
        if not await can_manage_rules(interaction):
            await interaction.response.send_message("Rules staff access is required.", ephemeral=True)
            return
        panel = await RulesPanel.open(interaction, self, staff=True)
        await interaction.response.send_message(embed=panel.embed(), view=panel, ephemeral=True)

    async def add_rule(
        self, interaction: discord.Interaction, category: str, text: str
    ):
        core = core_database(interaction)
        if core:
            try:
                rule = await CoreRules(core).append(interaction.guild_id, category, text)
            except ValueError:
                await interaction.response.send_message("Enter a category and rule text.", ephemeral=True)
                return
            await interaction.response.send_message(f"Rule added in **{category}** as #{rule.number}.", ephemeral=True)
            await update_rule_embed(interaction.guild, core=core)
            return
        guild_id = str(interaction.guild_id)
        count = (
            database.Rule.select()
            .where(
                (database.Rule.guild_id == guild_id)
                & (database.Rule.category == category)
            )
            .count()
        )
        rule = database.Rule.create(
            guild_id=guild_id,
            category=category,
            number=count + 1,
            text=text,
        )

        await interaction.response.send_message(
            f"✅ Rule added in **{category}** as #{rule.number}.", ephemeral=True
        )
        await update_rule_embed(interaction.guild)

    async def remove_rule(
        self, interaction: discord.Interaction, category: str, number: int
    ):
        guild_id = str(interaction.guild_id)
        rule = (
            database.Rule.select()
            .where(
                (database.Rule.guild_id == guild_id)
                & (database.Rule.category == category)
                & (database.Rule.number == number)
            )
            .first()
        )

        if not rule:
            await interaction.response.send_message("Rule not found.", ephemeral=True)
            return

        rule.delete_instance()

        remaining_rules = (
            database.Rule.select()
            .where(
                (database.Rule.guild_id == guild_id)
                & (database.Rule.category == category)
            )
            .order_by(database.Rule.number)
        )

        for i, r in enumerate(remaining_rules, start=1):
            r.number = i
            r.save()

        await interaction.response.send_message(
            f"❌ Rule #{number} removed from **{category}**.", ephemeral=True
        )
        await update_rule_embed(interaction.guild)

    async def edit_rule(
        self,
        interaction: discord.Interaction,
        category: str,
        number: int,
        new_text: str,
    ):
        rule = (
            database.Rule.select()
            .where(
                (database.Rule.guild_id == str(interaction.guild_id))
                & (database.Rule.category == category)
                & (database.Rule.number == number)
            )
            .first()
        )

        if not rule:
            await interaction.response.send_message("Rule not found.", ephemeral=True)
            return

        rule.text = new_text
        rule.save()
        await interaction.response.send_message(
            f"✏️ Rule #{number} in **{category}** updated.", ephemeral=True
        )
        await update_rule_embed(interaction.guild)

async def can_manage_rules(interaction):
    core = core_database(interaction)
    if core:
        if not guild_member(interaction.guild, interaction.user) or not await available(interaction):
            return False
        config = CoreConfiguration(core)
        member = interaction.user
        return (
            member.guild_permissions.administrator
            or await config.permit_tier(member.id) >= 2
            or await config.delegated_role(interaction.guild_id, "rules", (
                role.id for role in member.roles if not role.is_default() and not role.managed
            ))
        )
    return feature_staff(interaction.guild, interaction.user, "rules") or platform_administrator(interaction.user.id, tier=2)


class RulesPanel(discord.ui.View):
    @classmethod
    async def open(cls, interaction, commands, *, staff):
        core = core_database(interaction)
        branding = await CoreConfiguration(core).branding(interaction.guild_id, "rules") if core else None
        return cls(interaction, commands, await rules_for(interaction), branding, staff=staff)

    def __init__(self, interaction, commands, rules, branding, *, staff):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.commands = commands
        self.staff = staff
        self.page = 0
        self.current = None
        self.rules = rules
        self.branding = branding
        if not staff:
            for item in (self.add, self.edit, self.remove, self.preview):
                self.remove_item(item)
        self.refresh()

    def refresh(self):
        start = self.page * 25
        window = self.rules[start:start + 25]
        if self.current not in window:
            self.current = window[0] if window else None
        self.rule.options = [
            discord.SelectOption(label=f"{rule.category} · Rule {rule.number}"[:100], value=str(rule.id),
                                 default=rule.id == self.current.id)
            for rule in window
        ] or [discord.SelectOption(label="No rules", value="none")]
        self.rule.disabled = not window
        self.previous.disabled = self.page == 0
        self.following.disabled = start + 25 >= len(self.rules)
        self.edit.disabled = self.current is None
        self.remove.disabled = self.current is None
        self.preview.disabled = self.current is None

    def embed(self):
        rule = self.current
        embed = discord.Embed(
            title=f"{rule.category} · Rule {rule.number}"[:256] if rule else "Server Rules",
            description=rule.text[:4096] if rule else "No rules are configured.",
        )
        if self.branding is not None:
            return apply_branding(embed, self.branding)
        return brand_embed(embed, self.guild_id, "rules")

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.actor_id and interaction.guild_id == self.guild_id
                and await available(interaction) and (not self.staff or await can_manage_rules(interaction))):
            return True
        await interaction.response.send_message("This rules panel is unavailable to you.", ephemeral=True)
        return False

    @discord.ui.select(placeholder="Select a category and rule")
    async def rule(self, interaction, select):
        self.current = next(rule for rule in self.rules if str(rule.id) == select.values[0])
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Next")
    async def following(self, interaction, button):
        self.page = min((len(self.rules) - 1) // 25, self.page + 1)
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Add Rule", row=2)
    async def add(self, interaction, button):
        from utils.minecraft.admin import PagedSelection

        async def choose(clicked, category):
            await clicked.response.send_modal(RuleEdit(self, category=category))
        categories = sorted({rule.category for rule in self.rules}, key=str.casefold)
        view = PagedSelection(interaction, [("Create a category", None), *((category, category) for category in categories)], choose)
        view.interaction_check = self.interaction_check
        await interaction.response.edit_message(content="Choose a category for the new rule.", view=view)

    @discord.ui.button(label="Edit Rule", row=2)
    async def edit(self, interaction, button):
        if self.current:
            await interaction.response.send_modal(RuleEdit(self, self.current))

    @discord.ui.button(label="Remove Rule", style=discord.ButtonStyle.danger, row=2)
    async def remove(self, interaction, button):
        if self.current:
            await interaction.response.send_message(
                f"Remove rule {self.current.number} from {self.current.category}?",
                view=ConfirmRuleRemoval(self, self.current), ephemeral=True,
            )

    @discord.ui.button(label="Preview Rule", row=2)
    async def preview(self, interaction, button):
        await interaction.response.send_message(embed=self.embed(), ephemeral=True)


def current_rule(panel, rule):
    return database.Rule.get_or_none(database.Rule.id == rule.id, database.Rule.guild_id == str(panel.guild_id))


async def change_core_rule(interaction, rule, *, body=None, remove=False):
    core = core_database(interaction)
    try:
        changed = await CoreRules(core).change(interaction.guild_id, rule, body=body, remove=remove)
    except ValueError:
        await interaction.response.send_message("Enter rule text.", ephemeral=True)
        return
    if not changed:
        await interaction.response.send_message("This rule changed. Reopen the rules panel.", ephemeral=True)
        return
    action = "removed" if remove else "updated"
    await interaction.response.send_message(f"Rule #{rule.number} {action}.", ephemeral=True)
    await update_rule_embed(interaction.guild, core=core)


class RuleEdit(discord.ui.Modal):
    def __init__(self, panel, rule=None, *, category=None):
        super().__init__(title="Edit Rule" if rule else "Add Rule")
        self.panel = panel
        self.rule = rule
        self.category_name = category
        if rule is None and category is None:
            self.category = discord.ui.TextInput(label="New category name", max_length=100)
            self.add_item(self.category)
        self.text = discord.ui.TextInput(label="Rule", max_length=4000, style=discord.TextStyle.paragraph,
                                        default=rule.text[:4000] if rule else None)
        self.add_item(self.text)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        if self.rule is None:
            await self.panel.commands.add_rule(interaction, self.category_name or self.category.value.strip(), self.text.value)
            return
        if core_database(interaction):
            await change_core_rule(interaction, self.rule, body=self.text.value)
            return
        rule = current_rule(self.panel, self.rule)
        if rule is None or rule.text != self.rule.text:
            await interaction.response.send_message("This rule changed. Reopen the rules panel.", ephemeral=True)
            return
        await self.panel.commands.edit_rule(interaction, rule.category, rule.number, self.text.value)


class ConfirmRuleRemoval(discord.ui.View):
    def __init__(self, panel, rule):
        super().__init__(timeout=60)
        self.panel = panel
        self.rule = rule
        self.used = False

    @discord.ui.button(label="Remove Rule", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not await self.panel.interaction_check(interaction):
            return
        if self.used:
            await interaction.response.send_message("This confirmation was already used.", ephemeral=True)
            return
        self.used = True
        self.stop()
        if core_database(interaction):
            await change_core_rule(interaction, self.rule, remove=True)
            return
        rule = current_rule(self.panel, self.rule)
        if rule is None or rule.text != self.rule.text:
            await interaction.response.send_message("This rule changed. Reopen the rules panel.", ephemeral=True)
            return
        await self.panel.commands.remove_rule(interaction, rule.category, rule.number)


async def setup(bot: discord.Client):
    bot.tree.add_command(RulesCommands())
