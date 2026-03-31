"""
Gacha Database Setup Script
Run this once to initialize the gacha database and add sample data
Usage: python -m setup.setup_gacha_db
"""

from data_utils.gacha_database import init_gacha_db, GACHA_DB

if __name__ == "__main__":
    print("📦 Initializing gacha database...")
    init_gacha_db()

    print("\n✅ Gacha database setup complete!")
    print(f"📁 Gacha DB: {GACHA_DB}")