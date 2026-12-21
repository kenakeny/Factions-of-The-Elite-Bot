import discord
from discord.ext import commands
from discord import app_commands
import json
import sqlite3
from data_utils.fote_database import get_async_connection
from utils.logger import log_event
from cogs.fote import in_faction_category, can_open_menu, close_menu
from config import CATEGORY_ERROR_MESSAGE

# --------------------------------------------------
# SHOP ITEM DESCRIPTIONS (USER-FACING)
# --------------------------------------------------

ITEM_DESCRIPTIONS = {
    "Faction Transfer Ticket": (
        "Change your faction to another one of your choice, "
        "as long as the target faction is under its member cap."
    ),
    "Faction Swap Ticket": (
        "Swap factions with another player. "
        "Both players must own a Swap Ticket and confirm the exchange."
    ),
    "Money Steal": (
        "Steal **50%** of another player's Private Points."
    ),
    "Contract": (
        "Propose a binding agreement to another player for them to accept."
    ),
    "Forced Participation": (
        "Guarantees participation in restricted exams.\n"
        "_Passive Item_"
    ),
    "Game Reveal": (
        "Reveal the rules of one face-card game this month.\n"
        "_Passive Item_"
    ),
    "Game Manipulate": (
        "Replace a face-card game this month with your own ruleset, must follow suit conditions.\n"
        "_Passive Item_"
    ),
    "Hired Guns": (
        "Get a player outside Factions to play a Face Card Game "
        "on your behalf once per month.\n"
        "_Passive Item_"
    ),
    "Ace Card": (
        "Grants an **Ace Card**, used to issue challenges."
    ),
}

LIMITED_ITEMS = {
    "Money Steal",
    "Contract",
    "Forced Participation",
    "Game Reveal",
    "Game Manipulate",
    "Hired Guns",
    "Ace Card",
}


# --------------------------------------------------
# SHOP SELECT
# --------------------------------------------------

class ShopSelect(discord.ui.Select):
    def __init__(self, bot, items):
        options = []

        for name, price, stock in items:
            stock_text = "∞" if stock is None else f"Stock: {stock}"
            options.append(
                discord.SelectOption(
                    label=name,
                    description=f"{price:,} PPts • {stock_text}",
                    value=name
                )
            )

        super().__init__(
            placeholder="Select an item to purchase",
            options=options,
            min_values=1,
            max_values=1
        )

        self.bot = bot
        self.items = {
            name: (price, stock)
            for name, price, stock in items
        }

    async def callback(self, interaction: discord.Interaction):
        item_name = self.values[0]

        conn = await get_async_connection(isolation_level=None)
        in_transaction = False
        error_message = None
        price = 0

        try:
            await conn.execute("BEGIN IMMEDIATE")
            in_transaction = True

            async with conn.execute("""
                SELECT price, stock
                FROM shop
                WHERE item_name = ?
            """, (item_name,)) as cursor:
                shop_row = await cursor.fetchone()

            if not shop_row:
                await conn.execute("ROLLBACK")
                in_transaction = False
                error_message = "This item is no longer available."
            else:
                price, stock = shop_row

                async with conn.execute("""
                    SELECT private_points, items, ace_cards
                    FROM players
                    WHERE player_id = ?
                """, (interaction.user.id,)) as cursor:
                    row = await cursor.fetchone()

                if not row:
                    await conn.execute("ROLLBACK")
                    in_transaction = False
                    error_message = "You are not in a faction."
                else:
                    _, items_json, _ = row

                    # Decrement stock before charging so we fail cleanly if sold out.
                    if stock is not None:
                        async with conn.execute("""
                            UPDATE shop
                            SET stock = stock - 1
                            WHERE item_name = ? AND stock > 0
                        """, (item_name,)) as cursor:
                            if cursor.rowcount == 0:
                                await conn.execute("ROLLBACK")
                                in_transaction = False
                                error_message = "This item is out of stock."

                    if error_message is None:
                        async with conn.execute("""
                            UPDATE players
                            SET private_points = private_points - ?
                            WHERE player_id = ? AND private_points >= ?
                        """, (price, interaction.user.id, price)) as cursor:
                            if cursor.rowcount == 0:
                                await conn.execute("ROLLBACK")
                                in_transaction = False
                                error_message = "You do not have enough Private Points."

                    if error_message is None:
                        # Update inventory inside the same BEGIN IMMEDIATE transaction
                        # so concurrent purchases cannot overwrite each other's items JSON.
                        if item_name == "Ace Card":
                            await conn.execute("""
                                UPDATE players
                                SET ace_cards = ace_cards + 1
                                WHERE player_id = ?
                            """, (interaction.user.id,))
                        else:
                            items_dict = json.loads(items_json) if items_json else {}
                            items_dict[item_name] = items_dict.get(item_name, 0) + 1
                            await conn.execute("""
                                UPDATE players
                                SET items = ?
                                WHERE player_id = ?
                            """, (json.dumps(items_dict), interaction.user.id))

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
            await interaction.response.send_message(
                error_message,
                ephemeral=True
            )
            return

        close_menu("shop", interaction.user.id)

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🛍️ Item Purchased",
            description=(
                f"**Player:** {interaction.user.mention}\n"
                f"**Item:** {item_name}\n"
                f"**Cost:** {price:,} PPts"
            ),
            color=discord.Color.gold()
        )

        await interaction.response.send_message(
            f"✅ Purchased **{item_name}** for **{price:,} PPts**.",
            ephemeral=True
        )


