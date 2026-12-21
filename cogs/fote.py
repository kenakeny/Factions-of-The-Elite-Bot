"""
FOTE Cog
Contains regular player commands for the Fate of the Elite game
Including faction joining, profiles, transfers, challenges, and items
"""

import discord
from discord import app_commands
from discord.ext import commands
import json
import sqlite3
from data_utils.fote_database import get_async_connection, initialize_player_parties
from utils.logger import log_event

from config import (
    FACTION_JOIN_CHANNEL_ID,
    FACTION_CHAT_CHANNEL_ID,
    FACTION_CATEGORY_ID,
    CATEGORY_ERROR_MESSAGE,
    FACTION_ROLES,
    ACE_IMAGE,
    FACE_CARD_IMAGES,
    FACTION_ICONS,
    FACE_CARDS,
)

# -------------------------------------------------------
# CATEGORY CHECK - ALL OTHER COGS INHERIT THIS FUNCTION
# -------------------------------------------------------

def in_faction_category(interaction: discord.Interaction) -> bool:
    channel = interaction.channel
    return (
        channel is not None
        and channel.category_id == FACTION_CATEGORY_ID
    )


def is_not_faction_chat_channel(interaction: discord.Interaction) -> bool:
    channel = interaction.channel
    return (
        channel is not None
        and channel.id != FACTION_CHAT_CHANNEL_ID
    )


async def ensure_not_faction_chat_channel(interaction: discord.Interaction) -> bool:
    """Allow command usage everywhere except the configured faction chat channel.

    Returns True when allowed, False when blocked (and logs the blocked attempt).
    """
    if is_not_faction_chat_channel(interaction):
        return True

    block_message = "❌ This command cannot be used in the faction chat channel."
    if interaction.response.is_done():
        await interaction.followup.send(block_message, ephemeral=True)
    else:
        await interaction.response.send_message(block_message, ephemeral=True)

    channel = interaction.channel
    channel_value = channel.mention if channel and hasattr(channel, "mention") else str(FACTION_CHAT_CHANNEL_ID)
    command_name = interaction.command.qualified_name if interaction.command else "unknown"

    await log_event(
        bot=interaction.client,
        title="Faction Chat Command Blocked",
        description=f"{interaction.user.mention} attempted to run a blocked command.",
        color=discord.Color.orange(),
        fields=[
            {"name": "Command", "value": f"/{command_name}", "inline": True},
            {"name": "Channel", "value": channel_value, "inline": True},
            {"name": "Rule", "value": "Blocked in FACTION_CHAT_CHANNEL_ID", "inline": False},
        ],
    )

    return False

# -------------------------------------------------------
# ACTIVE MENU TRACKER - PREVENTS DUPLICATE MENUS
# -------------------------------------------------------

_active_menus = {}

def can_open_menu(command_name: str, user_id: int) -> bool:
    """
    Check if a user can open a menu for a specific command.
    Returns False if user already has this menu open.
    """
    if command_name not in _active_menus:
        _active_menus[command_name] = set()
    
    if user_id in _active_menus[command_name]:
        return False
    
    _active_menus[command_name].add(user_id)
    return True

def close_menu(command_name: str, user_id: int):
    """Close/untrack a menu for a user."""
    if command_name in _active_menus and user_id in _active_menus[command_name]:
        _active_menus[command_name].discard(user_id)

# --------------------------------------------------
# FOTE COG
# --------------------------------------------------

