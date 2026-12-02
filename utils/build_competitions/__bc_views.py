from __future__ import annotations
from utils.core_features.__guild import require_module
import discord
from utils.database import __database as database
from .__bc_logic import record_vote


class VoteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"build-vote:(?P<season>[0-9]+):(?P<entry>[0-9]+)"):
    def __init__(self, season_id: int, entry_id: int, label: str):
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label=label,
            custom_id=f"build-vote:{season_id}:{entry_id}",
        ))
        self.season_id = season_id
        self.entry_id = entry_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["season"]), int(match["entry"]), item.label)

    async def callback(self, interaction: discord.Interaction):
        if not await require_module(interaction, "build"):
            return
        msg = await record_vote(interaction, self.season_id, self.entry_id)
        await interaction.response.send_message(msg, ephemeral=True)


class BallotView(discord.ui.View):
    def __init__(self, *, timeout: float | None = None):
        super().__init__(timeout=timeout)


async def make_ballot_view(season: database.BuildSeason) -> BallotView:
    view = BallotView(timeout=None)
    entries = list(
        database.BuildEntry.select()
        .where(database.BuildEntry.season == season)
        .order_by(database.BuildEntry.created_at)
    )
    # Up to 25 buttons per message; paginate later if needed
    for e in entries[:25]:
        label = f"Vote #{e.id}"
        view.add_item(VoteButton(season.id, e.id, label))
    return view
