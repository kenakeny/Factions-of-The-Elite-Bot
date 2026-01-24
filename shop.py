import discord
from discord.ext import commands
from discord import app_commands
import json

from database import get_connection
from commands import in_faction_category

# --------------------------------------------------
# ACTIVE SHOP MENU GUARD
# --------------------------------------------------

ACTIVE_SHOP_MENUS: set[int] = set()

def acquire_shop_menu(user_id: int) -> bool:
    if user_id in ACTIVE_SHOP_MENUS:
        return False
    ACTIVE_SHOP_MENUS.add(user_id)
    return True

def release_shop_menu(user_id: int):
    ACTIVE_SHOP_MENUS.discard(user_id)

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
        "Steal **50%** of another player’s Private Points."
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
    def __init__(self, items):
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

        self.items = {
            name: (price, stock)
            for name, price, stock in items
        }

    async def callback(self, interaction: discord.Interaction):
        item_name = self.values[0]
        price, stock = self.items[item_name]

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT private_points, items, ace_cards
            FROM players
            WHERE player_id = ?
        """, (interaction.user.id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            release_shop_menu(interaction.user.id)
            await interaction.response.send_message(
                "You are not in a faction.",
                ephemeral=True
            )
            return

        ppts, items_json, ace_cards = row
        items_dict = json.loads(items_json) if items_json else {}

        if ppts < price:
            conn.close()
            release_shop_menu(interaction.user.id)
            await interaction.response.send_message(
                "You do not have enough Private Points.",
                ephemeral=True
            )
            return

        if stock is not None and stock <= 0:
            conn.close()
            release_shop_menu(interaction.user.id)
            await interaction.response.send_message(
                "This item is out of stock.",
                ephemeral=True
            )
            return

        # Deduct PPts
        cursor.execute("""
            UPDATE players
            SET private_points = private_points - ?
            WHERE player_id = ?
        """, (price, interaction.user.id))

        # Apply item
        if item_name == "Ace Card":
            cursor.execute("""
                UPDATE players
                SET ace_cards = ace_cards + 1
                WHERE player_id = ?
            """, (interaction.user.id,))
        else:
            items_dict[item_name] = items_dict.get(item_name, 0) + 1
            cursor.execute("""
                UPDATE players
                SET items = ?
                WHERE player_id = ?
            """, (json.dumps(items_dict), interaction.user.id))

        # Reduce stock if limited
        if stock is not None:
            cursor.execute("""
                UPDATE shop
                SET stock = stock - 1
                WHERE item_name = ?
            """, (item_name,))

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ Purchased **{item_name}** for **{price:,} PPts**.",
            ephemeral=True
        )

        release_shop_menu(interaction.user.id)


class ShopView(discord.ui.View):
    def __init__(self, items, user_id: int):
        super().__init__(timeout=180)
        self.user_id = user_id
        self.add_item(ShopSelect(items))

    async def on_timeout(self):
        release_shop_menu(self.user_id)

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
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        if not acquire_shop_menu(interaction.user.id):
            await interaction.response.send_message(
                "❌ You already have the shop open.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT item_name, price, stock
            FROM shop
        """)
        items = cursor.fetchall()
        conn.close()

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
            view=ShopView(items, interaction.user.id)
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
    async def restock(
        self,
        interaction: discord.Interaction,
        item: app_commands.Choice[str],
        amount: int
    ):

        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        if amount == 0:
            await interaction.response.send_message(
                "Amount cannot be zero.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE shop
            SET stock = stock + ?
            WHERE item_name = ?
        """, (amount, item.value))

        conn.commit()
        conn.close()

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


async def setup(bot: commands.Bot):
    await bot.add_cog(Shop(bot))