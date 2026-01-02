import discord
from discord import app_commands
from discord.ext import commands

from database import get_connection


# --------------------------------------------------
# UPGRADE DATA
# --------------------------------------------------

UPGRADES = {
    1: {
        "cost": 1_000_000,
        "description": "Gain **10 FPts**.\n+10% to exam FPt rewards."
    },
    2: {
        "cost": 1_500_000,
        "description": "Gain **10 FPts**.\n-10% to exam FPt penalties."
    },
    3: {
        "cost": 2_000_000,
        "description": "Gain **10 FPts**.\nIncrease member cap by **10**."
    },
    4: {
        "cost": 2_500_000,
        "description": (
            "Gain **10 FPts**.\n"
            "**+25% faction-wide monthly PPt earnings.**"
        )
    },
    5: {
        "cost": 3_000_000,
        "description": (
            "Gain **10 FPts**.\n"
            "One extra **Ace Card** awarded per month."
        )
    },
}


# --------------------------------------------------
# COG
# --------------------------------------------------

class Upgrades(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot


    # ===================== UPGRADE =====================

    @app_commands.command(
        name="upgrade",
        description="View or purchase the next faction upgrade"
    )
    async def upgrade(self, interaction: discord.Interaction):

        if interaction.guild is None:
            return

        conn = get_connection()
        cursor = conn.cursor()

        # -------- FETCH FACTION BY CHANNEL --------
        cursor.execute("""
            SELECT faction_name, role_id, channel_id,
                   faction_points, upgrade_level
            FROM factions
            WHERE channel_id = ?
        """, (interaction.channel_id,))
        faction_row = cursor.fetchone()

        if not faction_row:
            conn.close()
            await interaction.response.send_message(
                "This command can only be used in a **faction channel**.",
                ephemeral=True
            )
            return

        (
            faction_name,
            role_id,
            channel_id,
            faction_points,
            upgrade_level
        ) = faction_row

        # -------- ROLE CHECK (ADMIN OVERRIDE) --------
        is_admin = interaction.user.guild_permissions.administrator
        has_role = any(r.id == role_id for r in interaction.user.roles)

        if not is_admin and not has_role:
            conn.close()
            await interaction.response.send_message(
                f"Only **{faction_name}** members can use this command.",
                ephemeral=True
            )
            return

        current_level = upgrade_level or 0

        if current_level >= 5:
            conn.close()
            await interaction.response.send_message(
                f"🏆 **{faction_name}** has completed all upgrades.",
                ephemeral=True
            )
            return

        next_level = current_level + 1
        data = UPGRADES[next_level]

        cost = data["cost"]
        desc = data["description"]

        # -------- EMBED --------
        embed = discord.Embed(
            title=f"🔧 {faction_name} – Upgrade Level {next_level}",
            description=desc,
            color=discord.Color.blurple()
        )
        embed.add_field(
            name="Cost",
            value=f"**{cost:,} PPts**",
            inline=False
        )
        embed.set_footer(
            text=f"Current Level: {current_level} → {next_level}"
        )

        # -------- VIEW --------
        class UpgradeView(discord.ui.View):

            @discord.ui.button(
                label="Purchase Upgrade",
                style=discord.ButtonStyle.green
            )
            async def purchase(self, btn_inter: discord.Interaction, _):

                # -------- RECHECK PLAYER PPts --------
                cursor.execute("""
                    SELECT private_points
                    FROM players
                    WHERE player_id = ?
                """, (btn_inter.user.id,))
                row = cursor.fetchone()

                if not row or row[0] < cost:
                    await btn_inter.response.send_message(
                        "❌ You do not have enough **PPts**.",
                        ephemeral=True
                    )
                    return

                new_level = current_level + 1

                # -------- DEDUCT PPts FROM PLAYER --------
                cursor.execute("""
                    UPDATE players
                    SET private_points = private_points - ?
                    WHERE player_id = ?
                """, (cost, btn_inter.user.id))

                # -------- APPLY FACTION UPGRADE --------
                cursor.execute("""
                    UPDATE factions
                    SET faction_points = faction_points + 10,
                        upgrade_level = ?
                    WHERE faction_name = ?
                """, (new_level, faction_name))

                # -------- LEVEL 4 SPECIAL --------
                if new_level == 4:
                    cursor.execute("""
                        UPDATE factions
                        SET income_multiplier = 1.25
                        WHERE faction_name = ?
                    """, (faction_name,))

                conn.commit()
                conn.close()

                await btn_inter.response.send_message(
                    f"✅ **{faction_name}** upgraded to **Level {new_level}**.",
                    ephemeral=True
                )

                self.stop()

        await interaction.response.send_message(
            embed=embed,
            view=UpgradeView(),
            ephemeral=True
        )


# --------------------------------------------------
# SETUP
# --------------------------------------------------

async def setup(bot: commands.Bot):
    await bot.add_cog(Upgrades(bot))