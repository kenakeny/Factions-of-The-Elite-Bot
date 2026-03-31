"""
FOTE Database Manager
Handles all database operations for the FOTE game system
Manages fote.db: Players, factions, shop, currency, inventory, and gacha stats
"""

import sqlite3
import aiosqlite
import os
import json
from typing import Optional, List, Dict, Any
from config import DB_DIRECTORY

# ---------------- DATABASE PATH ----------------

FOTE_DB = os.path.join(DB_DIRECTORY, "fote.db")

# ---------------- CONNECTION ----------------

def get_connection():
    """Get synchronous database connection (for legacy code)"""
    conn = sqlite3.connect(FOTE_DB, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode for better concurrency
    return conn

async def get_async_connection():
    """Get asynchronous database connection (for Discord commands)"""
    conn = await aiosqlite.connect(FOTE_DB, timeout=10.0)
    await conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode for better concurrency
    return conn

# ---------------- INITIALIZATION ----------------

def init_fote_db():
    """Initialize the FOTE database with all required tables"""
    # Create data directory if it doesn't exist
    os.makedirs(DB_DIRECTORY, exist_ok=True)
    
    conn = sqlite3.connect(FOTE_DB, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode for better concurrency
    cursor = conn.cursor()

    # -------- PLAYERS TABLE --------
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS players (
        player_id INTEGER PRIMARY KEY,
        username TEXT NOT NULL,
        faction TEXT NOT NULL,
        private_points INTEGER NOT NULL,
        items TEXT,                                         -- JSON: {"Faction Transfer Ticket": 1, "Contract": 2}
        face_card TEXT,                                     -- Face cards ONLY (King / Queen / Jack)
        has_face_card INTEGER DEFAULT 0,
        ace_cards INTEGER DEFAULT 0,                        -- Ace cards are NOT items
        stardust INTEGER NOT NULL DEFAULT 0,                -- Gacha Currency
        has_freebie BOOLEAN DEFAULT 1,                      -- Daily freebie (1 = has freebie, 0 = used)
        held_items TEXT,                                    -- Comma-separated held item IDs that user has unlocked
        pity_meter INTEGER NOT NULL DEFAULT 0,              -- Pity system
        pity_character INTEGER,                             -- Pity character (references characters.id in gacha.db)
        pity_character_cost INTEGER,                        -- Pity cost for the selected character (NULL if no character selected)
        player_gacha_stats TEXT,                            -- JSON: user gacha stats
        gacha_collection TEXT,                              -- JSON: user gacha collection
        gacha_parties TEXT,                                 -- JSON: user gacha party list
        gauntlet_points INTEGER NOT NULL DEFAULT 1,         
        campaign_stage TEXT,                                -- JSON: user gacha campaign stage list
        tutorial_stage INTEGER NOT NULL DEFAULT 1,          -- The tutorial stage the user is on
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # -------- FACTIONS TABLE --------
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS factions (
        faction_name TEXT PRIMARY KEY,
        role_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        member_count INTEGER NOT NULL,
        member_cap INTEGER NOT NULL,
        faction_points INTEGER NOT NULL,
        income_multiplier REAL,
        face_card_count INTEGER DEFAULT 0,
        upgrade_level INTEGER DEFAULT 0,        -- Upgrade system
        upgrade_progress INTEGER DEFAULT 0,     -- Modular upgrades
        faction_gacha_stats TEXT                -- JSON: faction gacha stats
    )
    """)

    # -------- SHOP TABLE --------
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS shop (
        item_name TEXT PRIMARY KEY,
        price INTEGER NOT NULL,
        stock INTEGER                   -- NULL = infinite stock
    )
    """)

    conn.commit()
    conn.close()
    print("✅ FOTE database initialized")

# ===== USERNAME UPDATE OPERATION =====

async def update_username(user_id: int, new_username: str) -> bool:
    """
    Update the username for a given user_id in the database.
    Returns True if a row was updated, False otherwise.
    """
    db_path = os.path.join(DB_DIRECTORY, "fote.db")
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute(
            "UPDATE users SET username = ? WHERE player_id = ?",
            (new_username, user_id)
        )
        await db.commit()
        return cursor.rowcount > 0

# ===== ASYNC FREEBIE OPERATIONS =====

async def has_user_freebie(user_id: int) -> bool:
    """Check if user has their daily freebie available"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT has_freebie FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] == 1 if row else False

async def use_freebie(user_id: int) -> bool:
    """Mark freebie as used (set to 0). Returns True if successful, False if no freebie available."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        # Check if they have a freebie
        async with db.execute(
            "SELECT has_freebie FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or row[0] == 0:
                return False
        
        # Mark freebie as used
        await db.execute(
            "UPDATE players SET has_freebie = 0 WHERE player_id = ?",
            (user_id,)
        )
        await db.commit()
        return True

async def reset_all_freebies():
    """Reset all users' freebies to 1 at midnight UTC. Call this function daily."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        # Update all player freebies to 1
        await db.execute("UPDATE players SET has_freebie = 1")
        await db.commit()

async def initialize_user_freebie(user_id: int) -> bool:
    """Initialize freebie for a new user (set to 1 on first creation). Returns True if successful, False if user not found."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        cursor = await db.execute(
            "UPDATE players SET has_freebie = 1 WHERE player_id = ?",
            (user_id,)
        )
        await db.commit()
        return cursor.rowcount > 0

# ===== ASYNC STARDUST OPERATIONS =====

async def get_stardust(user_id: int) -> int:
    """Get user's currency balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT stardust FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def add_stardust(user_id: int, amount: int):
    """Add currency to user's balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            UPDATE players
            SET stardust = stardust + ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()


async def remove_stardust(user_id: int, amount: int) -> bool:
    """
    Remove currency from user's balance
    Returns True if successful, False if insufficient funds
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        # Check current balance
        async with db.execute(
            "SELECT stardust FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            current = row[0] if row else 0
        
        if current < amount:
            return False
        
        # Deduct currency
        await db.execute("""
            UPDATE players
            SET stardust = stardust - ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()
        return True


# ===== ASYNC GAUNTLET POINT OPERATIONS =====

async def get_gauntlet_points(user_id: int) -> int:
    """Get user's gauntlet points balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gauntlet_points FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def add_gauntlet_points(user_id: int, amount: int):
    """Add gauntlet points to user's balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            UPDATE players
            SET gauntlet_points = gauntlet_points + ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()


async def set_gauntlet_points(user_id: int, amount: int):
    """Set user's gauntlet points to a specific value"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            UPDATE players
            SET gauntlet_points = ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()


async def reset_all_gauntlet_points(amount: int = 1):
    """Set gauntlet points for all players to a specific value."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            UPDATE players
            SET gauntlet_points = ?
            """,
            (amount,),
        )
        await db.commit()


async def remove_gauntlet_points(user_id: int, amount: int) -> bool:
    """
    Remove gauntlet points from user's balance.
    Returns True if successful, False if insufficient points.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gauntlet_points FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            current = row[0] if row else 0

        if current < amount:
            return False

        await db.execute("""
            UPDATE players
            SET gauntlet_points = gauntlet_points - ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()
        return True


# ===== ASYNC FACTION POINTS OPERATIONS =====

async def get_faction_points(faction_name: str) -> int:
    """Get faction's faction points balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT faction_points FROM factions WHERE faction_name = ?",
            (faction_name,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def add_faction_points(faction_name: str, amount: int):
    """Add faction points to faction's balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            UPDATE factions
            SET faction_points = faction_points + ?
            WHERE faction_name = ?
        """, (amount, faction_name))
        await db.commit()


async def remove_faction_points(faction_name: str, amount: int) -> bool:
    """
    Remove faction points from faction's balance.
    Returns True if successful, False if insufficient points.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT faction_points FROM factions WHERE faction_name = ?",
            (faction_name,)
        ) as cursor:
            row = await cursor.fetchone()
            current = row[0] if row else 0

        if current < amount:
            return False

        await db.execute("""
            UPDATE factions
            SET faction_points = faction_points - ?
            WHERE faction_name = ?
        """, (amount, faction_name))
        await db.commit()
        return True


async def get_player_faction(user_id: int) -> str | None:
    """Get a player's faction."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT faction FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


# ===== ASYNC GAUNTLET EVENT STATE OPERATIONS =====

async def ensure_gauntlet_runtime_table() -> None:
    """Ensure runtime gauntlet state table exists."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS gauntlet_runtime_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                battle_format TEXT NOT NULL,
                registration_end_ts INTEGER NOT NULL,
                registration_limit INTEGER NOT NULL,
                event_end_ts INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                registered_user_ids TEXT NOT NULL,
                started INTEGER NOT NULL DEFAULT 0,
                closed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.commit()


async def load_gauntlet_runtime_state() -> dict[str, Any] | None:
    """Load persisted gauntlet runtime state, if present."""
    await ensure_gauntlet_runtime_table()
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            """
            SELECT battle_format, registration_end_ts, registration_limit, event_end_ts,
                   guild_id, channel_id, registered_user_ids, started, closed
            FROM gauntlet_runtime_state
            WHERE id = 1
            """
        ) as cursor:
            row = await cursor.fetchone()

        if not row:
            return None

        registered_raw = row[6]
        try:
            registered_user_ids = json.loads(registered_raw)
            if not isinstance(registered_user_ids, list):
                registered_user_ids = []
        except (TypeError, json.JSONDecodeError):
            registered_user_ids = []

        return {
            "battle_format": str(row[0] or "").strip().lower(),
            "registration_end_ts": int(row[1] or 0),
            "registration_limit": int(row[2] or 0),
            "event_end_ts": int(row[3] or 0),
            "guild_id": int(row[4] or 0),
            "channel_id": int(row[5] or 0),
            "registered_user_ids": [int(x) for x in registered_user_ids if str(x).isdigit() or isinstance(x, int)],
            "started": bool(int(row[7] or 0)),
            "closed": bool(int(row[8] or 0)),
        }


async def save_gauntlet_runtime_state(state: dict[str, Any]) -> None:
    """Persist current gauntlet runtime state."""
    await ensure_gauntlet_runtime_table()

    registered_user_ids = state.get("registered_user_ids", [])
    if not isinstance(registered_user_ids, list):
        registered_user_ids = []

    normalized_registered = []
    for user_id in registered_user_ids:
        try:
            normalized_registered.append(int(user_id))
        except (TypeError, ValueError):
            continue

    payload = (
        str(state.get("battle_format") or "1v1").strip().lower(),
        int(state.get("registration_end_ts") or 0),
        int(state.get("registration_limit") or 0),
        int(state.get("event_end_ts") or 0),
        int(state.get("guild_id") or 0),
        int(state.get("channel_id") or 0),
        json.dumps(normalized_registered),
        1 if bool(state.get("started", False)) else 0,
        1 if bool(state.get("closed", False)) else 0,
    )

    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            INSERT INTO gauntlet_runtime_state (
                id, battle_format, registration_end_ts, registration_limit,
                event_end_ts, guild_id, channel_id, registered_user_ids, started, closed
            )
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                battle_format = excluded.battle_format,
                registration_end_ts = excluded.registration_end_ts,
                registration_limit = excluded.registration_limit,
                event_end_ts = excluded.event_end_ts,
                guild_id = excluded.guild_id,
                channel_id = excluded.channel_id,
                registered_user_ids = excluded.registered_user_ids,
                started = excluded.started,
                closed = excluded.closed
            """,
            payload,
        )
        await db.commit()


async def clear_gauntlet_runtime_state() -> None:
    """Clear persisted gauntlet runtime state."""
    await ensure_gauntlet_runtime_table()
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("DELETE FROM gauntlet_runtime_state WHERE id = 1")
        await db.commit()

# ===== PARTY INITIALIZATION =====

def _initialize_party_slots() -> str:
    """
    Create the initial gacha_parties JSON structure with 11 party slots.
    Slots 1-10 are standard parties (only the first 4 unlocked initially).
    Slot 11 is the dedicated Gauntlet Party.
    Returns JSON string.
    """
    standard_parties = [
        {
            "slot": i + 1,
            "name": None,
            "type": None,
            "support_bonus": 0,
            "team": [],
            "is_unlocked": i < 4,  # Only slots 1-4 are unlocked initially
            "is_active": False,
            "created_at": None,
            "updated_at": None
        }
        for i in range(10)
    ]

    gauntlet_party = {
        "slot": 11,
        "name": "Gauntlet Party",
        "type": None,
        "support_bonus": 0,
        "team": [],
        "is_unlocked": True,
        "is_active": False,
        "created_at": None,
        "updated_at": None
    }

    parties = {
        "parties": [*standard_parties, gauntlet_party]
    }
    return json.dumps(parties, indent=2)


async def initialize_player_parties(user_id: int) -> bool:
    """
    Initialize gacha_parties for a new player with standard + gauntlet slots.
    Returns True if successful, False otherwise.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        parties_json = _initialize_party_slots()
        await db.execute(
            "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
            (parties_json, user_id)
        )
        await db.commit()
        return True

async def update_party_support_bonus(user_id: int, slot: int, support_bonus: float) -> bool:
    """
    Update the support_bonus field for a party slot.
    Returns True if successful, False otherwise.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current parties data
        async with db.execute(
            "SELECT gacha_parties FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return False
        
        try:
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if slot < 1 or slot > len(parties_list):
                return False
            
            # Update support_bonus for the party
            parties_list[slot - 1]["support_bonus"] = round(support_bonus)
            parties_data["parties"] = parties_list
            
            # Save back to database with proper indentation
            await db.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), user_id)
            )
            await db.commit()
            return True
        except (json.JSONDecodeError, IndexError, TypeError):
            return False

