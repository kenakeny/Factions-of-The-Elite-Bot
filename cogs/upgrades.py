import sqlite3

import discord
from discord import app_commands
from discord.ext import commands

from data_utils.fote_database import get_async_connection
from utils.logger import log_event
from cogs.fote import can_open_menu, close_menu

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
FIELD_SPACER = "\u200b"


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

        # -------- MENU CHECK --------
        if not can_open_menu("upgrade", interaction.user.id):
            await interaction.response.send_message(
                "❌ You already have the upgrade menu open.",
                ephemeral=True
            )
            return
        
        conn = await get_async_connection()
        try:
            cursor = await conn.cursor()

            await cursor.execute(
                """
                SELECT faction_name, role_id, upgrade_level, upgrade_progress
                FROM factions
                WHERE channel_id = ?
                """,
                (interaction.channel_id,)
            )
            row = await cursor.fetchone()
        finally:
            await conn.close()

        if not row:
            await interaction.response.send_message(
                "❌ This must be used in your own faction channel.",
                ephemeral=True
            )
            close_menu("upgrade", interaction.user.id)
            return

        faction, role_id, level, progress = row
        level = level or 0
        progress = min(progress or 0, TOTAL_COST)

        is_admin = interaction.user.guild_permissions.administrator
        has_role = any(r.id == role_id for r in interaction.user.roles)

        if not is_admin and not has_role:
            await interaction.response.send_message(
                f"Only **{faction}** members can use this.",
                ephemeral=True
            )
            close_menu("upgrade", interaction.user.id)
            return

        def build_upgrade_embed(
            faction_name: str,
            current_level: int,
            current_progress: int,
            contributed: int = 0,
            previous_level: int | None = None,
            refunded: int = 0,
        ) -> discord.Embed:
            embed = discord.Embed(
                title=f"🔧 {faction_name} — Upgrades",
                color=discord.Color.blurple()
            )

            updates = []
            if contributed > 0:
                updates.append(f"✅ Contributed **{contributed:,} PPts**.")
            if previous_level is not None and current_level > previous_level:
                updates.append(f"⬆️ Reached **Level {current_level}**.")
            if refunded > 0:
                updates.append(f"💸 Refunded **{refunded:,} PPts** (already at max progress).")
            if updates:
                embed.description = "\n".join(updates) + "\n" + FIELD_SPACER

            embed.set_footer(text=f"Total Invested: {current_progress:,} PPts")

            running_total = 0

            for i in range(1, 6):
                cost = UPGRADES[i]["cost"]
                desc = UPGRADES[i]["desc"]

                if current_progress >= running_total + cost:
                    embed.add_field(
                        name=f"Level {i} ✅",
                        value=f"{desc}\n{FIELD_SPACER}",
                        inline=False
                    )
                elif i == current_level + 1:
                    current = max(0, min(current_progress - running_total, cost))
                    embed.add_field(
                        name=f"Level {i} 🔓",
                        value=(
                            f"{desc}\n"
                            f"**{current:,}/{cost:,} PPts**\n"
                            f"{FIELD_SPACER}"
                        ),
                        inline=False
                    )
                else:
                    embed.add_field(
                        name=f"Level {i} 🔒",
                        value=f"**???**\n{FIELD_SPACER}",
                        inline=False
                    )

                running_total += cost

            return embed

        embed = build_upgrade_embed(faction, level, progress)

        # --------------------------------------------------
        # MODAL & VIEW
        # --------------------------------------------------

        class ContributeModal(discord.ui.Modal, title="Contribute PPts"):
            amount = discord.ui.TextInput(
                label="Amount to contribute",
                placeholder="Numbers only (e.g. 150000)",
                required=True
            )

            def __init__(self, bot, faction, origin_message):
                super().__init__()
                self.bot = bot
                self.faction = faction
                self.origin_message = origin_message

            async def on_submit(self, mi: discord.Interaction):
                conn = await get_async_connection(isolation_level=None)
                in_transaction = False
                faction = self.faction
                error_message = None
                lvl = 0
                new_level = 0
                new_progress = 0
                levels_gained = 0
                to_take = 0
                refund = 0

                try:
                    await conn.execute("BEGIN IMMEDIATE")
                    in_transaction = True

                    # re-fetch faction state inside the write transaction (prevents race issues)
                    async with conn.execute(
                        """
                        SELECT upgrade_level, upgrade_progress
                        FROM factions
                        WHERE faction_name = ?
                        """,
                        (faction,)
                    ) as cursor:
                        faction_row = await cursor.fetchone()

                    if not faction_row:
                        await conn.execute("ROLLBACK")
                        in_transaction = False
                        error_message = "❌ Faction data was not found."
                    else:
                        lvl, prog = faction_row
                        lvl = lvl or 0
                        prog = min(prog or 0, TOTAL_COST)

                        async with conn.execute(
                            """
                            SELECT private_points
                            FROM players
                            WHERE player_id = ?
                            """,
                            (mi.user.id,)
                        ) as cursor:
                            prow = await cursor.fetchone()

                        raw = self.amount.value.strip()
                        if not raw.isdigit():
                            await conn.execute("ROLLBACK")
                            in_transaction = False
                            error_message = "❌ Please enter **numbers only**."
                        else:
                            amount = int(raw)
                            if amount <= 0:
                                await conn.execute("ROLLBACK")
                                in_transaction = False
                                error_message = "❌ Amount must be greater than zero."
                            elif not prow or prow[0] <= 0:
                                await conn.execute("ROLLBACK")
                                in_transaction = False
                                error_message = "❌ You have no PPts to contribute."
                            else:
                                available = prow[0]
                                remaining = TOTAL_COST - prog
                                if remaining <= 0:
                                    await conn.execute("ROLLBACK")
                                    in_transaction = False
                                    error_message = "❌ All upgrades are already complete."
                                elif amount > available:
                                    await conn.execute("ROLLBACK")
                                    in_transaction = False
                                    error_message = f"❌ Not enough PPts. You currently have **{available:,} PPts**."
                                else:
                                    to_take = amount

                                    # Calculate how much can actually be invested
                                    actual_invested = min(to_take, remaining)
                                    refund = to_take - actual_invested

                                    new_progress = min(prog + actual_invested, TOTAL_COST)

                                    new_level = 0
                                    for i in range(1, 6):
                                        if new_progress >= completed_cost(i):
                                            new_level = i

                                    levels_gained = max(0, new_level - lvl)

                                    # Atomically deduct PPts (the full amount attempted)
                                    async with conn.execute(
                                        """
                                        UPDATE players
                                        SET private_points = private_points - ?
                                        WHERE player_id = ? AND private_points >= ?
                                        """,
                                        (to_take, mi.user.id, to_take)
                                    ) as cursor:
                                        if cursor.rowcount == 0:
                                            await conn.execute("ROLLBACK")
                                            in_transaction = False
                                            error_message = f"❌ Not enough PPts. You currently have **{available:,} PPts**."

                                    if error_message is None:
                                        # refund excess PPts if any
                                        if refund > 0:
                                            await conn.execute(
                                                """
                                                UPDATE players
                                                SET private_points = private_points + ?
                                                WHERE player_id = ?
                                                """,
                                                (refund, mi.user.id)
                                            )

                                        # update faction
                                        await conn.execute(
                                            """
                                            UPDATE factions
                                            SET upgrade_progress = ?,
                                                upgrade_level = ?,
                                                faction_points = faction_points + ?
                                            WHERE faction_name = ?
                                            """,
                                            (
                                                new_progress,
                                                new_level,
                                                levels_gained * 10,
                                                faction
                                            )
                                        )

                                        # level 4 multiplier (only once)
                                        if lvl < 4 <= new_level:
                                            await conn.execute(
                                                """
                                                UPDATE factions
                                                SET income_multiplier = 1.25
                                                WHERE faction_name = ?
                                                """,
                                                (faction,)
                                            )

                                        await conn.execute("COMMIT")
                                        in_transaction = False
                except Exception:
                    if in_transaction:
                        try:
                            await conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                    raise
                finally:
                    await conn.close()

                if error_message is not None:
                    await mi.response.send_message(error_message, ephemeral=True)
                    close_menu("upgrade", interaction.user.id)
                    return

                # -------- LOG EVENT (investment) --------
                await log_event(
                    self.bot,
                    title="⬆️ Upgrade Investment",
                    description=(
                        f"**User: {mi.user.mention}**\n"
                        f"**Faction: {faction}**\n"
                        f"**Cost: {to_take:,} PPts**"
                    ),
                    color=discord.Color.gold()
                )

                # -------- LOG EVENT (level up) --------
                if levels_gained > 0:
                    await log_event(
                        self.bot,
                        title="⬆️ Upgrade Level Up",
                        description=(
                            f"**Faction:** {faction}\n"
                            f"**Level:** {lvl} → {new_level}"
                        ),
                        color=discord.Color.gold()
                    )

                await mi.response.defer()

                refreshed_embed = build_upgrade_embed(
                    faction,
                    new_level,
                    new_progress,
                    contributed=to_take,
                    previous_level=lvl,
                    refunded=refund,
                )

                try:
                    await self.origin_message.edit(embed=refreshed_embed)
                except (discord.NotFound, discord.Forbidden):
                    await mi.followup.send(
                        "✅ Contribution applied, but I couldn't update the original upgrades message.",
                        ephemeral=True,
                    )

                close_menu("upgrade", interaction.user.id)

        class UpgradeView(discord.ui.View):
            def __init__(self, bot, faction):
                super().__init__(timeout=60)
                self.bot = bot
                self.faction = faction

            @discord.ui.button(label="Contribute PPts", style=discord.ButtonStyle.green)
            async def contribute(self, interaction: discord.Interaction, button: discord.ui.Button):
                close_menu("upgrade", interaction.user.id)
                await interaction.response.send_modal(
                    ContributeModal(self.bot, self.faction, interaction.message)
                )
                self.stop()

        await interaction.response.send_message(
            embed=embed,
            view=UpgradeView(self.bot, faction),
            ephemeral=False
        )

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        """
        print("⬆️ Upgrades cog loaded successfully!")

async def setup(bot: commands.Bot):
    await bot.add_cog(Upgrades(bot))