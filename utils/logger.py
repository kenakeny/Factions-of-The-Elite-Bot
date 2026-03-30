import discord
import asyncio
import logging
from typing import Optional, List, Dict, Any

# 🔧 CONFIG
LOG_CHANNEL_ID = 1456309947699560448

log = logging.getLogger(__name__)

MAX_SEND_RETRIES = 3
RETRY_BASE_DELAY_SECONDS = 1.0


def _is_transient_discord_error(error: Exception) -> bool:
    if isinstance(error, discord.DiscordServerError):
        return True
    return isinstance(error, discord.HTTPException) and getattr(error, "status", 0) >= 500

async def log_event(
    bot: discord.Client,
    *,
    title: str,
    description: str,
    color: discord.Color = discord.Color.dark_grey(),
    fields: Optional[List[Dict[str, Any]]] = None
):
    """
    Sends a log embed to the configured log channel.
    Fails silently if channel is missing or any error occurs.
    
    Args:
        bot: The Discord bot client
        title: Embed title
        description: Embed description
        color: Embed color (default: dark grey)
        fields: Optional list of field dicts with 'name', 'value', and optional 'inline' keys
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
        
        # Add fields if provided
        if fields:
            for field in fields:
                embed.add_field(
                    name=field.get('name', 'Field'),
                    value=field.get('value', 'N/A'),
                    inline=field.get('inline', False)
                )

        for attempt in range(1, MAX_SEND_RETRIES + 1):
            try:
                await channel.send(embed=embed)
                return
            except (discord.DiscordServerError, discord.HTTPException) as send_error:
                if not _is_transient_discord_error(send_error):
                    raise

                if attempt == MAX_SEND_RETRIES:
                    raise

                delay = RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
                log.warning(
                    "Log send failed with transient Discord error (attempt %s/%s): %s. Retrying in %.1fs.",
                    attempt,
                    MAX_SEND_RETRIES,
                    send_error,
                    delay,
                )
                await asyncio.sleep(delay)

    except Exception as e:
        # Never break commands because of logging
        log.exception("Logging failed: %s", e)