# ===== ASYNC PRIVATE POINTS OPERATIONS =====

async def get_private_points(user_id: int) -> int:
    """Get user's private points balance"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT private_points FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def remove_private_points(user_id: int, amount: int) -> bool:
    """
    Remove private points from user's balance
    Returns True if successful, False if insufficient funds
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        # Check current balance
        async with db.execute(
            "SELECT private_points FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            current = row[0] if row else 0
        
        if current < amount:
            return False
        
        # Deduct private points
        await db.execute("""
            UPDATE players
            SET private_points = private_points - ?
            WHERE player_id = ?
        """, (amount, user_id))
        await db.commit()
        return True


# ===== ASYNC INVENTORY OPERATIONS =====

async def get_user_inventory(user_id: int) -> List[int]:
    """
    Get all character IDs in user's inventory (gacha_collection JSON)
    Returns list of character_id values
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            try:
                collection = json.loads(row[0])
                return [int(char_id) for char_id in collection.keys()] if isinstance(collection, dict) else []
            except (json.JSONDecodeError, TypeError):
                return []


async def add_to_collection(user_id: int, character_id: int, banner_id: Optional[int] = None):
    """
    Add a character to user's inventory or increment dupe count
    New format: {"char_id": {"pulls": 1, "star_power": 100, "stars": 1, ...}, ...}
    """
    from config import STAR_POWER_PER_RARITY, STAR_POWER_PER_STAR, MAX_STARS, SCALING_PER_STAR
    from data_utils import gacha_database as gacha_db
    
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection_json = row[0] if row and row[0] else "{}"
                collection = json.loads(collection_json)
                # Ensure it's a dict, not a list
                if not isinstance(collection, dict):
                    collection = {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Get character base stats from gacha.db
        character = await gacha_db.get_character_by_id(character_id)
        if not character:
            return  # Character not found, can't add
        
        rarity = character.get('rarity', 1)
        star_power_gain = STAR_POWER_PER_RARITY.get(rarity, 100)
        base_scaling = int(float(character.get('scaling_points', 0) or 0))
        
        max_power = MAX_STARS * STAR_POWER_PER_STAR

        if char_id_str in collection:
            # Character exists - increment pulls and star power
            char_data = collection[char_id_str]
            old_stars = min(int(char_data.get('stars', 0)), MAX_STARS)
            char_data['pulls'] += 1
            char_data['star_power'] = min(
                char_data['star_power'] + star_power_gain,
                max_power
            )
            new_stars = min(
                char_data['star_power'] // STAR_POWER_PER_STAR,
                MAX_STARS
            )
            char_data['stars'] = new_stars
            # Scaling points are base character scaling plus star-based scaling bonus.
            char_data['scaling_points'] = base_scaling + int(round(new_stars * SCALING_PER_STAR))
            # Item slot unlock at star level 5
            if new_stars >= 5:
                char_data['has_item_slot'] = 1
            else:
                char_data['has_item_slot'] = 0
            # Moveslots: +1 at 15, +1 at 25
            type_count = char_data.get('type_count', 1)
            base_moveslots = type_count + 1
            bonus_moveslots = 0
            if new_stars >= 15:
                bonus_moveslots += 1
            if new_stars >= 25:
                bonus_moveslots += 1
            char_data['moveslots'] = base_moveslots + bonus_moveslots
        else:
            # New character - initialize with base stats
            new_stars = min(star_power_gain // STAR_POWER_PER_STAR, MAX_STARS)
            character_types = await gacha_db.get_character_types(character_id)
            type_count = len(character_types) if character_types else 1  # Minimum 1 slot
            ability = await gacha_db.get_character_ability(character_id)
            if ability and 'effects' in ability and isinstance(ability['effects'], str):
                try:
                    effects_obj = json.loads(ability['effects'])
                    ability['effects'] = json.dumps(effects_obj, separators=(",", ":"))
                except Exception:
                    pass
            has_item_slot = 1 if new_stars >= 5 else 0
            bonus_moveslots = 0
            if new_stars >= 15:
                bonus_moveslots += 1
            if new_stars >= 25:
                bonus_moveslots += 1
            collection[char_id_str] = {
                'pulls': 1,
                'star_power': min(star_power_gain, max_power),
                'stars': new_stars,
                'hp': character.get('hp', 100),
                'physical': character.get('physical', 10),
                'mental': character.get('mental', 10),
                'social': character.get('social', 10),
                'manipulation': character.get('manipulation', 10),
                'adaptability': character.get('adaptability', 10),
                'initiative': character.get('initiative', 10),
                'scaling_points': base_scaling + int(round(new_stars * SCALING_PER_STAR)),
                'moves': [],
                'moveslots': type_count + 1 + bonus_moveslots,
                'ability': ability,
                'held_item': None,
                'has_item_slot': has_item_slot,
                'type_count': type_count
            }
        
        # Update collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()


async def remove_from_inventory(user_id: int, character_id: int) -> bool:
    """
    Remove a character completely from user's inventory.
    Returns True if successful, False if character not found.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Check if character exists in collection
        if char_id_str not in collection:
            return False
        
        # Remove character completely
        del collection[char_id_str]
        
        # Update collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True


async def wipe_user_inventory(user_id: int):
    """Wipe all characters from a user's inventory"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps({}), user_id)
        )
        await db.commit()


async def get_character_data(user_id: int, character_id: int) -> Optional[Dict[str, Any]]:
    """
    Get a specific character's data from user's collection
    Returns dict with pulls, star_power, stars, stats, etc. or None if not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return None
            try:
                collection = json.loads(row[0])
                if isinstance(collection, dict):
                    return collection.get(str(character_id))
                return None
            except (json.JSONDecodeError, TypeError):
                return None


async def update_character_stats(user_id: int, character_id: int, stat_updates: Dict[str, int]) -> bool:
    """
    Update specific stats for a character in user's collection
    stat_updates: Dict like {'hp': 150, 'physical': 20, 'scaling_points': 3}
    Returns True if successful, False if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Check if character exists
        if char_id_str not in collection:
            return False
        
        # Update stats
        for stat_name, value in stat_updates.items():
            collection[char_id_str][stat_name] = value

        # If stars is being updated, recalculate moveslots
        if 'stars' in stat_updates:
            from data_utils import gacha_database as gacha_db
            character_types = await gacha_db.get_character_types(character_id)
            type_count = len(character_types) if character_types else 1
            new_stars = collection[char_id_str].get('stars', 0)
            collection[char_id_str]['moveslots'] = type_count + 1 + (1 if new_stars >= 10 else 0) + (1 if new_stars >= 25 else 0)

        # Save collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True


async def get_full_collection(user_id: int) -> Dict[str, Dict[str, Any]]:
    """
    Get user's entire gacha collection as a dict
    Returns: {\"char_id\": {pulls, star_power, stars, stats...}, ...}
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return {}
            try:
                collection = json.loads(row[0])
                if isinstance(collection, dict):
                    return collection
                return {}
            except (json.JSONDecodeError, TypeError):
                return {}


# ===== ASYNC PITY OPERATIONS =====

async def get_pity_meter(user_id: int) -> int:
    """Get user's pity meter value (0-100)"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT pity_meter FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def set_pity_meter(user_id: int, value: int):
    """Set user's pity meter to a specific value"""
    
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            "UPDATE players SET pity_meter = ? WHERE player_id = ?",
            (value, user_id)
        )
        await db.commit()

async def get_pity_character(user_id: int) -> Optional[int]:
    """Get user's pity character ID (None if not set)"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT pity_character FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row and row[0] else None


async def set_pity_character(user_id: int, character_id: int):
    """Set user's pity character"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            "UPDATE players SET pity_character = ? WHERE player_id = ?",
            (character_id, user_id)
        )
        await db.commit()


