"""Discord marker submission, scoped directory and ownership controls."""
from decimal import Decimal
from io import BytesIO
import asyncio

import discord
from discord import app_commands

from utils.database.core_configuration import BETA_TEST_CHANNELS, MRP_TEST_GUILD, snowflake
from utils.minecraft.admin import PagedSelection
from .content import prepare_image, staff
from .guide_admin import GuideInput, add_button
from .map_markers import DIMENSIONS, VISIBILITIES, Markers, categories, coordinates, load, owners, question_value, submission_allowed, visible


def repository(interaction):
    return Markers(interaction.client.core_database, interaction.guild_id)


async def available(interaction):
    return (interaction.guild_id in BETA_TEST_CHANNELS
            and (interaction.guild_id != MRP_TEST_GUILD or interaction.channel_id == BETA_TEST_CHANNELS[MRP_TEST_GUILD])
            and await interaction.client.core_module_enabled(interaction.guild_id, "map_markers"))


async def identity(interaction):
    member = isinstance(interaction.user, discord.Member)
    return {"member": member, "roles": [role.id for role in interaction.user.roles] if member else [],
            "staff": member and await staff(interaction, "map_markers")}


class MarkerMenu(PagedSelection):
    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor) and await available(interaction):
            return True
        await interaction.response.send_message("This marker menu is unavailable.", ephemeral=True)
        return False


def names(record):
    parts = load(record["text_lines"], [])
    return (parts[0] or record["marker_key"]) if parts else record["marker_key"], (parts[1] or "") if len(parts) > 1 else ""


def format_position(record):
    x, z = record["x"], record["z"]
    style = load(record["style"])
    y = f', {style["y"]}' if style.get("y") is not None else ""
    text = f'`{x:g}{y}, {z:g}`'
    if record["dimension"] == "end":
        return text
    factor, label = (8, "Overworld") if record["dimension"] == "nether" else (Decimal("0.125"), "Nether")
    return f'{text} · {label} `{x * factor:g}, {z * factor:g}`'


def listed_answers(record, allowed):
    answers = load(record["answers"])
    if not isinstance(answers, dict):
        return []
    return [(answer["prompt"], answer["value"]) for key, answer in answers.items()
            if key in allowed and isinstance(answer, dict) and answer.get("directory")]


def directory_records(records, config, viewer, allowed, *, season, realm=None, dimension=None, category=None,
                      owner=None, search="", origin=None):
    results = []
    for record in records:
        if not visible(record, config, **viewer):
            continue
        rule = load(record["style"])
        if ((season != "all" and rule.get("season_id") != season) or (realm and realm != rule.get("connection_id"))
                or (dimension and dimension != record["dimension"]) or (category and category != record["category"])
                or (owner and owner not in owners(record))):
            continue
        values = [*names(record), *(value for _, value in listed_answers(record, allowed.get(record["category"], ())))]
        if search.casefold() in " ".join(values).casefold():
            results.append(record)
    if origin:
        results.sort(key=lambda result: ((result["x"] - origin[0]) ** 2 + (result["z"] - origin[1]) ** 2, result["id"]))
    return results


async def approved_map(store, record, config):
    data = load(record["style"])
    key = f'{data.get("season_id")}:{data.get("connection_id")}:{record["dimension"]}'
    target = config.get("maps", {}).get(key)
    if not target or not visible(record, config, website=True):
        return None
    approved = await store.db.fetch("""SELECT public_base_url FROM website_integrations WHERE guild_id=%s AND feature='map_markers'
        AND enabled=1 AND approved_by IS NOT NULL AND approved_at IS NOT NULL AND revoked_at IS NULL""", (store.guild,))
    from urllib.parse import urlsplit
    if approved and approved[0]["public_base_url"]:
        base, link = urlsplit(approved[0]["public_base_url"]), urlsplit(target)
        if link.scheme == base.scheme == "https" and link.netloc == base.netloc:
            return target
    return None


