from utils.core_features.__branding import apply_branding, brand_embed
from utils.core_features.__guild import platform_administrator
import asyncio
import re
import time
import psutil
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import tasks
from discord import app_commands

from utils.helpers.__checks import has_admin_level
from utils.helpers.__logging_module import get_log
from utils.database import __database as database
from utils.database.core_reminders import CoreReminders
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration

from .__utility_logic import build_utility_embed, run_reminder_loop


_log = get_log(__name__)


class UtilityCommands(app_commands.Group):
    def __init__(self, bot: discord.Client):
        super().__init__(name="utility", description="General utility commands")
        self.bot = bot  # 🔧 Save it here
        self.check_reminders.start()

    def cog_unload(self):
        self.check_reminders.cancel()

    @tasks.loop(minutes=1)
    async def check_reminders(self):
        core = getattr(self.bot, "core_database", None)
        if core is not None:
            reminders = CoreReminders(core)
            try:
                for reminder in await reminders.claim_due():
                    delivered = False
                    try:
                        recipient = reminder["user_id"]
                        if await reminders.recipient() == recipient:
                            user = await self.bot.fetch_user(recipient)
                            if not user.bot:
                                await user.send(
                                    f'⏰ Reminder for {reminder["message_link"]}',
                                    allowed_mentions=discord.AllowedMentions.none(),
                                )
                                delivered = True
                    except discord.HTTPException:
                        _log.warning("A Core Beta reminder could not be delivered.")
                    await reminders.finish(reminder["guild_id"], reminder["id"], delivered=delivered)
            except Exception:
                _log.warning("The Core Beta reminder cycle failed.")
            return
        await run_reminder_loop(self.bot)

    @check_reminders.before_loop
    async def before_reminders(self):
        await self.bot.wait_until_ready()

    # ========== /utility ping ==========
    @app_commands.command(name="ping", description="Ping the bot")
    async def ping(self, interaction: discord.Interaction):
        try:
            _log.info(f"Ping command initiated by {interaction.user}")
            uptime = timedelta(seconds=int(time.time() - interaction.client.start_time))
            ping_latency = round(interaction.client.latency * 1000)

            memory = psutil.virtual_memory()

            embed = discord.Embed(
                title="Pong! ⌛",
                description="Current Discord API Latency",
                color=discord.Color.purple(),
            )
            embed.set_author(name="PortalBot")
            embed.add_field(
                name="Ping & Uptime:",
                value=f"```diff\n+ Ping: {ping_latency}ms\n+ Uptime: {str(uptime)}\n```",
            )
            embed.add_field(
                name="System Resource Usage",
                value=f"```diff\n- CPU Usage: {psutil.cpu_percent()}%\n- Memory Usage: {memory.percent}%\n"
                f"- Total Memory: {memory.total / (1024**3):.2f} GB\n- Available Memory: {memory.available / (1024**3):.2f} GB\n```",
                inline=False,
            )
            embed.set_footer(
                text=f"PortalBot Version: {interaction.client.version}",
                icon_url=interaction.user.display_avatar.url,
            )

            core = getattr(self.bot, "core_database", None)
            if core is not None:
                settings = await CoreConfiguration(core).branding(interaction.guild_id, "utility") if interaction.guild_id else {}
                embed = apply_branding(embed, settings)
            else:
                embed = brand_embed(embed, interaction.guild_id, "utility")
            await interaction.response.send_message(embed=embed)
        except Exception as e:
            _log.error(f"Error in /ping command: {e}")
            await interaction.response.send_message(
                "❌ An error occurred while fetching ping information.",
                ephemeral=True,
            )

    # ========== /utility remind_me ==========
    @app_commands.command(
        name="remind",
        description="Set a reminder to be notified later about a message.",
    )
    @app_commands.describe(
        message_link="A link to the message you want to be reminded about.",
        remind_after="How long until you're reminded (e.g., 10m, 2h, 1d)",
    )
    async def remind(
        self, interaction: discord.Interaction, message_link: str, remind_after: str
    ):
        await self.schedule_reminder(interaction, message_link, remind_after)

    async def schedule_reminder(self, interaction, message_link, remind_after):
        if not re.fullmatch(r"https://discord\.com/channels/(?:[0-9]+|@me)/[0-9]+/[0-9]+", message_link):
            await interaction.response.send_message(
                "⚠️ Please provide a valid Discord message link.", ephemeral=True
            )
            return

        try:
            units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
            match = re.fullmatch(r"([0-9]{1,9})([smhd])", remind_after.strip().lower())
            if not match or not int(match[1]):
                raise ValueError("Invalid duration.")
            duration = int(match[1]) * units[match[2]]
            core = getattr(self.bot, "core_database", None)
            if core is not None:
                await CoreReminders(core).schedule(
                    interaction.guild_id, interaction.user.id, interaction.id,
                    message_link, datetime.now(timezone.utc) + timedelta(seconds=duration),
                )
                await interaction.response.send_message(
                    "⏰ Reminder saved. I’ll send you a direct message when it’s due.", ephemeral=True,
                )
                return
            database.Reminder.create(
                user_id=str(interaction.user.id), message_link=message_link,
                remind_at=datetime.now() + timedelta(seconds=duration),
            )

            await interaction.response.send_message(
                f"⏰ Okay {interaction.user.mention}, I'll remind you in `{remind_after}`.",
                ephemeral=True,
            )

        except PermissionError:
            await interaction.response.send_message("Reminders are restricted to the verified Beta owner.", ephemeral=True)
        except (ValueError, OverflowError):
            await interaction.response.send_message(
                "⚠️ Invalid time format! Use `10m`, `2h`, `1d`, etc.", ephemeral=True
            )
        except Exception as e:
            _log.error(f"Error setting reminder: {e}", exc_info=True)
            await interaction.response.send_message(
                "❌ Failed to set reminder.", ephemeral=True
            )


    @app_commands.command(name="post", description="Preview and publish a message or embed.")
    @app_commands.guild_only()
    @has_admin_level(3)
    async def post(self, interaction: discord.Interaction):
        if getattr(self.bot, "core_database", None) and interaction.guild_id not in BETA_TEST_CHANNELS:
            await interaction.response.send_message("Posting is unavailable in this server.", ephemeral=True)
            return
        panel = PostEditor(interaction)
        await interaction.response.send_message("Choose a destination and compose your message.", view=panel, ephemeral=True)


