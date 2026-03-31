"""
FOTE Database Setup Script
Run this once to initialize the FOTE database and add sample data
Usage: python -m setup.setup_fote_db
"""

from data_utils.fote_database import init_fote_db, FOTE_DB

def seed_factions(faction_data: list[tuple]):
    """
    faction_data format:
    (faction_name, role_id, channel_id)
    """

    from data_utils.fote_database import get_connection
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
            upgrade_level,
            upgrade_progress
        )
        VALUES (?, ?, ?, 0, 20, 1000, NULL, 0, 0, 0)
        """, (faction_name, role_id, channel_id))

    conn.commit()
    conn.close()

def seed_shop_items():
    from data_utils.fote_database import get_connection
    conn = get_connection()
    cursor = conn.cursor()

    items = [
        ("Faction Transfer Ticket", 500_000, None),
        ("Faction Swap Ticket", 250_000, None),
        ("Money Steal", 150_000, 16),
        ("Contract", 200_000, 8),
        ("Forced Participation", 250_000, 8),
        ("Game Reveal", 250_000, 8),
        ("Game Manipulate", 800_000, 4),
        ("Hired Guns", 500_000, 4),
        ("Ace Card", 200_000, 1)
    ]

    for name, price, stock in items:
        cursor.execute("""
            INSERT OR IGNORE INTO shop (item_name, price, stock)
            VALUES (?, ?, ?)
        """, (name, price, stock))

    conn.commit()
    conn.close()

if __name__ == "__main__":
    print("📦 Initializing FOTE database...")
    init_fote_db()

    print("🌱 Seeding FOTE factions...")
    seed_factions([
        ("Ayanokoji", 1454114719458787511, 1455915733568458977),
        ("Ryuuen",    1454114779231682703, 1455915784961396961),
        ("Suzune",    1454114819866361970, 1455915843899756637),
        ("Honami",    1454114896869462289, 1455915906776436817),
    ])

    print("🌱 Seeding shop items...")
    seed_shop_items()

    print("\n✅ FOTE database setup complete!")
    print(f"📁 FOTE DB: {FOTE_DB}")