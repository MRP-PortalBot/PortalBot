"""Private administrator controls for the Beta Minecraft integration."""

import discord

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS
from utils.database.core_minecraft import CoreMinecraft
from .bedrock.errors import RealmsError


def is_admin(interaction):
    return (
        interaction.guild_id in BETA_MINECRAFT_CHANNELS
        and getattr(interaction.client, "core_database", None) is not None
        and interaction.permissions.administrator
    )


class ScopedAdminView(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=300)
        self.guild_id = interaction.guild_id
        self.actor = interaction.user.id

    async def interaction_check(self, interaction):
        if is_admin(interaction) and (interaction.guild_id, interaction.user.id) == (self.guild_id, self.actor):
            return True
        await interaction.response.send_message("Discord Administrator permission is required.", ephemeral=True)
        return False


class AdminForm(discord.ui.Modal):
    def __init__(self, view, title, fields, handler):
        super().__init__(title=title)
        self.view = view
        self.handler = handler
        for label, required, default in fields:
            self.add_item(discord.ui.TextInput(label=label, required=required, default=default, max_length=200))

    async def on_submit(self, interaction):
        if not await self.view.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.handler(interaction, *(item.value.strip() for item in self.children))
        except (ValueError, RealmsError) as error:
            await interaction.followup.send(f"Minecraft update failed ({error}).", ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())