async def detail(interaction, record, config, answers, *, manage=False):
    store = repository(interaction)
    name, description = names(record)
    style = load(record["style"])
    category = categories(config).get(record["category"], {})
    icon = style.get("icon") or category.get("icon") or ""
    embed = discord.Embed(title=f"{icon + ' ' if icon and not icon.startswith('https://') else ''}{name}"[:256],
                          description=description[:2000])
    if icon.startswith("https://"):
        embed.set_thumbnail(url=icon)
    embed.add_field(name=record["dimension"].title(), value=format_position(record), inline=False)
    location = next((binding for binding in await store.bindings()
                     if (binding["season_id"], binding["connection_id"]) == (style.get("season_id"), style.get("connection_id"))), None)
    if location:
        embed.add_field(name="Season and Realm", value=f'{location["season"]} · {location["realm"] or location["connection_id"]}'[:1024])
    owner_label = "Community" if style.get("community") else ", ".join(f"<@{identifier}>" for identifier in sorted(owners(record)))
    if owner_label:
        embed.add_field(name="Ownership", value=owner_label)
    if answers:
        embed.add_field(name="Questionnaire", value="\n".join(f"{prompt} · {answer}" for prompt, answer in answers)[:1000], inline=False)
    if link := await approved_map(store, record, config):
        embed.add_field(name="Website map", value=link)
    view = None
    if manage:
        from .map_admin import marker_actions
        view = marker_actions(interaction, record, staff_access=(await identity(interaction))["staff"])
    if record["has_image"]:
        files = await store.db.fetch("SELECT screenshot FROM map_markers WHERE guild_id=%s AND id=%s", (store.guild, record["id"]))
        if files and files[0]["screenshot"]:
            with discord.File(BytesIO(files[0]["screenshot"]), "marker.webp") as image:
                embed.set_image(url="attachment://marker.webp")
                await interaction.edit_original_response(content=None, embed=embed, view=view, attachments=[image],
                                                         allowed_mentions=discord.AllowedMentions.none())
                return
    await interaction.edit_original_response(content=None, embed=embed, view=view, attachments=[],
                                             allowed_mentions=discord.AllowedMentions.none())


