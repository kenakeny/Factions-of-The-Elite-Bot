# --------------------------------------------------
# LOGGER
# --------------------------------------------------

import discord
import logging

# 🔧 CONFIG
LOG_CHANNEL_ID = 1456360145176232151 

log = logging.getLogger(__name__)


async def log_event(
    bot: discord.Client,
    *,
    title: str,
    description: str,
    color: discord.Color = discord.Color.dark_grey()
):
    """
    Sends a log embed to the configured log channel.
    Fails silently if channel is missing or any error occurs.
    """

    try:
        channel = bot.get_channel(LOG_CHANNEL_ID)

        if channel is None:
            log.warning("Log channel not found.")
            return

        embed = discord.Embed(
            title=title,
            description=description,
            color=color
        )

        await channel.send(embed=embed)

    except Exception as e:
        # Never break commands because of logging
        log.exception("Logging failed: %s", e)