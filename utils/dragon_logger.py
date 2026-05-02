"""
Dragon's Awakening — dedicated logger.

Drop-in superset of utils/logger.py with thread support:

  log_event(bot, title=..., description=..., color=..., fields=...)
      → posts to DRAGON_LOG_CHANNEL_ID (same signature as the shared logger)

  log_to_thread(thread, title=..., description=..., color=..., fields=...)
      → posts to a specific discord.Thread (player session thread)

  create_session_thread(bot, name) → discord.Thread | None
      → creates a public thread in DRAGON_LOG_CHANNEL_ID and returns it

All functions fail silently — they never raise and never block commands.
"""

import discord
import asyncio
import logging
from typing import Optional, List, Dict, Any

# ── Config ────────────────────────────────────────────────────────────────────

DRAGON_LOG_CHANNEL_ID = 1456309947699560448   # same channel as shared logger for now

log = logging.getLogger(__name__)

MAX_SEND_RETRIES = 3
RETRY_BASE_DELAY_SECONDS = 1.0


# ── Internal helpers ──────────────────────────────────────────────────────────

async def _resolve_channel(bot: discord.Client, channel_id: int):
    """Return a channel object, fetching from the API if not in cache."""
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception:
            return None
    return channel


def _is_transient_discord_error(error: Exception) -> bool:
    if isinstance(error, discord.DiscordServerError):
        return True
    return isinstance(error, discord.HTTPException) and getattr(error, "status", 0) >= 500


def _build_embed(
    title: str,
    description: str,
    color: discord.Color,
    fields: Optional[List[Dict[str, Any]]],
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    if fields:
        for field in fields:
            embed.add_field(
                name=field.get("name", "Field"),
                value=field.get("value", "N/A"),
                inline=field.get("inline", False),
            )
    return embed


async def _send_with_retry(destination, embed: discord.Embed) -> None:
    """Send an embed to any messageable destination with exponential-backoff retry."""
    for attempt in range(1, MAX_SEND_RETRIES + 1):
        try:
            await destination.send(embed=embed)
            return
        except (discord.DiscordServerError, discord.HTTPException) as send_error:
            if not _is_transient_discord_error(send_error):
                raise
            if attempt == MAX_SEND_RETRIES:
                raise
            delay = RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
            log.warning(
                "Dragon log send failed (attempt %s/%s): %s. Retrying in %.1fs.",
                attempt, MAX_SEND_RETRIES, send_error, delay,
            )
            await asyncio.sleep(delay)


# ── Public API ────────────────────────────────────────────────────────────────

async def log_event(
    bot: discord.Client,
    *,
    title: str,
    description: str,
    color: discord.Color = discord.Color.dark_grey(),
    fields: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """
    Post a log embed to DRAGON_LOG_CHANNEL_ID.
    Same signature as utils.logger.log_event — drop-in replacement.
    Fails silently.
    """
    try:
        channel = await _resolve_channel(bot, DRAGON_LOG_CHANNEL_ID)
        if channel is None:
            log.warning("Dragon log channel not found (id=%s).", DRAGON_LOG_CHANNEL_ID)
            return
        embed = _build_embed(title, description, color, fields)
        await _send_with_retry(channel, embed)
    except Exception as e:
        log.exception("Dragon log_event failed: %s", e)


async def log_to_thread(
    thread: discord.Thread,
    *,
    title: str,
    description: str,
    color: discord.Color = discord.Color.dark_grey(),
    fields: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """
    Post a log embed directly to a player's session thread.
    Fails silently.
    """
    try:
        embed = _build_embed(title, description, color, fields)
        await _send_with_retry(thread, embed)
    except Exception as e:
        log.exception("Dragon log_to_thread failed: %s", e)


async def log_game_event(
    bot: discord.Client,
    game_state,
    *,
    title: str,
    description: str,
    color: discord.Color = discord.Color.dark_grey(),
    fields: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """
    Route a log embed to the player's session thread when one exists,
    otherwise fall back to DRAGON_LOG_CHANNEL_ID.

    Pass game_state=None to always post to the main channel.
    Fails silently.
    """
    thread_id = getattr(game_state, "log_thread_id", None) if game_state else None
    if thread_id:
        thread = await _resolve_channel(bot, thread_id)
        if isinstance(thread, discord.Thread):
            await log_to_thread(thread, title=title, description=description, color=color, fields=fields)
            return
    await log_event(bot, title=title, description=description, color=color, fields=fields)


async def create_session_thread(
    bot: discord.Client,
    name: str,
) -> Optional[discord.Thread]:
    """
    Create a public thread in DRAGON_LOG_CHANNEL_ID for a player's game session.

    Args:
        bot:  The bot client.
        name: Thread name, e.g. "🐉 Username — Session 1"

    Returns:
        The created discord.Thread, or None if creation failed.
    """
    try:
        channel = await _resolve_channel(bot, DRAGON_LOG_CHANNEL_ID)
        if channel is None:
            log.warning("Dragon log channel not found — cannot create session thread.")
            return None
        if not isinstance(channel, discord.TextChannel):
            log.warning("Dragon log channel is not a TextChannel — cannot create threads.")
            return None
        thread = await channel.create_thread(
            name=name[:100],   # Discord thread name limit
            type=discord.ChannelType.public_thread,
            auto_archive_duration=1440,   # archive after 24 h of inactivity
        )
        return thread
    except Exception as e:
        log.exception("Dragon create_session_thread failed: %s", e)
        return None