class PostEditor(discord.ui.View):
    def __init__(self, interaction):
        super().__init__(timeout=300)
        self.actor_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.channel_id = interaction.channel_id
        self.core = getattr(interaction.client, "core_database", None)
        if self.core:
            self.channel_id = BETA_TEST_CHANNELS.get(self.guild_id)
        self.title = ""
        self.body = ""
        self.fields = ""
        self.options = ""
        self.is_embed = False
        self.publishing = False
        self.published = False
        self.revision = 0

    async def interaction_check(self, interaction):
        if (interaction.guild_id == self.guild_id and interaction.user.id == self.actor_id
                and not self.publishing and not self.published):
            if self.core:
                if self.guild_id in BETA_TEST_CHANNELS and await CoreConfiguration(self.core).permit_tier(self.actor_id) >= 3:
                    return True
            elif platform_administrator(self.actor_id):
                return True
        await interaction.response.send_message("This posting action is unavailable.", ephemeral=True)
        return False

    def destination(self, interaction):
        if self.core and (self.channel_id is None or BETA_TEST_CHANNELS.get(interaction.guild_id) != self.channel_id):
            return None
        channel = interaction.guild.get_channel_or_thread(self.channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)) or interaction.guild.me is None:
            return None
        for member in (interaction.user, interaction.guild.me):
            permissions = channel.permissions_for(member)
            can_send = permissions.send_messages_in_threads if isinstance(channel, discord.Thread) else permissions.send_messages
            if not permissions.view_channel or not can_send or (self.is_embed and not permissions.embed_links):
                return None
        return channel

    def payload(self):
        if not self.is_embed:
            return {"content": self.body}
        options = {}
        for line in self.options.splitlines():
            if not line.strip():
                continue
            key, sep, value = line.partition("=")
            key = key.strip()
            if not sep or key not in PostContent.EMBED_OPTIONS or key in options:
                raise ValueError(f"Invalid or duplicate embed option: {key[:50]}")
            options[key] = value.strip()
        return {"embed": build_utility_embed(self.title, self.body, fields=self.fields or None, **options)}

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                       placeholder="Posting destination")
    async def channel(self, interaction, select):
        if self.core and select.values[0].id != BETA_TEST_CHANNELS.get(self.guild_id):
            await interaction.response.send_message("Choose the authorized Beta channel.", ephemeral=True)
            return
        self.channel_id = select.values[0].id
        self.revision += 1
        await interaction.response.edit_message(content=f"Destination <#{self.channel_id}>", view=self)

    @discord.ui.button(label="Edit Plain Text")
    async def edit_text(self, interaction, button):
        await interaction.response.send_modal(PostContent(self, is_embed=False))

    @discord.ui.button(label="Edit Embed")
    async def edit_embed(self, interaction, button):
        await interaction.response.send_modal(PostContent(self, is_embed=True))

    @discord.ui.button(label="Preview and Confirm", style=discord.ButtonStyle.primary)
    async def preview(self, interaction, button):
        channel = self.destination(interaction)
        if channel is None or not self.body.strip():
            await interaction.response.send_message("Provide message text and choose a channel you and PortalBot can post in.", ephemeral=True)
            return
        try:
            payload = self.payload()
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Preview for {channel.mention}. Use Publish to send this version.",
            view=ConfirmPost(self, self.revision, payload), allowed_mentions=discord.AllowedMentions.none(),
            ephemeral=True,
        )
        await interaction.followup.send(**payload, allowed_mentions=discord.AllowedMentions.none(), ephemeral=True)


