import sqlite3
import sys
from pathlib import Path

import pytest

# Ensure repository root is importable regardless of pytest invocation cwd
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture
def fote_db(tmp_path, monkeypatch):
    """Create an isolated SQLite fote.db with seeded faction, player, and shop items."""
    import data_utils.fote_database as db_mod

    db_dir = str(tmp_path)
    db_path = str(tmp_path / "fote.db")
    monkeypatch.setattr(db_mod, "DB_DIRECTORY", db_dir)
    monkeypatch.setattr(db_mod, "FOTE_DB", db_path)

    db_mod.init_fote_db()

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO factions (
            faction_name, role_id, channel_id, member_count, member_cap,
            faction_points, income_multiplier, face_card_count, upgrade_level, upgrade_progress
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("Ayanokoji", 111, 222, 1, 20, 500, 1.0, 0, 0, 0),
    )
    cur.execute(
        """
        INSERT INTO players (
            player_id, username, faction, private_points, items,
            ace_cards, stardust, has_freebie, gauntlet_points
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (1001, "tester", "Ayanokoji", 10_000, "{}", 0, 500, 1, 3),
    )
    cur.executemany(
        "INSERT INTO shop (item_name, price, stock) VALUES (?, ?, ?)",
        [
            ("Contract", 2_500, 2),
            ("Ace Card", 5_000, 1),
            ("Faction Transfer Ticket", 3_000, None),
            ("Money Steal", 1_000, 0),
        ],
    )
    conn.commit()
    conn.close()

    return db_path