async def browse(interaction, *, season=None, realm=None, dimension=None, category=None, owner=None, search="", near=""):
    if not await available(interaction):
        await interaction.edit_original_response(content="Map Markers is disabled here.")
        return
    store = repository(interaction)
    config, bindings = await store.config(), await store.bindings()
    options = categories(config)
    viewer = await identity(interaction)
    active = next((item["season_id"] for item in bindings if item["status"] == "active"), None)
    scoped = active if season is None else season
    if scoped == "legacy":
        scoped = None
    try:
        if near and not dimension:
            raise ValueError("Select a dimension for a nearby search.")
        origin = coordinates(near, 2) if near else None
    except ValueError as error:
        await interaction.edit_original_response(content=str(error))
        return
    from .map_markers import QUESTIONS, question_list
    current_questions = await store.db.fetch(QUESTIONS, (store.guild,))
    questions = {key: {q["question_key"] for q in question_list(current_questions, key) if q.get("directory")}
                 for key in options}
    records = directory_records(await store.records(), config, viewer, questions, season=scoped, realm=realm,
                                dimension=dimension, category=category, owner=owner, search=search, origin=origin)

    async def select(clicked, record):
        await clicked.response.defer()
        current = await store.records(record["id"])
        live_config = await store.config()
        if not current or not visible(current[0], live_config, **await identity(clicked)):
            await clicked.edit_original_response(content="This marker is unavailable.", embed=None, view=None)
            return
        allowed = {q["question_key"] for q in await store.questions(current[0]["category"]) if q.get("directory")}
        await detail(clicked, current[0], live_config, listed_answers(current[0], allowed))
    view = MarkerMenu(interaction, [(f'{names(item)[0]} · {item["dimension"].title()}', item) for item in records], select)
    if not records:
        view.clear_items()
    filters = dict(season=season, realm=realm, dimension=dimension, category=category, owner=owner, search=search, near=near)

    async def picker(clicked, label, field, choices):
        async def change(selected, value):
            await selected.response.defer()
            values = {**filters, field: value}
            if field == "season":
                values["realm"] = None
            if field == "dimension" and not value:
                values["near"] = ""
            await browse(selected, **values)
        await clicked.response.edit_message(content=label, embed=None, view=MarkerMenu(clicked, choices, change))

    season_options = {item["season_id"]: item["season"] for item in bindings if item["status"] != "planned"}
    realm_options = {item["connection_id"]: item["realm"] for item in bindings if scoped == "all" or item["season_id"] == scoped}
    for label, key, choices in (
        ("Season", "season", [("Active season", None), ("All seasons", "all"), ("Historical with unverified scope", "legacy"),
                              *((name, key) for key, name in season_options.items())]),
        ("Realm", "realm", [("All Realms", None), *((name or str(key), key) for key, name in realm_options.items())]),
        ("Dimension", "dimension", [("All dimensions", None), *((item.title(), item) for item in DIMENSIONS)]),
        ("Category", "category", [("All categories", None), *((options[key].get("name", key), key)
                   for key in dict.fromkeys(item["category"] for item in records) if key in options)]),
    ):
        async def button(clicked, label=label, key=key, choices=choices):
            await picker(clicked, f"Choose {label.lower()}.", key, choices)
        add_button(view, label, button, row=2)

    async def search_modal(clicked):
        async def change(selected, term, location):
            await browse(selected, **{**filters, "search": term, "near": location})
        await clicked.response.send_modal(GuideInput(view, "Marker search",
            [("Name, description or public answers", search, 100, False), ("Nearby X, Z", near, 80, False)], change))
    add_button(view, "Search or nearby", search_modal, row=2)
    async def owner_filter(clicked):
        picker = discord.ui.UserSelect(placeholder="Choose an owner or clear the filter", min_values=0, max_values=1,
            default_values=[discord.SelectDefaultValue(id=owner, type=discord.SelectDefaultValueType.user)] if owner else [])
        async def change(selected):
            await selected.response.defer()
            await browse(selected, **{**filters, "owner": picker.values[0].id if picker.values else None})
        picker.callback = change
        pick = MarkerMenu(clicked, [], None)
        pick.clear_items()
        pick.add_item(picker)
        await clicked.response.edit_message(content="Filter by owner.", view=pick)
    add_button(view, "Owner", owner_filter, row=3)
    await interaction.edit_original_response(content="Choose a marker." if records else "No markers match these filters.",
                                             embed=None, attachments=[], view=view)


async def begin(interaction, original=None):
    if not await available(interaction):
        await interaction.edit_original_response(content="Map Markers is disabled here.")
        return
    flow = MarkerDraft(interaction, original)
    await flow.choose_season(interaction)


