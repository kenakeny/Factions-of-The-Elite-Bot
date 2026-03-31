"""
Gacha Database Vacuum and Primary Key Reset Script
Vacuums all tables in gacha.db except character_types and resets primary keys to restart incrementing from the lowest available ID.
Usage: python -m utils.vacuum_gacha_db
"""

import sqlite3
import os
from data_utils.gacha_database import GACHA_DB


def get_all_tables(conn):
    """Get list of all tables in the database"""
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [row[0] for row in cursor.fetchall()]
    return tables


def reset_primary_key(conn, table_name):
    """Reset the AUTOINCREMENT value for a table to start from the lowest available ID"""
    cursor = conn.cursor()
    
    # Get the max ID currently in the table
    cursor.execute(f"SELECT MAX(id) FROM {table_name}")
    max_id = cursor.fetchone()[0]
    
    if max_id is None:
        # Table is empty, reset to 0
        next_id = 1
    else:
        # Set next ID to be max_id + 1
        next_id = max_id + 1
    
    # Update the sqlite_sequence table to reset AUTOINCREMENT
    cursor.execute(f"DELETE FROM sqlite_sequence WHERE name = ?", (table_name,))
    cursor.execute(f"INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table_name, max_id if max_id else 0))
    
    print(f"  ✅ Reset {table_name} primary key (next ID: {next_id})")


def vacuum_gacha_db():
    """Vacuum all tables except character_types and reset their primary keys"""
    
    if not os.path.exists(GACHA_DB):
        print(f"❌ Database not found at {GACHA_DB}")
        return
    
    conn = sqlite3.connect(GACHA_DB)
    cursor = conn.cursor()
    
    try:
        # Get all tables
        tables = get_all_tables(conn)
        print(f"📊 Found {len(tables)} tables in gacha.db")
        
        # Tables to skip
        skip_tables = {"character_types", "sqlite_sequence"}
        
        # Vacuum each table except character_types
        tables_vacuumed = [t for t in tables if t not in skip_tables]
        
        print(f"\n🧹 Vacuuming {len(tables_vacuumed)} tables...")
        for table in tables_vacuumed:
            # Delete all rows from the table
            cursor.execute(f"DELETE FROM {table}")
            print(f"  ✅ Cleared {table}")
        
        conn.commit()
        
        # Reset primary keys for each table
        print(f"\n🔄 Resetting primary keys...")
        for table in tables_vacuumed:
            reset_primary_key(conn, table)
        
        conn.commit()
        
        print(f"\n✅ Successfully vacuumed and reset {len(tables_vacuumed)} tables")
        print(f"⏭️  character_types table was preserved")
        
    except Exception as e:
        print(f"❌ Error during vacuum: {e}")
        conn.rollback()
    finally:
        conn.close()


if __name__ == "__main__":
    print("🗑️  Starting gacha database vacuum...")
    vacuum_gacha_db()
    print("🎉 Done!")
