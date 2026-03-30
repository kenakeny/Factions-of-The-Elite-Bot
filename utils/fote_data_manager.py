"""
FOTE Data Manager
Functions for adding, updating, and deleting real data in fote.db

HOW TO USE:
- When operating in this file, after a succesful operation, never delete anything,
ALWAYS comment out.
- When looking to update or delete something, use CTRL + F, to find the name of what you need,
then copy the ID.
- Each usage is detailed, and organized, you can use CTRL + F to find example usage. 
Refer to it when needed.
"""

import sqlite3
from typing import Optional, Dict, Any, List
from data.fote_database import FOTE_DB

def add_faction(faction: Dict[str, Any]) -> int:
    """Add a new faction to the database. Returns the new faction's ID."""
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO factions (faction_name, role_id, channel_id, member_count, member_cap, faction_points, income_multiplier, face_card_count, upgrade_level, upgrade_progress, faction_gacha_stats)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                faction.get("faction_name"),
                faction.get("role_id"),
                faction.get("channel_id"),
                faction.get("member_count"),
                faction.get("member_cap"),
                faction.get("faction_points"),
                faction.get("income_multiplier"),
                faction.get("face_card_count"),
                faction.get("upgrade_level"),
                faction.get("upgrade_progress"),
                faction.get("faction_gacha_stats")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Faction added: {cursor.lastrowid} ({faction.get('faction_name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add faction: {faction}")
            return -1

def add_shop_item(item: Dict[str, Any]) -> int:
    """Add a new shop item to the database. Returns the new item's ID."""
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO shop_items (item_name, description, price, item_type, effect)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                item.get("name"),
                item.get("description"),
                item.get("price"),
                item.get("item_type"),
                item.get("effect")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Shop item added: {cursor.lastrowid} ({item.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add shop item: {item}")
            return -1

def update_faction(faction_name: str, updates: dict) -> bool:
    """Update a faction by name. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(faction_name)
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE factions SET {', '.join(fields)} WHERE faction_name = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Faction updated: {faction_name} with {updates}")
        else:
            print(f"Failed to update faction: {faction_name}")
        return success

def remove_faction(faction_name: str) -> bool:
    """Remove a faction by name."""
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM factions WHERE faction_name = ?", (faction_name,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Faction removed: {faction_name}")
        else:
            print(f"Failed to remove faction: {faction_name}")
        return success

def update_shop_item(item_name: str, updates: dict) -> bool:
    """Update a shop item by name. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(item_name)
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE shop SET {', '.join(fields)} WHERE item_name = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Shop item updated: {item_name} with {updates}")
        else:
            print(f"Failed to update shop item: {item_name}")
        return success

def remove_shop_item(item_name: str) -> bool:
    """Remove a shop item by name."""
    with sqlite3.connect(FOTE_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM shop WHERE item_name = ?", (item_name,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Shop item removed: {item_name}")
        else:
            print(f"Failed to remove shop item: {item_name}")
        return success

if __name__ == "__main__":

    # ---------- ADDING FACTIONS ----------
    """
    Example:
    faction_id = add_faction({
        "faction_name": "Test Faction",
        "role_id": 123456,
        "channel_id": 654321,
        "member_count": 1,
        "member_cap": 10,
        "faction_points": 0,
        "income_multiplier": 1.0,
        "face_card_count": 0,
        "upgrade_level": 0,
        "upgrade_progress": 0,
        "faction_gacha_stats": None
    })
    """

    # ---------- UPDATING FACTIONS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL FACTION ID)
    updated = update_faction("Test Faction", {"member_count": 5, "faction_points": 100})
    """

    # ---------- REMOVING FACTIONS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL FACTION ID)
    removed = remove_faction("Test Faction")
    """

    # ---------- ADDING SHOP ITEMS ----------
    """
    Example:
    shop_item_id = add_shop_item({
        "item_name": "Test Item",
        "price": 100,
        "stock": None
    })
    """

    # ---------- UPDATING SHOP ITEMS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL SHOP ID)
    updated_item = update_shop_item("Test Potion", {"price": 150, "stock": 20})
    """

    # ---------- REMOVING SHOP ITEMS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL SHOP ID)
    removed_item = remove_shop_item("Test Potion")
    """