class MarkerDraft:
    def __init__(self, interaction, original):
        self.store, self.original = repository(interaction), original
        old = load(original["style"]) if original else {}
        title, description = names(original) if original else ("", "")
        self.data = {"season": old.get("season_id"), "realm": old.get("connection_id"), "dimension": original["dimension"] if original else None,
                     "title": title, "description": description, "category": original["category"] if original else None,
                     "visibility": old.get("visibility", "staff"), "visibility_roles": old.get("roles", []), "icon": old.get("icon", ""),
                     "community": old.get("community", False), "owners": owners(original) if original else {interaction.user.id},
                     "coordinates": f'{original["x"]},{old.get("y", "")},{original["z"]}' if original else "", "answers": {}}
        self.image = None
        self.remove_image = False

    async def pick(self, interaction, label, choices, callback):
        async def choose(clicked, value):
            await clicked.response.defer()
            await callback(clicked, value)
        await interaction.edit_original_response(content=label, embed=None,
            view=MarkerMenu(interaction, choices, choose) if choices else None)

    async def choose_season(self, interaction):
        viewer = await identity(interaction)
        if self.original and not viewer["staff"] and interaction.user.id not in owners(self.original):
            await interaction.edit_original_response(content="Only marker owners or staff can edit it.")
            return
        bindings = [item for item in await self.store.bindings() if item["status"] != "planned"]
        if self.original and self.data["season"] and self.data["realm"]:
            await self.choose_category(interaction)
            return
        eligible = {item["season_id"]: item for item in bindings}
        async def season(clicked, identifier):
            self.data["season"] = identifier
            options = [item for item in bindings if item["season_id"] == identifier]
            async def realm(selected, connection):
                self.data["realm"] = connection
                await self.choose_category(selected)
            await self.pick(clicked, "Choose the Realm. The default Realm appears first.",
                [(f'{item["realm"] or item["connection_id"]}{" · Default" if item["is_default"] else ""}', item["connection_id"])
                 for item in options], realm)
        async def select(clicked, identifier):
            await clicked.response.defer()
            await season(clicked, identifier)
        entries = [(f'{item["season"]} · {item["status"]}', key) for key, item in eligible.items()]
        if not entries:
            await interaction.edit_original_response(content="No season has an eligible Realm connection.")
            return
        view = MarkerMenu(interaction, entries, select)
        default = next((item for item in bindings if item["status"] == "active" and str(item["is_default"]) == "1"), None)
        if default:
            async def use_default(clicked):
                await clicked.response.defer()
                self.data.update(season=default["season_id"], realm=default["connection_id"])
                await self.choose_category(clicked)
            add_button(view, "Use active season and default Realm", use_default, row=2)
        await interaction.edit_original_response(content="Choose a season or use the active season and default Realm.", view=view)

    async def choose_category(self, interaction):
        config = await self.store.config()
        viewer = await identity(interaction)
        async def category(clicked, value):
            self.data["category"] = value
            if not self.original or self.original["category"] != value:
                self.data["visibility"] = config_category[value].get("visibility", "public")
                self.data["visibility_roles"] = config_category[value].get("visibility_roles", [])
            self.questions = await self.store.questions(value)
            prior = load(self.original["answers"]) if self.original else {}
            self.data["answers"] = {key: answer["value"] for key, answer in prior.items() if isinstance(answer, dict)} if isinstance(prior, dict) else {}
            async def dimension(selected, target):
                self.data["dimension"] = target
                await self.details(selected)
            await self.pick(clicked, "Choose the dimension.", [(item.title(), item) for item in DIMENSIONS], dimension)
        config_category = categories(config)
        await self.pick(interaction, "Choose a category.", [(item.get("name", key), key) for key, item in config_category.items()
                        if submission_allowed(item, viewer["roles"], viewer["staff"])], category)

    async def details(self, interaction):
        view = MarkerMenu(interaction, [], None)
        view.clear_items()
        async def open_input(clicked):
            await clicked.response.send_modal(MarkerInput(clicked, view, self))
        add_button(view, "Enter marker details", open_input)
        await interaction.edit_original_response(content="Enter the name, description, coordinates and optional screenshot.", view=view)

    async def question(self, interaction, index):
        if index >= len(self.questions):
            await self.preview(interaction)
            return
        item = self.questions[index]
        key = item["question_key"]
        view = MarkerMenu(interaction, [], None)
        view.clear_items()
        async def open_answer(clicked):
            async def save(submitted, value):
                self.data["answers"][key] = question_value(item, value)
                await self.question(submitted, index + 1)
            await clicked.response.send_modal(GuideInput(view, f"Question {index + 1}", [
                ("Answer", self.data["answers"].get(key), item.get("maximum", 500), item.get("required", False))], save))
        async def skip(clicked):
            await clicked.response.defer()
            self.data["answers"].pop(key, None)
            await self.question(clicked, index + 1)
        add_button(view, "Answer", open_answer)
        if not item.get("required"):
            add_button(view, "Skip", skip)
        hint = "\nChoices · " + ", ".join(item["choices"]) if item.get("choices") else ""
        await interaction.edit_original_response(content=f'Question {index + 1} of {len(self.questions)}\n{item["prompt"]}{hint}',
                                                 view=view, allowed_mentions=discord.AllowedMentions.none())

    async def preview(self, interaction):
        viewer = await identity(interaction)
        view = MarkerMenu(interaction, [], None)
        view.clear_items()
        async def confirmation(clicked):
            await clicked.response.defer()
            current = await identity(clicked)
            try:
                self.data["question_versions"] = [(item["question_key"], item["version"]) for item in self.questions]
                identifier, state = await self.store.save(clicked.user.id, current["roles"], current["staff"], self.data,
                                                          screenshot=self.image, remove_screenshot=self.remove_image, original=self.original)
            except ValueError as error:
                await clicked.edit_original_response(content=str(error), view=None)
                return
            if state == "pending_review":
                from .map_admin import notify_review
                await notify_review(clicked.client, clicked.guild, identifier)
            await clicked.edit_original_response(content="Marker published." if state == "active" else "Marker submitted for staff review.",
                                                 view=None, embed=None, attachments=[])
        add_button(view, "Confirm marker", confirmation, style=discord.ButtonStyle.success)
        async def visibility(clicked):
            async def choose(selected, scope):
                await selected.response.defer()
                self.data["visibility"] = scope
                await self.preview(selected)
            await clicked.response.edit_message(content="Choose marker visibility.", embed=None, view=MarkerMenu(clicked,
                [(item.replace("roles", "Selected roles").title(), item) for item in VISIBILITIES], choose))
        add_button(view, "Visibility", visibility)
        if self.data["visibility"] == "roles":
            async def visible_roles(clicked):
                scope = MarkerMenu(clicked, [], None)
                scope.clear_items()
                picker = discord.ui.RoleSelect(min_values=1, max_values=25, placeholder="Select visibility roles",
                    default_values=[role for key in self.data["visibility_roles"] if (role := clicked.guild.get_role(key)) is not None])
                async def change(selected):
                    await selected.response.defer()
                    self.data["visibility_roles"] = [role.id for role in picker.values if not role.is_default()]
                    await self.preview(selected)
                picker.callback = change
                scope.add_item(picker)
                await clicked.response.edit_message(view=scope)
            add_button(view, "Visibility roles", visible_roles)
        if not self.data["community"]:
            async def owner_menu(clicked):
                scope = MarkerMenu(clicked, [], None)
                scope.clear_items()
                picker = discord.ui.UserSelect(min_values=1, max_values=10, placeholder="Choose marker owners",
                    default_values=[discord.SelectDefaultValue(id=key, type=discord.SelectDefaultValueType.user)
                                    for key in self.data["owners"]])
                async def changed(selected):
                    await selected.response.defer()
                    access = await identity(selected)
                    chosen = {user.id for user in picker.values if isinstance(user, discord.Member) and not user.bot}
                    self.data["owners"] = chosen if access["staff"] else chosen | {selected.user.id}
                    await self.preview(selected)
                picker.callback = changed
                scope.add_item(picker)
                await clicked.response.edit_message(view=scope)
            add_button(view, "Owners", owner_menu)
        if viewer["staff"]:
            async def community(clicked):
                await clicked.response.defer()
                self.data["community"] = not self.data["community"]
                await self.preview(clicked)
            add_button(view, "Use player owners" if self.data["community"] else "Use community ownership", community)
        if self.image or self.original and self.original["has_image"]:
            async def screenshot(clicked):
                await clicked.response.defer()
                self.remove_image = not self.remove_image
                await self.preview(clicked)
            add_button(view, "Keep screenshot" if self.remove_image else "Remove screenshot", screenshot)
        x, y, z = coordinates(self.data["coordinates"])
        config = await self.store.config()
        near = [item for item in await self.store.records() if item["dimension"] == self.data["dimension"]
                and item["id"] != (self.original or {}).get("id") and load(item["style"]).get("season_id") == self.data["season"]
                and load(item["style"]).get("connection_id") == self.data["realm"] and abs(item["x"] - x) <= 8 and abs(item["z"] - z) <= 8
                and visible(item, config, **viewer)]
        embed = discord.Embed(title=self.data["title"], description=self.data["description"])
        embed.add_field(name="Location", value=f'{self.data["dimension"].title()} · {x:g}, {y:g}, {z:g}')
        embed.add_field(name="Visibility", value=self.data["visibility"])
        responses = [f'{item["prompt"]} · {self.data["answers"][item["question_key"]]}'
                     for item in self.questions if self.data["answers"].get(item["question_key"])]
        if responses:
            embed.add_field(name="Questionnaire", value="\n".join(responses)[:1000], inline=False)
        message = ("A visible marker is nearby. Confirm if this is a distinct location." if near
                   else "Review the marker and confirm submission.")
        if self.image and not self.remove_image:
            with discord.File(BytesIO(self.image), "marker-preview.webp") as file:
                embed.set_image(url="attachment://marker-preview.webp")
                await interaction.edit_original_response(content=message, embed=embed, view=view, attachments=[file],
                                                         allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.edit_original_response(content=message, embed=embed, view=view,
                                                     allowed_mentions=discord.AllowedMentions.none())


class MarkerInput(GuideInput):
    def __init__(self, interaction, parent, flow):
        self.flow = flow
        data = flow.data
        super().__init__(parent, "Marker details", [
            ("Name", data["title"], 100, True), ("Description", data["description"], 1000, False),
            ("Coordinates X, Y, Z", data["coordinates"], 100, True), ("Icon emoji or HTTPS URL", data["icon"], 450, False)], self.save)
        self.upload = discord.ui.FileUpload(min_values=0, max_values=1, required=False)
        self.add_item(discord.ui.Label(text="Screenshot", component=self.upload))

    async def on_submit(self, interaction):
        if not await self.parent.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.save(interaction, *(item.value.strip() for item in self.children[:-1]))
        except (ValueError, TimeoutError, discord.HTTPException) as error:
            await interaction.edit_original_response(content=str(error)[:1000])

    async def save(self, interaction, title, description, position, icon):
        from .guides import url
        coordinates(position)
        if icon:
            icon = url(icon) if "://" in icon else icon[:16]
        if self.upload.values:
            attachment = self.upload.values[0]
            if not 0 < attachment.size <= 3 * 1024 * 1024:
                raise ValueError("Choose a screenshot up to 3 MiB.")
            async with asyncio.timeout(8):
                asset = await asyncio.to_thread(prepare_image, await attachment.read())
            self.flow.image = asset[4]
        self.flow.data.update(title=title, description=description, coordinates=position, icon=icon)
        await self.flow.question(interaction, 0)


class MapPanel(discord.ui.DynamicItem[discord.ui.Button], template=r"portalbot:map:(?P<guild>[0-9]{1,20})"):
    def __init__(self, guild, item=None):
        super().__init__(item or discord.ui.Button(label="Browse map markers", custom_id=f"portalbot:map:{guild}"))
        self.guild = guild

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), item)

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.guild_id != self.guild or interaction.channel_id != BETA_TEST_CHANNELS.get(self.guild):
            await interaction.edit_original_response(content="This map panel is unavailable here.")
            return
        await browse(interaction)


