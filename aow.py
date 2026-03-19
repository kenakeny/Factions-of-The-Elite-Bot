import discord
from discord.ext import commands
from discord import app_commands
import time
import asyncio
import random

from database import get_connection, get_async_connection

# ================= CONFIG =================

AOW_LOG_CHANNEL_ID = 1456360145176232151  
AGENDA_CHANNEL_ID = 1484270328791175240   


# ================= COG =================

class AOW(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.agenda_active = False
        self.agenda_end_time = 0
        self.current_agenda = None
        self.policy_chosen = {}

    async def cog_load(self):
        self.bot.loop.create_task(self.election_watcher())

    # ================= SETUP ================= 

    @app_commands.command(name="aow_setup", description="Setup Art of War Exam")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction):

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='aow_players'
        """)
        if cursor.fetchone():
            conn.close()
            return await interaction.response.send_message(
                "❌ AOW setup already done.",
                ephemeral=True
            )

        # ---- PLAYERS TABLE ----
        cursor.execute("""
            CREATE TABLE aow_players (
                player_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                faction TEXT NOT NULL,
                status TEXT DEFAULT 'citizen',
                ip INTEGER DEFAULT 10,
                voted INTEGER DEFAULT 0,
                hp INTEGER
            )
        """)

        cursor.execute("""
            INSERT INTO aow_players
            SELECT player_id, username, faction, 'citizen', 10, 0, NULL
            FROM players
        """)

        # ---- POOL TABLE ----
        cursor.execute("""
            CREATE TABLE aow_pool (
                faction TEXT PRIMARY KEY,
                leader_id INTEGER,
                leader_username TEXT,
                war_pool INTEGER DEFAULT 0
            )
        """)

        # Initialize 4 factions
        factions = ["honami", "ayanokoji", "ryuuen", "suzune"]

        for f in factions:
            cursor.execute("""
                INSERT INTO aow_pool (faction, leader_id, leader_username, war_pool)
                VALUES (?, NULL, NULL, 0)
            """, (f,))

        # ---- ELECTION TABLE ----
        cursor.execute("""
            CREATE TABLE aow_election (
                active INTEGER,
                end_time INTEGER
            )
        """)

        cursor.execute("INSERT INTO aow_election VALUES (0, 0)")

        # ---- VOTES TABLE ----
        cursor.execute("""
            CREATE TABLE aow_votes (
                voter_id INTEGER,
                faction TEXT,
                leader_id INTEGER,
                general_id INTEGER,
                diplomat_id INTEGER
            )
        """)

        conn.commit()
        conn.close()

        embed = discord.Embed(
            title="Art of War Setup Complete",
            description="All players initialized as **Citizens with 10 IP**.\nFaction War Pools have been initialized.",
            color=discord.Color.green()
        )

        await interaction.response.send_message(embed=embed)

    # ================= ELECTION =================

    @app_commands.command(name="aow_election", description="Start election")
    @app_commands.checks.has_permissions(administrator=True)
    async def election(self, interaction: discord.Interaction):

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT active, end_time FROM aow_election")
        active, end_time = cursor.fetchone()

        now = int(time.time())

        if active == 1 and now < end_time:
            conn.close()
            return await interaction.response.send_message(
                "❌ Election already active.",
                ephemeral=True
            )

        end_time = now + 86400

        cursor.execute("DELETE FROM aow_votes")
        cursor.execute("UPDATE aow_players SET voted = 0")

        cursor.execute("""
            UPDATE aow_election
            SET active = 1, end_time = ?
        """, (end_time,))

        conn.commit()
        conn.close()

        embed = discord.Embed(
            title="AOW Elections Started",
            description="Voting is open for **24 hours**.\nUse `/aow_vote` in your Faction.",
            color=discord.Color.blurple()
        )

        await interaction.response.send_message(embed=embed)

    # ================= AUTO WATCHER =================

    async def election_watcher(self):
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            conn = get_connection()
            cursor = conn.cursor()

            try:
                cursor.execute("SELECT active, end_time FROM aow_election")
                data = cursor.fetchone()
            except Exception:
                conn.close()
                await asyncio.sleep(30)
                continue

            if data:
                active, end_time = data
                now = int(time.time())

                if active == 1 and now >= end_time:
                    await self.resolve_election_auto()

            conn.close()
            await asyncio.sleep(30)

    # ================= RESOLVE =================

    async def resolve_election_auto(self):

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT active FROM aow_election")
        active = cursor.fetchone()[0]

        if active == 0:
            conn.close()
            return

        # ✅ UPDATED WINNER FUNCTION WITH TIE BREAK
        def winner(rows, index):
            counts = {}
            for r in rows:
                uid = r[index]
                counts[uid] = counts.get(uid, 0) + 1

            if not counts:
                return None

            max_votes = max(counts.values())
            top_candidates = [uid for uid, v in counts.items() if v == max_votes]

            return random.choice(top_candidates)

        embed = discord.Embed(title="Election Results", color=discord.Color.gold())

        cursor.execute("SELECT DISTINCT faction FROM aow_players")
        factions = [f[0] for f in cursor.fetchall()]

        for faction in factions:

            cursor.execute("""
                SELECT leader_id, general_id, diplomat_id
                FROM aow_votes WHERE faction = ?
            """, (faction,))
            rows = cursor.fetchall()

            leader = winner(rows, 0)
            general = winner(rows, 1)
            diplomat = winner(rows, 2)

            for role, uid in {
                "leader": leader,
                "general": general,
                "diplomat": diplomat
            }.items():
                if uid:
                    cursor.execute("""
                        UPDATE aow_players
                        SET status = ?, hp = 300
                        WHERE player_id = ?
                    """, (role, uid))

            # ✅ Assign leader to pool
            if leader:
                cursor.execute("""
                    SELECT username FROM aow_players WHERE player_id = ?
                """, (leader,))
                username = cursor.fetchone()[0]

                cursor.execute("""
                    UPDATE aow_pool
                    SET leader_id = ?, leader_username = ?
                    WHERE faction = ?
                """, (leader, username, faction))

            def m(u): return f"<@{u}>" if u else "None"

            embed.add_field(
                name=faction,
                value=f"Leader: {m(leader)}\nGeneral: {m(general)}\nDiplomat: {m(diplomat)}",
                inline=False
            )

        cursor.execute("UPDATE aow_election SET active = 0")

        conn.commit()
        conn.close()

        # 🔥 Reliable channel fetch
        try:
            log_channel = self.bot.get_channel(AOW_LOG_CHANNEL_ID)
            if not log_channel:
                log_channel = await self.bot.fetch_channel(AOW_LOG_CHANNEL_ID)

            await log_channel.send(embed=embed)

        except Exception as e:
            print("LOG CHANNEL ERROR:", e)

    # ================= VOTE =================

    @app_commands.command(name="aow_vote", description="Vote for all special roles")
    async def vote(
        self,
        interaction: discord.Interaction,
        leader: discord.Member,
        general: discord.Member,
        diplomat: discord.Member
    ):

        conn = await get_async_connection()
        cursor = await conn.cursor()

        # ---- check election ----
        await cursor.execute("SELECT active, end_time FROM aow_election")
        data = await cursor.fetchone()

        if not data:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Election not initialized.",
                ephemeral=True
            )

        active, end_time = data
        now = int(time.time())

        if active == 0 or now >= end_time:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Voting has ended.",
                ephemeral=True
            )

        # ---- duplicate role check ----
        if len({leader.id, general.id, diplomat.id}) < 3:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Cannot vote same person for multiple roles.",
                ephemeral=True
            )

        # ---- fetch voter ----
        await cursor.execute("""
            SELECT faction, voted FROM aow_players WHERE player_id = ?
        """, (interaction.user.id,))
        voter = await cursor.fetchone()

        if not voter:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Not in AOW.",
                ephemeral=True
            )

        faction, voted = voter
        faction_key = faction.lower()

        # ---- prevent double voting (race safe) ----
        if voted == 1:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Already voted.",
                ephemeral=True
            )

        # ---- channel check ----
        await cursor.execute("""
            SELECT channel_id FROM factions WHERE faction_name = ?
        """, (faction,))
        faction_channel = await cursor.fetchone()

        if not faction_channel or interaction.channel.id != faction_channel[0]:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Vote in your Faction channel only.",
                ephemeral=True
            )

        # ---- validate targets belong to same faction ----
        for member in [leader, general, diplomat]:
            await cursor.execute("""
                SELECT faction FROM aow_players WHERE player_id = ?
            """, (member.id,))
            result = await cursor.fetchone()

            if not result or result[0].lower() != faction_key:
                await conn.close()
                return await interaction.response.send_message(
                    "❌ You can only vote for members within your own Faction.",
                    ephemeral=True
                )

        # ---- atomic vote lock ----
        await cursor.execute("""
            UPDATE aow_players
            SET voted = 1, ip = ip + 5
            WHERE player_id = ? AND voted = 0
        """, (interaction.user.id,))

        if cursor.rowcount == 0:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Vote already submitted.",
                ephemeral=True
            )

        # ---- insert vote ----
        await cursor.execute("""
            INSERT INTO aow_votes VALUES (?, ?, ?, ?, ?)
        """, (
            interaction.user.id,
            faction,
            leader.id,
            general.id,
            diplomat.id
        ))

        await conn.commit()
        await conn.close()

        await interaction.response.send_message(
            "✅ Vote submitted.",
            ephemeral=True
        )

    # ================= STATUS =================

    @app_commands.command(name="aow_status", description="View your AOW status")
    @app_commands.describe(player="(Admin only) View another player's status")
    async def status(self, interaction: discord.Interaction, player: discord.Member = None):

        target = player if player else interaction.user

        # ---- Admin check for viewing others ----
        if player and not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message(
                "❌ Only admins can view other players' status.",
                ephemeral=True
            )

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT status, ip, faction, hp
            FROM aow_players
            WHERE player_id = ?
        """, (target.id,))
        data = cursor.fetchone()

        if not data:
            conn.close()
            return await interaction.response.send_message(
                "❌ Player not found in AOW.",
                ephemeral=True
            )

        status, ip, faction, hp = data

        embed = discord.Embed(
            title=f"AOW Status — {target.display_name}",
            color=discord.Color.blue()
        )

        embed.add_field(name="Status", value=status.capitalize(), inline=False)
        embed.add_field(name="Influence Points", value=f"{ip} IP", inline=False)

        # ---- Tower HP display ----
        if status == "general":
            embed.add_field(name="Base Tower HP", value=f"{hp} HP", inline=False)

        elif status == "diplomat":
            embed.add_field(name="Parliament Tower HP", value=f"{hp} HP", inline=False)

        elif status == "leader":
            embed.add_field(name="Office Tower HP", value=f"{hp} HP", inline=False)

            # ---- Fetch War Pool ----
            cursor.execute("""
                SELECT war_pool FROM aow_pool WHERE faction = ?
            """, (faction.lower(),))
            pool = cursor.fetchone()

            war_pool_value = pool[0] if pool else 0

            embed.add_field(name="War Pool", value=f"{war_pool_value} IP", inline=False)

        conn.close()

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ================= CONTRIBUTE =================

    @app_commands.command(name="aow_contribute", description="Contribute IP to your faction's War Pool")
    @app_commands.describe(amount="Amount of IP to contribute")
    async def contribute(self, interaction: discord.Interaction, amount: int):

        # ---- validation ----
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Please enter a positive amount.",
                ephemeral=True
            )

        conn = await get_async_connection()
        cursor = await conn.cursor()

        # ---- fetch player ----
        await cursor.execute("""
            SELECT ip, faction FROM aow_players WHERE player_id = ?
        """, (interaction.user.id,))
        data = await cursor.fetchone()

        if not data:
            await conn.close()
            return await interaction.response.send_message(
                "❌ You are not part of AOW.",
                ephemeral=True
            )

        ip, faction = data
        faction_key = faction.lower()

        # ---- check balance ----
        if amount > ip:
            await conn.close()
            return await interaction.response.send_message(
                "❌ You don't have that much IP. Use `/aow_status` to check your IP.",
                ephemeral=True
            )

        # ---- ensure pool row exists ----
        await cursor.execute("""
            SELECT war_pool FROM aow_pool WHERE LOWER(faction) = ?
        """, (faction_key,))
        exists = await cursor.fetchone()

        if not exists:
            await cursor.execute("""
                INSERT INTO aow_pool (faction, leader_id, leader_username, war_pool)
                VALUES (?, NULL, NULL, 0)
            """, (faction_key,))

        # ---- atomic update (VERY IMPORTANT) ----
        # prevents race conditions
        await cursor.execute("""
            UPDATE aow_players
            SET ip = ip - ?
            WHERE player_id = ? AND ip >= ?
        """, (amount, interaction.user.id, amount))

        # check if deduction actually happened
        if cursor.rowcount == 0:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Failed DB write. Try again.",
                ephemeral=True
            )

        await cursor.execute("""
            UPDATE aow_pool
            SET war_pool = war_pool + ?
            WHERE LOWER(faction) = ?
        """, (amount, faction_key))

        await conn.commit()
        await conn.close()

        await interaction.response.send_message(
            f"✅ You contributed **{amount} IP** to your Faction's War Pool.",
            ephemeral=True
        )

    # ================= AGENDA =================

    @app_commands.command(name="aow_agenda", description="Start an agenda")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(number="Select agenda")
    @app_commands.choices(number=[
        app_commands.Choice(name="Agenda 1", value=1),
        app_commands.Choice(name="Agenda 2", value=2),
        app_commands.Choice(name="Agenda 3", value=3),
        app_commands.Choice(name="Agenda 4", value=4),
        app_commands.Choice(name="Agenda 5", value=5),
        app_commands.Choice(name="Agenda 6", value=6),
        app_commands.Choice(name="Agenda 7", value=7),
    ])
    async def agenda(self, interaction: discord.Interaction, number: app_commands.Choice[int]):

        agendas = {
            1: """# Agenda 1
*The price of Ace Card gets reduced to 200,000 PPts and gets 2 restocks monthly at different times, in exchange for the price of Game Manipulate rising to 800,000 PPts.*

- **Policy A**: We agree.
- **Policy B**: No, keep the current prices.
- **Policy C**: Rather, make the Ace Card worth 300,000 PPts and keep 1 monthly restock, in exchange for Hired Guns costing 400,000 PPts and being reworked to also work for people within a Faction.
- **Policy D**: Keep the prices as they are. Just give us 2 monthly restocks for Ace Card at different times, in exchange for none of the other challenge related items ever getting restocked. 
""",

            2: """# Agenda 2
*Choose how much Stardust you get when the Gacha releases. Note that 1000 Stardust for 1 spin, 10,000 for a 10 spin.*

- **Policy A**: 10 random members from the Faction get 20,000.
- **Policy B**: 3 selected members get 50,000.
- **Policy C**: All Face Card holders in the Faction get 150,000.
- **Policy D**: No one gets anything, but in the first Gauntlet the Stardust rewards would double.
""",

            3: """# Agenda 3
*Can we change the current shop restock format?*

- **Policy A**: We want it to restock randomly on the 1st day of the month.
- **Policy B**: Keep it as it is we don't care about restocks, we'd rather have the other Factions sweat this!
- **Policy C**: Restock it randomly within the first 3 days of the month instead.
- **Policy D**: Never restock the Ace Card in the shop again! Start giving them out in the Mini Events instead.
""",

            4: """# Agenda 4
*Every Faction from now on should get one free challenge without external items per month without the use of an Ace Card!*

- **Policy A**: We agree expeditiously.
- **Policy B**: No, keep the current system.
- **Policy C**: Only if the Face Card agrees to it. If the Face Card wins they get double PPts next payday.
- **Policy D**: Face Card has to agree and still gets double PPts next payday for winning, but the Face Card can only reject the first three challengers and would be forced to accept the fourth challenger. 
""",

            5: """# Agenda 5
*Get one member from your Faction expelled for the gain of 100,000 PPts!*

- **Policy A**: We agree. Bye bye, spy!
- **Policy B**: How about we get 200,000 PPts for expelling two?
- **Policy C**: No, I love all my Faction members...
- **Policy D**: Yes, but instead of us choosing the member to expel decide it by spinning a wheel publicly!
""",

            6: """# Agenda 6
*Everyone's upgrade tree gets 1,000,000 PPts added! Well, everyone but one...*

- **Policy A**: Yes, but Ayanokoji Faction should be excluded.
- **Policy B**: Yes, but Honami Faction should be excluded.
- **Policy C**: Yes, but Ryuuen Faction should be excluded. 
- **Policy D**: Yes, but Suzune Faction should be excluded.
""",

            7: """# Agenda 7
*Pick a Policy to gain a certain amount of FPts. If two Factions pick the same Policy they both lose that much amount of FPts.*

- **Policy A**: 100 FPts.
- **Policy B**: 150 FPts.
- **Policy C**: 200 FPts.
- **Policy D**: 300 FPts.
"""
        }

        selected = number.value

        self.agenda_active = True
        self.agenda_end_time = time.time() + 7200
        self.current_agenda = selected
        self.policy_chosen = {}

        embed = discord.Embed(
            description=agendas[selected],
            color=discord.Color.orange()
        )

        await interaction.response.send_message(embed=embed)

    # ================= POLICY =================

    @app_commands.command(name="aow_policy", description="Choose a Policy (Diplomat only)")
    @app_commands.describe(choice="Select Policy")
    @app_commands.choices(choice=[
        app_commands.Choice(name="Policy A", value="A"),
        app_commands.Choice(name="Policy B", value="B"),
        app_commands.Choice(name="Policy C", value="C"),
        app_commands.Choice(name="Policy D", value="D"),
    ])
    async def policy(self, interaction: discord.Interaction, choice: app_commands.Choice[str]):

        if not self.agenda_active or time.time() > self.agenda_end_time:
            return await interaction.response.send_message(
                "❌ No active Agenda.",
                ephemeral=True
            )

        if interaction.channel.id != AGENDA_CHANNEL_ID:
            return await interaction.response.send_message(
                "❌ Use this in the Agenda channel.",
                ephemeral=True
            )

        conn = await get_async_connection()
        cursor = await conn.cursor()

        # ---- fetch player ----
        await cursor.execute("""
            SELECT faction, status, hp FROM aow_players WHERE player_id = ?
        """, (interaction.user.id,))
        data = await cursor.fetchone()

        if not data:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Not in AOW.",
                ephemeral=True
            )

        faction, status, hp = data
        faction_key = faction.lower()

        if status != "diplomat":
            await conn.close()
            return await interaction.response.send_message(
                "❌ Only Diplomats can choose a Policy.",
                ephemeral=True
            )

        # ---- prevent duplicate selection ----
        if faction_key in self.policy_chosen:
            await conn.close()
            return await interaction.response.send_message(
                "❌ Policy already chosen.",
                ephemeral=True
            )

        selected = choice.value

        # ---- lock immediately ----
        self.policy_chosen[faction_key] = selected

        # ---- reward ONLY if alive ----
        reward_given = False
        if hp and hp > 0:
            await cursor.execute("""
                UPDATE aow_players
                SET ip = ip + 30
                WHERE player_id = ?
            """, (interaction.user.id,))
            reward_given = True

        await conn.commit()
        await conn.close()

        # 🔥 EMBED LOG
        embed = discord.Embed(
            title="Policy Selected",
            description=f"{interaction.user.mention} ({faction}) has chosen **Policy {selected}**.",
            color=discord.Color.orange()
        )

        embed.add_field(name="Agenda", value=f"Agenda {self.current_agenda}", inline=True)
        embed.add_field(name="Policy", value=f"{selected}", inline=True)

        if not reward_given:
            embed.add_field(
                name="Note",
                value="No IP reward (Parliament Tower destroyed).",
                inline=False
            )

        log_channel = self.bot.get_channel(AOW_LOG_CHANNEL_ID)
        if log_channel:
            await log_channel.send(embed=embed)

        # ---- response ----
        if reward_given:
            msg = f"✅ You chose Policy {selected}. (+30 IP)"
        else:
            msg = f"✅ You chose Policy {selected}. (No IP awarded)"

        await interaction.response.send_message(msg, ephemeral=True)

    # ================= DEBUG HP =================

    @app_commands.command(name="aow_debughp", description="Admin: Modify tower HP")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        action="Add or Remove HP",
        tower="Select tower",
        amount="Amount of HP"
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.choices(tower=[
        app_commands.Choice(name="Honami Office", value="honami_office"),
        app_commands.Choice(name="Honami Base", value="honami_base"),
        app_commands.Choice(name="Honami Parliament", value="honami_parliament"),

        app_commands.Choice(name="Ayanokoji Office", value="ayanokoji_office"),
        app_commands.Choice(name="Ayanokoji Base", value="ayanokoji_base"),
        app_commands.Choice(name="Ayanokoji Parliament", value="ayanokoji_parliament"),

        app_commands.Choice(name="Ryuuen Office", value="ryuuen_office"),
        app_commands.Choice(name="Ryuuen Base", value="ryuuen_base"),
        app_commands.Choice(name="Ryuuen Parliament", value="ryuuen_parliament"),

        app_commands.Choice(name="Suzune Office", value="suzune_office"),
        app_commands.Choice(name="Suzune Base", value="suzune_base"),
        app_commands.Choice(name="Suzune Parliament", value="suzune_parliament"),
    ])
    async def debughp(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        tower: app_commands.Choice[str],
        amount: int
    ):

        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Amount must be positive.",
                ephemeral=True
            )

        faction, role = tower.value.split("_")
        faction_key = faction.lower()  # 🔥 FIX

        role_map = {
            "office": "leader",
            "base": "general",
            "parliament": "diplomat"
        }

        status = role_map[role]

        conn = get_connection()
        cursor = conn.cursor()

        if action.value == "add":
            cursor.execute("""
                UPDATE aow_players
                SET hp = COALESCE(hp, 0) + ?
                WHERE LOWER(faction) = ? AND status = ?
            """, (amount, faction_key, status))
            verb = "Added"

        else:  # remove
            cursor.execute("""
                UPDATE aow_players
                SET hp = MAX(COALESCE(hp, 0) - ?, 0)
                WHERE LOWER(faction) = ? AND status = ?
            """, (amount, faction_key, status))
            verb = "Removed"

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ {verb} {amount} HP on {tower.name}.",
            ephemeral=True
        )

    # ================= DEBUG IP =================

    @app_commands.command(name="aow_debugip", description="Admin: Modify IP or War Pool")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        action="Add or Remove",
        player="Target player (optional)",
        war_pool="Target faction pool (optional)",
        amount="Amount"
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.choices(war_pool=[
        app_commands.Choice(name="Honami", value="honami"),
        app_commands.Choice(name="Ayanokoji", value="ayanokoji"),
        app_commands.Choice(name="Ryuuen", value="ryuuen"),
        app_commands.Choice(name="Suzune", value="suzune"),
    ])
    async def debugip(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        amount: int,
        player: discord.Member = None,
        war_pool: app_commands.Choice[str] = None
    ):

        # ---- validation ----
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Amount must be positive.",
                ephemeral=True
            )

        if not player and not war_pool:
            return await interaction.response.send_message(
                "❌ Provide either a player or a faction pool.",
                ephemeral=True
            )

        if player and war_pool:
            return await interaction.response.send_message(
                "❌ Choose either player OR war pool, not both.",
                ephemeral=True
            )

        conn = get_connection()
        cursor = conn.cursor()

        # ================= PLAYER =================
        if player:
            cursor.execute("""
                SELECT ip FROM aow_players WHERE player_id = ?
            """, (player.id,))
            data = cursor.fetchone()

            if not data:
                conn.close()
                return await interaction.response.send_message(
                    "❌ Player not found in AOW.",
                    ephemeral=True
                )

            if action.value == "add":
                cursor.execute("""
                    UPDATE aow_players
                    SET ip = COALESCE(ip, 0) + ?
                    WHERE player_id = ?
                """, (amount, player.id))
                verb = "Added"
            else:
                cursor.execute("""
                    UPDATE aow_players
                    SET ip = MAX(COALESCE(ip, 0) - ?, 0)
                    WHERE player_id = ?
                """, (amount, player.id))
                verb = "Removed"

            target_msg = f"{player.mention}'s IP"

        # ================= WAR POOL =================
        else:
            faction = war_pool.value
            faction_key = faction.lower()  # 🔥 FIX

            if action.value == "add":
                cursor.execute("""
                    UPDATE aow_pool
                    SET war_pool = COALESCE(war_pool, 0) + ?
                    WHERE LOWER(faction) = ?
                """, (amount, faction_key))
                verb = "Added"
            else:
                cursor.execute("""
                    UPDATE aow_pool
                    SET war_pool = MAX(COALESCE(war_pool, 0) - ?, 0)
                    WHERE LOWER(faction) = ?
                """, (amount, faction_key))
                verb = "Removed"

            target_msg = f"{war_pool.name} War Pool"

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ {verb} {amount} IP to {target_msg}.",
            ephemeral=True
        )

# ================= SETUP =================

async def setup(bot: commands.Bot):
    await bot.add_cog(AOW(bot))