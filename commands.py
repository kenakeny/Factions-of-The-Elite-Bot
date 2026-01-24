import discord
from discord import app_commands
from discord.ext import commands
import json
from database import get_connection
from logger import log_event

# --------------------------------------------------
# CONFIG
# --------------------------------------------------

FACTION_JOIN_CHANNEL_ID = 1453308831831560395
FACTION_CHAT_CHANNEL_ID = 1456360082156687482
LEADERBOARD_CHANNEL_ID = 1456360198774980762 
FACTION_CATEGORY_ID = 1313405866980151306  

FACTION_ROLES = {
    "Ayanokoji": 1453307346733371442,
    "Suzune": 1453307379591413791,
    "Honami": 1453307447698526353,
    "Ryuuen": 1453307416673390652,
}

ACE_IMAGE = "https://cdn.discordapp.com/attachments/1455877331976716452/1455895991147298989/IMG_20251231_174018.png"

FACE_CARD_IMAGES = {
    "Queen of Spades": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895992439279657/queen_of_spades2.png",
    "Queen of Diamonds": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895992787275888/queen_of_diamonds2.png",
    "Queen of Hearts": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895993101844522/queen_of_hearts2.png",
    "Queen of Clubs": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895993739382960/queen_of_clubs2.png",

    "King of Hearts": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895993395580950/king_of_hearts2.png",
    "King of Spades": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895994041368772/king_of_spades2.png",
    "King of Clubs": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895999892688960/king_of_clubs2.png",
    "King of Diamonds": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895999456350301/king_of_diamonds2.png",

    "Jack of Hearts": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895991487172824/jack_of_hearts2.png",
    "Jack of Diamonds": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895991814197268/jack_of_diamonds2.png",
    "Jack of Clubs": "https://cdn.discordapp.com/attachments/1455877331976716452/1455895992128766053/jack_of_clubs2.png",
    "Jack of Spades": "https://cdn.discordapp.com/attachments/1455877331976716452/1455896000538607730/jack_of_spades2.png",
}

FACTION_ICONS = {
    "Honami": "https://cdn.discordapp.com/attachments/1455877331976716452/1459543713700253747/1000418357.jpg?ex=6963a982&is=69625802&hm=f27a1276e5acfc319ccb59b365617a450f20cb2ef5ab99d337f646ad3cabc99d&",
    "Ayanokoji": "https://media.discordapp.net/attachments/1455877331976716452/1455877379703439545/IMG_20251231_162404.jpg",
    "Ryuuen": "https://cdn.discordapp.com/attachments/1455877331976716452/1455877373642805342/IMG_20251231_162006.jpg",
    "Suzune": "https://cdn.discordapp.com/attachments/1455877331976716452/1455877387698049066/1000417489.jpg"
}

ACTIVE_ITEM_MENUS: set[int] = set()

def acquire_item_menu(user_id: int) -> bool:
    if user_id in ACTIVE_ITEM_MENUS:
        return False
    ACTIVE_ITEM_MENUS.add(user_id)
    return True

def release_item_menu(user_id: int):
    ACTIVE_ITEM_MENUS.discard(user_id)

# --------------------------------------------------
# CARDS & ITEMS
# --------------------------------------------------

# -------- ACE --------
ACE_ITEM = "Ace"   

# -------- FACE CARDS --------
FACE_CARDS = [
    "King of Diamonds", "Queen of Diamonds", "Jack of Diamonds",
    "King of Clubs", "Queen of Clubs", "Jack of Clubs",
    "King of Hearts", "Queen of Hearts", "Jack of Hearts",
    "King of Spades", "Queen of Spades", "Jack of Spades",
]

# -------- SHOP ITEMS (NON-CARD ITEMS ONLY) --------
SHOP_ITEMS = [
    "Faction Transfer Ticket",
    "Faction Swap Ticket",
    "Money Steal",
    "Contract",
    "Forced Participation",
    "Game Reveal",
    "Game Manipulate",
    "Hired Guns",
]

# -------- ALL ITEMS (FOR DEBUG / ADMIN) --------
ALL_ITEMS = [ACE_ITEM] + FACE_CARDS + SHOP_ITEMS