class CommunityMap(app_commands.Group, name="map", description="Browse and manage community map markers"):
    @app_commands.command(name="submit", description="Submit a community map marker.")
    async def submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await begin(interaction)

    @app_commands.command(name="mine", description="Manage the markers you own.")
    async def mine(self, interaction: discord.Interaction):
        from .map_admin import management_list
        await interaction.response.defer(ephemeral=True, thinking=True)
        await management_list(interaction, mine=True)

    @app_commands.command(name="manage", description="Review, edit and archive community markers.")
    async def manage(self, interaction: discord.Interaction):
        from .map_admin import management_list
        await interaction.response.defer(ephemeral=True, thinking=True)
        await management_list(interaction, mine=False)

    @app_commands.command(name="view", description="Browse published community marker locations.")
    @app_commands.choices(dimension=[app_commands.Choice(name=item.title(), value=item) for item in DIMENSIONS])
    async def view(self, interaction: discord.Interaction, dimension: str = "", search: str = "", season: str = "",
                   realm: str = "", category: str = "", owner: discord.Member | None = None, near: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            season = season if season in ("all", "legacy") else snowflake(season) if season else None
            realm = snowflake(realm) if realm else None
        except ValueError:
            await interaction.edit_original_response(content="Use a valid season or Realm ID.")
            return
        await browse(interaction, dimension=dimension or None, season=season, realm=realm, category=category or None,
                     owner=owner.id if owner else None, near=near, search=search)
