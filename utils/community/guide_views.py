"""Private Discord guide browsing and restart-safe entry panels."""
import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD
from utils.database.core_rules import CoreRules
from utils.minecraft.admin import PagedSelection
from .content import staff
from .guides import Guides, decode, guide_unit, required_units, visible


def repository(interaction):
    return Guides(interaction.client.core_database, interaction.guild_id)


async def available(interaction):
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and (interaction.guild_id != MRP_TEST_GUILD or interaction.channel_id == BETA_TEST_CHANNELS[MRP_TEST_GUILD])
            and await interaction.client.core_module_enabled(interaction.guild_id, "guides"))


async def access(interaction, data):
    member = isinstance(interaction.user, discord.Member)
    roles = [role.id for role in interaction.user.roles] if member else []
    elevated = member and data.get("visibility") == "staff" and await staff(interaction, "guides")
    return visible(data, member=member, roles=roles, staff=elevated)


def season_matches(data, season):
    return season == "all" or data.get("season") is None or data.get("season") == season


def released(data, seasons):
    return data.get("season") is None or any(item["id"] == data["season"] and item["status"] != "planned"
                                              for item in seasons)


class ReaderSelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor) and await available(interaction):
            return True
        await interaction.response.send_message("This guide menu is unavailable.", ephemeral=True)
        return False


async def page_embed(interaction, record, page):
    description = page.get("text", "")[:4000]
    embed = discord.Embed(title=page["title"][:256], description=description)
    if page.get("image"):
        embed.set_image(url=page["image"])
    if page.get("caption"):
        embed.add_field(name="Image caption", value=page["caption"], inline=False)
    if page.get("link"):
        embed.add_field(name="Website", value=f'[Open linked page]({page["link"]})', inline=False)
    if page.get("channel_link"):
        channel = interaction.guild.get_channel_or_thread(page["channel_link"])
        if channel and channel.permissions_for(interaction.user).view_channel:
            embed.add_field(name="Discord channel", value=channel.mention, inline=False)
    if page.get("rules") and await interaction.client.core_module_enabled(interaction.guild_id, "rules"):
        rules = await CoreRules(interaction.client.core_database).list(interaction.guild_id)
        selected = [f'{discord.utils.escape_markdown(rule.category)} · Rule {rule.number}'
                    for rule in rules if rule.id in page["rules"]]
        if selected:
            embed.add_field(name="Related rules", value="\n".join(selected)[:900] + "\nUse /rules to read the rules.", inline=False)
    if page.get("guide_links"):
        store = repository(interaction)
        seasons = await store.seasons()
        related = [guide for guide in await store.active() if guide["guide_key"] in page["guide_links"]
                   and released(decode(guide), seasons) and await access(interaction, decode(guide))]
        if related:
            embed.add_field(name="Related guides", value="\n".join(f'`/guide key:{guide["guide_key"]}`' for guide in related),
                            inline=False)
    path = " / ".join([record["title"] or record["guide_key"], *page.get("section", ())])
    embed.set_footer(text=f"{path} · v{record['version']}"[:500])
    if len(embed) > 6000:
        embed.description = description[:max(0, len(description) - (len(embed) - 6000))]
    return embed


class GuideReader(ReaderSelection):
    def __init__(self, interaction, record):
        self.record = record
        self.index = 0
        data = decode(record)
        entries = [(" / ".join([*page.get("section", ()), page["title"]]), index)
                   for index, page in enumerate(data["pages"])]
        super().__init__(interaction, entries, self.open_page)

    async def current(self, interaction):
        store = repository(interaction)
        guide = await store.get(self.record["guide_key"], self.record["version"])
        if (guide and guide["active_key"] and released(decode(guide), await store.seasons())
                and await access(interaction, decode(guide))):
            return guide
        raise ValueError("This guide version is no longer available.")

    async def render(self, interaction, record, index, *, remember=True):
        store = repository(interaction)
        data = decode(record)
        if remember and isinstance(interaction.user, discord.Member):
            await store.track(record, interaction.user.id, interaction.user.display_name, "bookmark", index=index)
        self.index = index
        complete, units, _ = await store.state(record, interaction.user.id)
        mode = data.get("completion", "reference")
        self.ack.label = {"section": "Acknowledge section", "page": "Acknowledge page"}.get(mode, "Acknowledge guide")
        unit = guide_unit(data, index)
        self.ack.disabled = complete or not isinstance(interaction.user, discord.Member) or (
            mode != "guide" and (not unit or unit in units))
        required = required_units(data)
        status = ("Completed" if complete else f"{len(units & required)} of {len(required)} acknowledged" if required
                  else "Acknowledgment due" if mode == "guide" else "Reference")
        deadline = f' · Due {data["deadline"]} UTC' if data.get("deadline") else ""
        return {"content": f"Page {index + 1} of {len(data['pages'])} · {status}{deadline}",
                "embed": await page_embed(interaction, record, data["pages"][index]),
                "view": self, "allowed_mentions": discord.AllowedMentions.none()}

    async def open_page(self, interaction, index):
        if not interaction.response.is_done():
            await interaction.response.defer()
        try:
            result = await self.render(interaction, await self.current(interaction), index)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.edit_original_response(**result)

    @discord.ui.button(label="Continue guide", row=2)
    async def resume(self, interaction, button):
        await interaction.response.defer()
        try:
            record = await self.current(interaction)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        _, units, bookmark = await repository(interaction).state(record, interaction.user.id)
        data = decode(record)
        index = min(len(data["pages"]) - 1, int(bookmark)) if bookmark and bookmark.isdecimal() else 0
        if unit := guide_unit(data, index):
            if unit in units:
                index = next((i for i in range(len(data["pages"])) if (target := guide_unit(data, i)) and target not in units), index)
        await self.open_page(interaction, index)

    @discord.ui.button(label="Browse sections", row=2)
    async def sections(self, interaction, button):
        await interaction.response.defer()
        await section_menu(interaction, self, ())

    @discord.ui.button(label="All guides", row=2)
    async def back_to_guides(self, interaction, button):
        await interaction.response.defer()
        await browse(interaction, season=decode(self.record).get("season"))

    @discord.ui.button(label="Acknowledge guide", row=2)
    async def ack(self, interaction, button):
        await interaction.response.defer()
        try:
            if not isinstance(interaction.user, discord.Member):
                raise ValueError("Join the community to acknowledge this guide.")
            record = await self.current(interaction)
            _, new = await repository(interaction).track(record, interaction.user.id, interaction.user.display_name,
                                                        "acknowledge", index=self.index)
            if new:
                from .guide_delivery import after_completion
                await after_completion(interaction.client, interaction.user, record)
            await interaction.edit_original_response(**await self.render(interaction, record, self.index, remember=False))
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)