class FOTECog(commands.Cog):
    """Factions of the Elite - Regular player commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ===================== JOIN =====================

    @app_commands.command(name="join", description="Join a faction")
    @app_commands.choices(
        faction=[app_commands.Choice(name=k, value=k) for k in FACTION_ROLES.keys()]
    )
    async def join(
        self,
        interaction: discord.Interaction,
        faction: app_commands.Choice[str]
    ):

        # Channel restriction
        if interaction.channel_id != FACTION_JOIN_CHANNEL_ID:
            await interaction.response.send_message(
                "You can only use this command in the faction-join channel.",
                ephemeral=True
            )
            return

        member = interaction.user
        guild = interaction.guild

        conn = await get_async_connection()

        # Check if player already exists
        async with conn.execute(
            "SELECT 1 FROM players WHERE player_id = ?",
            (member.id,)
        ) as cursor:
            if await cursor.fetchone():
                await conn.close()
                await interaction.response.send_message(
                    "You already belong to a faction.",
                    ephemeral=True
                )
                return

        # Check faction capacity
        async with conn.execute("""
            SELECT member_count, member_cap
            FROM factions
            WHERE faction_name = ?
        """, (faction.value,)) as cursor:
            row = await cursor.fetchone()

            if not row or row[0] >= row[1]:
                await conn.close()
                await interaction.response.send_message(
                    "That faction is full or unavailable.",
                    ephemeral=True
                )
                return

        # Insert new player
        await conn.execute("""
            INSERT INTO players (
                player_id,
                username,
                faction,
                private_points,
                items,
                face_card,
                has_face_card,
                ace_cards
            )
            VALUES (?, ?, ?, ?, ?, NULL, 0, 0)
        """, (
            member.id,
            str(member),
            faction.value,
            100_000,
            json.dumps({})
        ))

        # Increment faction member count
        await conn.execute("""
            UPDATE factions
            SET member_count = member_count + 1
            WHERE faction_name = ?
        """, (faction.value,))

        await conn.commit()
        await conn.close()

        # Initialize party slots for new player
        await initialize_player_parties(member.id)

        # Assign Discord role
        await member.add_roles(guild.get_role(FACTION_ROLES[faction.value]))

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{member.mention} joined **{faction.value}**.",
                color=discord.Color.blue()
            )
        )

    # ===================== PROFILE =====================

    @app_commands.command(name="profile", description="View a player profile")
    @app_commands.describe(player="Player whose profile you want to view (Admin only)")
    async def profile(
        self,
        interaction: discord.Interaction,
        player: discord.Member | None = None
    ):
        """View your profile or another player's profile (admin only)"""

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        # -------- TARGET RESOLUTION --------
        target = interaction.user

        if player is not None:
            if not interaction.user.guild_permissions.administrator:
                await interaction.response.send_message(
                    "Only administrators can view other players' profiles.",
                    ephemeral=True
                )
                return
            target = player

        conn = await get_async_connection()

        async with conn.execute("""
            SELECT username, faction, private_points, stardust, items,
                   face_card, has_face_card, ace_cards
            FROM players
            WHERE player_id = ?
        """, (target.id,)) as cursor:
            row = await cursor.fetchone()
        
        await conn.close()

        if not row:
            await interaction.response.send_message(
                "That player is not in any faction.",
                ephemeral=True
            )
            return

        username, faction, ppts, stardust, items_json, face_card, has_face_card, ace_cards = row
        items: dict[str, int] = json.loads(items_json) if items_json else {}

        # -------- FORMAT ITEMS WITH QUANTITY --------
        if items:
            item_text = "\n".join(
                f"• **{name}** × {count}"
                for name, count in items.items()
            )
        else:
            item_text = "0"

        # ================= PAGE 1 =================
        page1 = discord.Embed(
            title=f"{username}'s Profile",
            color=discord.Color.green()
        )

        if faction in FACTION_ICONS:
            page1.set_thumbnail(url=FACTION_ICONS[faction])

        page1.add_field(name="Faction", value=faction, inline=False)
        page1.add_field(name="Private Points", value=f"{ppts:,}", inline=False)
        page1.add_field(name="Stardust", value=f"{stardust:,}", inline=False)
        page1.add_field(
            name="Face Card Status",
            value="Yes" if has_face_card else "No",
            inline=False
        )
        page1.add_field(
            name="Face Card",
            value=face_card if has_face_card else "—",
            inline=False
        )
        page1.add_field(name="Ace Cards", value=str(ace_cards), inline=False)
        page1.add_field(
            name="Items",
            value=item_text,
            inline=False
        )

        pages: list[discord.Embed] = [page1]

        # ================= PAGE 2 (ACE) =================
        if ace_cards > 0:
            ace_embed = discord.Embed(
                title="Ace Cards",
                description=f"**{ace_cards}× Ace Card**",
                color=discord.Color.red()
            )
            ace_embed.set_image(url=ACE_IMAGE)
            pages.append(ace_embed)

        # ================= PAGE 3 (FACE CARD) =================
        if has_face_card and face_card in FACE_CARD_IMAGES:
            face_embed = discord.Embed(
                title="Face Card",
                description=f"**{face_card}**",
                color=discord.Color.dark_red()
            )
            face_embed.set_image(url=FACE_CARD_IMAGES[face_card])
            pages.append(face_embed)

        # ================= VIEW =================
        class ProfileView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=180)
                self.page = 0

            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray)
            async def back(
                self,
                interaction: discord.Interaction,
                button: discord.ui.Button
            ):
                if (
                    interaction.user.id != target.id
                    and not interaction.user.guild_permissions.administrator
                ):
                    await interaction.response.send_message(
                        "You cannot control this profile.",
                        ephemeral=True
                    )
                    return

                self.page = (self.page - 1) % len(pages)
                await interaction.response.edit_message(
                    embed=pages[self.page],
                    view=self
                )

            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray)
            async def next(
                self,
                interaction: discord.Interaction,
                button: discord.ui.Button
            ):
                if (
                    interaction.user.id != target.id
                    and not interaction.user.guild_permissions.administrator
                ):
                    await interaction.response.send_message(
                        "You cannot control this profile.",
                        ephemeral=True
                    )
                    return

                self.page = (self.page + 1) % len(pages)
                await interaction.response.edit_message(
                    embed=pages[self.page],
                    view=self
                )

        await interaction.response.send_message(
            embed=pages[0],
            view=ProfileView(),
            ephemeral=True
        )

    # ===================== TRANSFER =====================

    @app_commands.command(name="transfer", description="Transfer PPts (10% tax)")
    async def transfer(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int
    ):
        """Transfer private points to another player (10% tax applies)"""
        
        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        conn = await get_async_connection(isolation_level=None)
        in_transaction = False
        error_message = None
        received = int(amount * 0.9)

        try:
            await conn.execute("BEGIN IMMEDIATE")
            in_transaction = True

            async with conn.execute(
                "SELECT private_points FROM players WHERE player_id = ?",
                (interaction.user.id,)
            ) as cursor:
                sender = await cursor.fetchone()

            async with conn.execute(
                "SELECT private_points FROM players WHERE player_id = ?",
                (member.id,)
            ) as cursor:
                receiver = await cursor.fetchone()

            if not sender or not receiver:
                await conn.execute("ROLLBACK")
                in_transaction = False
                error_message = "Both players must be registered."
            else:
                async with conn.execute(
                    """
                    UPDATE players
                    SET private_points = private_points - ?
                    WHERE player_id = ? AND private_points >= ?
                    """,
                    (amount, interaction.user.id, amount)
                ) as cursor:
                    if cursor.rowcount == 0:
                        await conn.execute("ROLLBACK")
                        in_transaction = False
                        error_message = "You do not have enough PPts."

                if error_message is None:
                    async with conn.execute(
                        "UPDATE players SET private_points = private_points + ? WHERE player_id = ?",
                        (received, member.id)
                    ) as cursor:
                        if cursor.rowcount == 0:
                            await conn.execute("ROLLBACK")
                            in_transaction = False
                            error_message = "Both players must be registered."
                        else:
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

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="💰 PPts Transfer",
            description=(
                f"**From:** {interaction.user.mention}\n"
                f"**To:** {member.mention}\n"
                f"**Amount:** {amount:,} PPts"
            ),
            color=discord.Color.orange()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=(
                    f"{interaction.user.mention} sent **{amount:,} PPts** to {member.mention}\n"
                    f"Receiver got **{received:,} PPts** (10% tax)."
                ),
                color=discord.Color.orange()
            )
        )

    # ===================== CHALLENGE =====================

    @app_commands.command(
        name="challenge",
        description="Challenge a face card holder (Consumes 1 Ace)"
    )
    @app_commands.choices(
        face_card=[app_commands.Choice(name=i, value=i) for i in FACE_CARDS]
    )
    async def challenge(
        self,
        interaction: discord.Interaction,
        face_card: app_commands.Choice[str]
    ):
        """Challenge a face card holder to take their card (costs 1 Ace Card)"""
        
        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        challenger = interaction.user

        conn = await get_async_connection()

        # ---- CHECK CHALLENGER ----
        async with conn.execute("""
            SELECT ace_cards, has_face_card
            FROM players
            WHERE player_id = ?
        """, (challenger.id,)) as cursor:
            row = await cursor.fetchone()

        if not row:
            await conn.close()
            await interaction.response.send_message(
                "You are not registered in any faction.",
                ephemeral=True
            )
            return

        ace_cards, has_face_card = row

        # ❌ FACE CARD HOLDERS CANNOT CHALLENGE
        if has_face_card == 1:
            await conn.close()
            await interaction.response.send_message(
                "Face Card holders **cannot challenge other Face Cards**.",
                ephemeral=True
            )
            return

        if ace_cards <= 0:
            await conn.close()
            await interaction.response.send_message(
                "You need at least **1 Ace Card** to issue a challenge.",
                ephemeral=True
            )
            return

        # ---- FIND FACE CARD HOLDER ----
        async with conn.execute("""
            SELECT player_id
            FROM players
            WHERE face_card = ?
              AND has_face_card = 1
        """, (face_card.value,)) as cursor:
            target = await cursor.fetchone()

        if not target:
            await conn.close()
            await interaction.response.send_message(
                "No player currently holds that Face Card.",
                ephemeral=True
            )
            return

        target_id = target[0]

        # ---- CONSUME ACE ----
        await conn.execute("""
            UPDATE players
            SET ace_cards = ace_cards - 1
            WHERE player_id = ?
        """, (challenger.id,))

        await conn.commit()
        await conn.close()

        guild = interaction.guild
        target_member = guild.get_member(target_id)
        channel = guild.get_channel(FACTION_CHAT_CHANNEL_ID)

        if target_member is None:
            await conn.close()
            await interaction.response.send_message(
                "Could not find the target player.",
                ephemeral=True
            )
            return

        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "Challenge channel not found.",
                ephemeral=True
            )
            return

        thread = await channel.create_thread(
            name=f"Challenge: {challenger.display_name} vs {target_member.display_name}",
            type=discord.ChannelType.private_thread,
            invitable=False
        )

        await thread.add_user(challenger)
        await thread.add_user(target_member)

        embed = discord.Embed(
            description=(
                f"{challenger.mention} has challenged {target_member.mention}!\n"
                f"**Target Card:** {face_card.value}\n"
                f"**1 Ace Card consumed.**"
            ),
            color=discord.Color.dark_red()
        )

        await interaction.response.send_message(embed=embed)
        await thread.send(embed=embed)

    # ===================== ITEM =====================

    @app_commands.command(name="item", description="Use one of your items")
    async def item(self, interaction: discord.Interaction):
        """Use an item from your inventory"""

        # -------- MENU CHECK --------
        if not can_open_menu("item", interaction.user.id):
            await interaction.response.send_message(
                "❌ You already have the item menu open.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            close_menu("item", interaction.user.id)
            return

        conn = await get_async_connection()

        async with conn.execute("""
            SELECT items, faction, has_face_card
            FROM players
            WHERE player_id = ?
        """, (interaction.user.id,)) as cursor:
            row = await cursor.fetchone()

        if not row:
            await conn.close()
            await interaction.response.send_message(
                "You are not registered in the game.",
                ephemeral=True
            )
            close_menu("item", interaction.user.id)
            return

        items_json, faction, has_face_card = row
        items = json.loads(items_json) if items_json else {}

        # Close connection before showing UI
        await conn.close()

        if not items:
            await interaction.response.send_message(
                "You have no usable items.",
                ephemeral=True
            )
            close_menu("item", interaction.user.id)
            return

        # ===================== ITEM SELECT =====================

        class ItemSelect(discord.ui.Select):
            def __init__(self):
                super().__init__(
                    placeholder="Choose an item to use",
                    options=[
                        discord.SelectOption(
                            label=name,
                            description=f"Owned: {qty}"
                        )
                        for name, qty in items.items()
                        if qty > 0
                    ]
                )

            async def callback(self, i: discord.Interaction):
                item_name = self.values[0]

                # =====================================================
                # FACTION TRANSFER TICKET
                # =====================================================
                if item_name == "Faction Transfer Ticket":

                    if has_face_card:
                        await i.response.send_message(
                            "Face card holders cannot change factions.",
                            ephemeral=True
                        )
                        return

                    class FactionSelect(discord.ui.Select):
                        def __init__(self):
                            super().__init__(
                                placeholder="Select target faction",
                                options=[
                                    discord.SelectOption(label=f)
                                    for f in FACTION_ROLES
                                    if f != faction
                                ]
                            )

                        async def callback(self, fi: discord.Interaction):
                            target_faction = self.values[0]

                            # Open new connection for this interaction
                            conn = await get_async_connection(isolation_level=None)
                            in_transaction = False
                            error_message = None
                            current_faction = None

                            try:
                                await conn.execute("BEGIN IMMEDIATE")
                                in_transaction = True

                                async with conn.execute("""
                                    SELECT items, faction, has_face_card
                                    FROM players
                                    WHERE player_id = ?
                                """, (interaction.user.id,)) as cursor:
                                    player_row = await cursor.fetchone()

                                if not player_row:
                                    await conn.execute("ROLLBACK")
                                    in_transaction = False
                                    error_message = "You are not registered in the game."
                                else:
                                    live_items_json, current_faction, live_has_face_card = player_row
                                    live_items = json.loads(live_items_json) if live_items_json else {}

                                    if live_has_face_card:
                                        await conn.execute("ROLLBACK")
                                        in_transaction = False
                                        error_message = "Face card holders cannot change factions."
                                    elif live_items.get(item_name, 0) <= 0:
                                        await conn.execute("ROLLBACK")
                                        in_transaction = False
                                        error_message = f"You no longer have a **{item_name}**."
                                    elif current_faction == target_faction:
                                        await conn.execute("ROLLBACK")
                                        in_transaction = False
                                        error_message = "You are already in that faction."
                                    else:
                                        async with conn.execute("""
                                            SELECT member_count, member_cap
                                            FROM factions
                                            WHERE faction_name = ?
                                        """, (target_faction,)) as cursor:
                                            row = await cursor.fetchone()

                                        if not row:
                                            await conn.execute("ROLLBACK")
                                            in_transaction = False
                                            error_message = "That faction does not exist."
                                        else:
                                            count, cap = row
                                            if count >= cap:
                                                await conn.execute("ROLLBACK")
                                                in_transaction = False
                                                error_message = "That faction is currently full."
                                            else:
                                                # Consume from the live inventory read inside BEGIN IMMEDIATE.
                                                live_items[item_name] -= 1
                                                if live_items[item_name] <= 0:
                                                    del live_items[item_name]

                                                await conn.execute("""
                                                    UPDATE players
                                                    SET faction = ?, items = ?
                                                    WHERE player_id = ?
                                                """, (target_faction, json.dumps(live_items), interaction.user.id))

                                                await conn.execute("""
                                                    UPDATE factions SET member_count = member_count - 1
                                                    WHERE faction_name = ?
                                                """, (current_faction,))
                                                await conn.execute("""
                                                    UPDATE factions SET member_count = member_count + 1
                                                    WHERE faction_name = ?
                                                """, (target_faction,))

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
                                close_menu("item", interaction.user.id)
                                await fi.response.send_message(
                                    error_message,
                                    ephemeral=True
                                )
                                return

                            await interaction.user.remove_roles(
                                interaction.guild.get_role(FACTION_ROLES[current_faction])
                            )
                            await interaction.user.add_roles(
                                interaction.guild.get_role(FACTION_ROLES[target_faction])
                            )

                            await log_event(
                                bot=interaction.client,
                                title="Faction Transfer",
                                description=(
                                    f"{interaction.user} transferred from **{current_faction}** "
                                    f"to **{target_faction}**"
                                )
                            )

                            close_menu("item", interaction.user.id)

                            await fi.response.send_message(
                                f"You have joined **{target_faction}**.",
                                ephemeral=True
                            )

                    view = discord.ui.View()
                    view.add_item(FactionSelect())
                    await i.response.send_message(
                        "Choose a faction to transfer to:",
                        view=view,
                        ephemeral=True
                    )

                # =====================================================
                # FACTION SWAP TICKET
                # =====================================================
                elif item_name == "Faction Swap Ticket":

                    if has_face_card:
                        await i.response.send_message(
                            "Face card holders cannot swap factions.",
                            ephemeral=True
                        )
                        return

                    class SwapSelect(discord.ui.UserSelect):
                        async def callback(self, si: discord.Interaction):
                            target = self.values[0]

                            # Open new connection for this interaction
                            conn = await get_async_connection()

                            async with conn.execute("""
                                SELECT faction, items, has_face_card
                                FROM players
                                WHERE player_id = ?
                            """, (target.id,)) as cursor:
                                row = await cursor.fetchone()

                            if not row:
                                await conn.close()
                                close_menu("item", interaction.user.id)
                                await si.response.send_message(
                                    "Target is not in the game.",
                                    ephemeral=True
                                )
                                return

                            t_faction, t_items_json, t_has_face = row
                            t_items = json.loads(t_items_json) if t_items_json else {}

                            if t_has_face or t_items.get(item_name, 0) <= 0:
                                await conn.close()
                                close_menu("item", interaction.user.id)
                                await si.response.send_message(
                                    "Swap not possible.",
                                    ephemeral=True
                                )
                                return

                            # Close connection before showing UI
                            await conn.close()

                            class SwapView(discord.ui.View):
                                def __init__(self):
                                    super().__init__(timeout=180)

                                @discord.ui.button(label="Accept", style=discord.ButtonStyle.green)
                                async def accept(self, bi: discord.Interaction, _):
                                    if bi.user.id != target.id:
                                        return

                                    # Open new connection for accept action
                                    conn2 = await get_async_connection(isolation_level=None)
                                    in_transaction = False
                                    error_message = None
                                    sender_faction = None
                                    target_faction = None

                                    try:
                                        await conn2.execute("BEGIN IMMEDIATE")
                                        in_transaction = True

                                        if interaction.user.id == target.id:
                                            await conn2.execute("ROLLBACK")
                                            in_transaction = False
                                            error_message = "Swap not possible."
                                        else:
                                            async with conn2.execute("""
                                                SELECT faction, items, has_face_card
                                                FROM players
                                                WHERE player_id = ?
                                            """, (interaction.user.id,)) as cursor:
                                                sender_row = await cursor.fetchone()

                                            async with conn2.execute("""
                                                SELECT faction, items, has_face_card
                                                FROM players
                                                WHERE player_id = ?
                                            """, (target.id,)) as cursor:
                                                target_row = await cursor.fetchone()

                                            if not sender_row or not target_row:
                                                await conn2.execute("ROLLBACK")
                                                in_transaction = False
                                                error_message = "Swap not possible."
                                            else:
                                                sender_faction, s_items_json, s_has_face = sender_row
                                                target_faction, t_items_json, t_has_face = target_row
                                                s_items = json.loads(s_items_json) if s_items_json else {}
                                                t_items = json.loads(t_items_json) if t_items_json else {}

                                                if (
                                                    s_has_face
                                                    or t_has_face
                                                    or s_items.get(item_name, 0) <= 0
                                                    or t_items.get(item_name, 0) <= 0
                                                ):
                                                    await conn2.execute("ROLLBACK")
                                                    in_transaction = False
                                                    error_message = "Swap not possible."
                                                else:
                                                    s_items[item_name] -= 1
                                                    t_items[item_name] -= 1

                                                    if s_items[item_name] <= 0:
                                                        del s_items[item_name]
                                                    if t_items[item_name] <= 0:
                                                        del t_items[item_name]

                                                    await conn2.execute("""
                                                        UPDATE players SET faction=?, items=?
                                                        WHERE player_id=?
                                                    """, (target_faction, json.dumps(s_items), interaction.user.id))
                                                    await conn2.execute("""
                                                        UPDATE players SET faction=?, items=?
                                                        WHERE player_id=?
                                                    """, (sender_faction, json.dumps(t_items), target.id))

                                                    await conn2.execute("COMMIT")
                                                    in_transaction = False
                                    except Exception:
                                        if in_transaction:
                                            try:
                                                await conn2.execute("ROLLBACK")
                                            except sqlite3.Error:
                                                pass
                                        raise
                                    finally:
                                        await conn2.close()

                                    if error_message is not None:
                                        close_menu("item", interaction.user.id)
                                        await bi.response.edit_message(
                                            content=error_message,
                                            view=None
                                        )
                                        return

                                    await log_event(
                                        bot=interaction.client,
                                        title="Faction Swap",
                                        description=(
                                            f"{interaction.user} ↔ {target}\n"
                                            f"{sender_faction} ↔ {target_faction}"
                                        )
                                    )

                                    close_menu("item", interaction.user.id)

                                    await bi.response.edit_message(
                                        content="Faction swap completed.",
                                        view=None
                                    )

                                @discord.ui.button(label="Reject", style=discord.ButtonStyle.red)
                                async def reject(self, bi: discord.Interaction, _):
                                    close_menu("item", interaction.user.id)
                                    await bi.response.edit_message(
                                        content="Faction swap rejected.",
                                        view=None
                                    )

                            embed = discord.Embed(
                                title="Faction Swap Request",
                                description=(
                                    f"{target.mention}, do you accept swapping factions "
                                    f"with {interaction.user.mention}?"
                                ),
                                color=discord.Color.orange()
                            )

                            await si.response.send_message(
                                content=target.mention,
                                embed=embed,
                                view=SwapView()
                            )

                    view = discord.ui.View()
                    view.add_item(SwapSelect())
                    await i.response.send_message(
                        "Choose a player to swap factions with:",
                        view=view,
                        ephemeral=True
                    )

                # =====================================================
                # MONEY STEAL
                # =====================================================
                elif item_name == "Money Steal":

                    class StealSelect(discord.ui.UserSelect):
                        async def callback(self, si: discord.Interaction):
                            target = self.values[0]

                            # Open new connection for this interaction
                            conn = await get_async_connection(isolation_level=None)
                            in_transaction = False
                            error_message = None
                            stolen = 0

                            try:
                                await conn.execute("BEGIN IMMEDIATE")
                                in_transaction = True

                                async with conn.execute("""
                                    SELECT items
                                    FROM players
                                    WHERE player_id = ?
                                """, (interaction.user.id,)) as cursor:
                                    attacker_row = await cursor.fetchone()

                                async with conn.execute("""
                                    SELECT private_points
                                    FROM players
                                    WHERE player_id = ?
                                """, (target.id,)) as cursor:
                                    target_row = await cursor.fetchone()

                                if not attacker_row:
                                    await conn.execute("ROLLBACK")
                                    in_transaction = False
                                    error_message = "You are not registered in the game."
                                elif not target_row:
                                    await conn.execute("ROLLBACK")
                                    in_transaction = False
                                    error_message = "Invalid target."
                                else:
                                    live_items = json.loads(attacker_row[0]) if attacker_row[0] else {}
                                    if live_items.get(item_name, 0) <= 0:
                                        await conn.execute("ROLLBACK")
                                        in_transaction = False
                                        error_message = f"You no longer have a **{item_name}**."
                                    else:
                                        stolen = target_row[0] // 2

                                        async with conn.execute("""
                                            UPDATE players SET private_points = private_points - ?
                                            WHERE player_id = ? AND private_points >= ?
                                        """, (stolen, target.id, stolen)) as cursor:
                                            if cursor.rowcount == 0:
                                                await conn.execute("ROLLBACK")
                                                in_transaction = False
                                                error_message = "Steal failed due to a balance change."

                                        if error_message is None:
                                            await conn.execute("""
                                                UPDATE players SET private_points = private_points + ?
                                                WHERE player_id = ?
                                            """, (stolen, interaction.user.id))

                                            live_items[item_name] -= 1
                                            if live_items[item_name] <= 0:
                                                del live_items[item_name]

                                            await conn.execute("""
                                                UPDATE players SET items = ?
                                                WHERE player_id = ?
                                            """, (json.dumps(live_items), interaction.user.id))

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
                                close_menu("item", interaction.user.id)
                                await si.response.send_message(
                                    error_message,
                                    ephemeral=True
                                )
                                return

                            await log_event(
                                bot=interaction.client,
                                title="Money Steal",
                                description=(
                                    f"{interaction.user} stole **{stolen:,} PPts** from {target}"
                                )
                            )

                            try:
                                await target.send(
                                    f"A mysterious force stole **half your Private Points**. ({stolen:,} PPts)"
                                )
                            except:
                                pass

                            close_menu("item", interaction.user.id)

                            await si.response.send_message(
                                "Money successfully stolen.",
                                ephemeral=True
                            )

                    view = discord.ui.View()
                    view.add_item(StealSelect())
                    await i.response.send_message(
                        "Choose a target:",
                        view=view,
                        ephemeral=True
                    )

                # =====================================================
                # CONTRACT
                # =====================================================

                elif item_name == "Contract":

                    class ContractModal(discord.ui.Modal, title="Draft Contract"):
                        target_id = discord.ui.TextInput(label="Target Discord ID")
                        terms = discord.ui.TextInput(
                            label="Contract Terms",
                            style=discord.TextStyle.long
                        )

                        async def on_submit(self, mi: discord.Interaction):
                            target = mi.guild.get_member(int(self.target_id.value))
                            if not target:
                                close_menu("item", interaction.user.id)
                                await mi.response.send_message(
                                    "Invalid target.",
                                    ephemeral=True
                                )
                                return

                            class ContractView(discord.ui.View):
                                def __init__(self, terms_text: str):
                                    super().__init__(timeout=300)
                                    self.terms_text = terms_text

                                @discord.ui.button(
                                    label="Accept",
                                    style=discord.ButtonStyle.green
                                )
                                async def accept(self, bi: discord.Interaction, _):
                                    if bi.user.id != target.id:
                                        return

                                    # Open new connection for accept action
                                    conn = await get_async_connection()

                                    # consume item ONLY on accept
                                    items[item_name] -= 1
                                    if items[item_name] <= 0:
                                        del items[item_name]

                                    await conn.execute("""
                                        UPDATE players
                                        SET items = ?
                                        WHERE player_id = ?
                                    """, (
                                        json.dumps(items),
                                        interaction.user.id
                                    ))
                                    await conn.commit()
                                    await conn.close()

                                    await log_event(
                                        bot=interaction.client,
                                        title="Contract Accepted",
                                        description=(
                                            f"{interaction.user} ↔ {target}\n\n"
                                            f"**Terms:**\n{self.terms_text}"
                                        )
                                    )

                                    close_menu("item", interaction.user.id)

                                    await bi.response.edit_message(
                                        content="Contract accepted.",
                                        view=None
                                    )

                                @discord.ui.button(
                                    label="Reject",
                                    style=discord.ButtonStyle.red
                                )
                                async def reject(self, bi: discord.Interaction, _):
                                    close_menu("item", interaction.user.id)
                                    await bi.response.edit_message(
                                        content="Contract rejected.",
                                        view=None
                                    )

                            embed = discord.Embed(
                                title="📜 Contract Proposal",
                                description=self.terms.value,
                                color=discord.Color.gold()
                            )
                            embed.set_footer(
                                text=f"Proposed by {interaction.user}"
                            )

                            await mi.channel.send(
                                content=target.mention,
                                embed=embed,
                                view=ContractView(self.terms.value)
                            )

                            await mi.response.send_message(
                                "Contract sent.",
                                ephemeral=True
                            )

                    await i.response.send_modal(ContractModal())

                # =====================================================
                # PASSIVE ITEMS
                # =====================================================
                else:
                    await i.response.send_message(
                        f"**{item_name}** is a passive item.",
                        ephemeral=True
                    )
                    close_menu("item", interaction.user.id)

        view = discord.ui.View(timeout=180)
        view.add_item(ItemSelect())

        def on_view_timeout():
            close_menu("item", interaction.user.id)

        view.on_timeout = on_view_timeout

        await interaction.response.send_message(
            "Select an item to use:",
            view=view,
            ephemeral=True
        )

    # ===================== INROLE =====================

    @app_commands.command(
        name="inrole",
        description="Show all members who have a specific role"
    )
    @app_commands.describe(role="Role to list members from")
    async def inrole(
        self,
        interaction: discord.Interaction,
        role: discord.Role
    ):
        """List all members with a specific role"""

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        members = role.members

        if not members:
            await interaction.response.send_message(
                embed=discord.Embed(
                    title=f"📋 Members with role: {role.name}",
                    description="No members currently have this role.",
                    color=discord.Color.greyple()
                )
            )
            return

        member_list = "\n".join(
            f"- {member.mention} ({member.name})"
            for member in members
        )

        embed = discord.Embed(
            title=f"📋 Members with role: {role.name}",
            description=member_list,
            color=discord.Color.blurple()
        )

        embed.set_footer(
            text=f"Total members: {len(members)}"
        )

        await interaction.response.send_message(embed=embed)

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """This runs when the cog is loaded"""
        print("🎮 FOTE cog loaded successfully!")

async def setup(bot: commands.Bot):
    """
    Load the FOTECog into the bot
    
    Args:
        bot: The bot instance
    """
    await bot.add_cog(FOTECog(bot))