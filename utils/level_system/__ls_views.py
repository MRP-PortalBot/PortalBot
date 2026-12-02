from utils.core_features.__guild import require_module
import discord
from discord.ui import View, Button


class LeaderboardView(View):
    def __init__(
        self, interaction: discord.Interaction, commands, entries: list, per_page: int = 10
    ):
        super().__init__(timeout=60)
        self.interaction = interaction
        self.entries = entries
        self.commands = commands
        self.per_page = per_page
        self.page = 0
        self.message = None

        self.update_buttons()

    def update_buttons(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * self.per_page >= len(self.entries)

    def get_embed(self):
        start = self.page * self.per_page
        end = start + self.per_page
        embed = discord.Embed(
            title=f"🏆 {self.interaction.guild.name} Leaderboard",
            description=f"Top XP earners (Page {self.page + 1}/{(len(self.entries)-1)//self.per_page+1}):",
            color=discord.Color.gold(),
        )

        for i, entry in enumerate(self.entries[start:end], start=start + 1):
            username = entry.DiscordName or f"<@{entry.DiscordLongID}>"
            embed.add_field(
                name=f"{i}. {username}",
                value=f"Level: {entry.Level} | XP: {entry.Score}",
                inline=False,
            )

        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await require_module(interaction, "levels"):
            return False
        if interaction.user.id == self.interaction.user.id and interaction.guild_id == self.interaction.guild_id:
            return True
        await interaction.response.send_message("Open your own leaderboard to use these actions.", ephemeral=True)
        return False

    @discord.ui.button(label="My Profile", row=1)
    async def profile(self, interaction, button):
        from utils.profile.__profile_commands import guard, show_display_card

        if await guard(interaction):
            await show_display_card(interaction, interaction.user, "Community", new_message=True)

    @discord.ui.button(label="My Rank and XP", row=1)
    async def rank(self, interaction, button):
        await self.commands.rank(interaction)

    @discord.ui.button(label="Level Rewards", row=1)
    async def rewards(self, interaction, button):
        await self.commands.list_roles(interaction)

    @discord.ui.button(
        label="⬅️ Previous", style=discord.ButtonStyle.secondary, custom_id="prev", row=0
    )
    async def previous(self, interaction: discord.Interaction, button: Button):
        self.page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    @discord.ui.button(
        label="Next ➡️", style=discord.ButtonStyle.secondary, custom_id="next", row=0
    )
    async def next(self, interaction: discord.Interaction, button: Button):
        self.page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)
