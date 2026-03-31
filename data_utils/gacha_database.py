"""
Gacha Database Manager
Handles all database operations for the gacha system ONLY
Manages gacha.db: Characters, banners, tags, types
Note: Currency, inventory, and stats are managed by fote_database.py
"""

import sqlite3
import aiosqlite
import os
import json
from typing import Optional, List, Dict, Any
from config import DB_DIRECTORY, SPIN_COST, PULL_RATES


# ===== DATABASE PATH =====
GACHA_DB = os.path.join(DB_DIRECTORY, "gacha.db")
_tag_name_to_id_cache: Optional[Dict[str, int]] = None

# ===== DATABASE INITIALIZATION =====

def init_gacha_db():
    """
    Initialize gacha database with required tables
    Called once when the bot starts
    """
    # Create data directory if it doesn't exist
    os.makedirs(DB_DIRECTORY, exist_ok=True)
    
    conn = sqlite3.connect(GACHA_DB)
    cursor = conn.cursor()
    
    # Characters table - stores all rollable characters
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS characters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            rarity INTEGER NOT NULL CHECK(rarity IN (1, 2, 3, 4, 5)),
            home_series TEXT,
            hp INTEGER NOT NULL,
            hp_scaling INTEGER DEFAULT 0,
            mental INTEGER DEFAULT 0,
            mental_scaling INTEGER DEFAULT 0,
            physical INTEGER DEFAULT 0,
            physical_scaling INTEGER DEFAULT 0,
            social INTEGER DEFAULT 0,
            social_scaling INTEGER DEFAULT 0,
            manipulation INTEGER DEFAULT 0,
            manipulation_scaling INTEGER DEFAULT 0,
            adaptability INTEGER DEFAULT 0,
            adaptability_scaling INTEGER DEFAULT 0,
            initiative INTEGER DEFAULT 0,
            initiative_scaling INTEGER DEFAULT 0,
            scaling_points INTEGER DEFAULT 0,
            tags TEXT,            -- Comma-separated tag IDs
            types TEXT,           -- Comma-separated type IDs
            moveslots INTEGER NOT NULL DEFAULT 1,
            unique_moves TEXT,    -- Comma-separated move IDs
            ability_ids TEXT,     -- Comma-separated ability IDs
            has_item_slot BOOLEAN NOT NULL DEFAULT 0,
            image_url TEXT,
            icon_url TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Held items table - stores all available held items
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS held_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            effects TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # Character tags metadata (master list) - NOT character links
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS character_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tag_id INTEGER NOT NULL UNIQUE,
            tag_name TEXT NOT NULL UNIQUE
        )
    """)
    
    # Character types metadata (master list) - NOT character links
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS character_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type_id INTEGER NOT NULL UNIQUE,
            type_name TEXT NOT NULL UNIQUE,
            attribute TEXT NOT NULL CHECK(attribute IN ('physical', 'mental', 'social', 'manipulation', 'adaptability')),
            weaknesses TEXT,     -- Comma-separated type IDs this type is weak to (takes 2x damage)
            resistances TEXT,    -- Comma-separated type IDs this type resists (takes 0.5x damage)
            immunities TEXT      -- Comma-separated type IDs this type is immune to (takes 0x damage)
        )
    """)
    
    # Moves table - stores all available moves
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS moves (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            type_id INTEGER NOT NULL,
            power INTEGER DEFAULT 100,              -- None = Status Move
            accuracy INTEGER DEFAULT 100,           -- None = Status Move / Guarenteed Hit
            cooldown INTEGER NOT NULL DEFAULT 0,
            description TEXT,
            tags TEXT,
            effects TEXT,
            is_character_specific BOOLEAN NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(type_id) REFERENCES character_types(type_id)
        )
    """)
    
    # Abilities table - stores all available abilities
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS abilities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            trigger TEXT,
            effects TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # Banners table - different gacha pools
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS banners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            active BOOLEAN DEFAULT 1,
            featured BOOLEAN DEFAULT 0,
            characters TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.commit()
    conn.close()
    print("✅ Gacha database initialized")


# ===== GACHA DATABASE QUERIES =====

def _row_to_dict(cursor, row) -> Dict[str, Any]:
    """Convert a sqlite3 row tuple to a dictionary using cursor.description"""
    if not row or not cursor.description:
        return {}
    try:
        # cursor.description is a list of tuples, first element is column name
        columns = [desc[0] if isinstance(desc, (tuple, list)) else str(desc) for desc in cursor.description]
        record = dict(zip(columns, row))
        return record
    except (TypeError, IndexError, AttributeError):
        # Fallback: return empty dict if we can't parse description
        return {}


async def get_all_characters() -> List[Dict[str, Any]]:
    """Get all characters from the database"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM characters ORDER BY rarity DESC, name") as cursor:
            rows = await cursor.fetchall()
            chars = [_row_to_dict(cursor, row) for row in rows]
            return [_enforce_moveslots_minimum(c) for c in chars]