class MinecraftAdminView(ScopedAdminView):
    def __init__(self, interaction):
        super().__init__(interaction)
        self.runtime = interaction.client.minecraft_runtime
        self.repo = CoreMinecraft(interaction.client.core_database, self.guild_id)

    @discord.ui.button(label="Manage accounts")
    async def list_accounts(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            accounts = await self.runtime.accounts(self.guild_id)
        except RealmsError as error:
            await interaction.edit_original_response(content=f"Account storage is unavailable ({error}).")
            return
        entries = [(tag, (ref, tag)) for ref, tag, revoked in accounts if not revoked]
        if not entries:
            await interaction.edit_original_response(content="No authorized accounts. Use Add account.")
            return
        view = AccountPicker(interaction, self, entries)
        await interaction.edit_original_response(content="Manage authorized Realm service accounts.", view=view)

    @discord.ui.button(label="Add account")
    async def authorize(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Microsoft authorization", [
            ("Expected Xbox gamertag", True, None),
        ], self.authorize_account))

    async def authorize_account(self, interaction, gamertag, ref=""):
        async def announce(challenge):
            await interaction.edit_original_response(content=(
                f"Open {challenge.verification_uri} yourself, sign in to the expected account, "
                f"and enter `{challenge.user_code.value}`. Keep this device code private."
            ), view=None)

        try:
            _, ref = await self.runtime.authorize(interaction, gamertag, ref, announce)
            await self.discover(interaction, ref, authorized=True)
        except RealmsError as error:
            await interaction.edit_original_response(content=f"Account or Realm discovery unavailable ({error}).", view=None)

    @discord.ui.button(label="Discover Realms")
    async def discovery(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            entries = [(tag, (ref, tag)) for ref, tag, revoked in await self.runtime.accounts(self.guild_id) if not revoked]
            if len(entries) == 1:
                await self.discover(interaction, entries[0][1][0])
                return
        except RealmsError as error:
            await interaction.edit_original_response(content=f"Realm discovery unavailable ({error}).")
            return
        if not entries:
            await interaction.edit_original_response(content="Add an authorized account first.")
            return
        await interaction.edit_original_response(content="Choose an account to discover accessible Realms.",
                                                 view=AccountPicker(interaction, self, entries))

    async def discover(self, interaction, ref, *, authorized=False):
        realms = await self.runtime.discover(self.guild_id, self.actor, ref)
        existing = await self.repo.connections()
        if not realms:
            await interaction.edit_original_response(content="No accessible Realms. Historical Realm records were retained.", view=None)
            return
        view = RealmDiscoveryView(interaction, self.runtime, self.repo, ref, realms, existing)
        inaccessible = len({str(row["realm_id"]) for row in existing} - {realm.id for realm in realms})
        headline = "Account authorized. " if authorized else ""
        await interaction.edit_original_response(
            content=f"{headline}Choose a Realm to review. {inaccessible} inaccessible or historical records retained.",
            view=view,
        )

    @discord.ui.button(label="Disconnect Realm")
    async def stop(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        connections = [(row["label"], row["id"]) for row in await self.repo.connections() if row["state"] == "authorized"]
        if not connections:
            await interaction.edit_original_response(content="No authorized connections.")
            return
        async def choose(selected, identifier):
            async def confirm(confirmed):
                await self.repo.disconnect(self.actor, identifier)
                await confirmed.response.edit_message(content="Realm disconnected. History was retained.", view=None)

            await selected.response.edit_message(content="Disconnect this Realm and stop collection?",
                                                view=ConfirmOperation(selected, confirm))

        await interaction.edit_original_response(content="Choose a Realm to disconnect.",
                                                 view=PagedSelection(interaction, connections, choose))

    @discord.ui.button(label="Repair a publication", row=3)
    async def repair_publication(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        records = await self.repo.repair_candidates()
        if not records:
            await interaction.edit_original_response(content="No confirmed publications are available to inspect.")
            return

        async def choose(selected, record):
            async def repair(confirmed):
                await confirmed.response.defer()
                channel = await self.runtime.publications.channel(self.guild_id)
                try:
                    await channel.fetch_message(record["message_id"])
                except discord.NotFound as error:
                    if error.code != 10008:
                        raise ValueError("Discord did not confirm that this message is missing.") from None
                except discord.HTTPException:
                    raise ValueError("Unable to verify the old message. Nothing changed.") from None
                else:
                    raise ValueError("The original message still exists. Nothing changed.")
                await self.repo.mark_missing_publication(self.actor, record)
                await confirmed.edit_original_response(
                    content="Confirmed missing. The configured publication may replace this message on its next eligible run.",
                    view=None,
                )
            await selected.response.edit_message(
                content="Verify this message is missing and allow its replacement in the existing approved channel?",
                view=ConfirmOperation(selected, repair),
            )
        entries = [(f'{row["kind"]} · {row["message_id"]}', row) for row in records]
        await interaction.edit_original_response(content="Choose a publication to verify.",
                                                 view=PagedSelection(interaction, entries, choose))

    @discord.ui.button(label="Realm diagnostics", row=2)
    async def diagnostics(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        connections = await self.repo.authorized_connections()
        if not connections:
            await interaction.edit_original_response(content="No authorized Realm connections.")
            return

        async def inspect(selected, connection):
            await selected.response.defer(ephemeral=True, thinking=True)
            snapshot = await self.repo.status(connection["id"])
            outcome = snapshot.get("outcome") if snapshot else None
            result = [f'Stored collection outcome · {outcome or "not observed"}']
            async with self.runtime.account(
                self.guild_id, self.actor, connection["account_ref"], realm=str(connection["realm_id"]),
            ) as (service, principal, _):
                client = service.client(principal)
                try:
                    realm = await client.realm()
                    result.append(f"Realm service state · {realm.data.state}")
                except RealmsError:
                    result.append("Realm service state · unavailable")
                try:
                    metrics = await client.metrics()
                    result.extend(f"{name} · {value}" for name, value in metrics.data.values.items() if value is not None)
                    if not metrics.data.values:
                        result.append("Realms Pro metrics · unavailable")
                except RealmsError:
                    result.append("Realms Pro metrics · unsupported or unavailable for this account")
            await selected.edit_original_response(content="\n".join(result), view=None)

        view = PagedSelection(interaction, [(row["label"], row) for row in connections], inspect)
        await interaction.edit_original_response(content="Choose a Realm for the private health check.", view=view)

    @discord.ui.button(label="Preview activity import", row=2)
    async def activity_import(self, interaction, button):
        from datetime import datetime, timezone

        await interaction.response.defer(ephemeral=True, thinking=True)
        connections = await self.repo.authorized_connections()
        if not connections:
            await interaction.edit_original_response(content="Connect an authorized Realm first.")
            return

        async def preview(selected, connection):
            await selected.response.defer(ephemeral=True, thinking=True)
            async with self.runtime.account(
                self.guild_id, self.actor, connection["account_ref"], realm=str(connection["realm_id"]),
            ) as (service, principal, _):
                snapshot = await service.client(principal).stories()
            now = datetime.now(timezone.utc)
            valid = tuple(item for item in snapshot.data if item.status == "observed" and item.xuid
                          and item.start and item.end and item.start < item.end <= now)

            async def confirm(confirmed):
                await confirmed.response.defer()
                count = await self.repo.import_activity(self.actor, connection, valid)
                await confirmed.edit_original_response(content=f"Imported {count} new timeline intervals.", view=None)

            count = len(snapshot.data) - len(valid)
            await selected.edit_original_response(
                content=f"Preview contains {len(valid)} eligible intervals and {count} skipped. "
                        "Existing records are retained. Timeline-only activity receives half credit.",
                view=ConfirmOperation(selected, confirm) if valid else None,
            )

        view = PagedSelection(interaction, [(row["label"], row) for row in connections], preview)
        await interaction.edit_original_response(content="Choose a Realm to preview historical activity.", view=view)

    @discord.ui.button(label="Season")
    async def season(self, interaction, button):
        await interaction.response.send_modal(AdminForm(self, "Create or edit community season", [
            ("Season number", True, None), ("Name", True, None), ("Start date (YYYY-MM-DD)", False, None),
            ("End date (YYYY-MM-DD)", False, None), ("Logo HTTPS URL", False, None),
        ], self.save_season))

    async def save_season(self, interaction, number, name, starts, ends, logo):
        from datetime import date

        await self.repo.save_season(self.actor, int(number), name, date.fromisoformat(starts) if starts else None,
                                    date.fromisoformat(ends) if ends else None, logo)
        await interaction.edit_original_response(content="Season saved.")

    @discord.ui.button(label="Manage seasons", row=1)
    async def activate(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        seasons = await self.repo.seasons()
        if not seasons:
            await interaction.edit_original_response(content="Create a season first.")
            return

        async def choose(selected, season):
            await selected.response.edit_message(content=f'Season {season["season_number"]} · {season["status"]}',
                                                 view=SeasonActions(selected, self.repo, season))

        entries = [(f'Season {row["season_number"]} · {row["name"]} ({row["status"]})', row) for row in seasons]
        await interaction.edit_original_response(content="Choose a season to manage.",
                                                 view=PagedSelection(interaction, entries, choose))

    @discord.ui.button(label="Default Realm", row=3)
    async def default_connection(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        connections = await self.repo.connections()
        if not connections:
            await interaction.edit_original_response(content="No Realm connections are available.")
            return

        async def choose(selected, identifier):
            await selected.response.defer()
            await self.repo.set_default(self.actor, identifier)
            await selected.edit_original_response(content="Default Realm saved.", view=None)

        entries = [(f'{row["label"]} · {"Default" if int(row["is_default"]) else row["state"]}', row["id"])
                   for row in connections]
        await interaction.edit_original_response(content="Choose the default Realm.",
                                                 view=PagedSelection(interaction, entries, choose))

    @discord.ui.button(label="Publications", row=1)
    async def publication(self, interaction, button, *, kind=None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        from .publication_settings import PUBLICATION_TYPES, PublicationSettings

        async def choose_kind(selected, kind):
            connections = await self.repo.connections()
            entries = [(row["label"], row["id"]) for row in connections]
            if kind in {"timeline", "leaderboard"}:
                entries.insert(0, ("Whole community", None))
            if not entries:
                edit = selected.edit_original_response if selected.response.is_done() else selected.response.edit_message
                await edit(content="Connect a Realm first.", embed=None, view=None)
                return

            async def choose_scope(scoped, identifier):
                records = await self.repo.publication_configs()
                existing = next((row["details"] for row in records if row["kind"] == kind
                                 and row["connection_id"] == identifier), {})
                label = next(name for name, key in entries if key == identifier)
                seasons = await self.repo.seasons() if kind in {"timeline", "leaderboard"} else []
                view = PublicationSettings(scoped, self, kind, identifier, label, existing, seasons)
                await scoped.response.edit_message(content=None, embed=view.embed(), view=view)

            edit = selected.edit_original_response if selected.response.is_done() else selected.response.edit_message
            await edit(content="Choose the Realm or community scope.", embed=None,
                       view=PagedSelection(selected, entries, choose_scope))

        if kind:
            await choose_kind(interaction, kind)
            return
        await interaction.edit_original_response(content="Choose a publication to configure.",
            view=PagedSelection(interaction, [(label, key) for key, label in PUBLICATION_TYPES.items()], choose_kind))

    async def review_publication(self, interaction, kind, identifier, settings):
        destination = BETA_MINECRAFT_CHANNELS[self.guild_id]

        async def apply(confirmed):
            await confirmed.response.defer()
            if settings["enabled"]:
                channel = await self.runtime.publications.channel(self.guild_id)
                if not await self.runtime.bot.core_module_enabled(self.guild_id, "minecraft"):
                    raise ValueError("Enable the Minecraft module before activating a publication.")
            notice = "Publication settings applied."
            if kind == "panel" and settings["enabled"]:
                selected = next((row for row in await self.repo.connections() if row["id"] == identifier), None)
                if selected is None:
                    raise ValueError("This Realm connection is unavailable.")
                async with self.runtime.publications.lock:
                    await self.repo.publication_config(self.actor, kind, identifier, settings, confirm=True)
                    message_id = await self.runtime.publications.enable_status_panel(self.repo, channel, selected)
                if not message_id:
                    notice = "Panel enabled. An earlier send is still awaiting verification."
            else:
                await self.repo.publication_config(self.actor, kind, identifier, settings, confirm=True)
            await confirmed.edit_original_response(content=notice, view=None)

        action = "Activate" if settings["enabled"] else "Pause"
        await interaction.edit_original_response(
            content=f"Draft saved. {action} {kind} publication in <#{destination}>? Existing settings stay active until confirmed.",
            view=ConfirmOperation(interaction, apply), allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Review saved publication", row=2)
    async def draft(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        names = {record["id"]: record["label"] for record in await self.repo.connections()}
        entries = [(f'{row["kind"]} · {names.get(row["connection_id"], "Community")}', row)
                   for row in await self.repo.publication_configs() if row["details"].get("pending_configuration")]
        if not entries:
            await interaction.edit_original_response(content="No publication drafts.")
            return

        async def choose(selected, row):
            await selected.response.defer(ephemeral=True, thinking=True)
            await self.review_publication(selected, row["kind"], row["connection_id"],
                                          row["details"]["pending_configuration"])

        await interaction.edit_original_response(content="Choose a draft to review.",
                                                 view=PagedSelection(interaction, entries, choose))

    @discord.ui.button(label="Import Story history", row=1)
    async def import_form(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        entries = [(row["label"], row["id"]) for row in await self.repo.authorized_connections()]
        if not entries:
            await interaction.edit_original_response(content="Connect a Realm first.")
            return

        async def choose(selected, identifier):
            async def submit(submitted, start, end):
                if bool(start) != bool(end):
                    raise ValueError("Enter both dates or leave both blank for all available history.")
                async def archive(confirmed):
                    await confirmed.response.defer()
                    await self.import_stories(confirmed, identifier, start, end, "IMPORT" if start else "ALL")
                await submitted.edit_original_response(content="Archive this Story history without creating Discord posts?",
                                                       view=ConfirmOperation(submitted, archive))

            await selected.response.send_modal(AdminForm(self, "Archive historical Stories", [
                ("Start date UTC (YYYY-MM-DD)", False, None),
                ("End date UTC (YYYY-MM-DD)", False, None),
            ], submit))

        await interaction.edit_original_response(content="Choose a Realm to archive.",
                                                 view=PagedSelection(interaction, entries, choose))

    async def import_stories(self, interaction, connection, start, end, confirmation):
        from datetime import date, datetime, time, timedelta, timezone

        if not (confirmation == "ALL" and not (start or end) or confirmation == "IMPORT" and start and end):
            raise ValueError("Enter both dates and IMPORT, or leave both blank and confirm ALL")
        since = datetime.combine(date.fromisoformat(start), time.min, timezone.utc) if start else None
        until = datetime.combine(date.fromisoformat(end) + timedelta(days=1), time.min, timezone.utc) if end else None
        if since and until <= since:
            raise ValueError("Check the selected date range")
        channel = await self.runtime.publications.channel(self.guild_id)
        settings = next((row["details"] for row in await self.repo.publication_configs()
                         if row["kind"] == "story" and row["connection_id"] == int(connection)), None)
        if settings is None:
            raise ValueError("Configure Stories for this connection first")
        count = await self.runtime.publications.stories(
            self.repo, channel, int(connection), settings, history=True, since=since, until=until,
        )
        await self.repo.audit(self.actor, "import_story_history", str(connection))
        await interaction.edit_original_response(content=f"Reviewed {count} Stories for archival. Discord history was left untouched.", view=None)


    @discord.ui.button(label="Realm staff", row=1)
    async def staff(self, interaction, button):
        await interaction.response.send_message("Select an eligible Discord role.",
                                                view=RealmStaffPicker(interaction, self), ephemeral=True)

    async def set_staff(self, interaction, role_id, action):
        if action not in {"grant", "revoke"}:
            raise ValueError("Enter grant or revoke")
        role = interaction.guild.get_role(int(role_id))
        if role is None or role.is_default() or role.managed or (action == "grant" and role.permissions.administrator):
            raise ValueError("Choose an assignable staff role in this guild")
        await self.repo.set_staff_role(self.actor, role.id, action == "grant")
        await interaction.edit_original_response(content="Realm staff assignment saved.")


class RealmStaffPicker(ScopedAdminView):
    def __init__(self, interaction, admin):
        super().__init__(interaction)
        self.admin = admin
        self.role = None
        self.grant.disabled = self.revoke.disabled = True

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Realm staff role")
    async def choose(self, interaction, select):
        self.role = select.values[0].id
        self.grant.disabled = self.revoke.disabled = False
        await interaction.response.edit_message(view=self)

    async def apply(self, interaction, action):
        await interaction.response.defer()
        await self.admin.set_staff(interaction, self.role, action)

    @discord.ui.button(label="Grant")
    async def grant(self, interaction, button):
        await self.apply(interaction, "grant")

    @discord.ui.button(label="Revoke")
    async def revoke(self, interaction, button):
        await self.apply(interaction, "revoke")


class ConfirmOperation(ScopedAdminView):
    def __init__(self, interaction, callback):
        super().__init__(interaction)
        self.callback = callback

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if self.is_finished():
            await interaction.response.send_message("This confirmation has expired.", ephemeral=True)
            return
        self.stop()
        try:
            await self.callback(interaction)
        except (RealmsError, ValueError) as error:
            send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
            await send(f"Minecraft operation failed ({error}).", ephemeral=True)


class PagedSelection(ScopedAdminView):
    def __init__(self, interaction, entries, callback):
        super().__init__(interaction)
        self.entries, self.callback, self.page = entries, callback, 0
        self.select = discord.ui.Select(placeholder="Select an item", options=self.options(), row=0)
        self.select.callback = self.choose
        self.add_item(self.select)
        self.controls()

    def options(self):
        offset = self.page * 25
        return [discord.SelectOption(label=label[:100] or "Unnamed", value=str(index))
                for index, (label, _) in enumerate(self.entries[offset:offset+25], offset)]

    def controls(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * 25 >= len(self.entries)

    async def choose(self, interaction):
        index = int(self.select.values[0])
        if not 0 <= index < len(self.entries) or index // 25 != self.page:
            await interaction.response.send_message("Select an item from this page.", ephemeral=True)
            return
        try:
            await self.callback(interaction, self.entries[index][1])
        except (RealmsError, ValueError) as error:
            send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
            await send(f"Minecraft operation failed ({error}).", ephemeral=True)

    @discord.ui.button(label="Previous", row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.select.options = self.options()
        self.controls()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Next", row=1)
    async def next(self, interaction, button):
        self.page = min((len(self.entries) - 1) // 25, self.page + 1)
        self.select.options = self.options()
        self.controls()
        await interaction.response.edit_message(view=self)


class AccountPicker(PagedSelection):
    def __init__(self, interaction, admin, entries):
        self.admin = admin
        self.selected = entries[0][1] if len(entries) == 1 else None
        super().__init__(interaction, entries, self.set_account)

    async def set_account(self, interaction, value):
        self.selected = value
        await interaction.response.edit_message(content=f"Selected {discord.utils.escape_markdown(value[1])}.",
                                                view=self, allowed_mentions=discord.AllowedMentions.none())

    async def selection(self, interaction):
        if self.selected is None:
            await interaction.response.send_message("Select an account first.", ephemeral=True)
        return self.selected

    @discord.ui.button(label="Discover Realms", row=2)
    async def discover(self, interaction, button):
        value = await self.selection(interaction)
        if value is not None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.admin.discover(interaction, value[0])
            except RealmsError as error:
                await interaction.edit_original_response(content=f"Discovery unavailable ({error}).")

    @discord.ui.button(label="Reauthorize", row=2)
    async def reauthorize(self, interaction, button):
        value = await self.selection(interaction)
        if value is not None:
            async def authorize(current, tag):
                await self.admin.authorize_account(current, tag, value[0])

            await interaction.response.send_modal(AdminForm(self, "Microsoft reauthorization", [
                ("Expected Xbox gamertag", True, value[1]),
            ], authorize))

    @discord.ui.button(label="Revoke", style=discord.ButtonStyle.danger, row=2)
    async def revoke(self, interaction, button):
        value = await self.selection(interaction)
        if value is not None:
            async def confirm(confirmed):
                await self.admin.runtime.revoke(self.guild_id, self.actor, value[0])
                await confirmed.response.edit_message(content="Account revoked. History was retained.", view=None)

            await interaction.response.edit_message(
                content="Revoke this account and stop collection for all its connections?",
                view=ConfirmOperation(interaction, confirm),
            )


class SeasonActions(ScopedAdminView):
    def __init__(self, interaction, repo, season):
        super().__init__(interaction)
        self.repo, self.season = repo, season
        self.selected = set()
        self.page = 0
        self.connections = None

    async def render_choices(self, interaction):
        offset = self.page * 25
        page = self.connections[offset:offset+25]
        self.clear_items()
        if page:
            select = discord.ui.Select(min_values=0, max_values=len(page), options=[
                discord.SelectOption(label=row["label"][:100], value=str(row["id"]), default=row["id"] in self.selected)
                for row in page
            ])
            async def change(selected):
                self.selected.difference_update(row["id"] for row in page)
                self.selected.update(int(value) for value in select.values)
                await self.render_choices(selected)
            select.callback = change
            self.add_item(select)
        for label, delta in (("Previous", -1), ("Next", 1)):
            index = self.page + delta
            button = discord.ui.Button(label=label, row=1, disabled=not 0 <= index <= (len(self.connections)-1)//25)
            async def change_page(component, destination=index):
                self.page = destination
                await self.render_choices(component)
            button.callback = change_page
            self.add_item(button)
        review = discord.ui.Button(label="Review activation", style=discord.ButtonStyle.primary, row=1)
        review.callback = self.review
        self.add_item(review)
        content = f"{len(self.selected)} selected. Existing associations are retained."
        if interaction.response.is_done():
            await interaction.edit_original_response(content=content, view=self)
        else:
            await interaction.response.edit_message(content=content, view=self)

    @discord.ui.button(label="Select Realms and activate", style=discord.ButtonStyle.primary)
    async def activate(self, interaction, button):
        if self.season["status"] == "archived":
            await interaction.response.send_message("An archived season cannot be activated.", ephemeral=True)
            return
        await interaction.response.defer()
        self.connections = await self.repo.connections()
        await self.render_choices(interaction)

    async def review(self, interaction):
        links = tuple(sorted(self.selected))
        number = self.season["season_number"]
        async def apply(confirmed):
            await confirmed.response.defer()
            await self.repo.activate_season(self.actor, number, links)
            await confirmed.edit_original_response(content=f"Season {number} active. History was retained.", view=None)
        await interaction.response.edit_message(
            content=f"Activate season {number} with {len(links)} selected associations? "
                    "Any previous active season becomes historical.",
            view=ConfirmOperation(interaction, apply),
        )

    @discord.ui.button(label="Archive")
    async def archive(self, interaction, button):
        if self.season["status"] == "active":
            await interaction.response.send_message("Activate another season before archiving the active season.", ephemeral=True)
            return
        async def apply(confirmed):
            await confirmed.response.defer()
            await self.repo.archive_season(self.actor, self.season["season_number"])
            await confirmed.edit_original_response(content="Season archived. Historical records remain available.", view=None)

        await interaction.response.edit_message(content="Archive this season?", view=ConfirmOperation(interaction, apply))


class RealmDiscoveryView(PagedSelection):
    def __init__(self, interaction, runtime, repo, account, realms, existing):
        current = {str(row["realm_id"]): row for row in existing}
        names = {row["label"].casefold() for row in existing}
        entries = []
        for realm in realms:
            action = ("Reconnect existing" if realm.id in current else
                      "Review matching name" if realm.name.casefold() in names else "Add new")
            entries.append((f"{action} · {realm.name}", (realm, action)))

        async def choose(selected, value):
            realm, action = value

            async def confirm(confirmed):
                await confirmed.response.defer()
                await runtime.connect(repo.guild_id, confirmed.user.id, account, realm.id)
                await confirmed.edit_original_response(content="Realm connected. Existing records and season links were retained.", view=None)

            await selected.response.edit_message(
                content=f"{action} for **{discord.utils.escape_markdown(realm.name)}**. Different Realm IDs stay separate.",
                view=ConfirmOperation(selected, confirm), allowed_mentions=discord.AllowedMentions.none(),
            )
        super().__init__(interaction, entries, choose)
