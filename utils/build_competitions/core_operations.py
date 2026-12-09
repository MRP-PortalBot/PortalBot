"""Local Core Beta build operations with approved forum and announcement gates."""
from datetime import datetime, timezone
import asyncio
from urllib.parse import urlsplit

import discord

from utils.database.core_competitions import CoreCompetitions
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration, approved_build_forum_id
from utils.minecraft.admin import AdminForm, ConfirmOperation, PagedSelection, ScopedAdminView


def approved_forum(guild):
    identifier = approved_build_forum_id(guild.id)
    channel = guild.get_channel(identifier) if identifier else None
    if (not isinstance(channel, discord.ForumChannel) or channel.guild.id != guild.id or not guild.me
            or not channel.permissions_for(guild.me).view_channel
            or not channel.permissions_for(guild.me).send_messages
            or not channel.permissions_for(guild.me).attach_files):
        return None
    return channel


async def staff(interaction):
    if interaction.guild_id not in BETA_TEST_CHANNELS:
        return False
    if interaction.permissions.manage_guild:
        return True
    return await CoreConfiguration(interaction.client.core_database).delegated_role(
        interaction.guild_id, "build", [role.id for role in interaction.user.roles
                                        if not role.managed and not role.is_default()],
    )


class BuildSelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (self.guild_id, self.actor) == (interaction.guild_id, interaction.user.id):
            if await interaction.client.core_module_enabled(self.guild_id, "build"):
                return True
        await interaction.response.send_message("This build operation is unavailable.", ephemeral=True)
        return False


class BuildDraftSelection(PagedSelection):
    async def interaction_check(self, interaction):
        if (self.guild_id, self.actor) == (interaction.guild_id, interaction.user.id) and await staff(interaction):
            return True
        await interaction.response.send_message("Build staff access is required.", ephemeral=True)
        return False


class BuildConfirmation(ConfirmOperation):
    async def interaction_check(self, interaction):
        if (self.guild_id, self.actor) == (interaction.guild_id, interaction.user.id):
            if await staff(interaction) and await interaction.client.core_module_enabled(self.guild_id, "build"):
                return True
        await interaction.response.send_message("Build staff access is required.", ephemeral=True)
        return False