async def get_character_by_id(character_id: int) -> Optional[Dict[str, Any]]:
    """Get a specific character by ID"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM characters WHERE id = ?", (character_id,)) as cursor:
            row = await cursor.fetchone()
            char = _row_to_dict(cursor, row) if row else None
            if char:
                char = _enforce_moveslots_minimum(char)
            return char


async def get_character_tags(character_id: int) -> List[str]:
    """Get resolved tag names for a character based on stored tag IDs"""
    async with aiosqlite.connect(GACHA_DB) as db:
        # Get tag ids stored on character (comma-separated)
        async with db.execute(
            "SELECT tags FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            tag_ids = _parse_id_list(row[0])
            if not tag_ids:
                return []
        # Resolve names from metadata table
        placeholders = ",".join(["?"] * len(tag_ids))
        async with db.execute(
            f"SELECT tag_name FROM character_tags WHERE tag_id IN ({placeholders}) ORDER BY tag_name",
            tag_ids
        ) as cursor:
            rows = await cursor.fetchall()
            return [row[0] for row in rows]


async def get_character_types(character_id: int) -> List[str]:
    """Get resolved type names for a character based on stored type IDs"""
    async with aiosqlite.connect(GACHA_DB) as db:
        # Get type ids stored on character (comma-separated)
        async with db.execute(
            "SELECT types FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            type_ids = _parse_id_list(row[0])
            if not type_ids:
                return []
        # Resolve names from metadata table
        placeholders = ",".join(["?"] * len(type_ids))
        async with db.execute(
            f"SELECT type_name FROM character_types WHERE type_id IN ({placeholders}) ORDER BY type_name",
            type_ids
        ) as cursor:
            rows = await cursor.fetchall()
            return [row[0] for row in rows]
        # Get type ids stored on character (comma-separated)
        async with db.execute(
            "SELECT types FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            type_ids = _parse_id_list(row[0])
            if not type_ids:
                return []
        # Resolve names from metadata table
        placeholders = ",".join(["?"] * len(type_ids))
        async with db.execute(
            f"SELECT type_name FROM character_types WHERE type_id IN ({placeholders}) ORDER BY type_name",
            type_ids
        ) as cursor:
            rows = await cursor.fetchall()
            return [row[0] for row in rows]


def _parse_id_list(csv_ids: str) -> List[int]:
    """Parse a comma-separated list of IDs into a list of ints"""
    if not csv_ids:
        return []
    try:
        return [int(x.strip()) for x in csv_ids.split(',') if x.strip().isdigit()]
    except Exception:
        return []


def get_tag_name_to_id_map(force_refresh: bool = False) -> Dict[str, int]:
    """Return a cached mapping of normalized tag name to tag_id from gacha.db."""
    global _tag_name_to_id_cache

    if not force_refresh and isinstance(_tag_name_to_id_cache, dict):
        return _tag_name_to_id_cache

    mapping: Dict[str, int] = {}
    try:
        with sqlite3.connect(GACHA_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT tag_id, tag_name FROM character_tags")
            for tag_id_raw, tag_name_raw in cursor.fetchall():
                try:
                    tag_id = int(tag_id_raw)
                except (TypeError, ValueError):
                    continue

                tag_name = str(tag_name_raw).strip().lower().replace("_", " ")
                if tag_name:
                    mapping[tag_name] = tag_id
    except Exception:
        mapping = {}

    _tag_name_to_id_cache = mapping
    return mapping


async def get_character_by_name(character_name: str) -> Optional[Dict[str, Any]]:
    """Get character by name from gacha.db"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT * FROM characters WHERE name = ?",
            (character_name,)
        ) as cursor:
            row = await cursor.fetchone()
            char = _row_to_dict(cursor, row) if row else None
            if char:
                char = _enforce_moveslots_minimum(char)
            return char


