"""
Gacha Image Utilities
Handles image processing for party embeds, character icons, and overlays
Works with URLs and returns in-memory image objects
"""

import io
import math
import os
import time
import asyncio
import json
import hashlib
import aiohttp
import aiosqlite
import discord
from PIL import Image, ImageDraw
from typing import Tuple, Optional, Dict
import sqlite3
from config import DB_DIRECTORY
from config import (
    DB_DIRECTORY,
    RARITY_COLORS,
    STAR_EMOJI_IMAGE,
    STAR_POWER_PER_STAR,
    MAX_STARS,
    BASE_BONUS,
    GROWTH_FACTOR,
    BACKGROUND_IMAGE,
    OVERLAY_IMAGE,
)

# Database path
GACHA_DB = os.path.join(DB_DIRECTORY, "gacha.db")

# Party slot positions for background overlay (left, top, right, bottom)
PARTY_SLOTS = [
    (69, 99, 369, 399),      # slot 1
    (433, 99, 733, 399),     # slot 2
    (797, 99, 1097, 399),    # slot 3
    (69, 517, 369, 817),     # slot 4
    (433, 517, 733, 817),    # slot 5
    (797, 517, 1097, 817),   # slot 6
]

# Character card cache (icon + overlay + stars)
CARD_CACHE_TTL_SECONDS = 900
CardCacheKey = Tuple[str, str, Tuple[int, int, int], int, int, str]

# Download behavior
DOWNLOAD_TIMEOUT_SECONDS = 10
DOWNLOAD_MAX_RETRIES = 2
DOWNLOAD_RETRY_BACKOFF_SECONDS = 0.25

# Party image cache (final rendered party card)
PARTY_IMAGE_CACHE_TTL_SECONDS = 300