# --------------------------------------------------
# CATEGORY CHECK
# --------------------------------------------------

def in_faction_category(interaction: discord.Interaction) -> bool:
    channel = interaction.channel
    return (
        channel is not None
        and channel.category_id == FACTION_CATEGORY_ID
    )

# --------------------------------------------------
# UI
# --------------------------------------------------

class ProfileView(discord.ui.View):
    def __init__(self, embeds: list[discord.Embed], user_id: int):
        super().__init__(timeout=120)
        self.embeds = embeds
        self.index = 0
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = (self.index - 1) % len(self.embeds)
        await interaction.response.edit_message(embed=self.embeds[self.index], view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def forward(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = (self.index + 1) % len(self.embeds)
        await interaction.response.edit_message(embed=self.embeds[self.index], view=self)

# --------------------------------------------------
# MAIN COG
# --------------------------------------------------

class GameCommands(commands.Cog):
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

        conn = get_connection()
        cursor = conn.cursor()

        # Check if player already exists
        cursor.execute(
            "SELECT 1 FROM players WHERE player_id = ?",
            (member.id,)
        )
        if cursor.fetchone():
            conn.close()
            await interaction.response.send_message(
                "You already belong to a faction.",
                ephemeral=True
            )
            return

        # Check faction capacity
        cursor.execute("""
            SELECT member_count, member_cap
            FROM factions
            WHERE faction_name = ?
        """, (faction.value,))
        row = cursor.fetchone()

        if not row or row[0] >= row[1]:
            conn.close()
            await interaction.response.send_message(
                "That faction is full or unavailable.",
                ephemeral=True
            )
            return

        # Insert new player (FIXED SCHEMA)
        cursor.execute("""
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
        cursor.execute("""
            UPDATE factions
            SET member_count = member_count + 1
            WHERE faction_name = ?
        """, (faction.value,))

        conn.commit()
        conn.close()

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

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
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

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT username, faction, private_points, items,
                   face_card, has_face_card, ace_cards
            FROM players
            WHERE player_id = ?
        """, (target.id,))
        row = cursor.fetchone()
        conn.close()

        if not row:
            await interaction.response.send_message(
                "That player is not in any faction.",
                ephemeral=True
            )
            return

        username, faction, ppts, items_json, face_card, has_face_card, ace_cards = row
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
        
        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return
        
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT private_points FROM players WHERE player_id = ?",
            (interaction.user.id,)
        )
        sender = cursor.fetchone()

        cursor.execute(
            "SELECT private_points FROM players WHERE player_id = ?",
            (member.id,)
        )
        receiver = cursor.fetchone()

        if not sender or not receiver:
            conn.close()
            await interaction.response.send_message(
                "Both players must be registered.",
                ephemeral=True
            )
            return

        if sender[0] < amount:
            conn.close()
            await interaction.response.send_message(
                "You do not have enough PPts.",
                ephemeral=True
            )
            return

        received = int(amount * 0.9)

        cursor.execute(
            "UPDATE players SET private_points = private_points - ? WHERE player_id = ?",
            (amount, interaction.user.id)
        )
        cursor.execute(
            "UPDATE players SET private_points = private_points + ? WHERE player_id = ?",
            (received, member.id)
        )

        conn.commit()
        conn.close()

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

    # ===================== INJECT =====================

    @app_commands.command(name="inject", description="Add or remove PPts")
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    async def inject(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        action: app_commands.Choice[str],
        amount: int
    ):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        # -------- AMOUNT CHECK --------
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "add" else -amount
        verb = "Added" if action.value == "add" else "Removed"

        conn = get_connection()
        cursor = conn.cursor()

        # -------- PLAYER EXISTS CHECK --------
        cursor.execute(
            "SELECT 1 FROM players WHERE player_id = ?",
            (member.id,)
        )
        exists = cursor.fetchone()

        if not exists:
            conn.close()
            await interaction.response.send_message(
                "That player is **not in any faction**.",
                ephemeral=True
            )
            return

        # -------- UPDATE POINTS --------
        cursor.execute(
            "UPDATE players SET private_points = private_points + ? WHERE player_id = ?",
            (sign, member.id)
        )

        conn.commit()
        conn.close()

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🛠️ PPts Inject",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {member.mention}\n"
                f"**Action:** {verb}\n"
                f"**Amount:** {amount:,} PPts"
            ),
            color=discord.Color.purple()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{amount:,} PPts** for {member.mention}.",
                color=discord.Color.purple()
            )
        )

    # ===================== ALLOCATE =====================

    @app_commands.command(name="allocate", description="Add or remove FPts")
    @app_commands.choices(
        faction=[app_commands.Choice(name=k, value=k) for k in FACTION_ROLES],
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ]
    )
    async def allocate(
        self,
        interaction: discord.Interaction,
        faction: app_commands.Choice[str],
        action: app_commands.Choice[str],
        amount: int
    ):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        # -------- AMOUNT CHECK --------
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "add" else -amount
        verb = "Added" if action.value == "add" else "Removed"

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "UPDATE factions SET faction_points = faction_points + ? WHERE faction_name = ?",
            (sign, faction.value)
        )

        conn.commit()
        conn.close()

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🏦 FPts Allocation",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Faction:** **{faction.value}**\n"
                f"**Action:** {verb}\n"
                f"**Amount:** {amount:,} FPts"
            ),
            color=discord.Color.teal()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{amount:,} FPts** for **{faction.value}**.",
                color=discord.Color.teal()
            )
        )

    # ===================== DEBUG =====================

    @app_commands.command(
        name="debug",
        description="Add or remove cards/items (Admin)"
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ],
        item=[app_commands.Choice(name=i, value=i) for i in ALL_ITEMS]
    )
    async def debug(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        action: app_commands.Choice[str],
        item: app_commands.Choice[str]
    ):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction, items, ace_cards, face_card, has_face_card
            FROM players
            WHERE player_id = ?
        """, (member.id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "Player not found in database.",
                ephemeral=True
            )
            return

        faction, items_json, ace_cards, face_card, has_face_card = row
        items = json.loads(items_json) if items_json else {}

        faction_delta = 0

        # ===================== ACE CARD =====================
        if item.value == ACE_ITEM:
            if action.value == "add":
                ace_cards += 1
            else:
                ace_cards = max(0, ace_cards - 1)

        # ===================== FACE CARD =====================
        elif item.value in FACE_CARDS:
            if action.value == "add":
                if has_face_card == 0:
                    has_face_card = 1
                    faction_delta = 1
                face_card = item.value
            else:
                if has_face_card == 1:
                    has_face_card = 0
                    faction_delta = -1
                face_card = None

        # ===================== NORMAL ITEMS =====================
        else:
            current_qty = items.get(item.value, 0)

            if action.value == "add":
                items[item.value] = current_qty + 1
            else:
                if current_qty <= 1:
                    items.pop(item.value, None)
                else:
                    items[item.value] = current_qty - 1

        # -------- UPDATE PLAYER --------
        cursor.execute("""
            UPDATE players
            SET items = ?, ace_cards = ?, face_card = ?, has_face_card = ?
            WHERE player_id = ?
        """, (
            json.dumps(items),
            ace_cards,
            face_card,
            has_face_card,
            member.id
        ))

        # -------- UPDATE FACTION FACE CARD COUNT --------
        if faction_delta != 0:
            cursor.execute("""
                UPDATE factions
                SET face_card_count = face_card_count + ?
                WHERE faction_name = ?
            """, (faction_delta, faction))

        conn.commit()
        conn.close()

        verb = "Added" if action.value == "add" else "Removed"

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🧪 Debug Action",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {member.mention}\n"
                f"**Action:** {verb}\n"
                f"**Item:** {item.value}"
            ),
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{item.value}** for {member.mention}.",
                color=discord.Color.red()
            ),
            ephemeral=True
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
        
        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        challenger = interaction.user

        conn = get_connection()
        cursor = conn.cursor()

        # ---- CHECK CHALLENGER ----
        cursor.execute("""
            SELECT ace_cards, has_face_card
            FROM players
            WHERE player_id = ?
        """, (challenger.id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "You are not registered in any faction.",
                ephemeral=True
            )
            return

        ace_cards, has_face_card = row

        # ❌ FACE CARD HOLDERS CANNOT CHALLENGE
        if has_face_card == 1:
            conn.close()
            await interaction.response.send_message(
                "Face Card holders **cannot challenge other Face Cards**.",
                ephemeral=True
            )
            return

        if ace_cards <= 0:
            conn.close()
            await interaction.response.send_message(
                "You need at least **1 Ace Card** to issue a challenge.",
                ephemeral=True
            )
            return

        # ---- FIND FACE CARD HOLDER ----
        cursor.execute("""
            SELECT player_id
            FROM players
            WHERE face_card = ?
              AND has_face_card = 1
        """, (face_card.value,))
        target = cursor.fetchone()

        if not target:
            conn.close()
            await interaction.response.send_message(
                "No player currently holds that Face Card.",
                ephemeral=True
            )
            return

        target_id = target[0]

        # ---- CONSUME ACE ----
        cursor.execute("""
            UPDATE players
            SET ace_cards = ace_cards - 1
            WHERE player_id = ?
        """, (challenger.id,))

        conn.commit()
        conn.close()

        guild = interaction.guild
        target_member = guild.get_member(target_id)
        channel = guild.get_channel(FACTION_CHAT_CHANNEL_ID)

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

        # ---------------- KICK ----------------

    @app_commands.command(
        name="kick",
        description="Remove a player from their faction (member or user ID)"
    )
    @app_commands.describe(
        member="Kick a current server member",
        user_id="Kick by Discord user ID (use if user already left)"
    )
    async def kick(
        self,
        interaction: discord.Interaction,
        member: discord.Member | None = None,
        user_id: str | None = None
    ):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        # -------- INPUT VALIDATION --------
        if member is None and user_id is None:
            await interaction.response.send_message(
                "You must provide **either a member or a user ID**.",
                ephemeral=True
            )
            return

        if member is not None and user_id is not None:
            await interaction.response.send_message(
                "Provide **only one**: member **or** user ID, not both.",
                ephemeral=True
            )
            return

        # -------- RESOLVE TARGET ID --------
        if member:
            target_id = member.id
            target_label = member.mention
        else:
            if not user_id.isdigit():
                await interaction.response.send_message(
                    "Discord user ID must contain **only numbers**.",
                    ephemeral=True
                )
                return

            target_id = int(user_id)
            target_label = f"`{user_id}`"

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT faction FROM players WHERE player_id = ?",
            (target_id,)
        )
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "That player is not in any faction.",
                ephemeral=True
            )
            return

        faction = row[0]

        # -------- DELETE PLAYER --------
        cursor.execute(
            "DELETE FROM players WHERE player_id = ?",
            (target_id,)
        )

        cursor.execute("""
            UPDATE factions
            SET member_count = member_count - 1
            WHERE faction_name = ?
        """, (faction,))

        conn.commit()
        conn.close()

        # -------- REMOVE ROLE IF MEMBER EXISTS --------
        if member:
            role_id = FACTION_ROLES.get(faction)
            if role_id:
                role = interaction.guild.get_role(role_id)
                if role:
                    await member.remove_roles(role)

        # -------- RESPONSE --------
        embed = discord.Embed(
            description=f"{target_label} was kicked from **{faction}**.",
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    # ---------------- MONTHLY ----------------

    @app_commands.command(
        name="monthly",
        description="Distribute monthly income to all factions"
    )
    async def monthly(self, interaction: discord.Interaction):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction_name, faction_points, income_multiplier
            FROM factions
        """)
        factions = cursor.fetchall()

        embed = discord.Embed(
            title="📅 Monthly Income Distributed",
            color=discord.Color.gold()
        )

        for faction_name, fpts, faction_multiplier in factions:

            base_income = fpts * 100
            faction_multiplier = faction_multiplier if faction_multiplier else 1

            # -------- FETCH PLAYERS --------
            cursor.execute("""
                SELECT player_id, has_face_card
                FROM players
                WHERE faction = ?
            """, (faction_name,))
            players = cursor.fetchall()

            normal_count = 0
            face_count = 0

            for player_id, has_face_card in players:

                if has_face_card:
                    face_count += 1
                    personal_multiplier = 1.5
                else:
                    normal_count += 1
                    personal_multiplier = 1

                final_income = int(
                    base_income * faction_multiplier * personal_multiplier
                )

                cursor.execute("""
                    UPDATE players
                    SET private_points = private_points + ?
                    WHERE player_id = ?
                """, (final_income, player_id))

            # -------- CALCULATE DISPLAY VALUES --------
            normal_income = int(base_income * faction_multiplier)
            face_income = int(base_income * faction_multiplier * 1.5)

            lines = []

            if normal_count > 0:
                lines.append(
                    f"• **{normal_count} members** received **{normal_income:,} PPts**"
                )

            if face_count > 0:
                lines.append(
                    f"• **{face_count} face-card holders** received **{face_income:,} PPts**"
                )

            if faction_multiplier != 1:
                lines.append(
                    f"• Faction bonus applied: **{faction_multiplier}×**"
                )

            embed.add_field(
                name=faction_name,
                value="\n".join(lines),
                inline=False
            )

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            embed=embed
        )
        
    # ---------------- EMBED ----------------

    @app_commands.command(
        name="embed",
        description="Send a custom embed message"
    )
    async def embed_cmd(
        self,
        interaction: discord.Interaction,
        message: str
    ):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            description=message,
            color=discord.Color.blurple()
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=False
        )

    # ===================== CAP =====================

    @app_commands.command(name="cap", description="Increase or decrease faction member cap")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Increase", value="increase"),
            app_commands.Choice(name="Decrease", value="decrease"),
        ],
        faction=[app_commands.Choice(name=k, value=k) for k in FACTION_ROLES.keys()]
    )
    async def cap(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        faction: app_commands.Choice[str],
        amount: int
    ):

        # -------- PERMISSION CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be a positive number.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "increase" else -amount

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE factions
            SET member_cap = MAX(member_cap + ?, 0)
            WHERE faction_name = ?
        """, (sign, faction.value))

        conn.commit()
        conn.close()

        verb = "Increased" if action.value == "increase" else "Decreased"

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{faction.value}** cap by **{amount}**.",
                color=discord.Color.teal()
            ),
            ephemeral=True
        )

        # ===================== ITEM =====================

    @app_commands.command(name="item", description="Use one of your items")
    async def item(self, interaction: discord.Interaction):

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
                ephemeral=True
            )
            return

        # -------- ACTIVE MENU CHECK --------
        if not acquire_item_menu(interaction.user.id):
            await interaction.response.send_message(
                "❌ You already have an item menu open.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT items, faction, has_face_card
            FROM players
            WHERE player_id = ?
        """, (interaction.user.id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            release_item_menu(interaction.user.id)
            await interaction.response.send_message(
                "You are not registered in the game.",
                ephemeral=True
            )
            return

        items_json, faction, has_face_card = row
        items = json.loads(items_json) if items_json else {}

        if not items:
            conn.close()
            release_item_menu(interaction.user.id)
            await interaction.response.send_message(
                "You have no usable items.",
                ephemeral=True
            )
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
                        release_item_menu(interaction.user.id)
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

                            cursor.execute("""
                                SELECT member_count, member_cap
                                FROM factions
                                WHERE faction_name = ?
                            """, (target_faction,))
                            count, cap = cursor.fetchone()

                            if count >= cap:
                                await fi.response.send_message(
                                    "That faction is currently full.",
                                    ephemeral=True
                                )
                                release_item_menu(interaction.user.id)
                                return

                            items[item_name] -= 1
                            if items[item_name] <= 0:
                                del items[item_name]

                            cursor.execute("""
                                UPDATE players
                                SET faction = ?, items = ?
                                WHERE player_id = ?
                            """, (target_faction, json.dumps(items), interaction.user.id))

                            cursor.execute("""
                                UPDATE factions SET member_count = member_count - 1
                                WHERE faction_name = ?
                            """, (faction,))
                            cursor.execute("""
                                UPDATE factions SET member_count = member_count + 1
                                WHERE faction_name = ?
                            """, (target_faction,))

                            conn.commit()

                            await interaction.user.remove_roles(
                                interaction.guild.get_role(FACTION_ROLES[faction])
                            )
                            await interaction.user.add_roles(
                                interaction.guild.get_role(FACTION_ROLES[target_faction])
                            )

                            await log_event(
                                bot=interaction.client,
                                title="Faction Transfer",
                                description=(
                                    f"{interaction.user} transferred from **{faction}** "
                                    f"to **{target_faction}**"
                                )
                            )

                            await fi.response.send_message(
                                f"You have joined **{target_faction}**.",
                                ephemeral=True
                            )

                            release_item_menu(interaction.user.id)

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
                        release_item_menu(interaction.user.id)
                        return

                    class SwapSelect(discord.ui.UserSelect):
                        async def callback(self, si: discord.Interaction):
                            target = self.values[0]

                            cursor.execute("""
                                SELECT faction, items, has_face_card
                                FROM players
                                WHERE player_id = ?
                            """, (target.id,))
                            row = cursor.fetchone()

                            if not row:
                                await si.response.send_message(
                                    "Target is not in the game.",
                                    ephemeral=True
                                )
                                release_item_menu(interaction.user.id)
                                return

                            t_faction, t_items_json, t_has_face = row
                            t_items = json.loads(t_items_json) if t_items_json else {}

                            if t_has_face or t_items.get(item_name, 0) <= 0:
                                await si.response.send_message(
                                    "Swap not possible.",
                                    ephemeral=True
                                )
                                release_item_menu(interaction.user.id)
                                return

                            class SwapView(discord.ui.View):
                                def __init__(self):
                                    super().__init__(timeout=180)

                                @discord.ui.button(label="Accept", style=discord.ButtonStyle.green)
                                async def accept(self, bi: discord.Interaction, _):
                                    if bi.user.id != target.id:
                                        return

                                    items[item_name] -= 1
                                    t_items[item_name] -= 1

                                    if items[item_name] <= 0:
                                        del items[item_name]
                                    if t_items[item_name] <= 0:
                                        del t_items[item_name]

                                    cursor.execute("""
                                        UPDATE players SET faction=?, items=?
                                        WHERE player_id=?
                                    """, (t_faction, json.dumps(items), interaction.user.id))
                                    cursor.execute("""
                                        UPDATE players SET faction=?, items=?
                                        WHERE player_id=?
                                    """, (faction, json.dumps(t_items), target.id))

                                    conn.commit()

                                    await log_event(
                                        bot=interaction.client,
                                        title="Faction Swap",
                                        description=(
                                            f"{interaction.user} ↔ {target}\n"
                                            f"{faction} ↔ {t_faction}"
                                        )
                                    )

                                    await bi.response.edit_message(
                                        content="Faction swap completed.",
                                        view=None
                                    )

                                    release_item_menu(interaction.user.id)

                                @discord.ui.button(label="Reject", style=discord.ButtonStyle.red)
                                async def reject(self, bi: discord.Interaction, _):
                                    await bi.response.edit_message(
                                        content="Faction swap rejected.",
                                        view=None
                                    )
                                    release_item_menu(interaction.user.id)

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

                            cursor.execute("""
                                SELECT private_points
                                FROM players
                                WHERE player_id = ?
                            """, (target.id,))
                            row = cursor.fetchone()

                            if not row:
                                await si.response.send_message(
                                    "Invalid target.",
                                    ephemeral=True
                                )
                                release_item_menu(interaction.user.id)
                                return

                            stolen = row[0] // 2

                            cursor.execute("""
                                UPDATE players SET private_points = private_points - ?
                                WHERE player_id = ?
                            """, (stolen, target.id))
                            cursor.execute("""
                                UPDATE players SET private_points = private_points + ?
                                WHERE player_id = ?
                            """, (stolen, interaction.user.id))

                            items[item_name] -= 1
                            if items[item_name] <= 0:
                                del items[item_name]

                            cursor.execute("""
                                UPDATE players SET items = ?
                                WHERE player_id = ?
                            """, (json.dumps(items), interaction.user.id))

                            conn.commit()

                            await log_event(
                                bot=interaction.client,
                                title="Money Steal",
                                description=(
                                    f"{interaction.user} stole **{stolen:,} PPts** from {target}"
                                )
                            )

                            try:
                                await target.send(
                                    "A mysterious force stole **half your Private Points**."
                                )
                            except:
                                pass

                            await si.response.send_message(
                                "Money successfully stolen.",
                                ephemeral=True
                            )

                            release_item_menu(interaction.user.id)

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
                                await mi.response.send_message(
                                    "Invalid target.",
                                    ephemeral=True
                                )
                                release_item_menu(interaction.user.id)
                                return

                            class ContractView(discord.ui.View):
                                def __init__(self, terms_text: str):
                                    super().__init__(timeout=300)
                                    self.terms_text = terms_text

                                @discord.ui.button(label="Accept", style=discord.ButtonStyle.green)
                                async def accept(self, bi: discord.Interaction, _):
                                    if bi.user.id != target.id:
                                        return

                                    items[item_name] -= 1
                                    if items[item_name] <= 0:
                                        del items[item_name]

                                    cursor.execute("""
                                        UPDATE players
                                        SET items = ?
                                        WHERE player_id = ?
                                    """, (
                                        json.dumps(items),
                                        interaction.user.id
                                    ))
                                    conn.commit()

                                    await log_event(
                                        bot=interaction.client,
                                        title="Contract Accepted",
                                        description=(
                                            f"{interaction.user} ↔ {target}\n\n"
                                            f"**Terms:**\n{self.terms_text}"
                                        )
                                    )

                                    await bi.response.edit_message(
                                        content="Contract accepted.",
                                        view=None
                                    )

                                    release_item_menu(interaction.user.id)

                                @discord.ui.button(label="Reject", style=discord.ButtonStyle.red)
                                async def reject(self, bi: discord.Interaction, _):
                                    await bi.response.edit_message(
                                        content="Contract rejected.",
                                        view=None
                                    )
                                    release_item_menu(interaction.user.id)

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
                    release_item_menu(interaction.user.id)

        view = discord.ui.View(timeout=180)
        view.add_item(ItemSelect())

        async def on_timeout():
            release_item_menu(interaction.user.id)

        view.on_timeout = on_timeout

        await interaction.response.send_message(
            "Select an item to use:",
            view=view,
            ephemeral=True
        )


    # ===================== LEADERBOARD =====================

    @app_commands.command(
        name="leaderboard",
        description="Show faction rankings by FPts"
    )
    async def leaderboard(self, interaction: discord.Interaction):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You must be an **Administrator** to use this command.",
                ephemeral=True
            )
            return

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != LEADERBOARD_CHANNEL_ID:
            await interaction.response.send_message(
                "This command can only be used in the **leaderboard channel**.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction_name, faction_points
            FROM factions
            ORDER BY faction_points DESC
        """)
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            await interaction.response.send_message(
                "No faction data available.",
                ephemeral=True
            )
            return

        # -------- BUILD TABLE --------
        lines = []
        lines.append("+---+--------------+-----------+\n")
        lines.append("| # | Faction      | FPts      |\n")
        lines.append("+---+--------------+-----------+\n")

        for idx, (name, fpts) in enumerate(rows, start=1):
            lines.append(
                f"| {idx:<1} | {name:<12} | {fpts:<9,} |\n"
            )
            lines.append("+---+--------------+-----------+\n")

        table = "".join(lines)

        embed = discord.Embed(
            title="🏆 Faction Leaderboard",
            description=f"```prolog\n{table}```",
            color=discord.Color.gold()
        )

        await interaction.response.send_message(embed=embed)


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

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                "This command can only be used inside faction channels.",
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

# --------------------------------------------------
# SETUP
# --------------------------------------------------

async def setup(bot: commands.Bot):
    await bot.add_cog(GameCommands(bot))