async def get_active_banners() -> List[Dict[str, Any]]:
    """Get all active banners"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT * FROM banners WHERE active = 1 ORDER BY featured DESC, name"
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]


async def get_all_banners() -> List[Dict[str, Any]]:
    """Get all banners (including inactive ones)"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT * FROM banners ORDER BY featured DESC, name"
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]

async def get_banner_characters(banner_id: int) -> List[int]:
    """Get all character IDs in a banner from the banners table"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT characters FROM banners WHERE id = ?",
            (banner_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return json.loads(row[0])
            return []

async def calculate_pity_cost(banner_id: int, target_rarity: int) -> int:
    """
    Calculate the cost (in currency) needed to guarantee a character of a specific rarity.
    
    Formula: SPIN_COST * (number of chars of that rarity in banner) / (pull rate %)
    """
    # Get all character IDs in the banner
    banner_char_ids = await get_banner_characters(banner_id)
    
    if not banner_char_ids:
        return 0
    
    # Get all characters and filter by rarity
    all_chars = await get_all_characters()
    chars_of_rarity = [
        c for c in all_chars 
        if c['id'] in banner_char_ids and c['rarity'] == target_rarity
    ]
    
    count_of_rarity = len(chars_of_rarity)
    
    if count_of_rarity == 0:
        return 0
    
    # Get pull rate for this rarity
    pull_rate = PULL_RATES.get(target_rarity, 0)
    
    if pull_rate == 0:
        return 0
    
    # Calculate: cost = SPIN_COST * (count / pull_rate) * 10
    pity_cost = int(SPIN_COST * (count_of_rarity / pull_rate) * 10)
    
    return pity_cost


# ===== MOVE QUERIES =====

def _enforce_moveslots_minimum(char_data: dict) -> dict:
    """Ensure moveslots is at least (number of types + 1)"""
    types_csv = char_data.get('types') or ''
    type_count = len([t for t in types_csv.split(',') if t.strip()])
    min_moveslots = max(1, type_count + 1)
    if 'moveslots' not in char_data or char_data['moveslots'] is None or char_data['moveslots'] < min_moveslots:
        char_data['moveslots'] = min_moveslots
    return char_data

async def get_move_by_id(move_id: int) -> Optional[Dict[str, Any]]:
    """Get a specific move by ID"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            WHERE moves.id = ?
            """,
            (move_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None


async def get_all_moves() -> List[Dict[str, Any]]:
    """Get all available moves"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            ORDER BY moves.name
            """
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]


async def get_moves_by_type(type_id: int) -> List[Dict[str, Any]]:
    """Get all moves of a specific type"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            WHERE moves.type_id = ?
            ORDER BY moves.name
            """,
            (type_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]


async def get_character_type_ids(character_id: int) -> List[int]:
    """Get type IDs for a character (parsed from characters.types column)"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT types FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return _parse_id_list(row[0])
            return []


async def get_all_types() -> List[Dict[str, Any]]:
    """Get all character types from the metadata table"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT type_id, type_name, attribute, weaknesses, resistances, immunities FROM character_types ORDER BY type_id"
        ) as cursor:
            rows = await cursor.fetchall()
            result = []
            for row in rows:
                result.append({
                    'id': row[0],
                    'name': row[1],
                    'attribute': row[2],
                    'weaknesses': row[3],
                    'resistances': row[4],
                    'immunities': row[5]
                })
            return result

async def get_type_info(type_id: int) -> Optional[Dict[str, Any]]:
    """Get type information by type_id"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT type_id, type_name, attribute, weaknesses, resistances, immunities FROM character_types WHERE type_id = ?",
            (type_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    'type_id': row[0],
                    'type_name': row[1],
                    'attribute': row[2],
                    'weaknesses': row[3],
                    'resistances': row[4],
                    'immunities': row[5]
                }
            return None

async def get_basic_moves() -> List[Dict[str, Any]]:
    """Get all basic moves (available to all characters)"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            WHERE moves.is_character_specific = 0
            ORDER BY moves.name
            """
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]
        
async def get_move_by_name(name: str) -> Optional[Dict[str, Any]]:
    """Get a specific move by name"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            WHERE moves.name = ?
            """,
            (name,)
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None