async def section_menu(interaction, reader, path):
    try:
        record = await reader.current(interaction)
    except ValueError as error:
        await interaction.edit_original_response(content=str(error), embed=None, view=None)
        return
    pages = decode(record)["pages"]
    entries = []
    folders = set()
    for index, page in enumerate(pages):
        section = tuple(page.get("section", ()))
        if section[:len(path)] != path:
            continue
        if len(section) == len(path):
            entries.append((page["title"], index))
        elif (child := section[len(path)]) not in folders:
            folders.add(child)
            entries.append((f"{child} · Section", (*path, child)))

    async def choose(clicked, target):
        if isinstance(target, int):
            await reader.open_page(clicked, target)
        else:
            await clicked.response.defer()
            await section_menu(clicked, reader, target)

    view = ReaderSelection(interaction, entries, choose)
    back = discord.ui.Button(label="Parent section" if path else "Return to page", row=2)
    async def go_back(clicked):
        if path:
            await clicked.response.defer()
            await section_menu(clicked, reader, path[:-1])
        else:
            await reader.open_page(clicked, reader.index)
    back.callback = go_back
    view.add_item(back)
    await interaction.edit_original_response(content=" / ".join(path) if path else "Choose a section or page.",
                                             embed=None, view=view, allowed_mentions=discord.AllowedMentions.none())


async def open_guide(interaction, record):
    data = decode(record)
    store = repository(interaction)
    if not data.get("pages") or not released(data, await store.seasons()) or not await access(interaction, data):
        await interaction.edit_original_response(content="This guide is unavailable.", embed=None, view=None)
        return
    view = GuideReader(interaction, record)
    _, _, bookmark = await store.state(record, interaction.user.id)
    index = min(len(data["pages"]) - 1, int(bookmark)) if bookmark and bookmark.isdecimal() else 0
    await interaction.edit_original_response(**await view.render(interaction, record, index))


async def browse(interaction, key=None, season=None):
    if not await available(interaction):
        await interaction.edit_original_response(content="Guides are disabled here.", embed=None, view=None)
        return
    store = repository(interaction)
    seasons = await store.seasons()
    scope = next((item["id"] for item in seasons if item["status"] == "active"), None) if season is None else season
    records = [record for record in await store.active(key) if decode(record).get("pages") and released(decode(record), seasons)
               and (key or season_matches(decode(record), scope)) and await access(interaction, decode(record))]
    if key and records:
        await open_guide(interaction, records[0])
        return

    async def select_guide(clicked, record):
        await clicked.response.defer()
        current = await store.get(record["guide_key"], record["version"])
        if not current or not current["active_key"]:
            await clicked.edit_original_response(content="This guide version changed. Reopen /guide.", view=None)
            return
        await open_guide(clicked, current)

    async def select_season(clicked):
        async def choose(selected, identifier):
            await selected.response.defer()
            await browse(selected, season=identifier)
        entries = [("Active season and permanent guides", None), ("All published seasons", "all")]
        entries += [(item["name"], item["id"]) for item in seasons if item["status"] != "planned"]
        await clicked.response.edit_message(content="Choose a season.", embed=None, view=ReaderSelection(clicked, entries, choose))

    view = ReaderSelection(interaction, [(item["title"] or item["guide_key"], item) for item in records], select_guide) if records else discord.ui.View()
    button = discord.ui.Button(label="Choose season", row=2)
    async def change(clicked):
        if clicked.user.id == interaction.user.id and clicked.guild_id == interaction.guild_id and await available(clicked):
            await select_season(clicked)
    button.callback = change
    view.add_item(button)
    await interaction.edit_original_response(content="Choose a guide." if records else "No guides are available in this selection.",
                                             embed=None, view=view)


@app_commands.guild_only()
async def guide(interaction: discord.Interaction, key: str = ""):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await browse(interaction, key=key or None)


class GuidePanelButton(discord.ui.DynamicItem[discord.ui.Button], template=r"portalbot:guide:(?P<guild>[0-9]{1,20})"):
    def __init__(self, guild, item=None):
        super().__init__(item or discord.ui.Button(label="Browse or continue guides", style=discord.ButtonStyle.primary,
                                                  custom_id=f"portalbot:guide:{guild}"))
        self.guild = guild

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), item)

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.guild_id != self.guild or interaction.channel_id != BETA_TEST_CHANNELS.get(self.guild):
            await interaction.edit_original_response(content="This guide panel is unavailable here.")
            return
        await browse(interaction)
