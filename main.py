import os
import discord
from discord.ext import commands
import asyncio
import logging
from dotenv import load_dotenv
from aiohttp import web

logging.basicConfig(level=logging.INFO)

# ---------------- ENV LOAD ----------------

load_dotenv()  # loads .env from project root

TOKEN = os.getenv("DISCORD_TOKEN")
_APPLICATION_ID = os.getenv("APPLICATION_ID")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN not set in environment")

if not _APPLICATION_ID:
    raise RuntimeError("APPLICATION_ID not set in environment")

APPLICATION_ID = int(_APPLICATION_ID)

# ---------------- DATABASE ----------------

from database import (
    initialize_database,
    seed_factions,
    seed_shop_items
)

# ---------------- DATABASE INIT ----------------

initialize_database()

seed_factions([
    ("Ayanokoji", 1453307346733371442, 1456360740108636313),
    ("Ryuuen",    1453307416673390652, 1456361015536123914),
    ("Suzune",    1453307379591413791, 1456360805996957953),
    ("Honami",    1453307447698526353, 1456361050797768928),
])

seed_shop_items()

# ---------------- CONFIG ----------------

GUILD_ID = 1313404440333520947
FACTION_CATEGORY_ID = 1313405866980151306

# ---------------- BOT SETUP ----------------

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    application_id=APPLICATION_ID
)

# ---------------- READY EVENT ----------------

@bot.event
async def on_ready():
    print("Connected guilds:", [g.id for g in bot.guilds])
    print(f"Logged in as {bot.user}", flush=True)

    guild = discord.Object(id=GUILD_ID)

    try:
        print("Attempting slash command sync...", flush=True)
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        print(f"Synced {len(synced)} commands.", flush=True)
    except Exception as e:
        print("Slash command sync FAILED:", repr(e), flush=True)

# ---------------- FLY HEALTH SERVER ----------------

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

    logging.info("Fly health server running on port 8080")

# ---------------- MAIN ENTRY ----------------

async def main():
    print("Starting bot process...")

    # 🔴 REQUIRED FOR FLY
    await start_health_server()

    async with bot:
        await bot.load_extension("commands")
        print("Commands extension loaded.")
        await bot.load_extension("shop")
        print("Shop extension loaded.")
        await bot.load_extension("upgrades")
        print("Upgrade Tree extension loaded.")
        await bot.start(TOKEN)

import traceback
# at line 116
try:
    asyncio.run(main())
except Exception:
    print("Exception in main():")
    traceback.print_exc()
    raise