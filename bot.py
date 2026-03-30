"""
Main Discord Bot File
Handles bot initialization, cog loading, and global event handling
"""

import discord
from discord.ext import commands
import os
import asyncio
import logging
import traceback
from dotenv import load_dotenv
import aiohttp
from aiohttp import web
from data import fote_database
from data import gacha_database
import config

# ===== LOGGING SETUP =====
logging.basicConfig(level=logging.INFO)

# ===== ENVIRONMENT SETUP =====
load_dotenv()

# ===== BOT CONFIGURATION =====
TOKEN = os.getenv('DISCORD_TOKEN')
APPLICATION_ID = os.getenv('APPLICATION_ID')
GUILD_ID = os.getenv('GUILD_ID')

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN not set in environment")

if APPLICATION_ID:
    APPLICATION_ID = int(APPLICATION_ID)

# Create bot instance with intents
intents = discord.Intents.default()
intents.members = True
intents.message_content = True

# Create bot
bot = commands.Bot(
    command_prefix="/",
    intents=intents,
    application_id=APPLICATION_ID if APPLICATION_ID else None
)

# Keep strong references to background tasks until completion.
BACKGROUND_TASKS: set[asyncio.Task] = set()

def track_background_task(task: asyncio.Task) -> None:
    BACKGROUND_TASKS.add(task)
    task.add_done_callback(BACKGROUND_TASKS.discard)

# ===== GLOBAL EVENTS =====

@bot.event
async def on_ready():
    """
    Called when the bot successfully connects to Discord
    Syncs all slash commands with Discord servers
    """
    print("Connected guilds:", [g.id for g in bot.guilds])
    print(f"✅ Logged in as {bot.user}", flush=True)
    print(f"📊 Bot is in {len(bot.guilds)} guild(s)")
    
    # # # TEMPORARY CODE TO CLEAR OLD COMMANDS, ONLY USE WHEN CLEARING OLD COMMANDS
    # try:
    #     if GUILD_ID:
    #         guild = discord.Object(id=GUILD_ID)
    #         bot.tree.clear_commands(guild=guild)
    #         await bot.tree.sync(guild=guild)
    #         print("🧹 Cleared guild commands", flush=True)
    #     bot.tree.clear_commands(guild=None)
    #     await bot.tree.sync(guild=None)
    #     print("🧹 Cleared global commands", flush=True)
    # except Exception as e:
    #     print(f'❌ Failed to clear commands: {e}', flush=True)
    # # # END TEMPORARY CODE

        # Sync slash commands with Discord
    try:
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)

            # Clear old commands to prevent duplicates
            bot.tree.clear_commands(guild=guild)

            # Sync fresh commands
            synced = await bot.tree.sync(guild=guild)
            print(f'🔄 Synced {len(synced)} command(s) to guild', flush=True)
        else:
            synced = await bot.tree.sync()
            print(f'🔄 Synced {len(synced)} command(s) globally', flush=True)

    except Exception as e:
        print(f'❌ Failed to sync commands: {e}', flush=True)
        traceback.print_exc()

# ===== GLOBAL ERROR HANDLER =====

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
    if isinstance(error, discord.app_commands.MissingPermissions):
        await interaction.response.send_message(
            "❌ You don't have permission to use this command.",
            ephemeral=True
        )
    elif isinstance(error, discord.app_commands.CommandOnCooldown):
        await interaction.response.send_message(
            f"❌ This command is on cooldown. Try again in {error.retry_after:.2f}s",
            ephemeral=True
        )
    else:
        await interaction.response.send_message(
            f"❌ An error occurred: {str(error)}",
            ephemeral=True
        )
        print(f"Error: {error}")

# ===== CLOUDINARY IMAGE WARM-UP =====

