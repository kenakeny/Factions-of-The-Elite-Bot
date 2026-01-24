import discord
from discord import app_commands
from discord.ext import commands

from database import get_connection

# --------------------------------------------------
# UPGRADE DATA
# --------------------------------------------------

UPGRADES = {
    1: {"cost": 1_000_000, "desc": "Gain **10 FPts**.\n+10% to exam FPt rewards."},
    2: {"cost": 1_500_000, "desc": "Gain **10 FPts**.\n-10% to exam FPt penalties."},
    3: {"cost": 2_000_000, "desc": "Gain **10 FPts**.\n+10 member cap."},
    4: {"cost": 2_500_000, "desc": "Gain **10 FPts**.\n+25% monthly PPts."},
    5: {"cost": 3_000_000, "desc": "Gain **10 FPts**.\n+1 Ace per month."},
}

TOTAL_COST = sum(v["cost"] for v in UPGRADES.values())


def completed_cost(level: int) -> int:
    return sum(UPGRADES[i]["cost"] for i in range(1, level + 1))


# --------------------------------------------------
# COG
# --------------------------------------------------

class Upgrades(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="upgrade",
        description="View and contribute to faction upgrades"
    )
    async def upgrade(self, interaction: discord.Interaction):

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction_name, role_id, upgrade_level, upgrade_progress
            FROM factions
            WHERE channel_id = ?
        """, (interaction.channel_id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "This must be used in a faction channel.",
                ephemeral=True
            )
            return

        faction, role_id, level, progress = row
        level = level or 0
        progress = min(progress or 0, TOTAL_COST)

        is_admin = interaction.user.guild_permissions.administrator
        has_role = any(r.id == role_id for r in interaction.user.roles)

        if not is_admin and not has_role:
            conn.close()
            await interaction.response.send_message(
                f"Only **{faction}** members can use this.",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title=f"🔧 {faction} — Upgrades",
            color=discord.Color.blurple()
        )

        running_total = 0

        for i in range(1, 6):
            cost = UPGRADES[i]["cost"]
            desc = UPGRADES[i]["desc"]

            if progress >= running_total + cost:
                embed.add_field(
                    name=f"Level {i} ✅",
                    value=(
                        f"{desc}\n\n"
                        f"**{cost:,}/{cost:,} PPts**"
                    ),
                    inline=False
                )
            elif i == level + 1:
                current = max(0, min(progress - running_total, cost))
                embed.add_field(
                    name=f"Level {i} 🔓",
                    value=(
                        f"{desc}\n\n"
                        f"**{current:,}/{cost:,} PPts**"
                    ),
                    inline=False
                )
            else:
                embed.add_field(
                    name=f"Level {i} 🔒",
                    value=f"**0/{cost:,} PPts**",
                    inline=False
                )

            running_total += cost

        # --------------------------------------------------
        # MODAL
        # --------------------------------------------------

        class ContributeModal(discord.ui.Modal, title="Contribute PPts"):
            amount = discord.ui.TextInput(
                label="Amount to contribute",
                placeholder="Numbers only (e.g. 150000)",
                required=True
            )

            async def on_submit(self, mi: discord.Interaction):

                raw = self.amount.value.strip()

                if not raw.isdigit():
                    await mi.response.send_message(
                        "❌ Please enter **numbers only**.",
                        ephemeral=True
                    )
                    return

                amount = int(raw)
                if amount <= 0:
                    await mi.response.send_message(
                        "❌ Amount must be greater than zero.",
                        ephemeral=True
                    )
                    return

                # re-fetch faction state (prevents race issues)
                cursor.execute("""
                    SELECT upgrade_level, upgrade_progress
                    FROM factions
                    WHERE faction_name = ?
                """, (faction,))
                lvl, prog = cursor.fetchone()
                lvl = lvl or 0
                prog = min(prog or 0, TOTAL_COST)

                cursor.execute("""
                    SELECT private_points
                    FROM players
                    WHERE player_id = ?
                """, (mi.user.id,))
                prow = cursor.fetchone()

                if not prow or prow[0] <= 0:
                    await mi.response.send_message(
                        "You have no PPts to contribute.",
                        ephemeral=True
                    )
                    return

                available = prow[0]
                remaining = TOTAL_COST - prog
                to_take = min(amount, available, remaining)

                if to_take <= 0:
                    await mi.response.send_message(
                        "All upgrades are already complete.",
                        ephemeral=True
                    )
                    return

                new_progress = min(prog + to_take, TOTAL_COST)

                new_level = 0
                for i in range(1, 6):
                    if new_progress >= completed_cost(i):
                        new_level = i

                levels_gained = max(0, new_level - lvl)

                # deduct PPts
                cursor.execute("""
                    UPDATE players
                    SET private_points = private_points - ?
                    WHERE player_id = ?
                """, (to_take, mi.user.id))

                # update faction
                cursor.execute("""
                    UPDATE factions
                    SET upgrade_progress = ?,
                        upgrade_level = ?,
                        faction_points = faction_points + ?
                    WHERE faction_name = ?
                """, (
                    new_progress,
                    new_level,
                    levels_gained * 10,
                    faction
                ))

                # level 4 multiplier (only once)
                if lvl < 4 <= new_level:
                    cursor.execute("""
                        UPDATE factions
                        SET income_multiplier = 1.25
                        WHERE faction_name = ?
                    """, (faction,))

                conn.commit()
                conn.close()

                await mi.response.send_message(
                    f"✅ Contributed **{to_take:,} PPts**.",
                    ephemeral=True
                )

        class UpgradeView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=60)

            @discord.ui.button(label="Contribute PPts", style=discord.ButtonStyle.green)
            async def contribute(self, btn: discord.Interaction, _):
                await btn.response.send_modal(ContributeModal())
                self.stop()

        await interaction.response.send_message(
            embed=embed,
            view=UpgradeView(),
            ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Upgrades(bot))