class BuildSetup(ScopedAdminView):
    def __init__(self, interaction):
        super().__init__(interaction)
        self.repository = CoreCompetitions(interaction.client.core_database)

    async def interaction_check(self, interaction):
        if (self.guild_id, self.actor) == (interaction.guild_id, interaction.user.id) and await staff(interaction):
            return True
        await interaction.response.send_message("Build staff access is required.", ephemeral=True)
        return False

    @discord.ui.button(label="Create season draft")
    async def draft(self, interaction, button):
        async def save(submitted, theme, *dates):
            try:
                parsed = [datetime.fromisoformat(value).astimezone(timezone.utc).replace(tzinfo=None)
                          for value in dates if datetime.fromisoformat(value).tzinfo is not None]
            except ValueError:
                raise ValueError("Enter ISO timestamps with a timezone, such as 2026-12-05T20:00Z.") from None
            if len(parsed) != 4:
                raise ValueError("All times need a UTC offset or Z suffix.")
            await self.repository.create_draft(self.guild_id, self.actor, theme, parsed)
            await submitted.edit_original_response(content="Draft saved. Forum and announcement operations remain inactive.")

        await interaction.response.send_modal(AdminForm(self, "Build competition draft", [
            ("Theme", True, None), ("Submissions open · ISO UTC", True, None),
            ("Submissions end · ISO UTC", True, None), ("Voting opens · ISO UTC", True, None),
            ("Voting closes · ISO UTC", True, None),
        ], save))

    @discord.ui.button(label="Set draft message minimum")
    async def message_minimum(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        entries = [(row["theme"], row) for row in await self.repository.local_seasons(self.guild_id)
                   if row["status"] == "draft"]
        if not entries:
            await interaction.edit_original_response(content="Create a local competition draft first.")
            return

        async def choose(selected, row):
            if not await staff(selected):
                await selected.response.send_message("Build staff access is required.", ephemeral=True)
                return
            async def save(submitted, minimum):
                if not minimum.isascii() or not minimum.isdecimal():
                    raise ValueError("Enter a whole number of messages. Use 0 for no minimum.")
                await self.repository.set_message_minimum(self.guild_id, self.actor, row["id"], int(minimum))
                await submitted.edit_original_response(content="Draft eligibility saved.")
            await selected.response.send_modal(AdminForm(self, "Draft message eligibility", [
                ("Minimum messages (0 means none)", True, str(row["min_server_messages"])),
            ], save))

        await interaction.edit_original_response(content="Choose a local draft.",
                                                 view=BuildDraftSelection(interaction, entries, choose))

    @discord.ui.button(label="Review season activation")
    async def activate(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        entries = [(row["theme"], row["id"]) for row in await self.repository.local_seasons(self.guild_id)
                   if row["status"] == "draft"]
        forum = approved_forum(interaction.guild)
        if not entries or forum is None:
            await interaction.edit_original_response(content="Activation requires a draft and an approved assignable Beta build forum.")
            return

        async def choose(selected, identifier):
            if not await staff(selected):
                await selected.response.send_message("Build staff access is required.", ephemeral=True)
                return

            async def activate(confirmed):
                await confirmed.response.defer()
                target = approved_forum(confirmed.guild)
                if target is None or target.id != forum.id:
                    raise ValueError("The approved forum changed. Reopen the review.")
                await self.repository.activate(self.guild_id, self.actor, identifier, target.id)
                await confirmed.edit_original_response(content="Local competition activated. No announcement was sent.", view=None)

            await selected.response.edit_message(content=f"Activate this local competition using <#{forum.id}>?",
                                                 view=BuildConfirmation(selected, activate))
        await interaction.edit_original_response(content="Choose a draft.", view=BuildSelection(interaction, entries, choose))


    @discord.ui.button(label="Preview announcement")
    async def announce(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        routes = CoreConfiguration(interaction.client.core_database)
        route = await routes.outbound_channel(self.guild_id, "competition.local.announce")
        channel = interaction.guild.get_channel(route) if route else None
        forum = approved_forum(interaction.guild)
        if not isinstance(channel, discord.TextChannel) or forum is None:
            await interaction.edit_original_response(content="Set the approved announcement route and forum first.")
            return
        seasons = [(row["theme"], row) for row in await self.repository.local_seasons(self.guild_id)
                   if row["status"] == "submissions" and row["forum_channel_id"] == forum.id
                   and row["announce_message_id"] is None]
        if not seasons:
            await interaction.edit_original_response(content="No active competition is awaiting an announcement.")
            return

        async def choose(selected, season):
            if not await self.interaction_check(selected):
                return

            async def publish(confirmed):
                await confirmed.response.defer()
                current = approved_forum(confirmed.guild)
                if current is None or current.id != forum.id:
                    raise ValueError("The approved forum changed.")
                args = (self.guild_id, self.actor, season["id"], forum.id, channel.id)
                await self.repository.announce(*args)
                embed = discord.Embed(title=f'Build competition · {season["theme"]}'[:256],
                                      description="Use `/build submit` to enter and `/build vote` when voting opens.")
                message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                await self.repository.announce(*args, message_id=message.id)
                await confirmed.edit_original_response(content=f"Announcement posted in {channel.mention}.", view=None)

            await selected.response.edit_message(content=f'Announce {season["theme"]} in {channel.mention}?',
                                                 view=BuildConfirmation(selected, publish),
                                                 allowed_mentions=discord.AllowedMentions.none())

        await interaction.edit_original_response(content="Choose a competition.",
                                                 view=BuildSelection(interaction, seasons, choose))


    @discord.ui.button(label="Finalize completed voting", row=1)
    async def finalize(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        forum = approved_forum(interaction.guild)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        entries = [(row["theme"], row["id"]) for row in await self.repository.local_seasons(self.guild_id)
                   if forum and row["status"] in {"submissions", "voting"}
                   and row["forum_channel_id"] == forum.id and row["voting_end"] <= now]
        if not entries:
            await interaction.edit_original_response(content="No approved competition is ready to finalize.")
            return

        async def choose(selected, identifier):
            if not await self.interaction_check(selected):
                return

            async def finalize(confirmed):
                await confirmed.response.defer()
                current = approved_forum(confirmed.guild)
                if current is None or current.id != forum.id:
                    raise ValueError("The approved forum changed.")
                count = await self.repository.finalize(self.guild_id, self.actor, identifier, current.id)
                await confirmed.edit_original_response(content=f"Results saved for {count} entries.", view=None)

            await selected.response.edit_message(content="Close voting and record the final ranks?",
                                                 view=BuildConfirmation(selected, finalize))

        await interaction.edit_original_response(content="Choose a competition to finalize.",
                                                 view=BuildSelection(interaction, entries, choose))


async def verified_messages(guild, member, minimum):
    """Return a lower bound from readable Discord messages in the member's own guild."""
    if minimum <= 0 or member.guild.id != guild.id or guild.id not in BETA_TEST_CHANNELS or not guild.me:
        return 0
    channels = (*guild.text_channels, *guild.threads)
    count = 0
    try:
        async with asyncio.timeout(40):
            for channel in channels:
                bot_permissions = channel.permissions_for(guild.me)
                member_permissions = channel.permissions_for(member)
                if not (bot_permissions.view_channel and bot_permissions.read_message_history
                        and member_permissions.view_channel and member_permissions.read_message_history):
                    continue
                if isinstance(channel, discord.Thread) and channel.is_private() and channel.get_member(member.id) is None:
                    continue
                try:
                    async for message in channel.history(limit=1000):
                        if message.author.id == member.id and not message.webhook_id and not message.is_system():
                            count += 1
                            if count >= minimum:
                                return count
                except discord.HTTPException:
                    continue
    except TimeoutError:
        pass
    return count


async def submit_core(interaction, caption, images, world_link):
    forum = approved_forum(interaction.guild)
    if forum is None:
        await interaction.response.send_message("Build submissions require an approved Beta forum.", ephemeral=True)
        return
    if any(not (image.content_type or "").startswith(("image/png", "image/jpeg", "image/webp", "image/gif"))
           or image.size > 8 * 1024 * 1024 for image in images):
        await interaction.response.send_message("Use PNG, JPEG, WebP or GIF images up to 8 MiB each.", ephemeral=True)
        return
    if world_link:
        try:
            link = urlsplit(world_link)
            if link.scheme != "https" or not link.hostname or link.username or link.password:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("Use an HTTPS world link without credentials.", ephemeral=True)
            return
    await interaction.response.defer(ephemeral=True, thinking=True)
    repository = CoreCompetitions(interaction.client.core_database)
    files = []
    try:
        minimum = await repository.submission_minimum(interaction.guild_id, forum.id)
        if minimum is None:
            raise ValueError("No local competition is accepting submissions here.")
        count = await verified_messages(interaction.guild, interaction.user, minimum)
        if count < minimum:
            raise ValueError("The minimum server message count could not be verified.")
        for attachment in images:
            async with asyncio.timeout(12):
                files.append(await attachment.to_file())
        entry = await repository.reserve_entry(interaction.guild_id, interaction.user, forum.id, caption[:1000],
                                               [image.url for image in images], world_link, message_count=count)
        thread = await forum.create_thread(name=f"Build entry {entry}", content=caption[:1000] or "Build entry",
                                           allowed_mentions=discord.AllowedMentions.none(), files=files)
        await repository.confirm_entry(interaction.guild_id, entry, thread.thread.id, thread.message.id)
    except ValueError as error:
        await interaction.edit_original_response(content=str(error))
    except (discord.HTTPException, TimeoutError):
        await interaction.edit_original_response(content="The forum submission could not be verified. A reserved entry is held for review.")
    else:
        await interaction.edit_original_response(content=f"Anonymous build entry submitted to <#{thread.thread.id}>.")
    finally:
        for file in files:
            file.close()


async def vote_core(interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    repository = CoreCompetitions(interaction.client.core_database)
    forum = approved_forum(interaction.guild)
    records = await repository.ballot(interaction.guild_id, forum.id) if forum else []
    if not records:
        await interaction.edit_original_response(content="No approved local competition ballot is open.")
        return

    async def choose(selected, record):
        await selected.response.defer()
        current = approved_forum(selected.guild)
        if current is None or current.id != forum.id:
            await selected.edit_original_response(content="This competition forum is no longer approved.", view=None)
            return
        count = await verified_messages(selected.guild, selected.user, record["min_server_messages"])
        try:
            await repository.vote(selected.guild_id, selected.user, record["id"], current.id, message_count=count)
        except ValueError as error:
            await selected.edit_original_response(content=str(error), view=None)
            return
        await selected.edit_original_response(content="Your vote was recorded privately.", view=None)

    await interaction.edit_original_response(
        content="Choose an entry. Selecting again replaces your vote for that competition.",
        view=BuildSelection(interaction, [(f'{row["theme"]} · Entry {row["id"]}', row) for row in records], choose),
    )
