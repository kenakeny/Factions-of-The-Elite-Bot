import sqlite3
import aiosqlite
from pathlib import Path

# ---------------- DATABASE PATH ----------------

DB_FILE = Path("/data/fote.db")

#holy shit

# ---------------- CONNECTION ----------------

def get_connection():
    """Get synchronous database connection (for legacy code)"""
    conn = sqlite3.connect(DB_FILE, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode for better concurrency
    return conn

async def get_async_connection():
    """Get asynchronous database connection (for Discord commands)"""
    conn = await aiosqlite.connect(DB_FILE, timeout=10.0)
    await conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode for better concurrency
    conn.row_factory = aiosqlite.Row
    return conn

# ---------------- INITIALIZATION ----------------

def initialize_database():
    conn = get_connection()
    cursor = conn.cursor()

    # -------- PLAYERS TABLE --------
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS players (
        player_id INTEGER PRIMARY KEY,
        username TEXT NOT NULL,
        faction TEXT NOT NULL,

        private_points INTEGER NOT NULL,

        -- JSON: {"Faction Transfer Ticket": 1, "Contract": 2}
        items TEXT,

        -- Face cards ONLY (King / Queen / Jack)
        face_card TEXT,
        has_face_card INTEGER DEFAULT 0,

        -- Ace cards are NOT items
        ace_cards INTEGER DEFAULT 0,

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

        -- Upgrade system
        upgrade_level INTEGER DEFAULT 0
    )
    """)

    # -------- SHOP TABLE --------
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS shop (
        item_name TEXT PRIMARY KEY,
        price INTEGER NOT NULL,

        -- NULL = infinite stock
        stock INTEGER
    )
    """)

    conn.commit()
    conn.close()


# ---------------- SEED FACTIONS ----------------

def seed_factions(faction_data: list[tuple]):
    """
    faction_data format:
    (faction_name, role_id, channel_id)
    """

    conn = get_connection()
    cursor = conn.cursor()

    for faction_name, role_id, channel_id in faction_data:
        cursor.execute("""
        INSERT OR IGNORE INTO factions (
            faction_name,
            role_id,
            channel_id,
            member_count,
            member_cap,
            faction_points,
            income_multiplier,
            face_card_count,
            upgrade_level
        )
        VALUES (?, ?, ?, 0, 20, 1000, NULL, 0, 0)
        """, (faction_name, role_id, channel_id))

    conn.commit()
    conn.close()


# ---------------- SEED SHOP ----------------

def seed_shop_items():
    conn = get_connection()
    cursor = conn.cursor()

    items = [
        ("Faction Transfer Ticket", 500_000, None),
        ("Faction Swap Ticket", 250_000, None),
        ("Money Steal", 100_000, 16),
        ("Contract", 200_000, 8),
        ("Forced Participation", 250_000, 8),
        ("Game Reveal", 250_000, 8),
        ("Game Manipulate", 500_000, 4),
        ("Ace Card", 250_000, 1),
    ]

    for name, price, stock in items:
        cursor.execute("""
            INSERT OR IGNORE INTO shop (item_name, price, stock)
            VALUES (?, ?, ?)
        """, (name, price, stock))

    conn.commit()
    conn.close()