class PostContent(discord.ui.Modal):
    EMBED_OPTIONS = {"color", "url", "thumbnail", "image", "author", "author_url", "author_icon", "footer", "footer_icon", "timestamp"}

    def __init__(self, editor, *, is_embed):
        super().__init__(title="Edit Embed" if is_embed else "Edit Plain Text")
        self.editor = editor
        self.is_embed = is_embed
        if is_embed:
            self.heading = discord.ui.TextInput(label="Title", max_length=256, default=editor.title)
            self.add_item(self.heading)
        self.body = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph,
                                        max_length=4000 if is_embed else 2000,
                                        default=editor.body[:4000 if is_embed else 2000])
        self.add_item(self.body)
        if is_embed:
            self.fields = discord.ui.TextInput(label="Fields (Name | Value | inline)", required=False,
                                              style=discord.TextStyle.paragraph, default=editor.fields)
            self.options = discord.ui.TextInput(
                label="Appearance (one option=value per line)", required=False, style=discord.TextStyle.paragraph,
                default=editor.options, placeholder="color=#9B59B6 (one option per line)",
            )
            self.add_item(self.fields)
            self.add_item(self.options)

    async def on_submit(self, interaction):
        if not await self.editor.interaction_check(interaction):
            return
        self.editor.body = self.body.value
        self.editor.is_embed = self.is_embed
        if self.is_embed:
            self.editor.title = self.heading.value
            self.editor.fields = self.fields.value
            self.editor.options = self.options.value
        self.editor.revision += 1
        await interaction.response.send_message("Draft saved. Select Preview and Confirm when ready.", ephemeral=True)


class ConfirmPost(discord.ui.View):
    def __init__(self, editor, revision, payload):
        super().__init__(timeout=60)
        self.editor = editor
        self.revision = revision
        self.payload = payload

    @discord.ui.button(label="Publish", style=discord.ButtonStyle.danger)
    async def publish(self, interaction, button):
        if not await self.editor.interaction_check(interaction):
            return
        channel = self.editor.destination(interaction)
        if self.editor.revision != self.revision or channel is None:
            await interaction.response.send_message("The draft or destination changed. Open a new preview.", ephemeral=True)
            return
        self.editor.publishing = True
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await channel.send(**self.payload, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.followup.send("PortalBot could not publish to that channel.", ephemeral=True)
        else:
            self.editor.published = True
            self.editor.stop()
            self.stop()
            await interaction.followup.send(f"Posted in {channel.mention}.", ephemeral=True)
        finally:
            self.editor.publishing = False


async def setup(bot: discord.Client):
    bot.tree.add_command(UtilityCommands(bot))  # ✅ Pass it in


class ReminderDuration(discord.ui.Modal, title="Remind Me"):
    duration = discord.ui.TextInput(label="Remind me after", placeholder="10m, 2h, or 1d", max_length=12)

    def __init__(self, utility, interaction, message):
        super().__init__()
        self.utility = utility
        self.actor_id = interaction.user.id
        self.message_link = message.jump_url

    async def on_submit(self, interaction):
        if interaction.user.id != self.actor_id:
            await interaction.response.send_message("This reminder belongs to another user.", ephemeral=True)
            return
        await self.utility.schedule_reminder(interaction, self.message_link, self.duration.value)