async def warm_up_cloudinary_images() -> None:
    enabled = os.getenv("CLOUDINARY_WARMUP_ON_START", "true").lower() in {"1", "true", "yes", "y"}
    if not enabled:
        logging.info("Cloudinary warm-up disabled")
        return

    try:
        characters = await gacha_database.get_all_characters()
        urls = [c.get("image_url") for c in characters if c.get("image_url")]

        config_urls = []
        if hasattr(config, 'BANNER_IMAGE'):
            config_urls.append(config.BANNER_IMAGE)
        if hasattr(config, 'ACE_IMAGE'):
            config_urls.append(config.ACE_IMAGE)
        if hasattr(config, 'BACKGROUND_IMAGE'):
            config_urls.append(config.BACKGROUND_IMAGE)
        if hasattr(config, 'OVERLAY_IMAGE'):
            config_urls.append(config.OVERLAY_IMAGE)
        if hasattr(config, 'FACTION_ICONS'):
            config_urls.extend(config.FACTION_ICONS.values())
        if hasattr(config, 'FACE_CARD_IMAGES'):
            config_urls.extend(config.FACE_CARD_IMAGES.values())
        if hasattr(config, 'RARITY_EMOJI_IMAGE'):
            config_urls.extend(config.RARITY_EMOJI_IMAGE.values())
        if hasattr(config, 'STAR_EMOJI_IMAGE'):
            config_urls.extend(config.STAR_EMOJI_IMAGE.values())

        all_urls = list(dict.fromkeys(urls + config_urls))
        if not all_urls:
            return

        async with aiohttp.ClientSession() as session:
            async def fetch(url):
                try:
                    async with session.get(url) as r:
                        await r.read()
                except:
                    pass

            await asyncio.gather(*(fetch(u) for u in all_urls))

    except Exception as e:
        logging.warning(f"Warm-up failed: {e}")

# ===== COG LOADING =====

async def load_cogs():
    cog_files = [
        'cogs.gacha',
        'cogs.admin',
        'cogs.fote',
        'cogs.shop',
        'cogs.upgrades',
        'cogs.party',
        'cogs.gauntlet',
        'cogs.battles',
    ]

    print("\n🔌 Loading cogs...")
    for cog in cog_files:
        try:
            await bot.load_extension(cog)
            print(f"✅ Loaded {cog}")
        except Exception as e:
            print(f"❌ Failed to load {cog}: {e}")
            traceback.print_exc()
    print("✅ All cogs loaded!\n")        

# ===== FLY.IO HEALTH SERVER =====

async def start_health_server():
    async def handle(request):
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", handle)

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    logging.info(f"Fly health server running on port {port}")

# ===== BOT EVENTS =====

@bot.event
async def on_user_update(before, after):
    if before.name != after.name:
        await fote_database.update_username(after.id, after.name)

@bot.event
async def setup_hook():
    """
    Called before the bot connects to Discord
    Used to load cogs
    """
    
    # Load cogs
    await load_cogs()

    # ================= 🔥 TEMP CLEAN (RUN ONCE ONLY) =================
    # 👉 UNCOMMENT THESE 2 LINES FOR FIRST RUN ONLY
    # 👉 This removes ALL old duplicate commands from Discord
    #
    # bot.tree.clear_commands(guild=None)
    # await bot.tree.sync(guild=None)
    #
    # 👉 AFTER FIRST RUN: COMMENT THEM BACK

    # ================= ✅ GUILD-ONLY SYNC =================
    try:
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))

            # Clear old guild commands (prevents duplicates)
            bot.tree.clear_commands(guild=guild)

            # Sync ONLY to your guild (instant updates)
            synced = await bot.tree.sync(guild=guild)
            print(f'🔄 Synced {len(synced)} command(s) to guild', flush=True)

    except Exception as e:
        print(f'❌ Failed to sync commands: {e}', flush=True)
        traceback.print_exc()

    # Background task
    warmup_task = asyncio.create_task(warm_up_cloudinary_images())
    track_background_task(warmup_task)

# ===== RUN THE BOT =====

async def main():
    print("🚀 Starting bot process...\n")

    await start_health_server()

    async with bot:
        await bot.start(TOKEN)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⚠️ Bot stopped by user")
    except Exception:
        print("❌ Exception in main():")
        traceback.print_exc()
        raise