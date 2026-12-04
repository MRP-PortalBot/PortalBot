import asyncio
import json
from types import SimpleNamespace

from utils.core_features.__branding import apply_branding, brand_embed
import discord
from utils.database import __database as database
from utils.database.core_beta import rows
from utils.database.core_configuration import BETA_TEST_CHANNELS, CoreConfiguration
from utils.database.core_rules import CoreRules
from utils.helpers.__logging_module import get_log

_log = get_log("rules_logic")
_core_publication_lock = asyncio.Lock()


async def _core_publication(core, guild):
    if guild.id not in BETA_TEST_CHANNELS:
        return None
    config = CoreConfiguration(core)
    settings = await config.guild(guild.id)
    if not settings or not settings.module_enabled("rules"):
        return None
    found = await core.fetch("""
        SELECT p.display_name,p.description,p.invite_url,p.extra_info,r.channel_id,r.message_id
        FROM guild_preferences p JOIN guild_routes r ON r.guild_id=p.guild_id
        WHERE p.guild_id=%s AND r.route='rules' AND r.channel_id=%s
        """, (guild.id, BETA_TEST_CHANNELS[guild.id]))
    if not found:
        return None
    record = found[0]
    extra = json.loads(record["extra_info"] or "[]")
    sections = extra[:2] if isinstance(extra, list) else []
    first, second = (sections + [{}, {}])[:2]
    return SimpleNamespace(
        rule_channel=record["channel_id"], rule_message_id=record["message_id"],
        server_name=record["display_name"] or guild.name,
        server_desc=record["description"] or "", server_invite=record["invite_url"] or "",
        other_info_1_title=first.get("title") or "", other_info_1_text=first.get("text") or "",
        other_info_2_title=second.get("title") or "", other_info_2_text=second.get("text") or "",
    )


async def update_rule_embed(guild: discord.Guild, *, core=None):
    if core:
        async with _core_publication_lock:
            await _update_rule_embed(guild, core=core)
        return
    await _update_rule_embed(guild)


async def _update_rule_embed(guild, *, core=None):
    try:
        if core:
            bot_data = await _core_publication(core, guild)
        else:
            bot_data = database.BotData.get_or_none(database.BotData.server_id == str(guild.id))
        if not bot_data or not bot_data.rule_channel:
            _log.warning(f"No rule channel configured for guild: {guild.name}")
            return

        channel = guild.get_channel(int(bot_data.rule_channel))
        if not channel:
            _log.warning(
                f"Rule channel ID {bot_data.rule_channel} not found in guild: {guild.name}"
            )
            return

        if core:
            rules = await CoreRules(core).list(guild.id)
        else:
            rules = list(database.Rule.select()
                         .where(database.Rule.guild_id == str(guild.id))
                         .order_by(database.Rule.category, database.Rule.number))

        if not rules and not core:
            _log.info(f"No rules found for guild: {guild.name}")
            return

        # Group rules by category
        categorized = {}
        for rule in rules:
            categorized.setdefault(rule.category, []).append((rule.number, rule.text))

        # Format each category block
        formatted_blocks = []
        for category, rule_list in categorized.items():
            formatted_rules = "\n".join([f"{num}: {text}" for num, text in rule_list])
            formatted_blocks.append(f"• **{category}**\n{formatted_rules}")

        # Combine final rules text
        rules_text = "\n\n".join(formatted_blocks) or "No rules are configured."
        if len(rules_text) > 1018:
            rules_text = rules_text[:1015] + "..."

        # Create embed
        embed = discord.Embed(
            title=f"__📜 About {bot_data.server_name.strip()}__",
            description=bot_data.server_desc.strip() + "\n\u200b",
            color=discord.Color.blurple(),
        )

        embed.add_field(
            name="════════════════════════════════════", value="\u200b", inline=False
        )

        embed.add_field(
            name="*📣 Invite your friends! The more the merrier*",
            value=bot_data.server_invite.strip() + "\n\u200b",
            inline=False,
        )

        embed.add_field(
            name="════════════════════════════════════", value="\u200b", inline=False
        )

        embed.add_field(
            name="__📏 Rules__",
            value="\u200b\n"
            + rules_text
            + "\n\u200b",  # Adds blank line before and after
            inline=False,
        )

        # Optional Section 1
        if bot_data.other_info_1_text.strip():
            embed.add_field(
                name="════════════════════════════════════",
                value="\u200b",
                inline=False,
            )
            embed.add_field(
                name=f"__{bot_data.other_info_1_title.strip()}__",
                value=bot_data.other_info_1_text.strip() + "\n\u200b",
                inline=False,
            )

        # Optional Section 2
        if bot_data.other_info_2_text.strip():
            embed.add_field(
                name="════════════════════════════════════",
                value="\u200b",
                inline=False,
            )
            embed.add_field(
                name=f"__{bot_data.other_info_2_title.strip()}__",
                value=bot_data.other_info_2_text.strip() + "\n\u200b",
                inline=False,
            )

        # Final divider before footer
        embed.add_field(
            name="════════════════════════════════════", value="\u200b", inline=False
        )

        embed.set_footer(text="Last updated")
        embed.timestamp = discord.utils.utcnow()
        if core:
            embed = apply_branding(embed, await CoreConfiguration(core).branding(guild.id, "rules"))
        else:
            embed = brand_embed(embed, guild.id, "rules")

        # Update or post new
        if bot_data.rule_message_id and str(bot_data.rule_message_id) != "0":
            try:
                message = await channel.fetch_message(int(bot_data.rule_message_id))
                if core and (guild.me is None or message.author.id != guild.me.id):
                    return
                await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                _log.info(f"Updated rule embed for guild {guild.name}.")
                return
            except discord.NotFound:
                _log.warning(
                    f"Rule message ID {bot_data.rule_message_id} not found; will re-post."
                )

        new_msg = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        if core:
            await core.transaction(lambda conn: rows(conn, """
                UPDATE guild_routes SET message_id=%s
                WHERE guild_id=%s AND route='rules' AND channel_id=%s AND message_id <=> %s
                """, (new_msg.id, guild.id, BETA_TEST_CHANNELS[guild.id], bot_data.rule_message_id)))
            return
        bot_data.rule_message_id = str(new_msg.id)
        bot_data.save()
        _log.info(f"Posted new rule embed and saved message ID for {guild.name}.")

    except Exception as e:
        _log.error(f"Failed to update rule embed for {guild.name}: {e}", exc_info=True)
