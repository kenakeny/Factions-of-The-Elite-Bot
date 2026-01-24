import logging
import random
import discord
from discord.ext import commands

token = ""
server_id = 930464411418771486

# Set up logging
logging.basicConfig(level=logging.INFO)

# Create intents
intents = discord.Intents.default()
intents.message_content = True  
intents.guilds = True  
intents.members = True  

# Initialize the bot
bot = commands.Bot(command_prefix="!", intents=intents)

# Setup for banks, channels, and leaders
world_bank = {}
enemy_bank = {}
turns = {}
max_turns = 24  # Total turns in the game

# Stores matchups information, leaders, and channels
matchups = {}
leaders = {}
faction_channels = {}

# Setup logging to a specific channel
log_channel_id = None  # To be set with a command

# Helper function to send logs to a specific channel
async def send_log(message):
    if log_channel_id is not None:
        log_channel = bot.get_channel(log_channel_id)
        if log_channel is not None:
            await log_channel.send(message)
    logging.info(message)

# Command to set the log channel
@bot.tree.command(name="set_log_channel")
@commands.has_permissions(manage_roles=True)
async def set_log_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    global log_channel_id
    log_channel_id = channel.id
    await interaction.response.send_message(f"Log channel set to {channel.mention}")
    await send_log(f"Log channel set to {channel.mention} by {interaction.user.display_name}")

# Command to set up matchups between specific factions
@bot.tree.command(name="setup_matchups")
@commands.has_permissions(manage_roles=True)
async def setup_matchups(interaction: discord.Interaction, faction1: discord.Role, faction2: discord.Role, faction3: discord.Role, faction4: discord.Role, faction5: discord.Role, faction6: discord.Role, faction7: discord.Role, faction8: discord.Role):
    factions = [faction1, faction2, faction3, faction4, faction5, faction6, faction7, faction8]
    random.shuffle(factions)  # Shuffle factions to randomly assign matchups

    # Assign matchups
    matchups[factions[0]] = factions[7]  # 1 vs 8
    matchups[factions[1]] = factions[6]  # 2 vs 7
    matchups[factions[2]] = factions[5]  # 3 vs 6
    matchups[factions[3]] = factions[4]  # 4 vs 5

    # Initialize banks and turns for factions
    for faction in factions:
        world_bank[faction.id] = 1000000  # World Bank starting amount
        enemy_bank[faction.id] = 3000000  # Enemy Bank starting amount
        turns[faction.id] = 0  # Initialize turns

    # Output assignments to the channel
    matchup_str = "\n".join([f"{wp.name} (WP) vs {ea.name} (EA)" for wp, ea in matchups.items()])
    await interaction.response.send_message(f"Matchups set up:\n{matchup_str}")
    await send_log(f"Matchups set up by {interaction.user.display_name}:\n" + matchup_str)

# Command to assign a leader for each faction
@bot.tree.command(name="assign_leader")
@commands.has_permissions(manage_roles=True)
async def assign_leader(interaction: discord.Interaction, faction_role: discord.Role, member: discord.Member):
    leaders[faction_role.id] = member.id
    await interaction.response.send_message(f"{member.display_name} has been assigned as the leader of {faction_role.name}.")
    await send_log(f"{member.display_name} has been assigned as the leader of {faction_role.name} by {interaction.user.display_name}.")

# Command to set faction channels
@bot.tree.command(name="set_faction_channel")
@commands.has_permissions(manage_roles=True)
async def set_faction_channel(interaction: discord.Interaction, faction_role: discord.Role, channel: discord.TextChannel):
    faction_channels[faction_role.id] = channel.id
    await interaction.response.send_message(f"Channel for {faction_role.name} set to {channel.mention}")
    await send_log(f"Channel for {faction_role.name} set to {channel.mention} by {interaction.user.display_name}")

# Command to manage points in any matchup's World Bank
@bot.tree.command(name="manage_points")
@commands.has_permissions(manage_roles=True)
async def manage_points(interaction: discord.Interaction, faction_role: discord.Role, amount: int):
    if faction_role.id in world_bank:
        world_bank[faction_role.id] += amount
        action = "added to" if amount >= 0 else "subtracted from"
        await interaction.response.send_message(f"{abs(amount)} points have been {action} {faction_role.name}'s World Bank.")
        await send_log(f"{abs(amount)} points have been {action} {faction_role.name}'s World Bank by {interaction.user.display_name}.")
    else:
        await interaction.response.send_message("This faction does not have an initialized World Bank.")

# Command to print the results up to the current turn
@bot.tree.command(name="print_results")
@commands.has_permissions(manage_roles=True)
async def print_results(interaction: discord.Interaction):
    results = []
    for faction_id, points in world_bank.items():
        faction_name = discord.utils.get(interaction.guild.roles, id=faction_id).name
        enemy_points = enemy_bank[faction_id]
        results.append(f"{faction_name}:\n  World Bank: {points} C-Points\n  Enemy Bank: {enemy_points} C-Points")

    result_str = "\n\n".join(results)
    await interaction.response.send_message(f"Results up to this turn:\n{result_str}")
    await send_log(f"Results printed by {interaction.user.display_name}:\n{result_str}")

# Attack and defend logic
async def handle_turn(faction, opponent, attacking):
    faction_channel = bot.get_channel(faction_channels[faction.id])
    opponent_channel = bot.get_channel(faction_channels[opponent.id])

    if attacking:
        if turns[faction.id] % 2 == 0:  # It's faction's turn to attack
            await faction_channel.send("It's your turn to attack. Submit your guess!")
            await opponent_channel.send("Prepare to defend!")
        else:
            await faction_channel.send("It's your opponent's turn to attack. Wait for your next turn.")
    else:
        if turns[opponent.id] % 2 == 0:  # It's opponent's turn to attack
            await faction_channel.send("It's your opponent's turn to attack. Wait for your next turn.")
            await opponent_channel.send("Prepare to defend!")
            await faction_channel.send("It's your turn to attack. Submit your guess!")

    # Increment the turn counter
    turns[faction.id] += 1
    turns[opponent.id] += 1

    # Every 6 turns, prompt to update code
    if turns[faction.id] % 6 == 0:
        await faction_channel.send("Phase change! Please update your bank code.")
        await opponent_channel.send("Phase change! Please update your bank code.")

# Example of how to handle a turn switch
@bot.tree.command(name="next_turn")
@commands.has_permissions(manage_roles=True)
async def next_turn(interaction: discord.Interaction, faction_role: discord.Role):
    if faction_role.id in matchups:
        opponent_role = matchups[faction_role]
        await handle_turn(faction_role, opponent_role, attacking=True)
        await handle_turn(opponent_role, faction_role, attacking=False)
        await interaction.response.send_message(f"Turn completed for {faction_role.name} and {opponent_role.name}.")
        await send_log(f"Turn completed for {faction_role.name} and {opponent_role.name} by {interaction.user.display_name}.")
    else:
        await interaction.response.send_message("This faction does not have an opponent assigned.")

@bot.event
async def on_ready():
    # Sync commands with the guild
    guild = discord.Object(id=server_id)
    await bot.tree.sync(guild=guild)
    print(f"We have logged in as {bot.user}")
    logging.info("Bot has started and is ready.")

bot.run(token)