async def get_moves_by_tag(tag: str) -> List[Dict[str, Any]]:
    """Get all moves that have the specified tag"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            """
            SELECT moves.*, character_types.attribute, character_types.type_name AS type
            FROM moves
            JOIN character_types ON moves.type_id = character_types.type_id
            WHERE moves.tags LIKE ?
            ORDER BY moves.name
            """,
            (f"%{tag}%",)
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]

async def get_character_specific_moves(character_id: int) -> list[dict]:
    """Get all unique moves associated with a character (as a list)"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT unique_moves FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            move_ids = _parse_id_list(row[0])
            if not move_ids:
                return []
            placeholders = ",".join(["?"] * len(move_ids))
            async with db.execute(
                f"""
                SELECT moves.*, character_types.attribute, character_types.type_name AS type
                FROM moves
                JOIN character_types ON moves.type_id = character_types.type_id
                WHERE moves.id IN ({placeholders})
                ORDER BY moves.name
                """,
                move_ids
            ) as move_cursor:
                rows = await move_cursor.fetchall()
                return [_row_to_dict(move_cursor, row) for row in rows]

async def get_all_character_specific_moves() -> List[Dict[str, Any]]:
    """Get all character-specific moves in the database"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM moves WHERE is_character_specific = 1 ORDER BY name") as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]


async def get_characters_learning_move(move_id: int) -> List[Dict[str, Any]]:
    """Get all characters that learn a specific move"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM characters ORDER BY name") as cursor:
            rows = await cursor.fetchall()

            matched_characters = []
            for row in rows:
                char = _row_to_dict(cursor, row)
                unique_moves_csv = char.get("unique_moves")
                if not unique_moves_csv:
                    continue

                unique_move_ids = _parse_id_list(str(unique_moves_csv))
                if move_id in unique_move_ids:
                    matched_characters.append(char)

            return matched_characters

# ===== ABILITY QUERIES =====

async def get_ability_by_id(ability_id: int) -> Optional[Dict[str, Any]]:
    """Get a specific ability by ID"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM abilities WHERE id = ?", (ability_id,)) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None


async def get_character_ability(character_id: int) -> Optional[Dict[str, Any]]:
    """Get all abilities associated with a character (as a list)"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute(
            "SELECT ability_ids FROM characters WHERE id = ?",
            (character_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            ability_ids = _parse_id_list(row[0])
            if not ability_ids:
                return []
            placeholders = ",".join(["?"] * len(ability_ids))
            async with db.execute(
                f"SELECT * FROM abilities WHERE id IN ({placeholders}) ORDER BY name",
                ability_ids
            ) as ability_cursor:
                rows = await ability_cursor.fetchall()
                return [_row_to_dict(ability_cursor, row) for row in rows]

async def get_all_abilities() -> List[Dict[str, Any]]:
    """Get all available abilities"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM abilities ORDER BY name") as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]
        
async def get_abilities_by_trigger(trigger: str) -> list[dict]:
    """
    Get all abilities with a specific trigger value.
    """
    import aiosqlite
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM abilities WHERE trigger = ? ORDER BY name", (trigger,)) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]

async def get_ability_by_name(name: str) -> Optional[Dict[str, Any]]:
    """Get a specific ability by name"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM abilities WHERE name = ?", (name,)) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None


async def get_characters_with_ability(ability_id: int) -> List[Dict[str, Any]]:
    """Get all characters that have a specific ability"""
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM characters ORDER BY name") as cursor:
            rows = await cursor.fetchall()

            matched_characters = []
            for row in rows:
                char = _row_to_dict(cursor, row)
                ability_ids_csv = char.get("ability_ids")
                if not ability_ids_csv:
                    continue

                ability_ids = _parse_id_list(str(ability_ids_csv))
                if ability_id in ability_ids:
                    matched_characters.append(char)

            return matched_characters

        
# ===== HELD ITEM HELPERS =====

async def get_held_item_by_id(item_id: int) -> Optional[Dict[str, Any]]:
    """
    Get a held item by its ID from the held_items table
    """
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM held_items WHERE id = ?", (item_id,)) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None

async def get_all_held_items() -> List[Dict[str, Any]]:
    """
    Get all held items from the held_items table
    """
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM held_items ORDER BY name") as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(cursor, row) for row in rows]

async def get_held_item_by_name(name: str) -> Optional[Dict[str, Any]]:
    """
    Get a held item by its name from the held_items table
    """
    async with aiosqlite.connect(GACHA_DB) as db:
        async with db.execute("SELECT * FROM held_items WHERE name = ?", (name,)) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(cursor, row) if row else None