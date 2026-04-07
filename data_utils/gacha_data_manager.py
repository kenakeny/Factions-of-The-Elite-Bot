"""
Gacha Data Manager
Functions for adding, updating, and deleting real data in gacha.db

HOW TO USE:
- When operating in this file, after a succesful operation, never delete anything,
ALWAYS comment out.
- When looking to update or delete something, use CTRL + F, to find the name of what you need,
then copy the ID.
- Each usage is detailed, and organized, you can use CTRL + F to find example usage. 
Refer to it when needed.
- Run script with python -m data_utils.gacha_data_manager
"""

import sqlite3
import json
from typing import Optional, Dict, Any, List
from data_utils.gacha_database import GACHA_DB, _enforce_moveslots_minimum
from config import SERIES_LIST


def _normalize_json_column(value: Any, field_name: str, wrap_trigger: bool = False) -> Optional[str]:
    """Validate and canonicalize JSON-like values before writing to DB."""
    if value is None:
        return None

    if isinstance(value, (dict, list)):
        return json.dumps(value)

    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            if wrap_trigger:
                return json.dumps({"type": stripped})
            raise ValueError(f"Invalid JSON for {field_name}: {exc}") from exc

        if wrap_trigger and isinstance(parsed, str):
            parsed = {"type": parsed}
        return json.dumps(parsed)

    raise ValueError(f"Unsupported {field_name} type: {type(value).__name__}")

