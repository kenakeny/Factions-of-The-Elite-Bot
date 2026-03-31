"""
Autocomplete utilities
Shared autocomplete helpers for bot commands
"""

import re
import discord
from discord import app_commands
from data_utils import fote_database as fote_db
from data_utils import gacha_database as gacha_db


async def banner_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for banner selection"""
    banners = await gacha_db.get_active_banners()
    return [
        app_commands.Choice(name=banner["name"], value=banner["name"])
        for banner in banners
    ]


async def faction_name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for faction names from fote.db factions table."""
    conn = await fote_db.get_async_connection()
    try:
        async with conn.execute("SELECT faction_name FROM factions ORDER BY faction_name") as cursor:
            rows = await cursor.fetchall()
    finally:
        await conn.close()

    current_lower = (current or "").lower().strip()
    faction_names = [str(row[0]) for row in rows if row and row[0]]
    filtered = [name for name in faction_names if current_lower in name.lower()][:25]

    return [app_commands.Choice(name=name, value=name) for name in filtered]


def _character_name_matches_terms(char_name: str, terms: list[str]) -> bool:
    """Return True when all search terms match at least one word fragment in name."""
    if not terms:
        return True

    name_words = [w for w in re.split(r"[^a-z0-9]+", char_name.lower()) if w]
    return all(any(term in word for word in name_words) for term in terms)


def _parse_rarity_and_name_filter(
    current_lower: str,
    allow_sp_filter: bool,
) -> tuple[int | None, str]:
    """Parse rarity token from input and return (rarity_filter, remaining_name_filter)."""
    rarity_filter = None
    name_filter = current_lower

    # Parse bracketed rarity like [n], [r], [sr], [ssr], [sp].
    rarity_pattern = r"\[(n|r|sr|ssr|sp)\]" if allow_sp_filter else r"\[(n|r|sr|ssr)\]"
    m = re.search(rarity_pattern, current_lower)
    if m:
        label = m.group(1)
        name_filter = current_lower.replace(f"[{label}]", "").strip()
        rarity_filter = {"n": 1, "r": 2, "sr": 3, "ssr": 4, "sp": 5}.get(label)
        return rarity_filter, name_filter

    # Parse plain tokens only when standalone to avoid treating names like "Nagumo" as rarity "N".
    rarity_tokens = [
        ("sp", 5),
        ("ssr", 4),
        ("sr", 3),
        ("r", 2),
        ("n", 1),
    ] if allow_sp_filter else [
        ("ssr", 4),
        ("sr", 3),
        ("r", 2),
        ("n", 1),
    ]
    for token, rarity in rarity_tokens:
        if current_lower == token or current_lower.startswith(f"{token} "):
            rarity_filter = rarity
            name_filter = current_lower[len(token):].strip()
            break

    return rarity_filter, name_filter


def _filter_characters_for_autocomplete(
    characters: list,
    current: str,
    exclude_sp: bool = False,
    allow_sp_filter: bool = True,
    return_value_type: str = "id",
) -> list[app_commands.Choice[str]]:
    """Shared filtering logic for character autocomplete."""
    filtered_chars = characters if not exclude_sp else [c for c in characters if c.get("rarity") != 5]

    current_lower = (current or "").lower().strip()
    rarity_filter, name_filter = _parse_rarity_and_name_filter(current_lower, allow_sp_filter)
    name_terms = [term for term in name_filter.split() if term]

    def matches(character: dict) -> bool:
        if rarity_filter is not None and character.get("rarity") != rarity_filter:
            return False
        return _character_name_matches_terms(character["name"], name_terms)

    filtered_sorted = sorted(
        [c for c in filtered_chars if matches(c)],
        key=lambda c: (-c["rarity"], c["name"]),
    )[:25]

    rarity_labels = {1: "[N]", 2: "[R]", 3: "[SR]", 4: "[SSR]", 5: "[SP]"}

    return [
        app_commands.Choice(
            name=f"{rarity_labels.get(c['rarity'], '[?]')} {c['name']}",
            value=str(c["id"]) if return_value_type == "id" else c["name"],
        )
        for c in filtered_sorted
    ]


async def pity_character_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for pity character selection (non-SP characters only)"""
    all_chars = await gacha_db.get_all_characters()
    return _filter_characters_for_autocomplete(
        all_chars,
        current,
        exclude_sp=True,
        return_value_type="id",
    )


async def character_name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for view-character (SP visible only if user already owns at least one SP)."""
    all_chars = await gacha_db.get_all_characters()

    user_inventory = await fote_db.get_user_inventory(interaction.user.id)
    owned_ids = set(user_inventory)
    user_owns_sp = any(c["id"] in owned_ids and c.get("rarity") == 5 for c in all_chars)

    if not user_owns_sp:
        all_chars = [c for c in all_chars if c.get("rarity") != 5]

    return _filter_characters_for_autocomplete(
        all_chars,
        current,
        exclude_sp=False,
        allow_sp_filter=user_owns_sp,
        return_value_type="name",
    )


async def move_name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for move name selection"""
    all_moves = await gacha_db.get_all_moves()
    current_lower = (current or "").lower().strip()

    filtered_sorted = sorted(
        [m for m in all_moves if current_lower in m["name"].lower()],
        key=lambda m: m["name"],
    )[:25]

    return [
        app_commands.Choice(name=m["name"], value=m["name"])
        for m in filtered_sorted
    ]


async def ability_name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for ability name selection"""
    all_abilities = await gacha_db.get_all_abilities()
    current_lower = (current or "").lower().strip()

    filtered_sorted = sorted(
        [a for a in all_abilities if current_lower in a["name"].lower()],
        key=lambda a: a["name"],
    )[:25]

    return [
        app_commands.Choice(name=a["name"], value=a["name"])
        for a in filtered_sorted
    ]


async def move_tag_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete for move tag selection"""
    all_moves = await gacha_db.get_all_moves()
    current_lower = (current or "").lower().strip()

    tags_set = set()
    for move in all_moves:
        if move.get("tags"):
            move_tags = [tag.strip() for tag in move["tags"].split(",")]
            tags_set.update(move_tags)

    filtered_tags = sorted([tag for tag in tags_set if current_lower in tag.lower()])[:25]

    def prettify_tag(tag: str) -> str:
        return " ".join(word.capitalize() for word in tag.replace("_", " ").split())

    return [
        app_commands.Choice(name=prettify_tag(tag), value=tag.lower())
        for tag in filtered_tags
    ]