def format_star_display(star_power: int, star_emoji: dict, star_power_per_star: int = 2500, max_stars: int = 25) -> str:
    """
    Return emoji string showing 5 emojis total with color progression.
    Each earned star replaces the last yellow: 1-5 yellow, 6 = 1 blue + 4 yellow, ..., 10 = 5 blue.
    Then continues with red: 11 = 1 red + 4 blue, etc. up to 25 stars max.
    """
    stars = int(min(star_power // star_power_per_star, max_stars))
    if stars <= 0:
        return ""

    # Map 1-25 stars to emoji tiers (1-5 yellow, 6-10 blue, 11-15 red, 16-20 purple, 21-25 rainbow)
    tier_index = (stars - 1) // 5  # 0=yellow, 1=blue, 2=red, 3=purple, 4=rainbow
    position_in_tier = (stars - 1) % 5  # 0-4: which position in this tier
    
    tier_emojis = [1, 2, 3, 4, 5]  # STAR_EMOJI keys for yellow, blue, red, purple, rainbow
    current_tier_emoji = tier_emojis[tier_index]
    
    # Show current tier emojis, then fill rest with previous tier (or yellow for tier 0)
    higher_tier_count = position_in_tier + 1
    lower_tier_count = 5 - higher_tier_count
    
    parts = []
    if higher_tier_count > 0:
        parts.append(star_emoji.get(current_tier_emoji, "") * higher_tier_count)
    if lower_tier_count > 0 and tier_index > 0:
        # Only fill with previous tier emoji if we're past tier 0 (yellow)
        # Tier 0 (yellow, stars 1-5) should only show the actual number of stars earned
        previous_tier_emoji = tier_emojis[tier_index - 1]
        parts.append(star_emoji.get(previous_tier_emoji, "") * lower_tier_count)
    
    return "".join(parts)


def construct_stat_table(character: dict, *, show_gain: bool = True, round_scaling: bool = False, stat_boosts: Optional[Dict[str, float]] = None) -> str:
    """
    Dynamically build a stats table with proper column widths
    based on the character's actual stat values.
    Pass stat_boosts to display effective (post-boost) values during battle.
    """
    _boosts: Dict[str, float] = stat_boosts if isinstance(stat_boosts, dict) else {}

    def _eff(stat: str, base) -> int:
        """Return effective display value rounded to nearest whole number."""
        try:
            base_value = float(base)
            boost_value = float(_boosts.get(stat, 0) or 0)
        except (TypeError, ValueError):
            base_value = 0.0
            boost_value = 0.0

        if abs(boost_value) <= 5.0:
            val = base_value + (base_value * boost_value)
        else:
            val = base_value + boost_value

        if val >= 0:
            return int(math.floor(val + 0.5))
        return int(math.ceil(val - 0.5))

    # Get all stat values
    hp = _eff('hp', character.get('hp', 0))
    initiative = _eff('initiative', character.get('initiative', 0))
    scaling_raw = character.get('scaling_points', 0)
    scaling = int(scaling_raw) if round_scaling else scaling_raw
    scaling_gain_raw = character.get('scaling_points_gained', 0) if show_gain else 0
    scaling_gain = int(scaling_gain_raw) if round_scaling else scaling_gain_raw
    mental = _eff('mental', character.get('mental', 0))
    physical = _eff('physical', character.get('physical', 0))
    social = _eff('social', character.get('social', 0))
    manipulation = _eff('manipulation', character.get('manipulation', 0))
    adaptability = _eff('adaptability', character.get('adaptability', 0))
    
    # Calculate column widths for first two rows (3 columns)
    scaling_display = (
        f"{scaling} (+{scaling_gain})" if scaling_gain > 0 else str(scaling)
    )
    col1_width = max(len("HP"), len(str(hp)), len("Mental"), len(str(mental)))
    col2_width = max(len("Initiative"), len(str(initiative)), len("Physical"), len(str(physical)))
    col3_width = max(len("Scaling"), len(scaling_display), len("Social"), len(str(social)))
    
    # Total width of top table (not including outer pipes and padding)
    top_table_width = col1_width + col2_width + col3_width + 8  # +8 for | x | x | x |
    
    # For bottom row, calculate widths that span the full top table width
    # We want Manipulation and Adaptability to fit within the total width
    col_manip_width = max(len("Manipulation"), len(str(manipulation)))
    col_adapt_width = max(len("Adaptability"), len(str(adaptability)))
    
    # Adjust bottom row widths to match top table width
    bottom_width_needed = col_manip_width + col_adapt_width + 5  # +5 for | x | x |
    if bottom_width_needed < top_table_width:
        # Distribute extra space proportionally
        extra_space = top_table_width - bottom_width_needed
        col_manip_width += extra_space // 2
        col_adapt_width += extra_space - (extra_space // 2)
    
    # Build table with dynamic widths
    stats_lines = []
    
    # Separator for 3-column rows
    sep_3col = f"+{'-' * (col1_width + 2)}+{'-' * (col2_width + 2)}+{'-' * (col3_width + 2)}+\n"
    
    # Transition separator - marks where the bottom table splits
    # This should align with where the bottom table's divider will be
    sep_transition = f"+{'-' * (col_manip_width + 2)}+{'-' * (col_adapt_width + 2)}+\n"
    
    # Separator for 2-column row (same as transition)
    sep_2col = sep_transition
    
    # Row 1: HP, Initiative, Scaling
    stats_lines.append(sep_3col)
    stats_lines.append(f"| {'HP':<{col1_width}} | {'Initiative':<{col2_width}} | {'Scaling':<{col3_width}} |\n")
    stats_lines.append(f"| {hp:<{col1_width}} | {initiative:<{col2_width}} | {scaling_display:<{col3_width}} |\n")
    stats_lines.append(sep_3col)
    
    # Row 2: Mental, Physical, Social
    stats_lines.append(f"| {'Mental':<{col1_width}} | {'Physical':<{col2_width}} | {'Social':<{col3_width}} |\n")
    stats_lines.append(f"| {mental:<{col1_width}} | {physical:<{col2_width}} | {social:<{col3_width}} |\n")
    stats_lines.append(sep_transition)  # Use transition separator
    
    # Row 3: Manipulation, Adaptability (2 columns spanning full width)
    stats_lines.append(f"| {'Manipulation':<{col_manip_width}} | {'Adaptability':<{col_adapt_width}} |\n")
    stats_lines.append(f"| {manipulation:<{col_manip_width}} | {adaptability:<{col_adapt_width}} |\n")
    stats_lines.append(sep_2col)
    
    return "".join(stats_lines)

# ===== IMAGE CACHE =====
class ImageCache:
    """Simple in-memory image cache with TTL (time-to-live)"""
    
    def __init__(self, ttl_seconds: int = 600):
        """
        Initialize image cache.
        
        Args:
            ttl_seconds: How long to keep images before expiring (default 10 min)
        """
        self.cache: Dict[str, Image.Image] = {}  # url → Image
        self.ttl = ttl_seconds
        self.timestamps: Dict[str, float] = {}   # url → time.time() when cached
    
    def get(self, url: str) -> Optional[Image.Image]:
        """
        Get cached image if it exists and hasn't expired.
        Returns a COPY (so mutations don't affect cache).
        
        Args:
            url: The image URL key
        
        Returns:
            PIL Image if cached and fresh, None otherwise
        """
        if url not in self.cache:
            return None
        
        age = time.time() - self.timestamps[url]
        if age < self.ttl:
            # Fresh, return a copy
            return self.cache[url].copy()
        else:
            # Expired, delete and return None
            del self.cache[url]
            del self.timestamps[url]
            return None
    
    def set(self, url: str, image: Image.Image):
        """
        Store an image in cache.
        
        Args:
            url: The image URL key
            image: PIL Image to cache
        """
        self.cache[url] = image
        self.timestamps[url] = time.time()
    
    def clear_all(self):
        """Manually clear entire cache (useful for debugging)"""
        self.cache.clear()
        self.timestamps.clear()
    
    def get_stats(self) -> Dict[str, float]:
        """
        Get cache statistics for monitoring.
        
        Returns:
            Dict with count of cached images and approximate memory usage in MB
        """
        memory_mb = sum(
            (img.size[0] * img.size[1] * 4) / (1024 * 1024)
            for img in self.cache.values()
        )
        return {
            'cached_images': len(self.cache),
            'memory_mb': round(memory_mb, 2)
        }

# Global cache instance
_image_cache = ImageCache(ttl_seconds=600)

class CharacterCardCache:
    """Cache for rendered 300x300 character cards."""

    def __init__(self, ttl_seconds: int = CARD_CACHE_TTL_SECONDS):
        self.cache: Dict[CardCacheKey, Image.Image] = {}
        self.ttl = ttl_seconds
        self.timestamps: Dict[CardCacheKey, float] = {}

    def get(self, key: CardCacheKey) -> Optional[Image.Image]:
        if key not in self.cache:
            return None

        age = time.time() - self.timestamps[key]
        if age < self.ttl:
            return self.cache[key].copy()

        del self.cache[key]
        del self.timestamps[key]
        return None

    def set(self, key: CardCacheKey, image: Image.Image):
        self.cache[key] = image
        self.timestamps[key] = time.time()

    def clear_all(self):
        self.cache.clear()
        self.timestamps.clear()


_card_cache = CharacterCardCache()

class PartyImageCache:
    """Cache for rendered party card images (PNG bytes)."""

    def __init__(self, ttl_seconds: int = PARTY_IMAGE_CACHE_TTL_SECONDS):
        self.cache: Dict[str, bytes] = {}
        self.ttl = ttl_seconds
        self.timestamps: Dict[str, float] = {}

    def get(self, key: str) -> Optional[bytes]:
        if key not in self.cache:
            return None

        age = time.time() - self.timestamps[key]
        if age < self.ttl:
            return self.cache[key]

        del self.cache[key]
        del self.timestamps[key]
        return None

    def set(self, key: str, payload: bytes):
        self.cache[key] = payload
        self.timestamps[key] = time.time()

    def clear_all(self):
        self.cache.clear()
        self.timestamps.clear()


_party_image_cache = PartyImageCache()


def clear_all_render_caches():
    """Clear all in-memory render caches."""
    _image_cache.clear_all()
    _card_cache.clear_all()
    _party_image_cache.clear_all()


def _build_party_cache_key(team: list, collection: Optional[dict]) -> str:
    normalized = []
    for member in team:
        char_id = member.get("character_id")
        position = member.get("position")
        if not char_id or not position:
            continue

        star_power = 0
        if collection and str(char_id) in collection:
            star_power = int(collection[str(char_id)].get("star_power", 0))

        normalized.append({
            "character_id": int(char_id),
            "position": int(position),
            "star_power": star_power
        })

    normalized.sort(key=lambda item: item["position"])
    payload = {
        "background": BACKGROUND_IMAGE,
        "overlay": OVERLAY_IMAGE,
        "team": normalized
    }
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()


def _build_card_cache_key(
    icon_url: str,
    overlay_url: str,
    rgb_color: Tuple[int, int, int],
    tolerance: int,
    star_count: int,
    star_emoji_url: Optional[str]
) -> CardCacheKey:
    return (
        icon_url,
        overlay_url,
        rgb_color,
        tolerance,
        star_count,
        star_emoji_url or ""
    )

async def generate_party_card_image(team: list, collection: dict = None) -> Optional[discord.File]:
    """
    Generate a party card image from team members.
    If team is empty, returns just the background image.
    Returns a discord.File with the image, or None if generation fails.
    """
    # If team is empty, return just the background image
    if not team:
        try:
            background = await download_image(BACKGROUND_IMAGE)
            img_bytes = image_to_bytes(background)
            return discord.File(img_bytes, filename="party_card.png")
        except Exception as e:
            print(f"Error generating empty party card image: {e}")
            return None

    try:
        cache_key = _build_party_cache_key(team, collection)
        cached_payload = _party_image_cache.get(cache_key)
        if cached_payload is not None:
            return discord.File(io.BytesIO(cached_payload), filename="party_card.png")

        # Fetch character data from gacha.db
        gacha_conn = await aiosqlite.connect(GACHA_DB, timeout=10.0)

        # Get rarity and icon_url for each character
        char_info_list = []
        for team_member in team:
            char_id = team_member.get("character_id")
            position = team_member.get("position")

            async with gacha_conn.execute(
                "SELECT rarity, icon_url FROM characters WHERE id = ?",
                (char_id,)
            ) as cursor:
                row = await cursor.fetchone()

            if row:
                rarity, icon_url = row
                rgb_color = RARITY_COLORS.get(rarity, (200, 200, 200))

                # Calculate star count from collection data.
                # Keep a minimum of 1 so the card always renders a visible star marker.
                star_count = 1
                if collection and str(char_id) in collection:
                    char_data = collection[str(char_id)]
                    star_power = int(char_data.get("star_power", 0))
                    star_count = int(min(star_power // STAR_POWER_PER_STAR, MAX_STARS))
                    if star_count == 0:
                        star_count = 1

                # Get star emoji image URL based on star tier
                star_tier = ((star_count - 1) // 5) + 1  # 1-5 = tier 1, 6-10 = tier 2, etc.
                star_tier = min(star_tier, 5)  # Cap at tier 5 (rainbow)
                star_emoji_url = STAR_EMOJI_IMAGE.get(star_tier, STAR_EMOJI_IMAGE[1])

                char_info_list.append({
                    "position": position,
                    "icon_url": icon_url or "",
                    "overlay_url": OVERLAY_IMAGE,
                    "rgb_color": rgb_color,
                    "star_count": star_count,
                    "star_emoji_url": star_emoji_url
                })

        await gacha_conn.close()

        if not char_info_list:
            return None

        # Prefetch all unique image assets in parallel to warm the cache
        urls_to_prefetch = {BACKGROUND_IMAGE, OVERLAY_IMAGE}
        for info in char_info_list:
            icon_url = info.get("icon_url")
            if icon_url:
                urls_to_prefetch.add(icon_url)
            star_emoji_url = info.get("star_emoji_url")
            if star_emoji_url:
                urls_to_prefetch.add(star_emoji_url)

        await asyncio.gather(*(download_image(url) for url in urls_to_prefetch))

        # Generate the composite image
        party_img = await create_party_embed_image(BACKGROUND_IMAGE, char_info_list)

        # Convert to bytes and create File object
        img_bytes = image_to_bytes(party_img)
        _party_image_cache.set(cache_key, img_bytes.getvalue())
        return discord.File(img_bytes, filename="party_card.png")

    except Exception as e:
        print(f"Error generating party card image: {e}")
        return None

async def download_image(url: str) -> Image.Image:
    """Download an image from URL and return as PIL Image (with caching)
    
    Images are cached in memory for 10 minutes to avoid repeated downloads
    of the same assets. Subsequent calls for the same URL will be instant.
    """
    # Check cache first
    cached_img = _image_cache.get(url)
    if cached_img is not None:
        return cached_img
    
    # Not in cache, download it with retry + timeout
    timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for attempt in range(DOWNLOAD_MAX_RETRIES + 1):
            try:
                async with session.get(url) as resp:
                    resp.raise_for_status()
                    img_data = await resp.read()
                    img = Image.open(io.BytesIO(img_data)).convert("RGBA")

                    # Store in cache for next time
                    _image_cache.set(url, img)

                    return img
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt >= DOWNLOAD_MAX_RETRIES:
                    raise
                backoff = DOWNLOAD_RETRY_BACKOFF_SECONDS * (2 ** attempt)
                await asyncio.sleep(backoff)


def create_star_sprite(size: int = 40) -> Image.Image:
    """Create a stylized star similar to the provided sample."""
    size = max(6, size)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = Image.new("L", (size, size), 0)
    draw_mask = ImageDraw.Draw(mask)

    cx = cy = size / 2
    r_outer = size * 0.48
    r_inner = r_outer * 0.45
    points = []
    for i in range(10):
        angle = math.radians(-90 + i * 36)
        radius = r_outer if i % 2 == 0 else r_inner
        x = cx + radius * math.cos(angle)
        y = cy + radius * math.sin(angle)
        points.append((x, y))

    draw_mask.polygon(points, fill=255)

    # Horizontal gradient fill
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    c1 = (248, 216, 124)
    c2 = (242, 138, 199)
    for x in range(size):
        t = x / (size - 1) if size > 1 else 0
        r = int(c1[0] + (c2[0] - c1[0]) * t)
        g = int(c1[1] + (c2[1] - c1[1]) * t)
        b = int(c1[2] + (c2[2] - c1[2]) * t)
        for y in range(size):
            px[x, y] = (r, g, b, 255)

    star = Image.composite(grad, Image.new("RGBA", (size, size), (0, 0, 0, 0)), mask)

    # Outline
    outline = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw_outline = ImageDraw.Draw(outline)
    draw_outline.polygon(points, outline=(209, 79, 177, 255), width=max(1, size // 10))
    star = Image.alpha_composite(star, outline)

    # Highlight
    highlight = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw_highlight = ImageDraw.Draw(highlight)
    highlight_points = [(cx, cy - r_inner * 0.6), (cx + r_inner * 0.9, cy), (cx, cy + r_inner * 0.3)]
    draw_highlight.polygon(highlight_points, fill=(255, 255, 255, 90))
    star = Image.alpha_composite(star, highlight)

    return star


def add_stars_diagonal(base_img: Image.Image, count: int = 5, base_size: int = 25, margin: int = 2) -> Image.Image:
    """Overlay stars with identical visual layout."""
    img = base_img.convert("RGBA")
    width, height = img.size

    # Compute sizes for 5 stars (smallest -> largest)
    full_sizes = [int(base_size * (1.22 ** i)) for i in range(5)]

    # Compute positions for all 5 based on smallest -> largest progression
    positions = []
    x = width - margin - full_sizes[0] - int(sum(full_sizes) * 0.5) - 30
    y = height - margin - full_sizes[0] - 3
    positions.append((x, y, full_sizes[0]))

    for i in range(1, 5):
        size = full_sizes[i]
        prev_size = full_sizes[i - 1]
        x += int((prev_size + size) / 2 * 0.65)
        y -= int(size * 0.19)
        positions.append((x, y, full_sizes[i]))

    # Select largest N stars by index so count=1 uses the largest star
    start_idx = max(0, 5 - int(max(1, min(5, count))))
    selected = positions[start_idx:]

    # Prepare sprites largest -> smallest
    sprite_cache = {}
    for _, _, sz in sorted(selected, key=lambda p: p[2], reverse=True):
        if sz not in sprite_cache:
            sprite_cache[sz] = create_star_sprite(sz)

    # Draw from smallest -> largest to keep layering identical
    for x, y, size in sorted(selected, key=lambda p: p[2]):
        star = sprite_cache[size]

        # Clamp to image bounds
        if x >= width or y >= height or x + size <= 0 or y + size <= 0:
            continue

        x = max(0, min(x, width - size))
        y = max(0, min(y, height - size))

        img.alpha_composite(star, (x, y))

    return img


async def add_stars_from_emoji_url(base_img: Image.Image, count: int = 5, star_emoji_url: str = None, base_size: int = 25, margin: int = 2) -> Image.Image:
    """
    Overlay stars using emoji image URLs with diagonal positioning.
    
    Args:
        base_img: Base image to add stars to
        count: Number of stars to display (1-5)
        star_emoji_url: URL to the star emoji image
        base_size: Base size for the first (smallest) star
        margin: Margin from edge
    
    Returns:
        Image with stars overlaid
    """
    img = base_img.convert("RGBA")
    width, height = img.size
    
    if not star_emoji_url or count < 1:
        return img
    
    try:
        # Download star emoji image
        star_sprite = await download_image(star_emoji_url)
    except Exception:
        # If download fails, return original image
        return img
    
    # Compute sizes for 5 stars (smallest -> largest)
    full_sizes = [int(base_size * (1.22 ** i)) for i in range(5)]
    
    # Compute positions for all 5 based on smallest -> largest progression
    positions = []
    x = width - margin - full_sizes[0] - int(sum(full_sizes) * 0.5) - 30
    y = height - margin - full_sizes[0] - 3
    positions.append((x, y, full_sizes[0]))
    
    for i in range(1, 5):
        size = full_sizes[i]
        prev_size = full_sizes[i - 1]
        x += int((prev_size + size) / 2 * 0.65)
        y -= int(size * 0.19)
        positions.append((x, y, full_sizes[i]))
    
    # Select largest N stars by index so count=1 uses the largest star
    start_idx = max(0, 5 - int(max(1, min(5, count))))
    selected = positions[start_idx:]
    
    # Draw from smallest -> largest to keep layering identical
    for x, y, size in sorted(selected, key=lambda p: p[2]):
        # Resize star sprite to fit size
        resized_star = star_sprite.resize((size, size), Image.Resampling.LANCZOS)
        
        # Clamp to image bounds
        if x >= width or y >= height or x + size <= 0 or y + size <= 0:
            continue
        
        x = max(0, min(x, width - size))
        y = max(0, min(y, height - size))
        
        img.alpha_composite(resized_star, (x, y))
    
    return img


async def apply_overlay_to_icon(
    icon_url: str,
    overlay_url: str,
    rgb_color: Tuple[int, int, int],
    tolerance: int = 0,
    star_count: int = 5,
    star_emoji_url: str = None
) -> Image.Image:
    """
    Download icon and overlay, colorize black pixels, add stars, and return image.
    
    Args:
        icon_url: URL to the icon/character image
        overlay_url: URL to the overlay image
        rgb_color: RGB tuple to replace black pixels with (R, G, B)
        tolerance: Tolerance for black pixel detection (0-255)
        star_count: Number of stars to display (1-5)
        star_emoji_url: URL to the star emoji image
    
    Returns:
        PIL Image object (RGBA, 300x300)
    """
    cache_key = _build_card_cache_key(
        icon_url,
        overlay_url,
        rgb_color,
        tolerance,
        star_count,
        star_emoji_url
    )
    cached_card = _card_cache.get(cache_key)
    if cached_card is not None:
        return cached_card

    # Download images
    icon_img = await download_image(icon_url)
    overlay_img = await download_image(overlay_url)
    
    # Resize to 300x300
    icon_img = icon_img.resize((300, 300), Image.Resampling.LANCZOS)
    overlay_img = overlay_img.resize((300, 300), Image.Resampling.LANCZOS)
    
    # Ensure both are RGBA
    if icon_img.mode != 'RGBA':
        icon_img = icon_img.convert('RGBA')
    if overlay_img.mode != 'RGBA':
        overlay_img = overlay_img.convert('RGBA')
    
    # Change black pixels in overlay to specified color
    pixels = overlay_img.load()
    width, height = overlay_img.size
    
    for y in range(height):
        for x in range(width):
            pixel = pixels[x, y]
            
            # Skip if transparent
            if len(pixel) == 4 and pixel[3] == 0:
                continue
            
            r, g, b = pixel[:3]
            
            # Check if pixel is black (within tolerance)
            if r <= tolerance and g <= tolerance and b <= tolerance:
                # Preserve alpha channel
                if len(pixel) == 4:
                    pixels[x, y] = rgb_color + (pixel[3],)
                else:
                    pixels[x, y] = rgb_color
    
    # Composite: icon as base, overlay on top
    result = Image.alpha_composite(icon_img, overlay_img)
    
    # Add stars on top using emoji image
    if star_emoji_url:
        result = await add_stars_from_emoji_url(result, count=star_count, star_emoji_url=star_emoji_url)
    else:
        result = add_stars_diagonal(result, count=star_count)
    
    _card_cache.set(cache_key, result)
    return result


async def create_party_embed_image(
    background_url: str,
    party_characters: list,
) -> Image.Image:
    """
    Create a party embed image with character icons in party slots.
    
    Args:
        background_url: URL to the background image
        party_characters: List of dicts with keys: overlay_url, icon_url, rgb_color, star_count, position
                         Position is 1-6 (will be mapped to PARTY_SLOTS)
    
    Returns:
        PIL Image object (RGBA, 1200x1000 or background size)
    """
    # Download background
    background = await download_image(background_url)
    background = background.convert("RGBA")
    
    result = background.copy()
    
    # Process each character
    for char_info in party_characters:
        position = char_info.get('position', 1) - 1  # Convert to 0-indexed
        
        if position < 0 or position >= len(PARTY_SLOTS):
            continue
        
        left, top, right, bottom = PARTY_SLOTS[position]
        box_w = right - left + 1
        box_h = bottom - top + 1
        
        if box_w <= 0 or box_h <= 0:
            continue
        
        # Create overlay image for this character
        char_img = await apply_overlay_to_icon(
            icon_url=char_info.get('icon_url'),
            overlay_url=char_info.get('overlay_url'),
            rgb_color=char_info.get('rgb_color', (200, 200, 200)),
            tolerance=char_info.get('tolerance', 0),
            star_count=char_info.get('star_count', 5),
            star_emoji_url=char_info.get('star_emoji_url')
        )
        
        # Resize to fit slot
        char_img = char_img.resize((box_w, box_h), Image.Resampling.LANCZOS)
        
        # Composite onto background
        result.alpha_composite(char_img, (left, top))
    
    return result


def image_to_bytes(img: Image.Image) -> io.BytesIO:
    """Convert PIL Image to bytes for Discord embed"""
    bytes_io = io.BytesIO()
    img.save(bytes_io, format='PNG')
    bytes_io.seek(0)
    return bytes_io

def calculate_support_bonus(team: list) -> int:
    """
    Calculate Support Bonus based on shared tags in the party.
    
    Formula: s = a * b^(n-2), where:
    - s is the total support bonus
    - a is BASE_BONUS from config.py
    - b is GROWTH_FACTOR from config.py
    - n is the number of characters sharing the tag
    
    Then sum all tag bonuses and round to nearest whole number.
    
    Args:
        team: List of party members (each with character_id)
    
    Returns:
        Integer representing Support Bonus percentage
    """
    if not team:
        return 0
    
    all_tags = {}
    
    # Collect all tags from all characters in the party
    try:
        conn = sqlite3.connect(GACHA_DB)
        cursor = conn.cursor()
        
        for member in team:
            char_id = member.get("character_id")
            if not char_id:
                continue
                
            # Fetch tags from gacha database
            cursor.execute("SELECT tags FROM characters WHERE id = ?", (int(char_id),))
            row = cursor.fetchone()
            
            if row and row[0]:
                tags_raw = row[0]
                
                # Parse tags from comma-separated string to list
                if isinstance(tags_raw, str):
                    tags = [tag.strip() for tag in tags_raw.split(",") if tag.strip()]
                else:
                    tags = tags_raw if isinstance(tags_raw, list) else []
                
                # Count each tag
                for tag in tags:
                    if tag not in all_tags:
                        all_tags[tag] = 0
                    all_tags[tag] += 1
        
        conn.close()
    except Exception as e:
        print(f"Error calculating support bonus: {e}")
        return 0
    
    # Calculate support bonus: s = a * b^(n-2) per tag, then sum
    total_bonus = 0.0
    for tag, count in all_tags.items():
        # Only calculate bonus if at least 2 characters share the tag
        if count >= 2:
            # Cap logic: count will be treated as higher than 6
            effective_count = min(count, 8)

            tag_bonus = BASE_BONUS * (GROWTH_FACTOR ** (effective_count - 2))
            total_bonus += tag_bonus
    
    return round(total_bonus)