import traceback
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
        await bot.load_extension("danganronpa")
        print("Game 1 extension loaded.")
        await bot.start(TOKEN)

try:
    asyncio.run(main())
except Exception:
    print("Exception in main():")
    traceback.print_exc()
    raise
