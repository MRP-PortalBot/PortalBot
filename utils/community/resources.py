"""Administrative website integration preview entry point."""
import io
import json

import discord


async def website_integration_status(interaction):
    from utils.database.core_configuration import CoreConfiguration
    from utils.minecraft.admin import ScopedAdminView
    from .website import WebsiteIntegration

    database = interaction.client.core_database
    permits = CoreConfiguration(database)
    service = WebsiteIntegration(database, interaction.guild_id)
    records = await service.approved_features()
    if not records and await permits.permit_tier(interaction.user.id) < 3:
        await interaction.edit_original_response(content="Website integration requires platform approval.")
        return

    class PreviewTools(ScopedAdminView):
        def __init__(self, source):
            super().__init__(source)
            choice = discord.ui.Select(placeholder="Choose authorized feature to preview",
                options=[discord.SelectOption(label=key.replace("_", " ").title(), value=key) for key in records])
            async def select(clicked):
                await clicked.response.defer(ephemeral=True, thinking=True)
                try:
                    payload = await service.preview(choice.values[0])
                except PermissionError as error:
                    await clicked.edit_original_response(content=str(error))
                    return
                file = discord.File(io.BytesIO(json.dumps(payload, default=str, indent=2).encode()), "website-preview.json")
                try:
                    await clicked.edit_original_response(content="Preview only.", attachments=[file])
                finally:
                    file.close()
            choice.callback = select
            self.add_item(choice)

    lines = [f"{key.replace('_', ' ').title()} · {'Authorized' if row['enabled'] else 'Paused'}"
             for key, row in records.items()]
    embed = discord.Embed(title="Website Integration", description="\n".join(lines) or "No active website approvals.")
    embed.set_footer(text="Beta publication requires a separately approved test website and credentials.")
    await interaction.edit_original_response(embed=embed, view=PreviewTools(interaction) if records else None)
