import discord
import asyncio
import logging
import inspect
import os
from typing import Optional, List, Dict, Any, cast
from config import FACTION_LOG_CHANNEL_ID, GACHA_LOG_CHANNEL_ID

log = logging.getLogger(__name__)

MAX_SEND_RETRIES = 3
RETRY_BASE_DELAY_SECONDS = 1.0

FACTION_LOG_SOURCES = {
    "fote.py",
    "shop.py",
    "upgrades.py",
    "admin.py",
}

GACHA_LOG_SOURCES = {
    "gacha.py",
    "battles.py",
    "gauntlet.py",
    "party.py",
}


def _resolve_log_source_info() -> tuple[str | None, str | None]:
    frame = inspect.currentframe()
    if frame is None:
        return None, None

    try:
        # Walk back to the first caller outside this logger module.
        parent = frame.f_back
        while parent is not None:
            source_path = str(parent.f_code.co_filename or "").strip()
            filename = os.path.basename(source_path).strip().lower()
            if filename and filename != "logger.py":
                normalized_path = source_path.replace("\\", "/").lower()
                return filename, normalized_path
            parent = parent.f_back
    finally:
        del frame

    return None, None


def _resolve_log_channel_id(source_filename: str | None, source_path: str | None = None) -> int:
    source = str(source_filename or "").strip().lower()
    normalized_path = str(source_path or "").strip().lower()

    if "/cogs/exams/" in normalized_path and normalized_path.endswith(".py"):
        return int(FACTION_LOG_CHANNEL_ID)

    if source in GACHA_LOG_SOURCES:
        return int(GACHA_LOG_CHANNEL_ID)
    if source in FACTION_LOG_SOURCES:
        return int(FACTION_LOG_CHANNEL_ID)
    return int(FACTION_LOG_CHANNEL_ID)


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
    fields: Optional[List[Dict[str, Any]]] = None,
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
        source_filename, source_path = _resolve_log_source_info()
        channel_id = _resolve_log_channel_id(source_filename, source_path)
        channel = bot.get_channel(channel_id)

        if channel is None:
            log.warning("Log channel not found for source '%s' (channel_id=%s).", source_filename, channel_id)
            return
        if not hasattr(channel, "send"):
            log.warning("Resolved log channel does not support sending messages (source='%s', channel_id=%s).", source_filename, channel_id)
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
                await cast(Any, channel).send(embed=embed)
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