def add_move(move: Dict[str, Any]) -> int:
    """Add a new move to the database. Returns the new move's ID."""
    effects_payload = _normalize_json_column(move.get("effects"), "moves.effects")
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO moves (name, type_id, power, accuracy, cooldown, description, tags, effects, is_character_specific)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                move.get("name"),
                move.get("type_id"),
                move.get("power"),
                move.get("accuracy"),
                move.get("cooldown", 0),
                move.get("description"),
                move.get("tags"),
                effects_payload,
                int(bool(move.get("is_character_specific", False)))
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Move added: {cursor.lastrowid} ({move.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add move: {move}")
            return -1

def add_ability(ability: Dict[str, Any]) -> int:
    """Add a new ability to the database. Returns the new ability's ID."""
    trigger_payload = _normalize_json_column(ability.get("trigger"), "abilities.trigger", wrap_trigger=True)
    effects_payload = _normalize_json_column(ability.get("effects"), "abilities.effects")
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO abilities (name, description, trigger, effects)
            VALUES (?, ?, ?, ?)
            """,
            (
                ability.get("name"),
                ability.get("description"),
                trigger_payload,
                effects_payload
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Ability added: {cursor.lastrowid} ({ability.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add ability: {ability}")
            return -1

def add_held_item(item: Dict[str, Any]) -> int:
    """Add a new held item to the database. Returns the new item's ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO held_items (name, description, effects)
            VALUES (?, ?, ?)
            """,
            (
                item.get("name"),
                item.get("description"),
                item.get("effects")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Held item added: {cursor.lastrowid} ({item.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add held item: {item}")
            return -1

def add_character(character: Dict[str, Any]) -> int:
    """Add a new character to the database. Returns the new character's ID."""
    # Enforce minimum moveslots and clean types/tags/unique_moves/ability_ids
    char_data = dict(character)
    # Clean types and tags to be comma-separated ints (if not already)
    if 'types' in char_data and isinstance(char_data['types'], list):
        char_data['types'] = ','.join(str(int(t)) for t in char_data['types'] if str(t).isdigit())
    if 'tags' in char_data and isinstance(char_data['tags'], list):
        char_data['tags'] = ','.join(str(int(t)) for t in char_data['tags'] if str(t).isdigit())
    # Clean unique_moves and ability_ids to be comma-separated ints
    if 'unique_moves' in char_data:
        if isinstance(char_data['unique_moves'], list):
            char_data['unique_moves'] = ','.join(str(int(m)) for m in char_data['unique_moves'] if str(m).isdigit())
        elif char_data['unique_moves'] is None:
            char_data['unique_moves'] = None
        else:
            char_data['unique_moves'] = str(char_data['unique_moves'])
    if 'ability_ids' in char_data:
        if isinstance(char_data['ability_ids'], list):
            char_data['ability_ids'] = ','.join(str(int(a)) for a in char_data['ability_ids'] if str(a).isdigit())
        elif char_data['ability_ids'] is None:
            char_data['ability_ids'] = None
        else:
            char_data['ability_ids'] = str(char_data['ability_ids'])
    # Enforce moveslots minimum
    char_data = _enforce_moveslots_minimum(char_data)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO characters (
                name, rarity, home_series, hp, hp_scaling, mental, mental_scaling,
                manipulation, manipulation_scaling, adaptability, adaptability_scaling,
                physical, physical_scaling, social, social_scaling, initiative, initiative_scaling,
                scaling_points, tags, types, moveslots, unique_moves, ability_ids, has_item_slot, image_url, icon_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                char_data.get("name"),
                char_data.get("rarity"),
                char_data.get("home_series"),
                char_data.get("hp"),
                char_data.get("hp_scaling"),
                char_data.get("mental"),
                char_data.get("mental_scaling"),
                char_data.get("manipulation"),
                char_data.get("manipulation_scaling"),
                char_data.get("adaptability"),
                char_data.get("adaptability_scaling"),
                char_data.get("physical"),
                char_data.get("physical_scaling"),
                char_data.get("social"),
                char_data.get("social_scaling"),
                char_data.get("initiative"),
                char_data.get("initiative_scaling"),
                char_data.get("scaling_points"),
                char_data.get("tags"),
                char_data.get("types"),
                char_data.get("moveslots"),
                char_data.get("unique_moves"),
                char_data.get("ability_ids"),
                char_data.get("has_item_slot"),
                char_data.get("image_url"),
                char_data.get("icon_url")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Character added: {cursor.lastrowid} ({char_data.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add character: {char_data}")
            return -1

def add_banner(banner: Dict[str, Any]) -> int:
    """Add a new gacha banner to the database. Returns the new banner's ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO banners (name, description, active, featured, characters)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                banner.get("name"),
                banner.get("description"),
                int(bool(banner.get("active", True))),
                int(bool(banner.get("featured", False))),
                banner.get("characters")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Banner added: {cursor.lastrowid} ({banner.get('name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add banner: {banner}")
            return -1

def update_move(move_id: int, updates: dict) -> bool:
    """Update a move by ID. 'updates' is a dict of column:value."""
    if not updates:
        return False
    updates_clean = dict(updates)
    if "effects" in updates_clean:
        updates_clean["effects"] = _normalize_json_column(updates_clean.get("effects"), "moves.effects")

    fields = []
    values = []
    for k, v in updates_clean.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(move_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE moves SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Move updated: {move_id} with {updates}")
        else:
            print(f"Failed to update move: {move_id}")
        return success

def remove_move(move_id: int) -> bool:
    """Remove a move by ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM moves WHERE id = ?", (move_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Move removed: {move_id}")
        else:
            print(f"Failed to remove move: {move_id}")
        return success

def update_ability(ability_id: int, updates: dict) -> bool:
    """Update an ability by ID. 'updates' is a dict of column:value."""
    if not updates:
        return False
    updates_clean = dict(updates)
    if "effects" in updates_clean:
        updates_clean["effects"] = _normalize_json_column(updates_clean.get("effects"), "abilities.effects")
    if "trigger" in updates_clean:
        updates_clean["trigger"] = _normalize_json_column(
            updates_clean.get("trigger"),
            "abilities.trigger",
            wrap_trigger=True,
        )

    fields = []
    values = []
    for k, v in updates_clean.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(ability_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE abilities SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Ability updated: {ability_id} with {updates}")
        else:
            print(f"Failed to update ability: {ability_id}")
        return success

def remove_ability(ability_id: int) -> bool:
    """Remove an ability by ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM abilities WHERE id = ?", (ability_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Ability removed: {ability_id}")
        else:
            print(f"Failed to remove ability: {ability_id}")
        return success

def update_held_item(item_id: int, updates: dict) -> bool:
    """Update a held item by ID. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(item_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE held_items SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Held item updated: {item_id} with {updates}")
        else:
            print(f"Failed to update held item: {item_id}")
        return success

def remove_held_item(item_id: int) -> bool:
    """Remove a held item by ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM held_items WHERE id = ?", (item_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Held item removed: {item_id}")
        else:
            print(f"Failed to remove held item: {item_id}")
        return success

def update_character(character_id: int, updates: dict) -> bool:
    """Update a character by ID. 'updates' is a dict of column:value."""
    if not updates:
        return False
    # Clean types/tags/unique_moves/ability_ids if present
    updates_clean = dict(updates)
    if 'types' in updates_clean and isinstance(updates_clean['types'], list):
        updates_clean['types'] = ','.join(str(int(t)) for t in updates_clean['types'] if str(t).isdigit())
    if 'tags' in updates_clean and isinstance(updates_clean['tags'], list):
        updates_clean['tags'] = ','.join(str(int(t)) for t in updates_clean['tags'] if str(t).isdigit())
    if 'unique_moves' in updates_clean:
        if isinstance(updates_clean['unique_moves'], list):
            updates_clean['unique_moves'] = ','.join(str(int(m)) for m in updates_clean['unique_moves'] if str(m).isdigit())
        elif updates_clean['unique_moves'] is None:
            updates_clean['unique_moves'] = None
        else:
            updates_clean['unique_moves'] = str(updates_clean['unique_moves'])
    if 'ability_ids' in updates_clean:
        if isinstance(updates_clean['ability_ids'], list):
            updates_clean['ability_ids'] = ','.join(str(int(a)) for a in updates_clean['ability_ids'] if str(a).isdigit())
        elif updates_clean['ability_ids'] is None:
            updates_clean['ability_ids'] = None
        else:
            updates_clean['ability_ids'] = str(updates_clean['ability_ids'])
    # If moveslots is being updated, enforce minimum
    if 'moveslots' in updates_clean or 'types' in updates_clean:
        # Fetch current character data
        with sqlite3.connect(GACHA_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM characters WHERE id = ?", (character_id,))
            row = cursor.fetchone()
            if row:
                columns = [desc[0] for desc in cursor.description]
                char_data = dict(zip(columns, row))
                char_data.update(updates_clean)
                char_data = _enforce_moveslots_minimum(char_data)
                updates_clean['moveslots'] = char_data['moveslots']
    fields = []
    values = []
    for k, v in updates_clean.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(character_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE characters SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Character updated: {character_id} with {updates_clean}")
        else:
            print(f"Failed to update character: {character_id}")
        return success

def remove_character(character_id: int) -> bool:
    """Remove a character by ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM characters WHERE id = ?", (character_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Character removed: {character_id}")
        else:
            print(f"Failed to remove character: {character_id}")
        return success

def update_banner(banner_id: int, updates: dict) -> bool:
    """Update a banner by ID. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(banner_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE banners SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Banner updated: {banner_id} with {updates}")
        else:
            print(f"Failed to update banner: {banner_id}")
        return success

def remove_banner(banner_id: int) -> bool:
    """Remove a banner by ID."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM banners WHERE id = ?", (banner_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Banner removed: {banner_id}")
        else:
            print(f"Failed to remove banner: {banner_id}")
        return success

def add_tag(tag: dict) -> int:
    """Add a new character tag. Expects dict with 'tag_id' and 'tag_name'. Returns new row id."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO character_tags (tag_id, tag_name)
            VALUES (?, ?)
            """,
            (
                tag.get("tag_id"),
                tag.get("tag_name")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Tag added: {cursor.lastrowid} ({tag.get('tag_name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add tag: {tag}")
            return -1

def update_tag(tag_id: int, updates: dict) -> bool:
    """Update a character tag by tag_id. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(tag_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE character_tags SET {', '.join(fields)} WHERE tag_id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Tag updated: {tag_id} with {updates}")
        else:
            print(f"Failed to update tag: {tag_id}")
        return success

def remove_tag(tag_id: int) -> bool:
    """Remove a character tag by tag_id."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM character_tags WHERE tag_id = ?", (tag_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Tag removed: {tag_id}")
        else:
            print(f"Failed to remove tag: {tag_id}")
        return success

def add_type(type_row: dict) -> int:
    """Add a new character type. Expects dict with 'type_id', 'type_name', 'attribute', 'weaknesses', 'resistances', 'immunities'. Returns new row id."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO character_types (type_id, type_name, attribute, weaknesses, resistances, immunities)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                type_row.get("type_id"),
                type_row.get("type_name"),
                type_row.get("attribute"),
                type_row.get("weaknesses"),
                type_row.get("resistances"),
                type_row.get("immunities")
            )
        )
        conn.commit()
        success = cursor.lastrowid is not None
        if success:
            print(f"Type added: {cursor.lastrowid} ({type_row.get('type_name')})")
            return cursor.lastrowid
        else:
            print(f"Failed to add type: {type_row}")
            return -1

def update_type(type_id: int, updates: dict) -> bool:
    """Update a character type by type_id. 'updates' is a dict of column:value."""
    if not updates:
        return False
    fields = []
    values = []
    for k, v in updates.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(type_id)
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE character_types SET {', '.join(fields)} WHERE type_id = ?", values)
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Type updated: {type_id} with {updates}")
        else:
            print(f"Failed to update type: {type_id}")
        return success

def remove_type(type_id: int) -> bool:
    """Remove a character type by type_id."""
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM character_types WHERE type_id = ?", (type_id,))
        conn.commit()
        success = cursor.rowcount > 0
        if success:
            print(f"Type removed: {type_id}")
        else:
            print(f"Failed to remove type: {type_id}")
        return success

if __name__ == "__main__":

    # ---------- ADDING TAGS ----------
    """
    tag_id = add_tag({"tag_id": 99, "tag_name": "TestTag"})
    print(f"Added tag with ID: {tag_id}")
    """

    physical_tag = add_tag({"tag_id": 1, "tag_name": "Physical"})

    mental_tag = add_tag({"tag_id": 2, "tag_name": "Mental"})

    social_tag = add_tag({"tag_id": 3, "tag_name": "Social"})

    manipulation_tag = add_tag({"tag_id": 4, "tag_name": "Manipulation"})

    adaptability_tag = add_tag({"tag_id": 5, "tag_name": "Adaptability"})

    boy_tag = add_tag({"tag_id": 6, "tag_name": "Boy"})

    girl_tag = add_tag({"tag_id": 7, "tag_name": "Girl"})

    senpai_tag = add_tag({"tag_id": 8, "tag_name": "Senpai"})

    kouhai_tag = add_tag({"tag_id": 9, "tag_name": "Kouhai"})

    sensei_tag = add_tag({"tag_id": 10, "tag_name": "Sensei"})

    apathetic_tag = add_tag({"tag_id": 11, "tag_name": "Apathetic"})

    cold_tag = add_tag({"tag_id": 12, "tag_name": "Cold"})

    benevolent_tag = add_tag({"tag_id": 13, "tag_name": "Benevolent"})

    savant_tag = add_tag({"tag_id": 14, "tag_name": "Savant"})

    cunning_tag = add_tag({"tag_id": 15, "tag_name": "Cunning"})

    bold_tag = add_tag({"tag_id": 16, "tag_name": "Bold"})

    explosive_tag = add_tag({"tag_id": 17, "tag_name": "Explosive"})

    timid_tag = add_tag({"tag_id": 18, "tag_name": "Timid"})

    selfish_tag = add_tag({"tag_id": 19, "tag_name": "Selfish"})

    persona_tag = add_tag({"tag_id": 20, "tag_name": "Persona"})

    politician_tag = add_tag({"tag_id": 21, "tag_name": "Politician"})

    a_class_tag = add_tag({"tag_id": 22, "tag_name": "A Class"})

    b_class_tag = add_tag({"tag_id": 23, "tag_name": "B Class"})

    c_class_tag = add_tag({"tag_id": 24, "tag_name": "C Class"})

    d_class_tag = add_tag({"tag_id": 25, "tag_name": "D Class"})

    white_room_tag = add_tag({"tag_id": 26, "tag_name": "White Room"})

    student_council_tag = add_tag({"tag_id": 27, "tag_name": "Student Council"})

    team_tag = add_tag({"tag_id": 28, "tag_name": "Team"})

    expelled_tag = add_tag({"tag_id": 29, "tag_name": "Expelled"})

    # ---------- UPDATING TAGS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL TAG ID)
    updated_tag = update_tag(99, {"tag_name": "UpdatedTestTag"})
    """

    # ---------- REMOVING TAGS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL TAG ID)
    removed_tag = remove_tag(99)
    """

    # hero_removed = remove_tag(1)

    # antihero_removed = remove_tag(2)

    # mystic_removed = remove_tag(3)

    # physical_removed = remove_tag(4)

    # tech_removed = remove_tag(5)

    # strategist_removed = remove_tag(6)

    # ---------- ADDING TYPES ----------
    """
    type_id = add_type({
        "type_id": 99,
        "type_name": "TestType",
        "attribute": "physical",
        "weaknesses": "1,2",
        "resistances": "3,4",
        "immunities": None
    })
    """

    strength_type = add_type({
        "type_id": 1,
        "type_name": "Strength",
        "attribute": "physical",
        "weaknesses": "2,4",
        "resistances": "6,14",
        "immunities": None
    })

    agility_type = add_type({
        "type_id": 2,
        "type_name": "Agility",
        "attribute": "physical",
        "weaknesses": "7,11",
        "resistances": "1,8,14",
        "immunities": "15"
    })

    endurance_type = add_type({
        "type_id": 3,
        "type_name": "Endurance",
        "attribute": "physical",
        "weaknesses": "5,15",
        "resistances": "3,8,11,13,14",
        "immunities": None
    })

    academia_type = add_type({
        "type_id": 4,
        "type_name": "Academia",
        "attribute": "mental",
        "weaknesses": "6,10,14",
        "resistances": "1,4",
        "immunities": None
    })

    reasoning_type = add_type({
        "type_id": 5,
        "type_name": "Reasoning",
        "attribute": "mental",
        "weaknesses": "7,8",
        "resistances": "3,5,11,13",
        "immunities": None
    })
    
    deduction_type = add_type({
        "type_id": 6,
        "type_name": "Deduction",
        "attribute": "mental",
        "weaknesses": "1,14",
        "resistances": "6,10",
        "immunities": "4"
    })

    charisma_type = add_type({
        "type_id": 7,
        "type_name": "Charisma",
        "attribute": "social",
        "weaknesses": "15",
        "resistances": "7,2,13",
        "immunities": None
    })

    empathy_type = add_type({
        "type_id": 8,
        "type_name": "Empathy",
        "attribute": "social",
        "weaknesses": "2,3,11,12,14",
        "resistances": "5,7,8,15",
        "immunities": None
    })

    leadership_type = add_type({
        "type_id": 9,
        "type_name": "Leadership",
        "attribute": "social",
        "weaknesses": "1",
        "resistances": None,
        "immunities": "10"
    })

    intimidation_type = add_type({
        "type_id": 10,
        "type_name": "Intimidation",
        "attribute": "manipulation",
        "weaknesses": "6,10",
        "resistances": "4,12,14",
        "immunities": "1,9"
    })

    negotiation_type = add_type({
        "type_id": 11,
        "type_name": "Negotiation",
        "attribute": "manipulation",
        "weaknesses": "1,3,13",
        "resistances": "11",
        "immunities": None
    })

    deception_type = add_type({
        "type_id": 12,
        "type_name": "Deception",
        "attribute": "manipulation",
        "weaknesses": "4,15",
        "resistances": "1,8,12,14",
        "immunities": None
    })

    willpower_type = add_type({
        "type_id": 13,
        "type_name": "Willpower",
        "attribute": "adaptability",
        "weaknesses": "1,3,15",
        "resistances": "2,4,8,9,11,13,14",
        "immunities": "12"
    })

    intuition_type = add_type({
        "type_id": 14,
        "type_name": "Intuition",
        "attribute": "adaptability",
        "weaknesses": "2,3,12",
        "resistances": "1,8,15",
        "immunities": None
    })

    strategy_type = add_type({
        "type_id": 15,
        "type_name": "Strategy",
        "attribute": "adaptability",
        "weaknesses": "5,8,11",
        "resistances": "12",
        "immunities": "7"
    })

    typeless_type = add_type({
        "type_id": 0,
        "type_name": "Typeless",
        "attribute": "physical",
        "weaknesses": None,
        "resistances": None,
        "immunities": None
    })

    # ---------- UPDATING TYPES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL TYPE ID)
    updated_type = update_type(99, {"type_name": "UpdatedTestType"})
    """

    # ---------- REMOVING TYPES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL TYPE ID)
    removed_type = remove_type(99)
    """

    # ---------- ADDING CHARACTERS ----------
    """
    Example:
    character_id = add_character({
        "name": "Test",
        "rarity": 1,
        "home_series": "Test Series",
        "hp": 1000,
        "hp_scaling": 1,
        "mental": 50,
        "mental_scaling": 1,
        "manipulation": 40,
        "manipulation_scaling": 1,
        "adaptability": 60,
        "adaptability_scaling": 1,
        "physical": 80,
        "physical_scaling": 1,
        "social": 70,
        "social_scaling": 1,
        "initiative": 90,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "test",
        "types": "1",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": None,
        "icon_url": None
    })
    """

    ai_character = add_character({
        "name": "Morishita Ai",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 58,
        "hp_scaling": 2,
        "mental": 55,
        "mental_scaling": 1,
        "manipulation": 33,
        "manipulation_scaling": 2,
        "adaptability": 47,
        "adaptability_scaling": 1,
        "physical": 39,
        "physical_scaling": 1,
        "social": 47,
        "social_scaling": 2,
        "initiative": 34,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "2,7,11,21",
        "types": "7,11",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457224/ai_yrd7vp.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457991/ai-icon_c1acoc.png"
    })

    airi_character = add_character({
        "name": "Sakura Airi",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 46,
        "hp_scaling": 2,
        "mental": 42,
        "mental_scaling": 1,
        "manipulation": 14,
        "manipulation_scaling": 2,
        "adaptability": 38,
        "adaptability_scaling": 1,
        "physical": 44,
        "physical_scaling": 1,
        "social": 54,
        "social_scaling": 2,
        "initiative": 18,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "3,7,18,20,25,29",
        "types": "8",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530542/airi_zlln6e.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530516/airi-icon_asfdzd.png"
    })

    akane_character = add_character({
        "name": "Tachibana Akane",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 63,
        "hp_scaling": 2,
        "mental": 56,
        "mental_scaling": 1,
        "manipulation": 35,
        "manipulation_scaling": 1,
        "adaptability": 29,
        "adaptability_scaling": 3,
        "physical": 36,
        "physical_scaling": 1,
        "social": 47,
        "social_scaling": 2,
        "initiative": 14,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "2,7,8,18,22,27",
        "types": "13",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542129/akane_tuedhu.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542120/akane-icon_y0o7vr.png"
    })

    amikura_character = add_character({
        "name": "Amikura Mako",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 25,
        "hp_scaling": 1,
        "mental": 25,
        "mental_scaling": 1,
        "manipulation": 17,
        "manipulation_scaling": 1,
        "adaptability": 15,
        "adaptability_scaling": 3,
        "physical": 27,
        "physical_scaling": 2,
        "social": 32,
        "social_scaling": 2,
        "initiative": 16,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "3,7,13,23",
        "types": "8",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457223/amikura_hyzfem.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458155/amikura-icon_dwe1tf.png"
    })

    arisu_character = add_character({
        "name": "Sakayanagi Arisu",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 89,
        "hp_scaling": 1,
        "mental": 108,
        "mental_scaling": 2,
        "manipulation": 106,
        "manipulation_scaling": 1,
        "adaptability": 85,
        "adaptability_scaling": 1,
        "physical": 13,
        "physical_scaling": 2,
        "social": 82,
        "social_scaling": 1,
        "initiative": 19,
        "initiative_scaling": 1,
        "scaling_points": 35,
        "tags": "2,7,14,22,29",
        "types": "4,15,9,7",
        "moveslots": 5,
        "unique_moves": "62",
        "ability_ids": "1",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457224/arisu_j85aps.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458159/arisu-icon_xf5tzf.png"
    })

    asuka_character = add_character({
        "name": "Shiraishi Asuka",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 74,
        "hp_scaling": 1,
        "mental": 79,
        "mental_scaling": 1,
        "manipulation": 61,
        "manipulation_scaling": 1,
        "adaptability": 62,
        "adaptability_scaling": 1,
        "physical": 65,
        "physical_scaling": 1,
        "social": 90,
        "social_scaling": 2,
        "initiative": 55,
        "initiative_scaling": 3,
        "scaling_points": 40,
        "tags": "3,7,13,22",
        "types": "5,7",
        "moveslots": 3,
        "unique_moves": "63",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457224/asuka_ugd1vc.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458157/asuka-icon_txfo0h.png"
    })

    atsuomi_character = add_character({
        "name": "Ayanokouji Atsuomi",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 83,
        "hp_scaling": 1,
        "mental": 53,
        "mental_scaling": 1,
        "manipulation": 107,
        "manipulation_scaling": 1,
        "adaptability": 90,
        "adaptability_scaling": 1,
        "physical": 46,
        "physical_scaling": 2,
        "social": 87,
        "social_scaling": 1,
        "initiative": 109,
        "initiative_scaling": 2,
        "scaling_points": 35,
        "tags": "5,6,10,19,21,21",
        "types": "15,12,7,13",
        "moveslots": 5,
        "unique_moves": "64",
        "ability_ids": "2",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457225/atsuomi_gjouur.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458162/atsuomi-icon_eycqo7.png"
    })

    chiaki_character = add_character({
        "name": "Matsushita Chiaki",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 44,
        "hp_scaling": 1,
        "mental": 75,
        "mental_scaling": 2,
        "manipulation": 35,
        "manipulation_scaling": 2,
        "adaptability": 48,
        "adaptability_scaling": 2,
        "physical": 35,
        "physical_scaling": 2,
        "social": 37,
        "social_scaling": 1,
        "initiative": 43,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "2,7,15,20,25",
        "types": "4,6",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457226/chiaki_zqmepw.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458166/chiaki-icon_joklln.png"
    })

    chie_character = add_character({
        "name": "Hoshinomiya Chie",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 58,
        "hp_scaling": 2,
        "mental": 59,
        "mental_scaling": 2,
        "manipulation": 48,
        "manipulation_scaling": 1,
        "adaptability": 46,
        "adaptability_scaling": 1,
        "physical": 44,
        "physical_scaling": 2,
        "social": 56,
        "social_scaling": 1,
        "initiative": 34,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "4,7,10,16,20,23",
        "types": "7,12",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457226/chie_kvkxbl.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458164/chie-icon_uitf9r.png"
    })

    daichi_character = add_character({
        "name": "Ishizaki Daichi",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 38,
        "hp_scaling": 2,
        "mental": 15,
        "mental_scaling": 3,
        "manipulation": 11,
        "manipulation_scaling": 3,
        "adaptability": 29,
        "adaptability_scaling": 1,
        "physical": 54,
        "physical_scaling": 2,
        "social": 27,
        "social_scaling": 1,
        "initiative": 27,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "1,6,17,24",
        "types": "3",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457227/daichi_i5ycb6.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458168/daichi-icon_uz4agp.png"
    })

    fuka_character = add_character({
        "name": "Kiryuuin Fuuka",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 94,
        "hp_scaling": 1,
        "mental": 85,
        "mental_scaling": 1,
        "manipulation": 84,
        "manipulation_scaling": 1,
        "adaptability": 98,
        "adaptability_scaling": 2,
        "physical": 92,
        "physical_scaling": 1,
        "social": 78,
        "social_scaling": 1,
        "initiative": 12,
        "initiative_scaling": 2,
        "scaling_points": 35,
        "tags": "1,7,8,19,23",
        "types": "3,4,7,6",
        "moveslots": 5,
        "unique_moves": "65",
        "ability_ids": "3",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457227/fuka_fuyduy.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458171/fuka-icon_igwslu.png"
    })

    haruka_character = add_character({
        "name": "Hasebe Haruka",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 69,
        "hp_scaling": 2,
        "mental": 47,
        "mental_scaling": 1,
        "manipulation": 37,
        "manipulation_scaling": 2,
        "adaptability": 57,
        "adaptability_scaling": 1,
        "physical": 34,
        "physical_scaling": 2,
        "social": 65,
        "social_scaling": 2,
        "initiative": 44,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "3,7,13,25",
        "types": "14,8",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457228/haruka_ewpzig.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458173/haruka-icon_wc5pm8.png"
    })

    haruki_character = add_character({
        "name": "Yamauchi Haruki",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 41,
        "hp_scaling": 2,
        "mental": 26,
        "mental_scaling": 1,
        "manipulation": 15,
        "manipulation_scaling": 3,
        "adaptability": 20,
        "adaptability_scaling": 3,
        "physical": 25,
        "physical_scaling": 1,
        "social": 26,
        "social_scaling": 1,
        "initiative": 29,
        "initiative_scaling": 2,
        "scaling_points": 50,
        "tags": "4,6,16,20,25,29",
        "types": "13",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457259/haruki_yj8scc.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458175/haruki-icon_kucnfs.png"
    })

    hayato_character = add_character({
        "name": "Kitou Hayato",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 67,
        "hp_scaling": 2,
        "mental": 30,
        "mental_scaling": 2,
        "manipulation": 36,
        "manipulation_scaling": 1,
        "adaptability": 43,
        "adaptability_scaling": 1,
        "physical": 65,
        "physical_scaling": 1,
        "social": 26,
        "social_scaling": 2,
        "initiative": 67,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "1,6,17,22",
        "types": "1,3",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457229/hayato_x4ny4x.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458177/hayato-icon_xvu52z.png"
    })

    hideo_character = add_character({
        "name": "Sotomura Hideo",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 26,
        "hp_scaling": 2,
        "mental": 39,
        "mental_scaling": 2,
        "manipulation": 13,
        "manipulation_scaling": 3,
        "adaptability": 21,
        "adaptability_scaling": 1,
        "physical": 20,
        "physical_scaling": 1,
        "social": 15,
        "social_scaling": 1,
        "initiative": 11,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "2,6,15,25",
        "types": "14",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457229/hideo_p5o3zv.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458055/hideo-icon_l5t6rs.png"
    })

    himeno_character = add_character({
        "name": "Himeno Yuki",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 68,
        "hp_scaling": 2,
        "mental": 62,
        "mental_scaling": 2,
        "manipulation": 31,
        "manipulation_scaling": 1,
        "adaptability": 46,
        "adaptability_scaling": 1,
        "physical": 30,
        "physical_scaling": 2,
        "social": 51,
        "social_scaling": 1,
        "initiative": 22,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "5,7,15,23",
        "types": "5,14",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769553960/himeno_a8pkdl.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769553970/himeno-icon_gnasym.png"
    })

    hiyori_character = add_character({
        "name": "Shiina Hiyori",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 63,
        "hp_scaling": 1,
        "mental": 87,
        "mental_scaling": 2,
        "manipulation": 12,
        "manipulation_scaling": 3,
        "adaptability": 55,
        "adaptability_scaling": 1,
        "physical": 31,
        "physical_scaling": 1,
        "social": 65,
        "social_scaling": 1,
        "initiative": 15,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "2,7,18,24",
        "types": "5,4,11",
        "moveslots": 4,
        "unique_moves": "66",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457230/hiyori_uwckfj.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458053/hiyori-icon_nf8ubd.png"
    })

    honami_character = add_character({
        "name": "Ichinose Honami",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 87,
        "hp_scaling": 1,
        "mental": 90,
        "mental_scaling": 1,
        "manipulation": 88,
        "manipulation_scaling": 1,
        "adaptability": 75,
        "adaptability_scaling": 1,
        "physical": 63,
        "physical_scaling": 1,
        "social": 106,
        "social_scaling": 2,
        "initiative": 55,
        "initiative_scaling": 2,
        "scaling_points": 35,
        "tags": "3,7,13,23,27",
        "types": "7,9,11,4",
        "moveslots": 5,
        "unique_moves": "67",
        "ability_ids": "4",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457231/honami_cpieid.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458057/honami-icon_vew55n.png"
    })

    ichika_character = add_character({
        "name": "Amasawa Ichika",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 96,
        "hp_scaling": 2,
        "mental": 74,
        "mental_scaling": 1,
        "manipulation": 74,
        "manipulation_scaling": 1,
        "adaptability": 75,
        "adaptability_scaling": 1,
        "physical": 80,
        "physical_scaling": 1,
        "social": 73,
        "social_scaling": 3,
        "initiative": 78,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "2,7,9,17,22,26",
        "types": "12,15,2,5",
        "moveslots": 5,
        "unique_moves": "68",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530516/ichika_vzeasc.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530516/ichika-icon_iovxa4.png"
    })

    ikuto_character = add_character({
        "name": "Kiriyama Ikuto",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 28,
        "hp_scaling": 1,
        "mental": 47,
        "mental_scaling": 2,
        "manipulation": 14,
        "manipulation_scaling": 3,
        "adaptability": 17,
        "adaptability_scaling": 3,
        "physical": 43,
        "physical_scaling": 1,
        "social": 45,
        "social_scaling": 2,
        "initiative": 29,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "2,6,8,19,23,27",
        "types": "12,5",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457381/ikuto_hfrbnp.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458062/ikuto-icon_ebp6fa.png"
    })

    kakeru_character = add_character({
        "name": "Ryuuen Kakeru",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 83,
        "hp_scaling": 1,
        "mental": 88,
        "mental_scaling": 1,
        "manipulation": 76,
        "manipulation_scaling": 1,
        "adaptability": 71,
        "adaptability_scaling": 1,
        "physical": 93,
        "physical_scaling": 1,
        "social": 48,
        "social_scaling": 2,
        "initiative": 107,
        "initiative_scaling": 2,
        "scaling_points": 35,
        "tags": "1,6,17,24",
        "types": "15,12,10,3",
        "moveslots": 5,
        "unique_moves": "69",
        "ability_ids": "5",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457231/kakeru_hkdh43.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458064/kakeru-icon_oxlnrr.png"
    })

    kanji_character = add_character({
        "name": "Ike Kanji",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 69,
        "hp_scaling": 2,
        "mental": 42,
        "mental_scaling": 2,
        "manipulation": 33,
        "manipulation_scaling": 2,
        "adaptability": 55,
        "adaptability_scaling": 1,
        "physical": 46,
        "physical_scaling": 1,
        "social": 55,
        "social_scaling": 2,
        "initiative": 52,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "3,6,16,25",
        "types": "8,14",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457233/kanji_tdokkc.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458066/kanji-icon_p76ulp.png"
    })

    katsunori_character = add_character({
        "name": "Shiba Katsunori",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 58,
        "hp_scaling": 1,
        "mental": 64,
        "mental_scaling": 2,
        "manipulation": 62,
        "manipulation_scaling": 1,
        "adaptability": 53,
        "adaptability_scaling": 1,
        "physical": 70,
        "physical_scaling": 2,
        "social": 40,
        "social_scaling": 2,
        "initiative": 51,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "5,6,10,11,21,26,29",
        "types": "1",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457233/katsunori_hsuwcg.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458068/katsunori-icon_g6rffo.png"
    })

    kayano_character = add_character({
        "name": "Onodera Kayano",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 36,
        "hp_scaling": 2,
        "mental": 25,
        "mental_scaling": 1,
        "manipulation": 21,
        "manipulation_scaling": 3,
        "adaptability": 24,
        "adaptability_scaling": 1,
        "physical": 55,
        "physical_scaling": 2,
        "social": 23,
        "social_scaling": 3,
        "initiative": 28,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "1,7,13,25",
        "types": "2",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457234/kayano_oknvju.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530517/kayano-icon_tpbmao.png"
    })

    kazuomi_character = add_character({
        "name": "Housen Kazuomi",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 69,
        "hp_scaling": 2,
        "mental": 41,
        "mental_scaling": 1,
        "manipulation": 23,
        "manipulation_scaling": 2,
        "adaptability": 34,
        "adaptability_scaling": 1,
        "physical": 91,
        "physical_scaling": 2,
        "social": 26,
        "social_scaling": 2,
        "initiative": 63,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "1,6,9,17,25",
        "types": "1,3,12",
        "moveslots": 4,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457235/kazuomi_jfoawe.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458072/kazuomi-icon_ha7sgd.png"
    })

    kei_character = add_character({
        "name": "Karuizawa Kei",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 57,
        "hp_scaling": 1,
        "mental": 69,
        "mental_scaling": 2,
        "manipulation": 22,
        "manipulation_scaling": 3,
        "adaptability": 41,
        "adaptability_scaling": 1,
        "physical": 38,
        "physical_scaling": 1,
        "social": 68,
        "social_scaling": 1,
        "initiative": 42,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "3,7,15,20,25",
        "types": "7,5",
        "moveslots": 3,
        "unique_moves": "70",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457260/kei_z4krl9.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458075/kei-icon_neoedy.png"
    })

    ken_character = add_character({
        "name": "Sudou Ken",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 82,
        "hp_scaling": 1,
        "mental": 66,
        "mental_scaling": 1,
        "manipulation": 22,
        "manipulation_scaling": 3,
        "adaptability": 68,
        "adaptability_scaling": 1,
        "physical": 91,
        "physical_scaling": 1,
        "social": 32,
        "social_scaling": 1,
        "initiative": 94,
        "initiative_scaling": 2,
        "scaling_points": 40,
        "tags": "1,6,17,25",
        "types": "1,2,13",
        "moveslots": 4,
        "unique_moves": "71",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457236/ken_qgowwj.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530519/ken-icon_bt0mnr.png"
    })

    kid_kiyotaka_character = add_character({
        "name": "Kid Kiyotaka",
        "rarity": 5,
        "home_series": SERIES_LIST[1],
        "hp": 79,
        "hp_scaling": 1,
        "mental": 76,
        "mental_scaling": 1,
        "manipulation": 100,
        "manipulation_scaling": 1,
        "adaptability": 151,
        "adaptability_scaling": 2,
        "physical": 109,
        "physical_scaling": 1,
        "social": 54,
        "social_scaling": 2,
        "initiative": 117,
        "initiative_scaling": 1,
        "scaling_points": 30,
        "tags": "5,6,9,11,21,26",
        "types": "3,15,6,14",
        "moveslots": 5,
        "unique_moves": "73,88",
        "ability_ids": "11",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530520/kid_kiyotaka_oh8e6i.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530521/kid_kiyotaka-icon_jz9jhn.png"
    })

    kikyo_character = add_character({
        "name": "Kushida Kikyou",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 76,
        "hp_scaling": 1,
        "mental": 69,
        "mental_scaling": 1,
        "manipulation": 76,
        "manipulation_scaling": 1,
        "adaptability": 42,
        "adaptability_scaling": 3,
        "physical": 48,
        "physical_scaling": 1,
        "social": 84,
        "social_scaling": 2,
        "initiative": 64,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "3,7,19,20,25,27",
        "types": "7,12,13",
        "moveslots": 4,
        "unique_moves": "72",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457236/kikyo_nxxbvp.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458079/kikyo-icon_fx4xai.png"
    })

    kiyotaka_character = add_character({
        "name": "Ayanokouji Kiyotaka",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 93,
        "hp_scaling": 1,
        "mental": 99,
        "mental_scaling": 1,
        "manipulation": 91,
        "manipulation_scaling": 2,
        "adaptability": 104,
        "adaptability_scaling": 2,
        "physical": 91,
        "physical_scaling": 1,
        "social": 98,
        "social_scaling": 1,
        "initiative": 97,
        "initiative_scaling": 1,
        "scaling_points": 35,
        "tags": "5,6,11,20,21,22,25,26",
        "types": "1,9,15,4",
        "moveslots": 5,
        "unique_moves": "73",
        "ability_ids": "6",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457236/kiyotaka_ftrfis.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458081/kiyotaka-icon_hxcvrv.png"
    }) 

    kohei_character = add_character({
        "name": "Katsuragi Kouhei",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 74,
        "hp_scaling": 1,
        "mental": 57,
        "mental_scaling": 1,
        "manipulation": 37,
        "manipulation_scaling": 3,
        "adaptability": 57,
        "adaptability_scaling": 1,
        "physical": 77,
        "physical_scaling": 2,
        "social": 55,
        "social_scaling": 1,
        "initiative": 68,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "2,6,14,22,24",
        "types": "4,13,3",
        "moveslots": 4,
        "unique_moves": "74",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542127/kohei_lxkseo.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542121/kohei-icon_fhedjv.png"
    })

    kyo_character = add_character({
        "name": "Ishigami Kyou",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 66,
        "hp_scaling": 2,
        "mental": 61,
        "mental_scaling": 2,
        "manipulation": 48,
        "manipulation_scaling": 1,
        "adaptability": 49,
        "adaptability_scaling": 1,
        "physical": 37,
        "physical_scaling": 2,
        "social": 49,
        "social_scaling": 1,
        "initiative": 44,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "4,6,9,15,21,22",
        "types": "6,12,15",
        "moveslots": 4,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542125/kyo_vjrp2x.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769542123/kyo-icon_nlbp8y.png"
    })

    manabu_character = add_character({
        "name": "Horikita Manabu",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 106,
        "hp_scaling": 1,
        "mental": 100,
        "mental_scaling": 1,
        "manipulation": 74,
        "manipulation_scaling": 2,
        "adaptability": 86,
        "adaptability_scaling": 1,
        "physical": 106,
        "physical_scaling": 2,
        "social": 84,
        "social_scaling": 1,
        "initiative": 88,
        "initiative_scaling": 1,
        "scaling_points": 35,
        "tags": "5,6,8,12,22,27",
        "types": "9,4,2,10",
        "moveslots": 5,
        "unique_moves": "75",
        "ability_ids": "7",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530522/manabu_mzxmwq.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530523/manabu-icon_zynwqz.png"
    })

    masayoshi_character = add_character({
        "name": "Hashimoto Masayoshi",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 66,
        "hp_scaling": 2,
        "mental": 47,
        "mental_scaling": 1,
        "manipulation": 44,
        "manipulation_scaling": 2,
        "adaptability": 52,
        "adaptability_scaling": 1,
        "physical": 49,
        "physical_scaling": 1,
        "social": 69,
        "social_scaling": 2,
        "initiative": 33,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "4,6,19,22",
        "types": "12,7",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457240/masayoshi_wzssgg.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458098/masayoshi-icon_p5yvmo.png"
    })

    masumi_character = add_character({
        "name": "Kamuro Masumi",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 65,
        "hp_scaling": 2,
        "mental": 43,
        "mental_scaling": 2,
        "manipulation": 33,
        "manipulation_scaling": 1,
        "adaptability": 28,
        "adaptability_scaling": 2,
        "physical": 30,
        "physical_scaling": 2,
        "social": 38,
        "social_scaling": 1,
        "initiative": 42,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "2,7,12,22,29",
        "types": "14,12",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457241/masumi_oqnaj7.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530525/masumi-icon_dcrbz5.png"
    })

    maya_character = add_character({
        "name": "Satou Maya",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 35,
        "hp_scaling": 1,
        "mental": 39,
        "mental_scaling": 2,
        "manipulation": 17,
        "manipulation_scaling": 3,
        "adaptability": 22,
        "adaptability_scaling": 1,
        "physical": 29,
        "physical_scaling": 1,
        "social": 47,
        "social_scaling": 2,
        "initiative": 19,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "3,7,13,25",
        "types": "8",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457241/maya_yayyty.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458103/maya-icon_qzgp1z.png"
    })

    mei_yu_character = add_character({
        "name": "Wang Mei-Yu",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 46,
        "hp_scaling": 2,
        "mental": 45,
        "mental_scaling": 2,
        "manipulation": 12,
        "manipulation_scaling": 3,
        "adaptability": 29,
        "adaptability_scaling": 1,
        "physical": 27,
        "physical_scaling": 1,
        "social": 17,
        "social_scaling": 1,
        "initiative": 13,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "3,7,18,25",
        "types": "4",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457242/mei_yu_h74vmj.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458105/mei_yu-icon_geykeq.png"
    })

    miki_character = add_character({
        "name": "Yamamura Miki",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 58,
        "hp_scaling": 2,
        "mental": 57,
        "mental_scaling": 2,
        "manipulation": 36,
        "manipulation_scaling": 2,
        "adaptability": 40,
        "adaptability_scaling": 1,
        "physical": 36,
        "physical_scaling": 1,
        "social": 47,
        "social_scaling": 1,
        "initiative": 26,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "2,7,18,22",
        "types": "14",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457242/miki_bxvolg.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458094/miki-icon_bt6k5s.png"
    })

    mio_character = add_character({
        "name": "Ibuki Mio",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 66,
        "hp_scaling": 2,
        "mental": 38,
        "mental_scaling": 2,
        "manipulation": 22,
        "manipulation_scaling": 2,
        "adaptability": 43,
        "adaptability_scaling": 1,
        "physical": 65,
        "physical_scaling": 2,
        "social": 44,
        "social_scaling": 1,
        "initiative": 59,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "1,7,17,24",
        "types": "3,2",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457243/mio_vwwjue.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458107/mio-icon_ngw9mx.png"
    })

    miyabi_character = add_character({
        "name": "Nagumo Miyabi",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 97,
        "hp_scaling": 1,
        "mental": 85,
        "mental_scaling": 1,
        "manipulation": 100,
        "manipulation_scaling": 1,
        "adaptability": 76,
        "adaptability_scaling": 2,
        "physical": 87,
        "physical_scaling": 1,
        "social": 105,
        "social_scaling": 1,
        "initiative": 109,
        "initiative_scaling": 2,
        "scaling_points": 35,
        "tags": "4,6,8,15,22,27",
        "types": "7,9,11,12",
        "moveslots": 5,
        "unique_moves": "76",
        "ability_ids": "8",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457245/miyabi_ehreu0.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458109/miyabi-icon_mdxduw.png"
    })

    miyake_character = add_character({
        "name": "Akito Miyake",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 63,
        "hp_scaling": 2,
        "mental": 31,
        "mental_scaling": 2,
        "manipulation": 33,
        "manipulation_scaling": 2,
        "adaptability": 56,
        "adaptability_scaling": 1,
        "physical": 62,
        "physical_scaling": 2,
        "social": 46,
        "social_scaling": 1,
        "initiative": 51,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "1,6,19,25",
        "types": "1,3",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530525/miyake_bdvaar.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530527/miyake-icon_vr8azk.png"
    })

    narimori_character = add_character({
        "name": "Sakayanagi Narimori",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 49,
        "hp_scaling": 1,
        "mental": 58,
        "mental_scaling": 2,
        "manipulation": 44,
        "manipulation_scaling": 1,
        "adaptability": 33,
        "adaptability_scaling": 2,
        "physical": 48,
        "physical_scaling": 1,
        "social": 65,
        "social_scaling": 2,
        "initiative": 43,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "5,6,10,14,21",
        "types": "13,5",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457245/narimori_n24kw4.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458100/narimori-icon_qzinyt.png"
    }) 

    nazuna_character = add_character({
        "name": "Asahina Nazuna",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 53,
        "hp_scaling": 2,
        "mental": 31,
        "mental_scaling": 1,
        "manipulation": 31,
        "manipulation_scaling": 1,
        "adaptability": 28,
        "adaptability_scaling": 2,
        "physical": 27,
        "physical_scaling": 2,
        "social": 64,
        "social_scaling": 2,
        "initiative": 46,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "3,7,8,13,22",
        "types": "8,5",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457246/nazuna_bqs9n4.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458118/nazuna-icon_urdyqu.png"
    })

    honami_rem_character = add_character({
        "name": "Honami + Rem",
        "rarity": 5,
        "home_series": SERIES_LIST[1],
        "hp": 99,
        "hp_scaling": 1,
        "mental": 91,
        "mental_scaling": 1,
        "manipulation": 96,
        "manipulation_scaling": 1,
        "adaptability": 98,
        "adaptability_scaling": 1,
        "physical": 96,
        "physical_scaling": 1,
        "social": 155,
        "social_scaling": 2,
        "initiative": 59,
        "initiative_scaling": 2,
        "scaling_points": 30,
        "tags": "1,3,7,13,23,28",
        "types": "7,9,1,13",
        "moveslots": 5,
        "unique_moves": "67,89,91",
        "ability_ids": "4,12,14",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769487020/rem_honami_b6i9ek.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769487013/rem_honami-icon_fbdrwq.png"
    })

    rokosuke_character = add_character({
        "name": "Kouenji Rokusuke",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 87,
        "hp_scaling": 1,
        "mental": 92,
        "mental_scaling": 1,
        "manipulation": 62,
        "manipulation_scaling": 1,
        "adaptability": 94,
        "adaptability_scaling": 1,
        "physical": 105,
        "physical_scaling": 2,
        "social": 42,
        "social_scaling": 1,
        "initiative": 19,
        "initiative_scaling": 3,
        "scaling_points": 40,
        "tags": "1,6,19,21,25",
        "types": "1,3,14,11",
        "moveslots": 5,
        "unique_moves": "77",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457236/koenji_wvljrr.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458083/koenji-icon_n4q8yt.png"
    })

    ryoko_character = add_character({
        "name": "Nishikawa Ryouko",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 74,
        "hp_scaling": 1,
        "mental": 87,
        "mental_scaling": 2,
        "manipulation": 63,
        "manipulation_scaling": 1,
        "adaptability": 64,
        "adaptability_scaling": 1,
        "physical": 82,
        "physical_scaling": 1,
        "social": 58,
        "social_scaling": 3,
        "initiative": 72,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "1,7,15,22",
        "types": "3,4",
        "moveslots": 2,
        "unique_moves": "78",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457248/ryoko_y1kp7v.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458116/ryoko-icon_kcftbi.png"
    })

    ryuji_character = add_character({
        "name": "Kanzaki Ryuuji",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 50,
        "hp_scaling": 2,
        "mental": 44,
        "mental_scaling": 1,
        "manipulation": 18,
        "manipulation_scaling": 2,
        "adaptability": 29,
        "adaptability_scaling": 1,
        "physical": 28,
        "physical_scaling": 2,
        "social": 63,
        "social_scaling": 2,
        "initiative": 46,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "4,6,12,21,23",
        "types": "13,15",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457248/ryuji_etjffw.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458122/ryuji-icon_oxpw2j.png"
    })

    sae_character = add_character({
        "name": "Chabashira Sae",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 80,
        "hp_scaling": 1,
        "mental": 74,
        "mental_scaling": 1,
        "manipulation": 84,
        "manipulation_scaling": 2,
        "adaptability": 63,
        "adaptability_scaling": 1,
        "physical": 55,
        "physical_scaling": 1,
        "social": 50,
        "social_scaling": 3,
        "initiative": 77,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "4,7,10,19,25",
        "types": "12,5,13",
        "moveslots": 4,
        "unique_moves": "79",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457262/sae_dtpyk6.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458124/sae-icon_e5dmgb.png"
    })

    sakurako_character = add_character({
        "name": "Tsubaki Sakurako",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 68,
        "hp_scaling": 1,
        "mental": 64,
        "mental_scaling": 1,
        "manipulation": 48,
        "manipulation_scaling": 1,
        "adaptability": 71,
        "adaptability_scaling": 2,
        "physical": 46,
        "physical_scaling": 1,
        "social": 69,
        "social_scaling": 1,
        "initiative": 40,
        "initiative_scaling": 3,
        "scaling_points": 40,
        "tags": "5,7,9,11,24",
        "types": "6,11",
        "moveslots": 3,
        "unique_moves": 80,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457249/sakurako_pbm9xf.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458131/sakurako-icon_bswpyl.png"
    })

    satsuki_character = add_character({
        "name": "Shinohara Satsuki",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 34,
        "hp_scaling": 2,
        "mental": 21,
        "mental_scaling": 1,
        "manipulation": 14,
        "manipulation_scaling": 3,
        "adaptability": 31,
        "adaptability_scaling": 2,
        "physical": 16,
        "physical_scaling": 3,
        "social": 24,
        "social_scaling": 1,
        "initiative": 28,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "3,7,17,25",
        "types": "14",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457249/satsuki_gsgoki.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458129/satsuki-icon_bzuveb.png"
    })

    shiho_character = add_character({
        "name": "Manabe Shiho",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 24,
        "hp_scaling": 1,
        "mental": 18,
        "mental_scaling": 3,
        "manipulation": 22,
        "manipulation_scaling": 1,
        "adaptability": 16,
        "adaptability_scaling": 3,
        "physical": 28,
        "physical_scaling": 1,
        "social": 32,
        "social_scaling": 2,
        "initiative": 38,
        "initiative_scaling": 2,
        "scaling_points": 50,
        "tags": "4,7,19,24,29",
        "types": "14",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457250/shiho_j5oszy.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458133/shiho-icon_a0y9rz.png"
    })

    shiro_character = add_character({
        "name": "Shirou",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 68,
        "hp_scaling": 1,
        "mental": 85,
        "mental_scaling": 1,
        "manipulation": 48,
        "manipulation_scaling": 3,
        "adaptability": 89,
        "adaptability_scaling": 1,
        "physical": 90,
        "physical_scaling": 2,
        "social": 48,
        "social_scaling": 1,
        "initiative": 66,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "1,6,9,11,26",
        "types": "3,2,13",
        "moveslots": 4,
        "unique_moves": "81",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457251/shiro_wzwtfc.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458111/shiro-icon_s2ccwn.png"
    })

    suzune_character = add_character({
        "name": "Horikita Suzune",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 94,
        "hp_scaling": 1,
        "mental": 99,
        "mental_scaling": 2,
        "manipulation": 77,
        "manipulation_scaling": 1,
        "adaptability": 72,
        "adaptability_scaling": 2,
        "physical": 97,
        "physical_scaling": 1,
        "social": 79,
        "social_scaling": 1,
        "initiative": 88,
        "initiative_scaling": 1,
        "scaling_points": 35,
        "tags": "5,7,12,25,27",
        "types": "9,4,13",
        "moveslots": 4,
        "unique_moves": "82",
        "ability_ids": "9",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457251/suzune_b1h7sm.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458135/suzune-icon_qvcqvf.png"
    })

    takuya_character = add_character({
        "name": "Yagami Takuya",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 72,
        "hp_scaling": 1,
        "mental": 84,
        "mental_scaling": 2,
        "manipulation": 63,
        "manipulation_scaling": 3,
        "adaptability": 67,
        "adaptability_scaling": 1,
        "physical": 72,
        "physical_scaling": 1,
        "social": 72,
        "social_scaling": 1,
        "initiative": 80,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "4,6,9,15,20,23,26,27,29",
        "types": "12,15,7",
        "moveslots": 4,
        "unique_moves": "83",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530528/takuya_v9mym6.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530529/takuya-icon_yxkj09.png"
    })

    teruhiko_character = add_character({
        "name": "Yukimura Teruhiko",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 59,
        "hp_scaling": 2,
        "mental": 62,
        "mental_scaling": 2,
        "manipulation": 26,
        "manipulation_scaling": 2,
        "adaptability": 20,
        "adaptability_scaling": 2,
        "physical": 37,
        "physical_scaling": 1,
        "social": 36,
        "social_scaling": 1,
        "initiative": 47,
        "initiative_scaling": 1,
        "scaling_points": 45,
        "tags": "2,6,14,25",
        "types": "4,5",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530531/teruhiko_jbxb4g.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530532/teruhiko-icon_uncp31.png"
    })

    tokinari_character = add_character({
        "name": "Tsukishiro Tokinari",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 63,
        "hp_scaling": 1,
        "mental": 58,
        "mental_scaling": 1,
        "manipulation": 73,
        "manipulation_scaling": 1,
        "adaptability": 64,
        "adaptability_scaling": 1,
        "physical": 82,
        "physical_scaling": 2,
        "social": 44,
        "social_scaling": 3,
        "initiative": 77,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "5,6,10,14,21,26,29",
        "types": "1,3,15",
        "moveslots": 4,
        "unique_moves": "84",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530534/tokinari_m4qtal.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530535/tokinari-icon_carhg5.png"
    })

    tomonari_character = add_character({
        "name": "Mashima Tomonari",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 44,
        "hp_scaling": 2,
        "mental": 33,
        "mental_scaling": 1,
        "manipulation": 17,
        "manipulation_scaling": 1,
        "adaptability": 23,
        "adaptability_scaling": 1,
        "physical": 47,
        "physical_scaling": 2,
        "social": 16,
        "social_scaling": 3,
        "initiative": 15,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "1,6,10,12,21,22",
        "types": "13,5",
        "moveslots": 3,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457255/tomonari_hvcjpk.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458126/tomonari-icon_aglrqa.png"
    })

    tsubasa_character = add_character({
        "name": "Nanase Tsubasa",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 62,
        "hp_scaling": 1,
        "mental": 57,
        "mental_scaling": 1,
        "manipulation": 29,
        "manipulation_scaling": 3,
        "adaptability": 40,
        "adaptability_scaling": 1,
        "physical": 63,
        "physical_scaling": 2,
        "social": 53,
        "social_scaling": 1,
        "initiative": 48,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "4,7,9,17,20,25,27",
        "types": "9,13,11",
        "moveslots": 4,
        "unique_moves": "85",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457256/tsubasa_qceweh.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458146/tsubasa-icon_bvgvrs.png"
    })

    utomiya_character = add_character({
        "name": "Utomiya Riku",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 47,
        "hp_scaling": 2,
        "mental": 43,
        "mental_scaling": 2,
        "manipulation": 18,
        "manipulation_scaling": 3,
        "adaptability": 29,
        "adaptability_scaling": 1,
        "physical": 43,
        "physical_scaling": 1,
        "social": 29,
        "social_scaling": 1,
        "initiative": 34,
        "initiative_scaling": 3,
        "scaling_points": 50,
        "tags": "1,6,9,12,24",
        "types": "3",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457256/utomiya_jtd5i2.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530534/utomiya-icon_tn7i1e.png"
    })

    yahiko_character = add_character({
        "name": "Totsuka Yahiko",
        "rarity": 1,
        "home_series": SERIES_LIST[1],
        "hp": 44,
        "hp_scaling": 2,
        "mental": 31,
        "mental_scaling": 2,
        "manipulation": 19,
        "manipulation_scaling": 3,
        "adaptability": 29,
        "adaptability_scaling": 1,
        "physical": 24,
        "physical_scaling": 1,
        "social": 19,
        "social_scaling": 3,
        "initiative": 29,
        "initiative_scaling": 1,
        "scaling_points": 50,
        "tags": "1,6,16,22,29",
        "types": "13",
        "moveslots": 2,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769457257/yahiko_hmnoue.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769458137/yahiko-icon_s944vy.png"
    })

    yamada_character = add_character({
        "name": "Yamada Albert",
        "rarity": 2,
        "home_series": SERIES_LIST[1],
        "hp": 63,
        "hp_scaling": 1,
        "mental": 37,
        "mental_scaling": 1,
        "manipulation": 22,
        "manipulation_scaling": 2,
        "adaptability": 25,
        "adaptability_scaling": 2,
        "physical": 71,
        "physical_scaling": 2,
        "social": 45,
        "social_scaling": 1,
        "initiative": 65,
        "initiative_scaling": 2,
        "scaling_points": 45,
        "tags": "1,6,12,24",
        "types": "1,2,10",
        "moveslots": 4,
        "unique_moves": None,
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530538/yamada_podqmp.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530538/yamada-icon_psnrga.png"
    })

    yamagod_character = add_character({
        "name": "YamaGod",
        "rarity": 5,
        "home_series": SERIES_LIST[1],
        "hp": 156,
        "hp_scaling": 2,
        "mental": 100,
        "mental_scaling": 1,
        "manipulation": 92,
        "manipulation_scaling": 2,
        "adaptability": 105,
        "adaptability_scaling": 1,
        "physical": 92,
        "physical_scaling": 1,
        "social": 99,
        "social_scaling": 1,
        "initiative": 98,
        "initiative_scaling": 1,
        "scaling_points": 30,
        "tags": "5,6,11,20,25,29",
        "types": "13,4,9,10",
        "moveslots": 5,
        "unique_moves": "90",
        "ability_ids": "13",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769487020/yamagod_ma3kah.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769487013/YamaGod-icon_z9oval.png"
    })

    yousuke_character = add_character({
        "name": "Hirata Yousuke",
        "rarity": 3,
        "home_series": SERIES_LIST[1],
        "hp": 75,
        "hp_scaling": 1,
        "mental": 63,
        "mental_scaling": 1,
        "manipulation": 64,
        "manipulation_scaling": 1,
        "adaptability": 51,
        "adaptability_scaling": 3,
        "physical": 75,
        "physical_scaling": 1,
        "social": 81,
        "social_scaling": 2,
        "initiative": 63,
        "initiative_scaling": 1,
        "scaling_points": 40,
        "tags": "3,6,13,20,25",
        "types": "9,7,4,3",
        "moveslots": 5,
        "unique_moves": "86",
        "ability_ids": None,
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530543/yousuke_qraiqk.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769530540/yousuke-icon_gyot5h.png"
    })

    yuki_character = add_character({
        "name": "Yuki",
        "rarity": 4,
        "home_series": SERIES_LIST[1],
        "hp": 93,
        "hp_scaling": 2,
        "mental": 70,
        "mental_scaling": 1,
        "manipulation": 60,
        "manipulation_scaling": 2,
        "adaptability": 79,
        "adaptability_scaling": 1,
        "physical": 72,
        "physical_scaling": 1,
        "social": 82,
        "social_scaling": 1,
        "initiative": 79,
        "initiative_scaling": 1,
        "scaling_points": 35,
        "tags": "3,7,9,13,20,26",
        "types": "8,14,13,3",
        "moveslots": 5,
        "unique_moves": "87",
        "ability_ids": "10",
        "has_item_slot": 0,
        "image_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769553960/yuki_h3ldyg.png",
        "icon_url": "https://res.cloudinary.com/fote-v3/image/upload/v1769553970/yuki-icon_vmrzm3.png"
    })

    # ---------- UPDATING CHARACTERS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL CHARACTER ID)
    updated_char = update_character(character_id, {"hp": 1200, "rarity": 2})
    """

    # ---------- REMOVING CHARACTERS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL CHARACTER ID)
    removed_char = remove_character(character_id)
    """

    # ---------- ADDING MOVES ----------
    """
    Example: 
    move_id = add_move({
        "name": "Blazing Kick",
        "type_id": 2,
        "power": 90,
        "accuracy": 95,
        "cooldown": 0,
        "description": "A fiery kick attack.",
        "tags": "fire, attack",
        "effects": '{"type": "damage", "amount": 90}',
        "is_character_specific": False
    })
    """

    # ===== BASIC MOVES =====

    # Struggle
    struggle_move = add_move({
        "name": "Struggle",
        "type_id": 0,
        "power": 50,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user rams into the target. This attack's recoil damage is always a quarter of the user's max HP.",
        "tags": "struggle",
        "effects": '[{"type": "recoil", "percent_max_hp": 0.25}]',
        "is_character_specific": False
    })

    # Strength Move 1
    superpower_move = add_move({
        "name": "Superpower",
        "type_id": 1,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks the target with great power. This also lowers the user's physical stat by 30%.",
        "tags": "basic, attack, debuff",
        "effects": '[{"type": "stat_boost", "stat": "physical", "amount": -0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Strength Move 2
    triple_kick_move = add_move({
        "name": "Triple Kick",
        "type_id": 1,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks the target with three sharp kicks in succession. This move has a 50% chance to lower the target's physical stat by 30%. This move has a 30% chance to flinch the target.",
        "tags": "basic, attack, status, debuff",
        "effects": '[{"type": "stat_boost", "stat": "physical", "amount": -0.3, "targets": ["target"], "chance": 0.5}, {"type": "status", "status": "flinch", "targets": ["target"], "chance": 0.3}]',
        "is_character_specific": False
    })

    # Strength Move 3
    mach_punch_move = add_move({
        "name": "Mach Punch",
        "type_id": 1,
        "power": 40,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user throws a punch at lightning speed. This move always goes first.",
        "tags": "basic, attack, priority",
        "effects": '[{"type": "priority", "priority": 2}]',
        "is_character_specific": False
    })

    # Strength Move 4
    coaching_move = add_move({
        "name": "Coaching",
        "type_id": 1,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user coaches the target, raising their physical and initiative stats by 30%.",
        "tags": "basic, buff",
        "effects": '[{"type": "stat_boost", "stats": {"physical": 0.3, "initiative": 0.3}, "targets": ["target"]}]',
        "is_character_specific": False
    })

    # Agility Move 1
    heavy_sprint_move = add_move({
        "name": "Heavy Sprint",
        "type_id": 2,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user crashes into the target at a high speed. This move causes 30% recoil damage.",
        "tags": "basic, attack, recoil",
        "effects": '[{"type": "recoil", "percent_damage": 0.3}]',
        "is_character_specific": False
    })

    # Agility Move 2
    pickpocket_move = add_move({
        "name": "Pickpocket",
        "type_id": 2,
        "power": 80,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user rushes past the opponent to steal their belongings.", # The user steals the held-item of the target.
        "tags": "basic, attack", # thief
        "effects": '[{"type": "steal_item", "targets": ["target"]}]',
        "is_character_specific": False
    })

    # Agility Move 3
    speed_blitz_move = add_move({
        "name": "Speed Blitz",
        "type_id": 2,
        "power": 60,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user attacks the target before they can react. This move never misses. This move usually goes first.",
        "tags": "basic, attack, never_miss, priority",
        "effects": '[{"type": "never_miss"}, {"type": "priority", "priority": 1}]',
        "is_character_specific": False
    })

    # Agility Move 4
    short_rest_move = add_move({
        "name": "Short Rest",
        "type_id": 2,
        "power": None,
        "accuracy": None,
        "cooldown": 2,
        "description": "The user takes a short break to recover stamina. This heals the user up to half of their max HP.",
        "tags": "basic, heal",
        "effects": '[{"type": "heal", "heal_type": "max_hp", "percent": "0.5", "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Endurance Move 1
    burning_intensity_move = add_move({
        "name": "Burning Intensity",
        "type_id": 3,
        "power": 140,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user lets off a burning desire to win. This move hits all enemies, and has a 50% chance to burn the user.",
        "tags": "basic, attack, status, aoe",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "status", "status": "burn", "targets": ["self"], "chance": 0.5}]',
        "is_character_specific": False
    })

    # Endurance Move 2
    fire_punch_move = add_move({
        "name": "Fire Punch",
        "type_id": 3,
        "power": 90,
        "accuracy": 95,
        "cooldown": 0,
        "description": "The user punches the target with a burning intensity. This move has a 20% chance to Burn the target.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "burn", "targets": ["target"], "chance": 0.2}]',
        "is_character_specific": False
    })

    # Endurance Move 3
    flame_charge_move = add_move({
        "name": "Flame Charge",
        "type_id": 3,
        "power": 50,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user sets their heart ablaze mid-attack. This increases the user's initiative stat by 30%.",
        "tags": "basic, attack, buff",
        "effects": '[{"type": "stat_boost", "stat": "initiative", "amount": 0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Endurance Move 4
    pocket_lighter_move = add_move({
        "name": "Pocket Lighter",
        "type_id": 3,
        "power": None,
        "accuracy": 85,
        "cooldown": 0,
        "description": "The user uses a lighter to set the target on fire. This move has a 100% chance to Burn.",
        "tags": "basic, status",
        "effects": '[{"type": "status", "status": "burn", "targets": ["target"]}]',
        "is_character_specific": False
    })

    # Academic Move 1
    future_plan_move = add_move({
        "name": "Future Plan",
        "type_id": 4,
        "power": 130,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user plans a future attack. This move never misses, but takes 2 turns to deal damage.",
        "tags": "basic, attack, never_miss, delayed",
        "effects": '[{"type": "never_miss"}, {"type": "delayed", "duration": 2}]',
        "is_character_specific": False
    })

    # Academic Move 2
    confusing_plan = add_move({
        "name": "Confusing Plan",
        "type_id": 4,
        "power": 100,
        "accuracy": 85,
        "cooldown": 0,
        "description": "The user thinks up a confusing plan to disorient the target. This move has a 50% chance to cause Confusion.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "confusion", "targets": ["target"], "chance": 0.5}]',
        "is_character_specific": False
    })

    # Academic Move 3
    quick_plan_move = add_move({
        "name": "Quick Plan",
        "type_id": 4,
        "power": 50,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user thinks up an attack on the spot. This move raises the user's mental stat by 30%.",
        "tags": "basic, attack, buff",
        "effects": '[{"type": "stat_boost", "stat": "mental", "amount": 0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Academic Move 4
    ally_switch_move = add_move({
        "name": "Ally Switch",
        "type_id": 4,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user swaps places with their ally. Consecutive uses of this move have a 50% chance of failing.",
        "tags": "basic, protect",
        "effects": '[{"type": "switch_ally", "targets": ["self"]}, {"type": "conditional_fail", "condition": "consecutive", "chance": 0.5}]',
        "is_character_specific": False
    })

    # Reasoning Move 1
    clear_thought_move = add_move({
        "name": "Clear Thought",
        "type_id": 5,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user works to clear everyone's thoughts. All characters on the field are cured from their status conditions.",
        "tags": "basic, attack, heal",
        "effects": '[{"type": "cure_status", "targets": ["all"]}]',
        "is_character_specific": False
    })

    # Reasoning Move 2
    sea_of_thought_move = add_move({
        "name": "Sea of Thought",
        "type_id": 5,
        "power": 90,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user lays out their thought process behind all enemy action. This move hits all enemies.",
        "tags": "basic, attack, aoe",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}]',
        "is_character_specific": False
    })

    # Reasoning Move 3
    quick_thought_move = add_move({
        "name": "Quick Thought",
        "type_id": 5,
        "power": 40,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user thinks quickly and readies an attack. This move always goes first.",
        "tags": "basic, attack, priority",
        "effects": '[{"type": "priority", "priority": 2}]',
        "is_character_specific": False
    })

    # Reasoning Move 4
    life_line_move = add_move({
        "name": "Life Line",
        "type_id": 5,
        "power": None,
        "accuracy": None,
        "cooldown": 1,
        "description": "The user throws their ally a life line, healing both the user and their ally by up to 35% of their max HP.",
        "tags": "basic, heal, aoe",
        "effects": '[{"type": "heal", "heal_type": "max_hp", "percent": "0.35", "targets": ["self", "ally"]}]',
        "is_character_specific": False
    })

    # Deduction Move 1
    quick_reaction_move = add_move({
        "name": "Quick Reaction",
        "type_id": 6,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user attacks the target after seeing them prep an attack. This move always goes first, however, it fails if the target doesn't use a damaging move.",
        "tags": "basic, attack, priority, conditional",
        "effects": '[{"type": "priority", "priority": 3}, {"type": "conditional_fail", "condition": "target_attacked"}]',
        "is_character_specific": False
    })

    # Deduction Move 2
    payback_move = add_move({
        "name": "Payback",
        "type_id": 6,
        "power": 60,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks the target based off their last move. If the user moves after the target, this move does 100% more damage.",
        "tags": "basic, attack",
        "effects": '[{"type": "conditional_power", "condition": "move_after_target", "multiplier": 2.0}]',
        "is_character_specific": False
    })

    # Deduction Move 3
    confiscate_move = add_move({
        "name": "Confiscate",
        "type_id": 6,
        "power": 60,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user confiscates any belongings of the target.", # If the target has an item, this move deals 50% more damage, and steals the held-item of the target.
        "tags": "basic, attack", # thief
        "effects": '[{"type": "conditional_power", "condition": "target_has_item", "multiplier": 1.5}, {"type": "steal_item", "targets": ["target"]}]',
        "is_character_specific": False
    })

    # Deduction Move 4
    nasty_plot_move = add_move({
        "name": "Nasty Plot",
        "type_id": 6,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user thinks up a nefarious plot. This raises the user's mental stat by 50%.",
        "tags": "basic, buff",
        "effects": '[{"type": "stat_boost", "stat": "mental", "amount": 0.5, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Charisma Move 1
    provocative_pose_move = add_move({
        "name": "Provocative Pose",
        "type_id": 7,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user strikes an erotic pose. This move has a 20% chance to Charm the target. This move hits everyone on the field.",
        "tags": "basic, attack, status, aoe",
        "effects": '[{"type": "status", "status": "charm", "targets": ["all"], "chance": 0.2}, {"type": "aoe", "targets": ["all"]}]',
        "is_character_specific": False
    })

    # Charisma Move 2
    handshake_move = add_move({
        "name": "Handshake",
        "type_id": 7,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user offers the target a handshake. This move has a 10% chance to Charm the target.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "charm", "targets": ["target"], "chance": 0.5}]',
        "is_character_specific": False
    })

    # Charisma Move 3
    wink_move = add_move({
        "name": "Wink",
        "type_id": 7,
        "power": 20,
        "accuracy": 90,
        "cooldown": 1,
        "description": "The user cutely winks at the target. The move has a 100% chance to Charm the target.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "charm", "targets": ["target"], "chance": 1.0}]',
        "is_character_specific": False
    })

    # Charisma Move 4
    rally_move = add_move({
        "name": "Rally",
        "type_id": 7,
        "power": None,
        "accuracy": None,
        "cooldown": 1,
        "description": "The user rallies their allies together. The user and their ally have their social stats increased by 10% for each tag the user shares with their ally.",
        "tags": "basic, buff",
        "effects": '[{"type": "stat_boost", "stat": "social", "amount": {"per_shared_tag": 0.1}, "targets": ["self", "allies"]}]',
        "is_character_specific": False
    })

    # Empathy Move 1
    beg_move = add_move({
        "name": "Beg",
        "type_id": 8,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user begs for the target not to fight with all they have. This move causes 30% recoil damage.",
        "tags": "basic, attack, recoil",
        "effects": '[{"type": "recoil", "percent_damage": 0.3}]',
        "is_character_specific": False
    })

    # Empathy Move 2
    will_drain_move = add_move({
        "name": "Will Drain",
        "type_id": 8,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attempts to drain the target of their will to fight. The user recovers HP equal to 50% of the damage dealt.",
        "tags": "basic, attack, heal",
        "effects": '[{"type": "heal", "heal_type": "drain", "percent": "0.5", "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Empathy Move 3
    trailblaze_move = add_move({
        "name": "Trailblaze",
        "type_id": 8,
        "power": 50,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user prepares a route to attack. This increases the user's initiative stat by 30%.",
        "tags": "basic, attack, buff",
        "effects": '[{"type": "stat_boost", "stat": "initiative", "amount": 0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Empathy Move 4
    plead_move = add_move({
        "name": "Plead",
        "type_id": 8,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user pleads with the enemies, causing their attacks to miss. Enemies that miss as a result of this move lose 10% of their max HP. Consecutive uses of this move have a 50% chance of failing.",
        "tags": "basic, debuff, protect, priority",
        "effects": '[{"type": "protect", "protection": "guard", "on_fail": {"type": "recoil", "percent_max_hp": 0.1, "targets": ["attacker"]}, "targets": ["self"], "duration": 1}, {"type": "conditional_fail", "condition": "consecutive", "chance": 0.5}, {"type": "priority", "priority": 5}]',
        "is_character_specific": False
    })

    # Leadership Move 1
    team_bomb_move = add_move({
        "name": "Team Bomb",
        "type_id": 9,
        "power": 250,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user works with the whole team to deal devastating damage. This move can only be used once per battle.",
        "tags": "basic, attack, conditional",
        "effects": '[{"type": "conditional_fail", "condition": "already_used"}]',
        "is_character_specific": False
    })

    # Leadership Move 2
    team_attack_move = add_move({
        "name": "Team Attack",
        "type_id": 9,
        "power": 75,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks in unison with the party. This move has a 20% chance to inflict a random status condition.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "random", "targets": ["target"], "chance": 0.2}]',
        "is_character_specific": False
    })

    # Leadership Move 3
    fake_out_move = add_move({
        "name": "Fake Out",
        "type_id": 9,
        "power": 20,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user performs a fake-out attack, stopping the target from acting. This move always goes first. This move can only be used on the first turn the user is on the field.",
        "tags": "basic, attack, status, priority, conditional",
        "effects": '[{"type": "priority", "priority": 4}, {"type": "status", "status": "flinch", "targets": ["target"], "duration": 1}, {"type": "conditional_fail", "condition": "first_turn"}]',
        "is_character_specific": False
    })

    # Leadership Move 4
    protect_move = add_move({
        "name": "Protect",
        "type_id": 9,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user protects themselves and their allies from all incoming damage. Consecutive uses of this move have a 25% chance of failing.",
        "tags": "basic, protect, aoe",
        "effects": '[{"type": "protect", "protection": "guard", "on_fail": null, "targets": ["self"], "duration": 1}, {"type": "conditional_fail", "condition": "consecutive", "chance": 0.25}, {"type": "priority", "priority": 5}]',
        "is_character_specific": False
    })

    # Intimidation Move 1
    intimidative_aura_move = add_move({
        "name": "Intimidative Aura",
        "type_id": 10,
        "power": 150,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user intimidates the target, trapping them on the field. On the next turn, the user attacks.",
        "tags": "basic, attack, trap, delayed",
        "effects": '[{"type": "status", "status": "trap", "targets": ["target"], "duration": 1}, {"type": "delayed", "duration": 1}]',
        "is_character_specific": False
    })

    # Intimidation Move 2
    angry_snarl_move = add_move({
        "name": "Angry Snarl",
        "type_id": 10,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user snarls angrily at the target. This move hits all enemies on the field.",
        "tags": "basic, attack, aoe",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}]',
        "is_character_specific": False
    })

    # Intimidation Move 3
    shadow_strike_move = add_move({
        "name": "Shadow Strike",
        "type_id": 10,
        "power": 40,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user sneak attacks the target from the shadows. This move always goes first.",
        "tags": "basic, attack, priority",
        "effects": '[{"type": "priority", "priority": 2}]',
        "is_character_specific": False
    })

    # Intimidation Move 4
    sacrifice_move = add_move({
        "name": "Sacrifice",
        "type_id": 10,
        "power": None,
        "accuracy": None,
        "cooldown": 1,
        "description": "Prepare to take your opponent down with you. If the user is KO'd the turn they use this move, the character that attacked them is KO'd as well. This move always goes first.",
        "tags": "basic, status, priority",
        "effects": '[{"type": "priority", "priority": 4}, {"type": "conditional_ko", "knockout": "others", "effects": [{"type": "ko", "targets": ["attacker"]}]}]',
        "is_character_specific": False
    })

    # Negotiation Move 1
    asset_freeze_move = add_move({
        "name": "Asset Freeze",
        "type_id": 11,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user prevents negotiation by freezing their assets. This move has a 20% to Freeze the target.",
        "tags": "basic, attack, status",
        "effects": '[{"type": "status", "status": "freeze", "targets": ["target"], "chance": 0.2}]',
        "is_character_specific": False
    })

    # Negotiation Move 2
    freezing_glare_move = add_move({
        "name": "Freezing Glare",
        "type_id": 11,
        "power": 50,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user gives off a freezing glare to the target. This move has a 10% chance to Freeze the target. This move lowers the target's initiative stats by 30%. This move hits all enemies.",
        "tags": "basic, attack, status, debuff, aoe",
        "effects": '[{"type": "status", "status": "freeze", "targets": ["all"], "chance": 0.1}, {"type": "stat_boost", "stat": "initiative", "amount": -0.3, "targets": ["all"]}, {"type": "aoe", "targets": ["enemies"]}]',
        "is_character_specific": False
    })

    # Negotiation Move 3
    early_negotiation_move = add_move({
        "name": "Early Negotiation",
        "type_id": 11,
        "power": 40,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user begins early negotiations with the target. This move usually goes first. This move has a 10% chance to Freeze the target.",
        "tags": "basic, attack, priority, status",
        "effects": '[{"type": "priority", "priority": 1}, {"type": "status", "status": "freeze", "targets": ["target"], "chance": 0.1}]',
        "is_character_specific": False
    })

    # Negotiation Move 4
    collateral_move = add_move({
        "name": "Collateral",
        "type_id": 11,
        "power": None,
        "accuracy": None,
        "cooldown": 4,
        "description": "The user sets up collateral assets, halving all damage done to the user and their allies, and increasing the user and their allies manipulation stats by 50% for 5 turns.",
        "tags": "basic, buff, aoe, protect",
        "effects": '[{"type": "stat_boost", "stat": "manipulation", "amount": 0.5, "targets": ["self", "allies"], "duration": 5}, {"type": "protect", "protection": "damage_reduction", "percent": 0.5, "targets": ["self", "allies"], "duration": 5}]',
        "is_character_specific": False
    })

    # Deception Move 1
    fake_trade_move = add_move({
        "name": "Fake Trade",
        "type_id": 12,
        "power": 120,
        "accuracy": 80,
        "cooldown": 0,
        "description": "The user offers a fake trade to the target.", # If the move fails, or the target dodges, the user loses their held item.
        "tags": "basic, attack", # thief
        "effects": '[{"type": "steal_item", "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Deception Move 2
    poison_food_move = add_move({
        "name": "Poison Food",
        "type_id": 12,
        "power": 90,
        "accuracy": 95,
        "cooldown": 0,
        "description": "The user offers the target tainted food. This move has a 20% chance to poison the target. This move hits all enemies.",
        "tags": "basic, attack, status, aoe",
        "effects": '[{"type": "status", "status": "poison", "targets": ["enemies"], "chance": 0.2}, {"type": "aoe", "targets": ["enemies"]}]',
        "is_character_specific": False
    })

    # Deception Move 3
    toxic_caltrops_move = add_move({
        "name": "Toxic Caltrops",
        "type_id": 12,
        "power": 50,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user throws toxic caltrops at the target. If the move connects, the toxic caltrops are left on the field. This move has a 10% chance to poison the target.",
        "tags": "basic, attack, status, hazards",
        "effects": '[{"type": "status", "status": "poison", "targets": ["target"], "chance": 0.1}, {"type": "hazard", "name": "toxic_caltrops", "count": 1}]',
        "is_character_specific": False
    })

    # Deception Move 4
    toxic_move = add_move({
        "name": "Toxic",
        "type_id": 12,
        "power": None,
        "accuracy": 85,
        "cooldown": 0,
        "description": "The user's toxic attitude infects the target. This move has a 100% chance to badly poison the target.",
        "tags": "basic, status",
        "effects": '[{"type": "status", "status": "toxic", "targets": ["target"]}]',
        "is_character_specific": False
    })

    # Willpower Move 1
    immovable_object_move = add_move({
        "name": "Immovable Object",
        "type_id": 13,
        "power": 200,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user fortifies themselves for an attack. This attack's recoil damage is always half of the user's max HP.",
        "tags": "basic, attack, recoil",
        "effects": '[{"type": "recoil", "percent_max_hp": 0.5}]',
        "is_character_specific": False
    })

    # Willpower Move 2
    steely_spirit_move = add_move({
        "name": "Steely Spirit",
        "type_id": 13,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user steels themselves for a long fight. The user's adaptability stat is increased by 30%.",
        "tags": "basic, attack, buff",
        "effects": '[{"type": "stat_boost", "stat": "adaptability", "amount": 0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Willpower Move 3
    clean_up_move = add_move({
        "name": "Clean Up",
        "type_id": 13,
        "power": 30,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user surveys the battlefield and cleans up anything they find. This move removes all hazards on the user's field. This move raises the user's initiative stat by 30%.",
        "tags": "basic, attack, hazards",
        "effects": '[{"type": "remove_hazards", "targets": ["self"]}, {"type": "stat_boost", "stat": "initiative", "amount": 0.3, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Willpower Move 4
    shift_gear_move = add_move({
        "name": "Shift Gear",
        "type_id": 13,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user switches their fighting style. This move raises the user's initiative stat by 30%. This move raises the user's lowest attacking stat by 50%.",
        "tags": "basic, buff",
        "effects": '[{"type": "stat_boost", "stats": {"initiative": 0.3, "lowest_stat": 0.5}, "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Intuiton Move 1
    pre_emptive_strike_move = add_move({
        "name": "Pre-emptive Strike",
        "type_id": 14,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user surprises the target with a welcoming strike. This move always goes first. This move can only be used on the first turn the user is on the field.",
        "tags": "basic, attack, priority, conditional",
        "effects": '[{"type": "priority", "priority": 3}, {"type": "conditional_fail", "condition": "first_turn"}]',
        "is_character_specific": False
    })

    # Intuiton Move 2
    healing_blow_move = add_move({
        "name": "Healing Blow",
        "type_id": 14,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks the target while attempting to heal. The user recovers HP equal to 50% of the damage dealt.",
        "tags": "basic, attack, heal",
        "effects": '[{"type": "heal", "heal_type": "drain", "percent": "0.5", "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Intuiton Move 3
    early_retreat_move = add_move({
        "name": "Early Retreat",
        "type_id": 14,
        "power": 60,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user gets in one final attack, before retreating. The user switches out after damage calculation.",
        "tags": "basic, attack, pivot",
        "effects": '[{"type": "pivot", "targets": ["self"]}]',
        "is_character_specific": False
    })

    # Intuiton Move 4
    danger_preperation_move = add_move({
        "name": "Danger Preparation",
        "type_id": 14,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "In preperation of danger, the user sets up hazardous material on the enemies' field. On switch in, the enemies' initiative, and their highest stats are lowered by 30%.",
        "tags": "basic, hazards",
        "effects": '[{"type": "hazard", "name": "danger_preparation", "count": 1}]',
        "is_character_specific": False
    })

    # Strategy Move 1
    ground_beat_move = add_move({
        "name": "Ground Beat",
        "type_id": 15,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user strikes the ground with tremendous force, causing quakes. This move hits everyone on the field.",
        "tags": "basic, attack, aoe",
        "effects": '[{"type": "aoe", "targets": ["all"]}]',
        "is_character_specific": False
    })

    # Strategy Move 2
    perfect_preperations_move = add_move({
        "name": "Perfect Preperations",
        "type_id": 15,
        "power": 60,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user's advanced preperation causes this move to never miss, and to always be super-effective.",
        "tags": "basic, attack, never_miss, type_change",
        "effects": '[{"type": "never_miss"}, {"type": "type_change", "change": "move", "new_type": "super_effective"}]',
        "is_character_specific": False
    })

    # Strategy Move 3
    caltrop_move = add_move({
        "name": "Caltrops",
        "type_id": 15,
        "power": 50,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user throws caltrops at the target. If the move connects, the caltrops are left on the field.",
        "tags": "basic, attack, hazards",
        "effects": '[{"type": "hazard", "name": "caltrops", "count": 1}]',
        "is_character_specific": False
    })

    # Strategy Move 4
    perfect_guard_move = add_move({
        "name": "Perfect Guard",
        "type_id": 15,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user perfectly blocks an oncoming attack. Enemies that attack the user this turn have the stat they attacked with lowered by 30%. Consecutive uses of this move have a 50% chance of failing.",
        "tags": "basic, debuff, protect",
        "effects": '[{"type": "protect", "protection": "guard", "on_fail": {"type": "stat_boost", "stat": "attack_stat", "amount": -0.3, "targets": ["attacker"]}, "targets": ["self"], "duration": 1}, {"type": "conditional_fail", "condition": "consecutive", "chance": 0.5}, {"type": "priority", "priority": 5}]',
        "is_character_specific": False
    })

    # ===== UNIQUE MOVES =====

    # Arisu Move
    perfect_plan_move = add_move({
        "name": "Perfect Plan",
        "type_id": 4,
        "power": 150,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user develops an unbeatable plan. This move deals more damage the greater the difference between your mental and physical stats, then reduces your mental stat by that difference for 1 turn.",
        "tags": "attack, debuff",
        "effects": '[{"type": "scaling_damage", "scale": "mental-physical"}, {"type": "stat_boost", "stat": "mental", "amount": "physical-mental", "targets": ["self"], "duration": 1}]',
        "is_character_specific": True
    })

    # Asuka Move
    social_train_move = add_move({
        "name": "Social Train",
        "type_id": 7,
        "power": 50,
        "accuracy": 90,
        "cooldown": 1,
        "description": "The user attacks in tandem with their party. This move hits once for every active non-KO'd party member. The user's social stat is increased by 10% for each time the move hits.",
        "tags": "attack, buff, multihit",
        "effects": '[{"type": "multihit", "count": "active_members"}, {"type": "stat_boost", "stat": "social", "amount": {"per_hit": 0.1}, "targets": ["self"]}]',
        "is_character_specific": True
    })

    # Atsuomi Move
    hidden_machinations_move = add_move({
        "name": "Hidden Machinations",
        "type_id": 12,
        "power": 150,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user plans, before their devious machinations finally come forth. This attack hits all enemies. This attack never misses. This attack takes two turns to deal damage.",
        "tags": "attack, aoe, never_miss, delayed",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "never_miss"}, {"type": "delayed", "duration": 2}]',
        "is_character_specific": True
    })

    # Fuka Move
    acrobatics_move = add_move({
        "name": "Acrobatics",
        "type_id": 2,
        "power": 80,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks at flying speeds. The user's physical stat is increased by the damage dealt by this move. If this move knocks out the enemy, initiative is increased by 30%.",
        "tags": "attack, buff",
        "effects": '[{"type": "stat_boost", "stat": "physical", "amount": "damage_dealt", "targets": ["self"]}, {"type": "conditional_boost", "condition": "ko_target", "stats": {"initiative": 0.3}, "targets": ["user"]}]',
        "is_character_specific": True
    })

    # Hiyori Move
    bookworm_move = add_move({
        "name": "Bookworm",
        "type_id": 4,
        "power": None,
        "accuracy": None,
        "cooldown": 1,
        "description": "The user becomes completely enveloped in their reading. The user's mental is raised by 300% for two turns. The user takes 30% less damage for two turns.",
        "tags": "buff, protect",
        "effects": '[{"type": "stat_boost", "stat": "mental", "amount": 3.0, "targets": ["self"], "duration": 2}, {"type": "protect", "protection": "damage_reduction", "percent": 0.3, "targets": ["self"], "duration": 2}]',
        "is_character_specific": True
    })

    # Honami Move
    blow_kiss_movee = add_move({
        "name": "Blow Kiss",
        "type_id": 7,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user blows a kiss at the target. The target has a 50% chance to become charmed. If this move Charms the target, the user's social stat is increased by 50%. This move hits all enemies.",
        "tags": "attack, status, buff, aoe",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "status", "status": "charm", "targets": ["target"], "chance": 0.5}, {"type": "conditional_boost", "condition": "status_success", "stats": {"social": 0.5}, "targets": ["self"]}]',
        "is_character_specific": True
    })

    # Ichika Move
    white_room_intelligence_move = add_move({
        "name": "White Room Intelligence",
        "type_id": 6,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user strikes with all the intelligence of the White Room. This move's base power is increased by 50 for every active party member with the White Room tag.",
        "tags": "attack",
        "effects": '[{"type": "scaling_damage", "scale": {"per_tag": "White Room"}, "increase": 50}]',
        "is_character_specific": True
    })

    # Kakeru Move
    unstoppable_force_move = add_move({
        "name": "Unstoppable Force",
        "type_id": 3,
        "power": 150,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user strikes with no regard for their well-being. This bypasses all protection. This move bypasses all stat changes. This move always deals recoil damage equal to 10% of the user's max HP.",
        "tags": "attack, recoil",
        "effects": '[{"type": "bypass", "bypass": "protection"}, {"type": "bypass", "bypass": "stat_changes"}, {"type": "recoil", "percent_max_hp": 0.1}]',
        "is_character_specific": True
    })

    # Kei Move
    fake_persona_move = add_move({
        "name": "Fake Persona",
        "type_id": 5,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks behind a fake persona. This move has a 30% chance to Confuse the target. The target's social stat is reduced by 30%. The target's initiative stat is reduced by 30%.",
        "tags": "attack, status, debuff",
        "effects": '[{"type": "status", "status": "confusion", "targets": ["target"], "chance": 0.3}, {"type": "stat_boost", "stats": {"social": -0.3, "initiative": -0.3}, "targets": ["target"]}]',
        "is_character_specific": True
    })

    # Ken Move
    basketball_drill_move = add_move({
        "name": "Basketball Drill",
        "type_id": 3,
        "power": 70,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user performs a basketball drill with great speed and precision. This move usually goes first. This move never misses.",
        "tags": "attack, priority, never_miss",
        "effects": '[{"type": "priority", "priority": 1}, {"type": "never_miss"}]',
        "is_character_specific": True
    })

    # Kikyo Move
    hidden_persona_move = add_move({
        "name": "Hidden Persona",
        "type_id": 7,
        "power": 100,
        "accuracy": 90,
        "cooldown": 0,
        "description": "The user unleashed a persona tailor-made for the target. When used on an enemy, it deals damage, and has a 100% chance to inflict Charm. When used on an ally, this move heals them by 50% of the user's max HP, and cures them of all status conditions.",
        "tags": "attack, heal, status",
        "effects": '[{"type": "conditional_effect", "condition": "enemy", "effects": [{"type": "status", "status": "charm", "targets": ["target"]}]}, {"type": "conditional_effect", "condition": "ally", "effects": [{"type": "heal", "heal_type": "max_hp", "percent": 0.5, "targets": ["target"]}, {"type": "cure_status", "targets": ["target"]}]}]',
        "is_character_specific": True
    })

    # Kiyotaka Move
    white_room_adaptiveness_move = add_move({
        "name": "White Room Adaptiveness",
        "type_id": 14,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user strikes with all the adaptive skills of the White Room. This move's base power is increased by 50 for every active party member with the White Room tag.",
        "tags": "attack",
        "effects": '[{"type": "scaling_damage", "scale": {"per_tag": "White Room"}, "increase": 50}]',
        "is_character_specific": True
    })

    # Kohei Move
    unwavering_leadership_move = add_move({
        "name": "Unwavering Leadership",
        "type_id": 9,
        "power": 120,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user hones their leadership skills. The user and their allies' social stat is increased by 30%. This attack never misses. This attack hits all enemies.",
        "tags": "attack, buff, never_miss, aoe",
        "effects": '[{"type": "stat_boost", "stat": "social", "amount": 0.3, "targets": ["self", "allies"]}, {"type": "never_miss"}, {"type": "aoe", "targets": ["enemies"]}]',
        "is_character_specific": True
    })

    # Manabu Move
    kaebedon_move = add_move({
        "name": "Kabedon",
        "type_id": 1,
        "power": 90,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user pins the target to the wall. While the user remains on the field, the target becomes trapped. This move is super-effective on any character with the girl tag.",
        "tags": "attack, trap, type_change",
        "effects": '[{"type": "status", "status": "trap", "targets": ["target"]}, {"type": "type_change", "change": "move", "new_type": [{"super_effective_on_tag": "girl"}]}]',
        "is_character_specific": True
    })

    # Miyabi Move
    mr_president_move = add_move({
        "name": "Mr. President",
        "type_id": 11,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user gets their ally to act in their place, giving their ally an extra turn. All attacks targeting the user are redirected to their ally.",
        "tags": "buff, protect",
        "effects": '[{"type": "extra_turn", "targets": ["ally"]}, {"type": "protect", "protection": "redirection", "targeting": "self", "recipient": "ally", "duration": 1}]',
        "is_character_specific": True
    })

    # Rokosuke Move
    unhinged_narcissist_move = add_move({
        "name": "Unhinged Narcissist",
        "type_id": 13,
        "power": 150,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user acts on their own. This move never misses. This move has three effects that activate randomly. 1: This move's base power is increased by 50 and hits all enemies. 2: The user is healed up to 50% of their max HP. 3: The user buffs all of their stats by 30%.",
        "tags": "attack, never_miss, aoe, buff, heal",
        "effects": '[{"type": "never_miss"}, {"type": "conditional_effect", "condition": "random", "effects": [{"type": "conditional_effect", "effects": [{"type": "aoe", "targets": ["enemies"]}, {"type": "scaling_damage", "scale": 50}]}, {"type": "heal", "heal_type": "max_hp", "percent": 0.5, "targets": ["self"]}, {"type": "omni_boost", "amount": 0.3, "targets": ["self"]}]}]',
        "is_character_specific": True
    })

    # Ryoko Move
    physical_train_move = add_move({
        "name": "Physical Train",
        "type_id": 2,
        "power": 50,
        "accuracy": 90,
        "cooldown": 1,
        "description": "The user attacks in tandem with their party. This move hits once for every active non-KO'd party member. The user's physical stat is increased by 10% for each time the move hits.",
        "tags": "attack, buff, multihit",
        "effects": '[{"type": "multihit", "count": "active_members"}, {"type": "stat_boost", "stat": "physical", "amount": {"per_hit": 0.1}, "targets": ["self"]}]',
        "is_character_specific": True
    })

    # Sae Move
    final_gambit_move = add_move({
        "name": "Final Gambit",
        "type_id": 11,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user negotiates with their body to give them one last spurt of energy. The user is trapped. All of the user's stats are doubled. This move can only be used once per battle.",
        "tags": "omni_boost, trap, conditional",
        "effects": '[{"type": "status", "status": "trap", "targets": ["self"]}, {"type": "omni_boost", "amount": 1.0, "targets": ["self"]}, {"type": "conditional_fail", "condition": "already_used"}]',
        "is_character_specific": True
    })

    # Tsubaki Move
    lollipop_toss_move = add_move({
        "name": "Lollipop Toss",
        "type_id": 6,
        "power": 60,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user tosses the lollipop they've been eating at the target. This move has a 50% chance to Flinch the target. This move has a 50% chance to Confuse the target. This move has a 50% chance to lower the target's adaptability stats by 30%.",
        "tags": "attack, status, debuff",
        "effects": '[{"type": "status", "status": "flinch", "targets": ["target"], "chance": 0.5, "duration": 1}, {"type": "status", "status": "confusion", "targets": ["target"], "chance": 0.5}, {"type": "stat_boost", "stat": "adaptability", "amount": -0.3, "chance": 0.5}]',
        "is_character_specific": True
    })

    # Shiro Move
    white_room_physicality_move = add_move({
        "name": "White Room Physicality",
        "type_id": 2,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user strikes with all the physicality of the White Room. This move's base power is increased by 50 for every active party member with the White Room tag.",
        "tags": "attack",
        "effects": '[{"type": "scaling_damage", "scale": {"per_tag": "White Room"}, "increase": 50}]',
        "is_character_specific": True
    })

    # Suzune Move
    icy_stare_move = add_move({
        "name": "Icy Stare",
        "type_id": 10,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user stares at you with utter contempt. The move has a 20% chance to Freeze the target. This move has a 20% chance to Flinch the target. The move lowers the target's initiative stats by 30%. This move hits all enemies.",
        "tags": "attack, aoe, status, debuff",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "status", "status": "freeze", "targets": ["enemies"], "chance": 0.2}, {"type": "status", "status": "flinch", "targets": ["all_enemies"], "chance": 0.2, "duration": 1}, {"type": "stat_boost", "stat": "initiative", "amount": -0.3, "targets": ["enemies"]}]',
        "is_character_specific": True
    })

    # Takuya Move
    white_room_manipulatability_move = add_move({
        "name": "White Room Manipulatability",
        "type_id": 10,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user strikes with all the manipulatability of the White Room. This move's base power is increased by 50 for every active party member with the White Room tag.",
        "tags": "attack",
        "effects": '[{"type": "scaling_damage", "scale": {"per_tag": "White Room"}, "increase": 50}]',
        "is_character_specific": True
    })

    # Tokinori Move
    corporal_punishment_move = add_move({
        "name": "Corporal Punishment",
        "type_id": 2,
        "power": 60,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user dishes out swift corporal punishment to the target. This move has a 20% to flinch the target. This move usually goes first.",
        "tags": "attack, status, priority",
        "effects": '[{"type": "status", "status": "flinch", "targets": ["target"], "chance": 0.2, "duration": 1}, {"type": "priority", "priority": 2}]',
        "is_character_specific": True
    })

    # Tsubasa Move
    false_personality_move = add_move({
        "name": "False Personality",
        "type_id": 12,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user flips between their two personalities. Every other time this move is used, its effect changes between two options. 1: This move is Deception-type, and has a 30% chance to Confuse the target. 2: This move is Charisma-type, and has a 30% chance to Charm the target.",
        "tags": "attack, status, type_change",
        "effects": '[{"type": "conditional_effect", "condition": "alternating", "effects": [{"type": "conditional_effect", "effects": [{"type": "type_change", "change": "move", "new_type": 12}, {"type": "status", "status": "confusion", "targets": ["target"], "chance": 0.3}]}, {"type": "conditional_effect", "effects": [{"type": "type_change", "change": "move", "new_type": 7}, {"type": "status", "status": "charm", "targets": ["target"], "chance": 0.3}]}]}]',
        "is_character_specific": True
    })

    # Yousuke Move
    self_sacrifice_move = add_move({
        "name": "Self Sacrifice",
        "type_id": 8,
        "power": None,
        "accuracy": None,
        "cooldown": 0,
        "description": "The user sacrifices themselves to help their team. The user is KO'd. The target loses 15% in every stat. The target is inflicted with a random status effect. The target is trapped for 2 turns. This move affects all enemies.",
        "tags": "debuff, aoe, status, trap",
        "effects": '[{"type": "conditional_ko", "knockout": "self", "targets": ["target"], "effects": [{"type": "omni_boost", "amount": -0.15, "targets": ["enemies"]}, {"type": "status", "status": "random", "targets": ["enemies"]}, {"type": "status", "status": "trap", "targets": ["enemies"], "duration": 2}]}]',
        "is_character_specific": True
    })

    # Yuki Move
    white_room_socialite_move = add_move({
        "name": "White Room Socialite",
        "type_id": 7,
        "power": 100,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user strikes with all the social ability of the White Room. This move's base power is increased by 50 for every active party member with the White Room tag.",
        "tags": "attack",
        "effects": '[{"type": "scaling_damage", "scale": {"per_tag": "White Room"}, "increase": 50}]',
        "is_character_specific": True
    })

    # Kid Kiyotaka Move
    masterpiece_move = add_move({
        "name": "Masterpiece",
        "type_id": 14,
        "power": 120,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user masterfully attacks with their intuition. The move hits all enemies. If this move knocks out an enemy, the user's manipulation is increased by 30%.",
        "tags": "attack, aoe, buff",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "conditional_boost", "condition": "ko_target", "stats": {"manipulation": 0.3}, "targets": ["user"]}]',
        "is_character_specific": True
    })

    # Honami + Rem Move
    blue_rose_alliance_move = add_move({
        "name": "Blue Rose Alliance",
        "type_id": 9,
        "power": 200,
        "accuracy": 100,
        "cooldown": 1,
        "description": "The user and their partner attack together. The target has a 50% chance to become charmed. If this move Charms the target, the user's social stat is increased by 50%. This move does double damage to the target if they are inflicted with a status condition. This move hits all enemies.",
        "tags": "attack, status, buff, aoe",
        "effects": '[{"type": "aoe", "targets": ["enemies"]}, {"type": "status", "status": "charm", "targets": ["enemies"], "chance": 0.5}, {"type": "conditional_boost", "condition": "status_success", "targets": ["self"], "stats": {"social": 0.5}, "targets": ["user"]}, {"type": "conditional_power", "condition": "target_has_status", "multiplier": 2.0}]',
        "is_character_specific": True
    })

    # Yamagod Move
    but_does_he_solo_koji_move = add_move({
        "name": "But Does He Solo Koji?",
        "type_id": 15,
        "power": 200,
        "accuracy": 100,
        "cooldown": 0,
        "description": "Yes. Yes he does. The move's base power is doubled if used against a character with the White Room tag. If this move is used against a character with the White Room tag, all of the user's stats are increased by 30%.",
        "tags": "attack, omni_boost",
        "effects": '[{"type": "conditional_power", "condition": "target_has_tag", "tag": "White Room", "multiplier": 2.0}, {"type": "conditional_boost", "condition": "target_has_tag", "tag": "White Room", "stats": {"all": 0.3}, "targets": ["user"]}]',
        "is_character_specific": True
    })

    # Rem Move
    morning_star_move = add_move({
        "name": "Morning Star",
        "type_id": 1,
        "power": 100,
        "accuracy": 100,
        "cooldown": 0,
        "description": "The user attacks using their mace-like weapon. This move does double damage to the target if they are inflicted with a status condition.",
        "tags": "attack",
        "effects": '[{"type": "conditional_power", "condition": "target_has_status", "multiplier": 2.0}]',
        "is_character_specific": True
    })

    # ---------- UPDATING MOVES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL MOVE ID)
    updated = update_move(move_id, {"power": 100, "description": "A blazing hot kick!"})
    """

    # ---------- REMOVING MOVES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL MOVE ID)
    removed = remove_move(move_id)
    """

    # ---------- ADDING ABILITES ----------
    """
    Example:
    ability_id = add_ability({
        "name": "Quick Reflexes",
        "description": "Increases evasion in a pinch.",
        "trigger": "low_hp"
        "effects": '{"effect_type": "stat_boost", "stat": "evasion", "amount": 0.2}'
    })
    """

    # Arisu Ability
    class_a_intellect_ability = add_ability({
        "name": "Class-A Intellect",
        "description": "While on the field, increases your and your allies' mental stats by 25%.",
        "trigger": "on_field",
        "effects": '{"type": "stat_boost", "stat": "mental", "amount": 0.25, "targets": ["self", "allies"], "duration": "while_on_field"}'
    })

    # Atsuomi Ability
    intimidate_ability = add_ability({
        "name": "Intimidate",
        "description": "On switch-in, lowers the physical and manipulation stats of all enemies on the field by 30%.",
        "trigger": "on_switch_in",
        "effects": '{"type": "stat_boost", "stats": {"manipulation": -0.3, "physical": -0.3}, "targets": ["enemies"]}'
    })

    # Fuka Ability
    truant_ability = add_ability({
        "name": "Truant",
        "description": "This character's attacks do double damage, but they can only move every other turn.",
        "trigger": "on_attack",
        "effects": '{"type": "truant", "multiplier": 2.0, "restriction": "2", "targets": ["self"]}'
    })

    # Honami Ability
    cute_charm_ability = add_ability({
        "name": "Cute Charm",
        "description": "When this character is attacked, the attacker has a 50% chance to become Charmed.",
        "trigger": "on_attacked",
        "effects": '{"type": "status", "status": "charm", "targets": ["attacker"], "chance": 0.5}'
    })

    # Kakeru Ability
    no_guard_ability = add_ability({
        "name": "No Guard",
        "description": "All attacks used by, or against this character are guarenteed to hit.",
        "trigger": "on_field",
        "effects": '{"type": "never_miss", "targets": ["all"], "duration": "while_on_field"}'
    })

    # Kiyotaka Ability
    adaptation_ability = add_ability({
        "name": "Adaptation",
        "description": "After this character is attacked, they become resistant to the type of the attack they were hit by until they switch out.",
        "trigger": "on_attacked",
        "effects": '{"type": "type_change", "change": "targets", "targets": ["self"], "type_spec": "attack_type", "duration": "until_switch"}'
    })

    # Manabu Ability
    class_a_physique_ability = add_ability({
        "name": "Class-A Physique",
        "description": "While on the field, increases your and your allies' physical stats by 25%.",
        "trigger": "on_field",
        "effects": '{"type": "stat_boost", "stat": "physical", "amount": 0.25, "targets": ["self", "allies"], "duration": "while_on_field"}'
    })

    # Miyabi Ability
    overwhelming_presence_ability = add_ability({
        "name": "Overwhelming Presence",
        "description": "While on the field, decrease all enemy stats by 10%.",
        "trigger": "on_field",
        "effects": '{"type": "omni_boost", "amount": -0.1, "targets": ["enemies"], "duration": "while_on_field"}'
    })

    # Suzune Ability
    ice_queen_ability = add_ability({
        "name": "Ice Queen",
        "description": "This character is immune to all social moves.",
        "trigger": "on_field",
        "effects": '{"type": "immunity", "immune_to": {"attribute": "social"}, "targets": ["self"], "duration": "while_on_field"}'
    })

    # Yuki Ability
    fragile_blooming_flower_ability = add_ability({
        "name": "Fragile Blooming Flower",
        "description": "This character's social and adaptability stats are reduced by 50%, when two characters (including this one) are on the field with the White Room tag, all characters on your field have their social and adaptability stats boosted by 50%.",
        "trigger": "on_field",
        "effects": '{"type": "stat_boost", "stats": {"social": -0.5, "adaptability": -0.5}, "targets": ["self"], "duration": "while_on_field", "condition": {"tag_count": 2}, "tag": "White Room", "tag_id": 26}'
    })

    # Kid Kiyotaka Ability
    one_against_six_ability = add_ability({
        "name": "One Against Six",
        "description": "All of this character's moves are treated as adjacent moves.",
        "trigger": "on_attack",
        "effects": '{"type": "move_change", "category": "aoe", "aoe_type": ["enemies"], "targets": ["self"], "duration": "while_on_field"}'
    })

    # Honami + Rem Ability
    team_up_ability = add_ability({
        "name": "Team-up",
        "description": "All damaging moves hit two times, they also have their base power reduced by 40%.",
        "trigger": "on_attack",
        "effects": '{"type": "move_change", "category": "multihit", "hits": 2, "hit_modifier": 0.6, "application": "attack", "targets": ["self"], "duration": "while_on_field"}'
    })

    # Yamagod Ability
    simulation_ability = add_ability({
        "name": "Simulation",
        "description": "Upon being defeated, instead of being KO'd, revert back to the exact state you were in 3 turns ago. This effect only applies once per battle.",
        "trigger": "on_defeat",
        "effects": '{"type": "revive", "revive_type": "revert", "turns": 3, "limit": 1}'
    })

    # Rem Ability
    oni_mode_ability = add_ability({
        "name": "Oni Mode",
        "description": "While above 50% HP, all of your stats are boosted by 15%.",
        "trigger": '{"type": "hp_requirement", "hp_threshold": 0.50}',
        "effects": '{"type": "omni_boost", "amount": 0.15, "targets": ["self"], "duration": "while_on_field"}'
    })

    # ---------- UPDATING ABILITES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL ABILITY ID)
    updated_ability = update_ability(ability_id, {"description": "Boosts evasion greatly when HP is low."})
    """

    # ---------- REMOVING ABILITIES ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL ABILITY ID)
    removed_ability = remove_ability(ability_id)
    """

    # ---------- ADDING HELD ITEMS ----------
    """
    Example:
    item_id = add_held_item({
        "name": "Mystic Amulet",
        "description": "Boosts special attack.",
        "effects": '{"trigger": "battle_start", "effect_type": "stat_boost", "stat": "special_attack", "amount": 0.15}'
    })
    """

    # ---------- UPDATING HELD ITEMS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL ITEM ID)
    updated_item = update_held_item(item_id, {"description": "Greatly boosts special attack."})
    """

    # ---------- REMOVING HELD ITEMS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL ITEM ID)
    removed_item = remove_held_item(item_id)
    """

    # ---------- ADDING BANNERS ----------
    """
    Example:
    banner_id = add_banner({
        "name": "Test Banner",
        "description": "A banner for testing.",
        "active": True,
        "featured": False,
        "characters": "[1,2,3]"
    })
    """
    # Dynamically fetch all character IDs by series from the database
    with sqlite3.connect(GACHA_DB) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM characters WHERE home_series = ?", (SERIES_LIST[1],))
        cote_ids = [row[0] for row in cursor.fetchall()]

    banner_cote = add_banner({
        "name": "Classroom of the Elite",
        "description": "Welcome to the Classroom of the Elite! With 61 characters to pull from, this is a good banner to pull from if you want to build a wide variety of teams!",
        "active": True,
        "featured": True,
        "characters": str(cote_ids)
    })

    # ---------- UPDATING BANNERS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL BANNER ID)
    updated_banner = update_banner(banner_id, {"active": False, "description": "No longer available."})
    """

    # ---------- REMOVING BANNERS ----------
    """
    Example: (REQUIRES UNCOMMENTING THE ORIGINAL BANNER ID)
    removed_banner = remove_banner(banner_id)
    """