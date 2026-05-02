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
from data_utils import fote_database
from data_utils import gacha_database
import config

# ===== LOGGING SETUP =====
logging.basicConfig(level=logging.INFO)

# ===== ENVIRONMENT SETUP =====
load_dotenv()

# ===== BOT CONFIGURATION =====
TOKEN = os.getenv('DISCORD_TOKEN')
APPLICATION_ID = os.getenv('APPLICATION_ID')
GUILD_ID = 1313404440333520947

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
    """Store task to avoid garbage collection and remove it when done."""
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

    # # # TEMPORARY CODE TO CLEAR OLD COMMANDS (USE ONLY ONCE)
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

            # IMPORTANT: copy global commands to this guild
            bot.tree.copy_global_to(guild=guild)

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
    """
    Global error handler for all slash commands
    """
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
    """
    Preload all character image URLs and config image URLs to warm Cloudinary's cache.
    This helps embeds render images immediately after cold starts.
    """
    enabled = os.getenv("CLOUDINARY_WARMUP_ON_START", "true").lower() in {
        "1", "true", "yes", "y"}
    if not enabled:
        logging.info(
            "Cloudinary warm-up disabled via CLOUDINARY_WARMUP_ON_START")
        return

    try:
        # Collect character URLs from database
        characters = await gacha_database.get_all_characters()
        urls = [c.get("image_url") for c in characters if c.get("image_url")]

        # Collect URLs from config.py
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

        # Combine and deduplicate all URLs
        all_urls = urls + config_urls
        unique_urls = list(dict.fromkeys(all_urls))
        if not unique_urls:
            logging.info("Cloudinary warm-up skipped: no image URLs found")
            return

        concurrency = int(os.getenv("CLOUDINARY_WARMUP_CONCURRENCY", "8"))
        timeout = aiohttp.ClientTimeout(total=12)
        semaphore = asyncio.Semaphore(concurrency)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async def fetch(url: str) -> None:
                async with semaphore:
                    try:
                        async with session.get(url) as response:
                            await response.content.read(1)
                            if response.status >= 400:
                                logging.warning(
                                    "Cloudinary warm-up failed (%s): %s", response.status, url)
                    except Exception as exc:
                        logging.warning(
                            "Cloudinary warm-up error for %s: %s", url, exc)

            logging.info("Warming %d Cloudinary image(s)...", len(unique_urls))
            await asyncio.gather(*(fetch(url) for url in unique_urls))
            logging.info("Cloudinary warm-up completed")
    except Exception as exc:
        logging.warning("Cloudinary warm-up failed: %s", exc)

# ===== COG LOADING =====


async def load_cogs():
    """
    Automatically load all cogs from the cogs directory
    Cogs are modules that contain related bot features
    """
    cog_files = [
        'cogs.gacha',      # Gacha system commands
        'cogs.admin',      # Admin/debug commands
        'cogs.fote',       # FOTE game commands
        'cogs.shop',       # Shop system
        'cogs.upgrades',   # Upgrade tree
        'cogs.party',      # Party system
        'cogs.gauntlet',   # Gauntlet system
        'cogs.battles',    # Battle system
        'cogs.exams.dragon_awakening',  # Dragon Awakening exam commands
        'cogs.exams.advanced_features',  # Advanced Features
        # Add new cogs here as you create them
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
    """
    Start HTTP health check server for Fly.io deployment
    Responds to health checks on port 8080
    """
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
    """
    Update username in the database if a user changes their username.
    """
    if before.name != after.name:
        updated = await fote_database.update_username(after.id, after.name)
        if updated:
            print(
                f"[DB] Updated username for user_id {after.id}: {before.name} -> {after.name}")
        else:
            print(
                f"[DB] No username record updated for user_id {after.id} (may not exist in DB)")


@bot.event
async def setup_hook():
    """
    Called before the bot connects to Discord
    Used to load cogs
    """

    # Load cogs
    await load_cogs()

    # Warm Cloudinary images in the background (non-blocking)
    warmup_task = asyncio.create_task(warm_up_cloudinary_images())
    track_background_task(warmup_task)

# ===== RUN THE BOT =====


async def main():
    """
    Main entry point for the bot
    Initializes databases, starts health server, loads cogs, and runs bot
    """
    print("🚀 Starting bot process...\n")

    # Start Fly.io health server (required for deployment)
    await start_health_server()

    # Start bot (setup_hook will handle database initialization and cog loading)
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