async def remove_pity_character(user_id: int):
    """Clear user's pity character"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            "UPDATE players SET pity_character = NULL WHERE player_id = ?",
            (user_id,)
        )
        await db.commit()

async def get_pity_character_cost(user_id: int) -> Optional[int]:
    """Get the pity cost for user's selected character"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT pity_character_cost FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def set_pity_character_cost(user_id: int, cost: Optional[int]):
    """Set the pity cost for user's selected character"""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            "UPDATE players SET pity_character_cost = ? WHERE player_id = ?",
            (cost, user_id)
        )
        await db.commit()


# ===== ASYNC GACHA STATS OPERATIONS =====

_PVP_GAMEMODES = ("1v1", "singles", "doubles")


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return float(numerator) if numerator > 0 else 0.0
    return round(float(numerator) / float(denominator), 2)


def _dump_gacha_stats_json(payload: Dict[str, Any]) -> str:
    """Serialize gacha stats payload in a readable DB-friendly JSON format."""
    return json.dumps(payload, indent=2)


def _canonical_pvp_mode(mode: str) -> str:
    normalized = str(mode or "").strip().lower()
    if normalized in {"1v1", "1v-1", "onevone", "one-v-one"}:
        return "1v1"
    if normalized in {"singles", "single"} or "single" in normalized:
        return "singles"
    if normalized in {"doubles", "double"} or "double" in normalized:
        return "doubles"
    raise ValueError(f"Unsupported PvP mode: {mode}")


