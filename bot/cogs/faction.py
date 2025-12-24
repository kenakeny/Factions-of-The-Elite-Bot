import discord
from discord import app_commands
from discord.ext import commands
from bot.config.factions import FACTIONS, FactionType
from bot.services.faction_service import FactionService
from bot.utils.embeds import create_faction_embed


class FactionCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.faction_service = FactionService(bot.db)

    @app_commands.command(name="faction-join", description="Join a faction")
    @app_commands.describe(suit="Choose your faction")
    @app_commands.choices(suit=[
        app_commands.Choice(name="♥️ Hearts", value="HEARTS"),
        app_commands.Choice(name="♦️ Diamonds", value="DIAMONDS"),
        app_commands.Choice(name="♣️ Clubs", value="CLUBS"),
        app_commands.Choice(name="♠️ Spades", value="SPADES")
    ])
    async def faction_join(self, interaction: discord.Interaction, suit: str):
        try:
            faction_type = FactionType[suit]
            result = await self.faction_service.assign_faction(
                interaction.user.id,
                interaction.guild.id,
                faction_type
            )

            if result:
                config = FACTIONS[faction_type]
                embed = create_faction_embed(config, "joined")
                await interaction.response.send_message(embed=embed)
            else:
                await interaction.response.send_message(
                    "You're already in a faction!", ephemeral=True
                )
        except Exception as e:
            self.bot.logger.error(f"Error joining faction: {e}")
            await interaction.response.send_message(
                "An error occurred. Please try again.", ephemeral=True
            )

    @app_commands.command(name="faction-info", description="View faction information")
    async def faction_info(self, interaction: discord.Interaction):
        stats = await self.faction_service.get_user_faction_stats(
            interaction.user.id,
            interaction.guild.id
        )
        embed = create_faction_embed(stats, "info")
        await interaction.response.send_message(embed=embed)


async def setup(bot):
    await bot.add_cog(FactionCog(bot))
