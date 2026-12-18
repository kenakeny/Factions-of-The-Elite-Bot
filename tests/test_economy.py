import asyncio
import json
import sqlite3
from types import SimpleNamespace

from cogs import shop as shop_mod
from cogs.upgrades import TOTAL_COST, UPGRADES, completed_cost
from data_utils import fote_database as db


class _FakeResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, *, ephemeral=False, **kwargs):
        self.messages.append((content, ephemeral))


def _make_fake_interaction(user_id: int):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id, mention=f"<@{user_id}>"),
        client=SimpleNamespace(),
        response=_FakeResponse(),
    )


def test_init_fote_db_creates_core_tables(fote_db):
    conn = sqlite3.connect(fote_db)
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    conn.close()
    assert {"players", "factions", "shop"}.issubset(tables)


def test_private_points_deduction_and_insufficient_funds(fote_db):
    async def scenario():
        assert await db.get_private_points(1001) == 10_000
        assert await db.remove_private_points(1001, 4_000) is True
        assert await db.get_private_points(1001) == 6_000

        # Insufficient balance should fail without mutating balance
        assert await db.remove_private_points(1001, 6_001) is False
        assert await db.get_private_points(1001) == 6_000

        # Exact balance should succeed
        assert await db.remove_private_points(1001, 6_000) is True
        assert await db.get_private_points(1001) == 0

        # Unknown player returns 0 / False
        assert await db.get_private_points(9999) == 0
        assert await db.remove_private_points(9999, 10) is False

    asyncio.run(scenario())


def test_stardust_and_daily_freebie_lifecycle(fote_db):
    async def scenario():
        assert await db.get_stardust(1001) == 500
        await db.add_stardust(1001, 250)
        assert await db.get_stardust(1001) == 750
        assert await db.remove_stardust(1001, 800) is False
        assert await db.remove_stardust(1001, 750) is True
        assert await db.get_stardust(1001) == 0

        assert await db.has_user_freebie(1001) is True
        assert await db.use_freebie(1001) is True
        assert await db.has_user_freebie(1001) is False
        assert await db.use_freebie(1001) is False

        await db.reset_all_freebies()
        assert await db.has_user_freebie(1001) is True

    asyncio.run(scenario())


def test_faction_and_gauntlet_points_operations(fote_db):
    async def scenario():
        assert await db.get_faction_points("Ayanokoji") == 500
        await db.add_faction_points("Ayanokoji", 150)
        assert await db.get_faction_points("Ayanokoji") == 650
        assert await db.remove_faction_points("Ayanokoji", 700) is False
        assert await db.remove_faction_points("Ayanokoji", 200) is True
        assert await db.get_faction_points("Ayanokoji") == 450

        assert await db.get_gauntlet_points(1001) == 3
        await db.add_gauntlet_points(1001, 2)
        assert await db.get_gauntlet_points(1001) == 5
        assert await db.remove_gauntlet_points(1001, 6) is False
        assert await db.remove_gauntlet_points(1001, 4) is True
        assert await db.get_gauntlet_points(1001) == 1
        await db.set_gauntlet_points(1001, 9)
        assert await db.get_gauntlet_points(1001) == 9
        await db.reset_all_gauntlet_points(amount=1)
        assert await db.get_gauntlet_points(1001) == 1

    asyncio.run(scenario())


def test_upgrade_tier_costs_are_consistent():
    assert len(UPGRADES) == 5
    assert TOTAL_COST == 10_000_000
    assert completed_cost(0) == 0
    assert completed_cost(1) == 1_000_000
    assert completed_cost(3) == 4_500_000
    assert completed_cost(5) == TOTAL_COST


def test_shop_purchase_deducts_ppts_updates_inventory_and_stock(fote_db, monkeypatch):
    async def _noop_log(*args, **kwargs):
        return None

    monkeypatch.setattr(shop_mod, "log_event", _noop_log)

    items = [
        ("Contract", 2_500, 2),
        ("Ace Card", 5_000, 1),
        ("Faction Transfer Ticket", 3_000, None),
        ("Money Steal", 1_000, 0),
    ]

    async def scenario():
        # 1. Buy limited regular item ("Contract")
        select = shop_mod.ShopSelect(bot=None, items=items)
        select._values = ["Contract"]
        inter = _make_fake_interaction(1001)
        await select.callback(inter)
        assert "Purchased **Contract**" in inter.response.messages[-1][0]

        # 2. Buy "Ace Card" (increments ace_cards column, not items JSON)
        select = shop_mod.ShopSelect(bot=None, items=items)
        select._values = ["Ace Card"]
        inter = _make_fake_interaction(1001)
        await select.callback(inter)
        assert "Purchased **Ace Card**" in inter.response.messages[-1][0]

        # 3. Attempt purchase with insufficient PPts (2,500 left < 3,000)
        select = shop_mod.ShopSelect(bot=None, items=items)
        select._values = ["Faction Transfer Ticket"]
        inter = _make_fake_interaction(1001)
        await select.callback(inter)
        assert "not have enough Private Points" in inter.response.messages[-1][0]

        # 4. Attempt purchase of out-of-stock item ("Money Steal")
        select = shop_mod.ShopSelect(bot=None, items=items)
        select._values = ["Money Steal"]
        inter = _make_fake_interaction(1001)
        await select.callback(inter)
        assert "out of stock" in inter.response.messages[-1][0]

        # 5. Non-member cannot buy
        select = shop_mod.ShopSelect(bot=None, items=items)
        select._values = ["Contract"]
        inter = _make_fake_interaction(9999)
        await select.callback(inter)
        assert "not in a faction" in inter.response.messages[-1][0]

    asyncio.run(scenario())

    conn = sqlite3.connect(fote_db)
    ppts, items_json, ace_cards = conn.execute(
        "SELECT private_points, items, ace_cards FROM players WHERE player_id = 1001"
    ).fetchone()
    contract_stock = conn.execute(
        "SELECT stock FROM shop WHERE item_name = 'Contract'"
    ).fetchone()[0]
    ace_stock = conn.execute(
        "SELECT stock FROM shop WHERE item_name = 'Ace Card'"
    ).fetchone()[0]
    conn.close()

    assert ppts == 2_500
    assert json.loads(items_json) == {"Contract": 1}
    assert ace_cards == 1
    assert contract_stock == 1
    assert ace_stock == 0