def _empty_mode_stats() -> Dict[str, Any]:
    return {
        "wins": 0,
        "losses": 0,
        "win_loss_ratio": 0.0,
        "kos": 0,
        "defeats": 0,
        "ko_defeat_ratio": 0.0,
    }


def _empty_gauntlet_stats() -> Dict[str, Any]:
    return {
        "wins": 0,
        "losses": 0,
        "win_loss_ratio": 0.0,
        "kos": 0,
        "defeats": 0,
        "ko_defeat_ratio": 0.0,
    }


def _compute_overall_mode_stats(pvp_payload: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Compute overall PvP metrics as the average of 1v1/singles/doubles buckets."""
    buckets = [
        pvp_payload.get(mode, _empty_mode_stats())
        for mode in _PVP_GAMEMODES
    ]
    count = len(buckets)
    if count <= 0:
        return _empty_mode_stats()

    wins_avg = round(sum(_safe_int(bucket.get("wins", 0)) for bucket in buckets) / count, 2)
    losses_avg = round(sum(_safe_int(bucket.get("losses", 0)) for bucket in buckets) / count, 2)
    kos_avg = round(sum(_safe_int(bucket.get("kos", 0)) for bucket in buckets) / count, 2)
    defeats_avg = round(sum(_safe_int(bucket.get("defeats", 0)) for bucket in buckets) / count, 2)

    wl_avg = round(sum(_safe_float(bucket.get("win_loss_ratio", 0.0)) for bucket in buckets) / count, 2)
    kd_avg = round(sum(_safe_float(bucket.get("ko_defeat_ratio", 0.0)) for bucket in buckets) / count, 2)

    return {
        "wins": wins_avg,
        "losses": losses_avg,
        "win_loss_ratio": wl_avg,
        "kos": kos_avg,
        "defeats": defeats_avg,
        "ko_defeat_ratio": kd_avg,
    }


def _ensure_gacha_stats_payload(raw: Any) -> Dict[str, Any]:
    payload = raw if isinstance(raw, dict) else {}
    payload["total_rolls"] = _safe_int(payload.get("total_rolls", 0))
    payload["pity_drops"] = _safe_int(payload.get("pity_drops", 0))

    pvp = payload.get("pvp")
    if not isinstance(pvp, dict):
        pvp = {}

    normalized_pvp: Dict[str, Dict[str, Any]] = {}
    for mode in _PVP_GAMEMODES:
        mode_payload = pvp.get(mode)
        if not isinstance(mode_payload, dict):
            mode_payload = {}

        wins = _safe_int(mode_payload.get("wins", 0))
        losses = _safe_int(mode_payload.get("losses", 0))
        kos = _safe_int(mode_payload.get("kos", 0))
        defeats = _safe_int(mode_payload.get("defeats", 0))
        normalized_pvp[mode] = {
            "wins": wins,
            "losses": losses,
            "win_loss_ratio": _safe_ratio(wins, losses),
            "kos": kos,
            "defeats": defeats,
            "ko_defeat_ratio": _safe_ratio(kos, defeats),
        }

    normalized_pvp["overall"] = _compute_overall_mode_stats(normalized_pvp)
    payload["pvp"] = normalized_pvp

    gauntlet_payload = payload.get("gauntlet")
    if not isinstance(gauntlet_payload, dict):
        gauntlet_payload = {}
    gauntlet_wins = _safe_int(gauntlet_payload.get("wins", 0))
    gauntlet_losses = _safe_int(gauntlet_payload.get("losses", 0))
    gauntlet_kos = _safe_int(gauntlet_payload.get("kos", 0))
    gauntlet_defeats = _safe_int(gauntlet_payload.get("defeats", 0))
    payload["gauntlet"] = {
        "wins": gauntlet_wins,
        "losses": gauntlet_losses,
        "win_loss_ratio": _safe_ratio(gauntlet_wins, gauntlet_losses),
        "kos": gauntlet_kos,
        "defeats": gauntlet_defeats,
        "ko_defeat_ratio": _safe_ratio(gauntlet_kos, gauntlet_defeats),
    }
    return payload


def _apply_pvp_mode_delta(
    stats_payload: Dict[str, Any],
    *,
    mode: str,
    wins_delta: int = 0,
    losses_delta: int = 0,
    kos_delta: int = 0,
    defeats_delta: int = 0,
) -> None:
    canonical_mode = _canonical_pvp_mode(mode)
    stats_payload = _ensure_gacha_stats_payload(stats_payload)
    mode_stats = stats_payload["pvp"].setdefault(canonical_mode, _empty_mode_stats())

    mode_stats["wins"] = _safe_int(mode_stats.get("wins", 0)) + _safe_int(wins_delta)
    mode_stats["losses"] = _safe_int(mode_stats.get("losses", 0)) + _safe_int(losses_delta)
    mode_stats["kos"] = _safe_int(mode_stats.get("kos", 0)) + _safe_int(kos_delta)
    mode_stats["defeats"] = _safe_int(mode_stats.get("defeats", 0)) + _safe_int(defeats_delta)
    mode_stats["win_loss_ratio"] = _safe_ratio(mode_stats["wins"], mode_stats["losses"])
    mode_stats["ko_defeat_ratio"] = _safe_ratio(mode_stats["kos"], mode_stats["defeats"])
    stats_payload["pvp"]["overall"] = _compute_overall_mode_stats(stats_payload["pvp"])


def _apply_gauntlet_delta(
    stats_payload: Dict[str, Any],
    *,
    wins_delta: int = 0,
    losses_delta: int = 0,
    kos_delta: int = 0,
    defeats_delta: int = 0,
) -> None:
    stats_payload = _ensure_gacha_stats_payload(stats_payload)
    gauntlet_stats = stats_payload.setdefault("gauntlet", _empty_gauntlet_stats())

    gauntlet_stats["wins"] = _safe_int(gauntlet_stats.get("wins", 0)) + _safe_int(wins_delta)
    gauntlet_stats["losses"] = _safe_int(gauntlet_stats.get("losses", 0)) + _safe_int(losses_delta)
    gauntlet_stats["kos"] = _safe_int(gauntlet_stats.get("kos", 0)) + _safe_int(kos_delta)
    gauntlet_stats["defeats"] = _safe_int(gauntlet_stats.get("defeats", 0)) + _safe_int(defeats_delta)
    gauntlet_stats["win_loss_ratio"] = _safe_ratio(gauntlet_stats["wins"], gauntlet_stats["losses"])
    gauntlet_stats["ko_defeat_ratio"] = _safe_ratio(gauntlet_stats["kos"], gauntlet_stats["defeats"])


async def update_pvp_battle_stats(
    *,
    mode: str,
    winner_user_id: int,
    loser_user_id: int,
    winner_kos: int = 0,
    loser_kos: int = 0,
    winner_defeats: int = 0,
    loser_defeats: int = 0,
) -> bool:
    """
    Persist PvP battle outcome deltas for players and factions by mode.
    Only call for PvP battles (not training/campaign).
    """
    canonical_mode = _canonical_pvp_mode(mode)

    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")

        async def _fetch_player_row(user_id: int) -> Optional[tuple[Any, Any]]:
            async with db.execute(
                "SELECT player_gacha_stats, faction FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                return await cursor.fetchone()

        winner_row = await _fetch_player_row(winner_user_id)
        loser_row = await _fetch_player_row(loser_user_id)
        if winner_row is None or loser_row is None:
            return False

        try:
            winner_stats_raw = json.loads(winner_row[0]) if winner_row[0] else {}
        except (json.JSONDecodeError, TypeError):
            winner_stats_raw = {}
        winner_stats = _ensure_gacha_stats_payload(winner_stats_raw)
        _apply_pvp_mode_delta(
            winner_stats,
            mode=canonical_mode,
            wins_delta=1,
            kos_delta=winner_kos,
            defeats_delta=winner_defeats,
        )

        try:
            loser_stats_raw = json.loads(loser_row[0]) if loser_row[0] else {}
        except (json.JSONDecodeError, TypeError):
            loser_stats_raw = {}
        loser_stats = _ensure_gacha_stats_payload(loser_stats_raw)
        _apply_pvp_mode_delta(
            loser_stats,
            mode=canonical_mode,
            losses_delta=1,
            kos_delta=loser_kos,
            defeats_delta=loser_defeats,
        )

        await db.execute(
            "UPDATE players SET player_gacha_stats = ? WHERE player_id = ?",
            (_dump_gacha_stats_json(winner_stats), winner_user_id),
        )
        await db.execute(
            "UPDATE players SET player_gacha_stats = ? WHERE player_id = ?",
            (_dump_gacha_stats_json(loser_stats), loser_user_id),
        )

        faction_deltas: Dict[str, Dict[str, int]] = {}

        winner_faction = winner_row[1]
        if winner_faction:
            faction_deltas.setdefault(
                winner_faction,
                {"wins": 0, "losses": 0, "kos": 0, "defeats": 0},
            )
            faction_deltas[winner_faction]["wins"] += 1
            faction_deltas[winner_faction]["kos"] += _safe_int(winner_kos)
            faction_deltas[winner_faction]["defeats"] += _safe_int(winner_defeats)

        loser_faction = loser_row[1]
        if loser_faction:
            faction_deltas.setdefault(
                loser_faction,
                {"wins": 0, "losses": 0, "kos": 0, "defeats": 0},
            )
            faction_deltas[loser_faction]["losses"] += 1
            faction_deltas[loser_faction]["kos"] += _safe_int(loser_kos)
            faction_deltas[loser_faction]["defeats"] += _safe_int(loser_defeats)

        for faction_name, delta in faction_deltas.items():
            async with db.execute(
                "SELECT faction_gacha_stats FROM factions WHERE faction_name = ?",
                (faction_name,),
            ) as cursor:
                faction_row = await cursor.fetchone()

            if faction_row is None:
                continue

            try:
                faction_stats_raw = json.loads(faction_row[0]) if faction_row[0] else {}
            except (json.JSONDecodeError, TypeError):
                faction_stats_raw = {}

            faction_stats = _ensure_gacha_stats_payload(faction_stats_raw)
            _apply_pvp_mode_delta(
                faction_stats,
                mode=canonical_mode,
                wins_delta=delta.get("wins", 0),
                losses_delta=delta.get("losses", 0),
                kos_delta=delta.get("kos", 0),
                defeats_delta=delta.get("defeats", 0),
            )

            await db.execute(
                "UPDATE factions SET faction_gacha_stats = ? WHERE faction_name = ?",
                (_dump_gacha_stats_json(faction_stats), faction_name),
            )

        await db.commit()
        return True


async def update_gauntlet_battle_stats(
    *,
    winner_user_id: int,
    loser_user_id: int,
    winner_kos: int = 0,
    loser_kos: int = 0,
    winner_defeats: int = 0,
    loser_defeats: int = 0,
) -> bool:
    """Persist gauntlet-only battle outcome totals for players."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")

        async def _fetch_player_stats(user_id: int) -> Optional[Any]:
            async with db.execute(
                "SELECT player_gacha_stats FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None

        winner_raw = await _fetch_player_stats(winner_user_id)
        loser_raw = await _fetch_player_stats(loser_user_id)
        if winner_raw is None or loser_raw is None:
            return False

        try:
            winner_stats_payload = json.loads(winner_raw) if winner_raw else {}
        except (json.JSONDecodeError, TypeError):
            winner_stats_payload = {}
        try:
            loser_stats_payload = json.loads(loser_raw) if loser_raw else {}
        except (json.JSONDecodeError, TypeError):
            loser_stats_payload = {}

        winner_stats = _ensure_gacha_stats_payload(winner_stats_payload)
        loser_stats = _ensure_gacha_stats_payload(loser_stats_payload)

        _apply_gauntlet_delta(
            winner_stats,
            wins_delta=1,
            kos_delta=winner_kos,
            defeats_delta=winner_defeats,
        )
        _apply_gauntlet_delta(
            loser_stats,
            losses_delta=1,
            kos_delta=loser_kos,
            defeats_delta=loser_defeats,
        )

        await db.execute(
            "UPDATE players SET player_gacha_stats = ? WHERE player_id = ?",
            (_dump_gacha_stats_json(winner_stats), winner_user_id),
        )
        await db.execute(
            "UPDATE players SET player_gacha_stats = ? WHERE player_id = ?",
            (_dump_gacha_stats_json(loser_stats), loser_user_id),
        )
        await db.commit()
        return True

async def update_gacha_stats(user_id: int, rolls: int = 1, pity_drops: int = 0):
    """Update player and faction gacha statistics."""
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        # Get current player stats and faction in a single read
        async with db.execute(
            "SELECT player_gacha_stats, faction FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return

            try:
                player_stats_raw = json.loads(row[0]) if row[0] else {}
            except (json.JSONDecodeError, TypeError):
                player_stats_raw = {}
            player_stats = _ensure_gacha_stats_payload(player_stats_raw)

            player_faction = row[1]
        
        # Update player totals
        player_stats["total_rolls"] = int(player_stats.get("total_rolls", 0)) + int(rolls)
        player_stats["pity_drops"] = int(player_stats.get("pity_drops", 0)) + int(pity_drops)
        
        # Persist player stats
        await db.execute(
            "UPDATE players SET player_gacha_stats = ? WHERE player_id = ?",
            (_dump_gacha_stats_json(player_stats), user_id)
        )

        # Keep faction aggregate in sync when faction is available
        if player_faction:
            async with db.execute(
                "SELECT faction_gacha_stats FROM factions WHERE faction_name = ?",
                (player_faction,)
            ) as cursor:
                faction_row = await cursor.fetchone()

            if faction_row is not None:
                try:
                    faction_stats_raw = json.loads(faction_row[0]) if faction_row[0] else {}
                except (json.JSONDecodeError, TypeError):
                    faction_stats_raw = {}

                faction_stats = _ensure_gacha_stats_payload(faction_stats_raw)

                faction_stats["total_rolls"] = int(faction_stats.get("total_rolls", 0)) + int(rolls)
                faction_stats["pity_drops"] = int(faction_stats.get("pity_drops", 0)) + int(pity_drops)

                await db.execute(
                    "UPDATE factions SET faction_gacha_stats = ? WHERE faction_name = ?",
                    (_dump_gacha_stats_json(faction_stats), player_faction)
                )

        await db.commit()


async def reconcile_all_faction_gacha_stats() -> Dict[str, int]:
    """
    Recompute faction_gacha_stats from player_gacha_stats for all factions.
    Returns summary metadata for logging/monitoring.
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")

        # Start from known factions so empty factions get zeroed out.
        faction_totals: Dict[str, Dict[str, Any]] = {}
        async with db.execute("SELECT faction_name FROM factions") as cursor:
            async for row in cursor:
                faction_name = row[0]
                if faction_name:
                    faction_totals[faction_name] = _ensure_gacha_stats_payload({"total_rolls": 0, "pity_drops": 0})

        players_processed = 0
        async with db.execute("SELECT faction, player_gacha_stats FROM players") as cursor:
            async for row in cursor:
                players_processed += 1
                faction_name, raw_stats = row
                if not faction_name:
                    continue

                if faction_name not in faction_totals:
                    faction_totals[faction_name] = _ensure_gacha_stats_payload({"total_rolls": 0, "pity_drops": 0})

                try:
                    stats_raw = json.loads(raw_stats) if raw_stats else {}
                except (json.JSONDecodeError, TypeError):
                    stats_raw = {}

                stats = _ensure_gacha_stats_payload(stats_raw)
                faction_payload = faction_totals[faction_name]

                faction_payload["total_rolls"] = _safe_int(faction_payload.get("total_rolls", 0)) + _safe_int(stats.get("total_rolls", 0))
                faction_payload["pity_drops"] = _safe_int(faction_payload.get("pity_drops", 0)) + _safe_int(stats.get("pity_drops", 0))

                for mode in _PVP_GAMEMODES:
                    source_mode = stats["pvp"].get(mode, _empty_mode_stats())
                    _apply_pvp_mode_delta(
                        faction_payload,
                        mode=mode,
                        wins_delta=_safe_int(source_mode.get("wins", 0)),
                        losses_delta=_safe_int(source_mode.get("losses", 0)),
                        kos_delta=_safe_int(source_mode.get("kos", 0)),
                        defeats_delta=_safe_int(source_mode.get("defeats", 0)),
                    )

        for faction_name, payload in faction_totals.items():
            await db.execute(
                "UPDATE factions SET faction_gacha_stats = ? WHERE faction_name = ?",
                (_dump_gacha_stats_json(payload), faction_name)
            )

        await db.commit()

        return {
            "factions_updated": len(faction_totals),
            "players_processed": players_processed,
        }

# ===== CHARACTER MOVE OPERATIONS =====

async def get_character_equipped_moves(user_id: int, character_id: int) -> List[int]:
    """
    Get the list of equipped move IDs for a character in user's collection
    Returns empty list if character not owned or no moves equipped
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            try:
                collection = json.loads(row[0])
                char_data = collection.get(str(character_id))
                if char_data:
                    moves = char_data.get('moves', [])
                    return moves if isinstance(moves, list) else []
                return []
            except (json.JSONDecodeError, TypeError):
                return []


async def set_character_equipped_moves(user_id: int, character_id: int, move_ids: List[int]) -> bool:
    """
    Update the equipped moves for a character in user's collection
    Returns True if successful, False if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Check if character exists
        if char_id_str not in collection:
            return False
        
        # Update moves
        # If moves are stored as objects in the future, ensure effects are compact JSON
        moves = []
        for move in move_ids:
            if isinstance(move, dict) and 'effects' in move and isinstance(move['effects'], str):
                try:
                    effects_obj = json.loads(move['effects'])
                    move['effects'] = json.dumps(effects_obj, separators=(",", ":"))
                except Exception:
                    pass
            moves.append(move)
        collection[char_id_str]['moves'] = moves
        
        # Save collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True


async def validate_character_moveslot_loadout(user_id: int, character_id: int, move_ids: List[int]) -> List[str]:
    """
    Validate a character's move loadout
    Returns list of error messages (empty if valid)
    
    Checks:
    1. Move count does not exceed moveslots
    2. All moves exist in gacha.db and are available to this character
    3. At least one move per character type is present
    4. Non-type-required moves are either basic or character-specific
    """
    from data_utils import gacha_database as gacha_db
    
    errors = []
    
    # Get character data from collection
    char_data = await get_character_data(user_id, character_id)
    if not char_data:
        errors.append(f"Character {character_id} not owned by user {user_id}")
        return errors
    
    moveslots = char_data.get('moveslots', 0)
    
    # Check 1: Move count within slots
    if len(move_ids) > moveslots:
        errors.append(f"Too many moves: {len(move_ids)} equipped, but only {moveslots} slots available")
    
    # Get character's types and available moves
    char_type_ids = await gacha_db.get_character_type_ids(character_id)
    basic_moves = await gacha_db.get_basic_moves()
    char_specific_moves = await gacha_db.get_character_specific_moves(character_id)
    
    # Create lookup sets
    basic_move_ids = {m['id'] for m in basic_moves}
    char_specific_ids = {m['id'] for m in char_specific_moves}
    all_available_ids = basic_move_ids | char_specific_ids
    move_id_to_type = {m['id']: m['type_id'] for m in basic_moves + char_specific_moves}
    
    # Check 2: All moves exist and are available to this character
    valid_move_ids = set()
    for move_id in move_ids:
        if move_id not in all_available_ids:
            errors.append(f"Move {move_id} is not available for this character")
        else:
            valid_move_ids.add(move_id)
    
    # Check 3: At least one move per character type
    if char_type_ids:
        char_types = await gacha_db.get_character_types(character_id)
        for type_id in char_type_ids:
            type_covered = any(
                move_id_to_type.get(mid) == type_id 
                for mid in move_ids if mid in valid_move_ids
            )
            if not type_covered:
                type_idx = char_type_ids.index(type_id)
                type_name = char_types[type_idx] if type_idx < len(char_types) else f"Type {type_id}"
                errors.append(f"Missing required move for type: {type_name}")
    
    return errors

# ===== HELD ITEM OPERATIONS =====

async def get_held_item(user_id: int, character_id: int) -> Optional[int]:
    """
    Get the held item ID for a character in user's collection (None if not set)
    """
    char_data = await get_character_data(user_id, character_id)
    if char_data:
        return char_data.get('held_item')
    return None

async def set_held_item(user_id: int, character_id: int, item_id: Optional[int]) -> bool:
    """
    Set the held item ID for a character in user's collection
    Returns True if successful, False if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        char_id_str = str(character_id)
        if char_id_str not in collection:
            return False
        collection[char_id_str]['held_item'] = item_id
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True

async def remove_held_item(user_id: int, character_id: int) -> bool:
    """
    Remove the held item from a character in user's collection
    Returns True if successful, False if character not owned
    """
    return await set_held_item(user_id, character_id, None)

async def get_unlocked_held_items(user_id: int) -> List[int]:
    """
    Get the list of held item IDs the user has unlocked (from held_items column)
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT held_items FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return []
            return [int(i) for i in row[0].split(",") if i.strip().isdigit()]

async def add_unlocked_held_item(user_id: int, item_id: int) -> bool:
    """
    Add a held item ID to the user's unlocked held items (held_items column)
    Returns True if added, False if already present
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT held_items FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            items = set()
            if row and row[0]:
                items = set(int(i) for i in row[0].split(",") if i.strip().isdigit())
            if item_id in items:
                return False
            items.add(item_id)
            items_str = ",".join(str(i) for i in sorted(items))
        await db.execute(
            "UPDATE players SET held_items = ? WHERE player_id = ?",
            (items_str, user_id)
        )
        await db.commit()
        return True

async def remove_unlocked_held_item(user_id: int, item_id: int) -> bool:
    """
    Remove a held item ID from the user's unlocked held items (held_items column)
    Returns True if removed, False if not present
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT held_items FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            items = set()
            if row and row[0]:
                items = set(int(i) for i in row[0].split(",") if i.strip().isdigit())
            if item_id not in items:
                return False
            items.remove(item_id)
            items_str = ",".join(str(i) for i in sorted(items))
        await db.execute(
            "UPDATE players SET held_items = ? WHERE player_id = ?",
            (items_str, user_id)
        )
        await db.commit()
        return True

async def has_unlocked_held_item(user_id: int, item_id: int) -> bool:
    """
    Check if the user has unlocked a specific held item ID
    """
    unlocked = await get_unlocked_held_items(user_id)
    return item_id in unlocked

# ===== CHARACTER MOVESLOT OPERATIONS =====

async def get_character_moveslots(user_id: int, character_id: int) -> Optional[int]:
    """
    Get the number of moveslots for a character in user's collection
    Returns None if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return None
            try:
                collection = json.loads(row[0])
                char_data = collection.get(str(character_id))
                if char_data and 'moveslots' in char_data:
                    return char_data['moveslots']
                return None
            except (json.JSONDecodeError, TypeError):
                return None


async def set_character_moveslots(user_id: int, character_id: int, slot_count: int) -> bool:
    """
    Set the moveslot count for a character in user's collection
    Returns True if successful, False if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Check if character exists
        if char_id_str not in collection:
            return False
        
        # Update moveslots
        collection[char_id_str]['moveslots'] = slot_count
        
        # Save collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True


async def add_character_moveslots(user_id: int, character_id: int, amount: int) -> bool:
    """
    Increment moveslots for a character by the given amount
    Returns True if successful, False if character not owned
    """
    async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        
        # Get current collection
        async with db.execute(
            "SELECT gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                collection = json.loads(row[0]) if row and row[0] else {}
            except (json.JSONDecodeError, TypeError):
                collection = {}
        
        char_id_str = str(character_id)
        
        # Check if character exists
        if char_id_str not in collection:
            return False
        
        # Increment moveslots
        current_slots = collection[char_id_str].get('moveslots', 0)
        collection[char_id_str]['moveslots'] = current_slots + amount
        
        # Save collection
        await db.execute(
            "UPDATE players SET gacha_collection = ? WHERE player_id = ?",
            (json.dumps(collection, indent=2), user_id)
        )
        await db.commit()
        return True