class ShopView(discord.ui.View):
    def __init__(self, bot, items, user_id):
        super().__init__(timeout=180)
        self.bot = bot
        self.user_id = user_id
        self.add_item(ShopSelect(bot, items))

    async def on_timeout(self):
        close_menu("shop", self.user_id)


# --------------------------------------------------
# SHOP COG
# --------------------------------------------------

class Shop(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ---------------- SHOP ----------------

    @app_commands.command(name="shop", description="View the faction shop")
    async def shop(self, interaction: discord.Interaction):

        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            close_menu("shop", interaction.user.id)
            return

        if not can_open_menu("shop", interaction.user.id):
            await interaction.response.send_message(
                "❌ You already have the shop menu open.",
                ephemeral=True
            )
            return

        conn = await get_async_connection()

        async with conn.execute("""
            SELECT item_name, price, stock
            FROM shop
        """) as cursor:
            items = await cursor.fetchall()
        
        await conn.close()

        embed = discord.Embed(
            title="Faction Shop",
            description="Purchase items using your Private Points.\n\u200b",
            color=discord.Color.blurple()
        )

        for name, price, stock in items:
            desc = ITEM_DESCRIPTIONS.get(name, "—")
            stock_text = "∞" if stock is None else str(stock)

            embed.add_field(
                name=f"> **{name}**",
                value=(
                    f"{desc}\n\n"
                    f"💰 **Cost:** {price:,} PPts\n"
                    f"📦 **Stock:** {stock_text}\n"
                    f"\u200b"
                ),
                inline=False
            )

        await interaction.response.send_message(
            embed=embed,
            view=ShopView(self.bot, items, interaction.user.id)
        )

    # ---------------- RESTOCK ----------------

    @app_commands.command(
        name="restock",
        description="Restock a limited shop item (Admin only)"
    )
    @app_commands.describe(
        amount="Amount to add (negative to reduce)"
    )
    @app_commands.choices(
        item=[
            app_commands.Choice(name=i, value=i)
            for i in LIMITED_ITEMS
        ]
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def restock(
        self,
        interaction: discord.Interaction,
        item: app_commands.Choice[str],
        amount: int
    ):
        # ----- CATEGORY CHECK -----
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        if amount == 0:
            await interaction.response.send_message(
                "Amount cannot be zero.",
                ephemeral=True
            )
            return

        conn = await get_async_connection()

        await conn.execute("""
            UPDATE shop
            SET stock = MAX(0, stock + ?)
            WHERE item_name = ? AND stock IS NOT NULL
        """, (amount, item.value))

        await conn.commit()
        await conn.close()

        verb = "added to" if amount > 0 else "removed from"

        await interaction.response.send_message(
            embed=discord.Embed(
                description=(
                    f"✅ **{abs(amount)}** stock {verb} "
                    f"**{item.value}**."
                ),
                color=discord.Color.green()
            ),
            ephemeral=True
        )

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        """
        print("🏪 Shop cog loaded successfully!")


async def setup(bot: commands.Bot):
    await bot.add_cog(Shop(bot))