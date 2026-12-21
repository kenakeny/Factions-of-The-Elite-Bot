import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

from cogs import fote as fote_mod
from cogs import gacha as gacha_mod
from cogs import shop as shop_mod
from cogs import upgrades as upgrades_mod
from cogs.upgrades import TOTAL_COST, UPGRADES, completed_cost
from config import MAX_STARS, STAR_POWER_PER_RARITY, STAR_POWER_PER_STAR
from data_utils import fote_database as db
from data_utils import gacha_database as gacha_db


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


class _FakeInteractionResponse:
    def __init__(self):
        self.messages = []
        self.deferred = False
        self.modal = None
        self.sent_view = None

    async def send_message(self, content=None, *, embed=None, view=None, ephemeral=False, **kwargs):
        self.messages.append((content, ephemeral))
        self.sent_view = view

    async def edit_message(self, content=None, *, embed=None, view=None, **kwargs):
        self.messages.append((content, False))
        self.sent_view = view

    async def defer(self, **kwargs):
        self.deferred = True

    async def send_modal(self, modal):
        self.modal = modal


class _FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, *, ephemeral=False, **kwargs):
        self.messages.append((content, ephemeral))


class _FakeOriginMessage:
    def __init__(self):
        self.embeds = []

    async def edit(self, *, embed=None, **kwargs):
        self.embeds.append(embed)


def _make_rich_interaction(user_id: int, *, channel_id: int = 222, is_admin: bool = True):
    return SimpleNamespace(
        user=SimpleNamespace(
            id=user_id,
            mention=f"<@{user_id}>",
            roles=[],
            guild_permissions=SimpleNamespace(administrator=is_admin),
            remove_roles=AsyncMock(),
            add_roles=AsyncMock(),
        ),
        guild=SimpleNamespace(get_role=lambda role_id: SimpleNamespace(id=role_id)),
        client=SimpleNamespace(),
        channel_id=channel_id,
        channel=SimpleNamespace(id=channel_id, category_id=0),
        message=_FakeOriginMessage(),
        response=_FakeInteractionResponse(),
        followup=_FakeFollowup(),
    )


class TestEconomyConcurrency(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

        db_dir = str(Path(self._tmpdir.name))
        self.db_path = str(Path(self._tmpdir.name) / "fote.db")

        for target, value in (("DB_DIRECTORY", db_dir), ("FOTE_DB", self.db_path)):
            patcher = patch.object(db, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        db.init_fote_db()

        conn = sqlite3.connect(self.db_path)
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
        cur.executemany(
            """
            INSERT INTO players (
                player_id, username, faction, private_points, items,
                ace_cards, stardust, has_freebie, gauntlet_points
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (1001, "tester", "Ayanokoji", 10_000, "{}", 0, 500, 1, 3),
                (1002, "buyer2", "Ayanokoji", 10_000, "{}", 0, 500, 1, 3),
            ],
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

        self.addCleanup(fote_mod.close_menu, "shop", 1001)
        self.addCleanup(fote_mod.close_menu, "shop", 1002)
        self.addCleanup(fote_mod.close_menu, "upgrade", 1001)
        self.addCleanup(fote_mod.close_menu, "item", 1001)
        self.addCleanup(fote_mod.close_menu, "item", 1002)

    def _exec(self, sql: str, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def _fetchone(self, sql: str, params=()):
        conn = sqlite3.connect(self.db_path)
        row = conn.execute(sql, params).fetchone()
        conn.close()
        return row

    def test_stale_shop_menu_uses_live_price_stock_and_availability(self):
        stale_items = [
            ("Contract", 2_500, 2),
            ("Ace Card", 5_000, 1),
        ]

        async def scenario():
            # Stock depleted after menu creation
            self._exec("UPDATE shop SET stock = 0 WHERE item_name = 'Contract'")
            select = shop_mod.ShopSelect(bot=None, items=stale_items)
            select._values = ["Contract"]
            inter = _make_fake_interaction(1001)
            await select.callback(inter)
            self.assertIn("out of stock", inter.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 10_000)
            self.assertEqual(self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0], 0)

            # Price raised after menu creation; must charge live DB price (6,000, not stale 2,500)
            self._exec("UPDATE shop SET price = 6000, stock = 2 WHERE item_name = 'Contract'")
            select = shop_mod.ShopSelect(bot=None, items=stale_items)
            select._values = ["Contract"]
            inter = _make_fake_interaction(1001)
            await select.callback(inter)
            self.assertIn("6,000 PPts", inter.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 4_000)
            self.assertEqual(self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0], 1)

            # Raised price now exceeds remaining balance (4,000 < 6,000); stock must remain unchanged
            select = shop_mod.ShopSelect(bot=None, items=stale_items)
            select._values = ["Contract"]
            inter = _make_fake_interaction(1001)
            await select.callback(inter)
            self.assertIn("not have enough Private Points", inter.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 4_000)
            self.assertEqual(self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0], 1)

            # Item removed from shop after menu creation
            self._exec("DELETE FROM shop WHERE item_name = 'Ace Card'")
            select = shop_mod.ShopSelect(bot=None, items=stale_items)
            select._values = ["Ace Card"]
            inter = _make_fake_interaction(1001)
            await select.callback(inter)
            self.assertIn("no longer available", inter.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 4_000)
            self.assertEqual(self._fetchone("SELECT ace_cards FROM players WHERE player_id = 1001")[0], 0)

        with patch.object(shop_mod, "log_event", new=AsyncMock()):
            asyncio.run(scenario())

    def test_concurrent_shop_purchases_stock_one(self):
        items = [("Ace Card", 5_000, 1)]

        async def attempt(user_id: int):
            select = shop_mod.ShopSelect(bot=None, items=items)
            select._values = ["Ace Card"]
            inter = _make_fake_interaction(user_id)
            await select.callback(inter)
            return inter.response.messages[-1][0]

        async def scenario():
            return await asyncio.gather(
                attempt(1001),
                attempt(1002),
                attempt(1001),
                attempt(1002),
            )

        with patch.object(shop_mod, "log_event", new=AsyncMock()):
            messages = asyncio.run(scenario())

        successes = [m for m in messages if "Purchased **Ace Card**" in m]
        out_of_stock = [m for m in messages if "out of stock" in m]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(out_of_stock), 3)

        stock = self._fetchone("SELECT stock FROM shop WHERE item_name = 'Ace Card'")[0]
        ppts_sum = self._fetchone("SELECT SUM(private_points) FROM players WHERE player_id IN (1001, 1002)")[0]
        ace_sum = self._fetchone("SELECT SUM(ace_cards) FROM players WHERE player_id IN (1001, 1002)")[0]
        self.assertEqual(stock, 0)
        self.assertEqual(ppts_sum, 15_000)
        self.assertEqual(ace_sum, 1)

    def test_concurrent_shop_purchases_balance_limit_and_items_json_preserved(self):
        items = [
            ("Contract", 2_500, 5),
            ("Faction Transfer Ticket", 3_000, None),
        ]

        async def buy(item_name: str):
            select = shop_mod.ShopSelect(bot=None, items=items)
            select._values = [item_name]
            inter = _make_fake_interaction(1001)
            await select.callback(inter)
            return inter.response.messages[-1][0]

        async def scenario():
            # Part 1: Balance only covers one Contract (5,000 balance vs 3,000 price)
            self._exec("UPDATE players SET private_points = 5000 WHERE player_id = 1001")
            self._exec("UPDATE shop SET price = 3000, stock = 5 WHERE item_name = 'Contract'")
            msgs_balance = await asyncio.gather(
                buy("Contract"),
                buy("Contract"),
                buy("Contract"),
            )

            self.assertEqual(len([m for m in msgs_balance if "Purchased **Contract**" in m]), 1)
            self.assertEqual(len([m for m in msgs_balance if "not have enough Private Points" in m]), 2)
            ppts, items_json = self._fetchone(
                "SELECT private_points, items FROM players WHERE player_id = 1001"
            )
            self.assertEqual(ppts, 2_000)
            self.assertEqual(json.loads(items_json), {"Contract": 1})
            self.assertEqual(self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0], 4)

            # Part 2: Concurrent purchase of two distinct items preserves both keys in items JSON
            self._exec("UPDATE players SET private_points = 10000, items = '{}' WHERE player_id = 1001")
            self._exec("UPDATE shop SET price = 2500, stock = 2 WHERE item_name = 'Contract'")
            msgs_items = await asyncio.gather(
                buy("Contract"),
                buy("Faction Transfer Ticket"),
            )
            self.assertEqual(len([m for m in msgs_items if "Purchased **" in m]), 2)
            ppts, items_json = self._fetchone(
                "SELECT private_points, items FROM players WHERE player_id = 1001"
            )
            self.assertEqual(ppts, 4_500)
            self.assertEqual(json.loads(items_json), {"Contract": 1, "Faction Transfer Ticket": 1})
            self.assertEqual(self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0], 1)

        with patch.object(shop_mod, "log_event", new=AsyncMock()):
            asyncio.run(scenario())

    def test_concurrent_atomic_db_deductions_and_freebie(self):
        async def scenario():
            ppts_results = await asyncio.gather(
                *(db.remove_private_points(1001, 4_000) for _ in range(5))
            )
            self.assertEqual(sum(ppts_results), 2)
            self.assertEqual(await db.get_private_points(1001), 2_000)
            self.assertFalse(await db.remove_private_points(1001, -100))
            self.assertEqual(await db.get_private_points(1001), 2_000)

            stardust_results = await asyncio.gather(
                *(db.remove_stardust(1001, 200) for _ in range(5))
            )
            self.assertEqual(sum(stardust_results), 2)
            self.assertEqual(await db.get_stardust(1001), 100)
            self.assertFalse(await db.remove_stardust(1001, -10))
            self.assertEqual(await db.get_stardust(1001), 100)

            gauntlet_results = await asyncio.gather(
                *(db.remove_gauntlet_points(1001, 1) for _ in range(5))
            )
            self.assertEqual(sum(gauntlet_results), 3)
            self.assertEqual(await db.get_gauntlet_points(1001), 0)
            self.assertFalse(await db.remove_gauntlet_points(1001, -1))
            self.assertEqual(await db.get_gauntlet_points(1001), 0)

            faction_results = await asyncio.gather(
                *(db.remove_faction_points("Ayanokoji", 200) for _ in range(5))
            )
            self.assertEqual(sum(faction_results), 2)
            self.assertEqual(await db.get_faction_points("Ayanokoji"), 100)
            self.assertFalse(await db.remove_faction_points("Ayanokoji", -50))
            self.assertEqual(await db.get_faction_points("Ayanokoji"), 100)

            freebie_results = await asyncio.gather(
                *(db.use_freebie(1001) for _ in range(5))
            )
            self.assertEqual(sum(freebie_results), 1)
            self.assertFalse(await db.has_user_freebie(1001))

        asyncio.run(scenario())

    def test_gacha_freebie_checks_atomic_use_freebie_result(self):
        cog = object.__new__(gacha_mod.GachaCog)
        perform_roll = AsyncMock(return_value=None)
        cog._perform_roll = perform_roll

        async def scenario():
            inter1 = _make_fake_interaction(1001)
            inter2 = _make_fake_interaction(1001)
            await asyncio.gather(
                gacha_mod.GachaCog.freebie.callback(cog, inter1),
                gacha_mod.GachaCog.freebie.callback(cog, inter2),
            )
            return inter1.response.messages[-1], inter2.response.messages[-1]

        with (
            patch.object(gacha_mod, "in_faction_category", return_value=True),
            patch.object(gacha_mod, "ensure_not_faction_chat_channel", new=AsyncMock(return_value=True)),
            patch.object(gacha_mod.fote_db, "has_user_freebie", new=AsyncMock(return_value=True)),
            patch.object(gacha_mod.fote_db, "get_pity_character", new=AsyncMock(return_value=1)),
            patch.object(gacha_mod.gacha_db, "get_all_banners", new=AsyncMock(return_value=[{"id": 1, "name": "Test"}])),
            patch.object(gacha_mod.gacha_db, "get_banner_characters", new=AsyncMock(return_value=[1])),
            patch.object(gacha_mod.fote_db, "get_pity_character_cost", new=AsyncMock(return_value=None)),
            patch.object(gacha_mod.fote_db, "get_pity_meter", new=AsyncMock(return_value=0)),
        ):
            msg1, msg2 = asyncio.run(scenario())

        # Only one call may claim the freebie and roll; the other gets the already-used ephemeral error.
        self.assertEqual(perform_roll.await_count, 1)
        texts = [msg1[0], msg2[0]]
        self.assertEqual(len([t for t in texts if "already used your freebie" in t]), 1)
        self.assertEqual(len([t for t in texts if "Roll failed" in t]), 1)
        self.assertTrue(msg1[1] and msg2[1])

    def test_concurrent_transfer_prevents_double_spend(self):
        self._exec("UPDATE players SET private_points = 0 WHERE player_id = 1002")
        cog = object.__new__(fote_mod.FOTECog)
        member = SimpleNamespace(id=1002, mention="<@1002>")

        async def attempt():
            inter = _make_fake_interaction(1001)
            await fote_mod.FOTECog.transfer.callback(cog, inter, member, 6_000)
            return inter.response.messages[-1]

        async def scenario():
            return await asyncio.gather(attempt(), attempt())

        with (
            patch.object(fote_mod, "in_faction_category", return_value=True),
            patch.object(fote_mod, "log_event", new=AsyncMock()),
        ):
            results = asyncio.run(scenario())

        errors = [content for content, _ in results if content and "not have enough PPts" in content]
        self.assertEqual(len(errors), 1)
        self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 4_000)
        self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1002")[0], 5_400)

    def test_concurrent_upgrade_investment_prevents_double_spend(self):
        cog = object.__new__(upgrades_mod.Upgrades)
        cog.bot = None

        async def scenario():
            open_inter = _make_rich_interaction(1001)
            await upgrades_mod.Upgrades.upgrade.callback(cog, open_inter)
            view = open_inter.response.sent_view

            btn_inter = _make_rich_interaction(1001)
            await view.contribute.callback(btn_inter)
            modal = btn_inter.response.modal

            modal.amount._value = "6000"
            mi1 = _make_rich_interaction(1001)
            mi2 = _make_rich_interaction(1001)
            await asyncio.gather(modal.on_submit(mi1), modal.on_submit(mi2))
            return mi1, mi2

        with patch.object(upgrades_mod, "log_event", new=AsyncMock()):
            mi1, mi2 = asyncio.run(scenario())

        deferred_count = sum([mi1.response.deferred, mi2.response.deferred])
        error_msgs = [m[0] for m in (mi1.response.messages + mi2.response.messages)]
        self.assertEqual(deferred_count, 1)
        self.assertEqual(len(error_msgs), 1)
        self.assertIn("Not enough PPts", error_msgs[0])
        self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 4_000)
        self.assertEqual(
            self._fetchone("SELECT upgrade_progress FROM factions WHERE faction_name = 'Ayanokoji'")[0],
            6_000,
        )

    def test_update_username_updates_players_table(self):
        async def scenario():
            self.assertTrue(await db.update_username(1001, "renamed_player"))
            self.assertFalse(await db.update_username(9999, "missing_player"))

        asyncio.run(scenario())

        self.assertEqual(
            self._fetchone("SELECT username FROM players WHERE player_id = 1001")[0],
            "renamed_player",
        )
        self.assertEqual(
            self._fetchone("SELECT username FROM players WHERE player_id = 1002")[0],
            "buyer2",
        )

    def test_add_to_collection_concurrent_calls_preserve_all_pulls(self):
        async def fake_get_character(character_id: int):
            await asyncio.sleep(0.02)
            if character_id == 999:
                return None
            return {
                "id": character_id,
                "rarity": 3,
                "hp": 120,
                "physical": 15,
                "mental": 14,
                "social": 13,
                "manipulation": 12,
                "adaptability": 11,
                "initiative": 10,
                "scaling_points": 2,
            }

        async def fake_get_types(character_id: int):
            await asyncio.sleep(0.02)
            return ["Physical", "Mental"]

        async def fake_get_ability(character_id: int):
            await asyncio.sleep(0.02)
            return {"name": f"Ability-{character_id}", "effects": '{"bonus": 1}'}

        async def scenario():
            # 5 concurrent pulls for the same character must preserve all 5 pulls
            await asyncio.gather(*(db.add_to_collection(1001, 101) for _ in range(5)))

            # 2 concurrent pulls for distinct characters must preserve both keys
            await asyncio.gather(
                db.add_to_collection(1001, 102),
                db.add_to_collection(1001, 103),
            )

            # Missing character and missing player should no-op cleanly
            await db.add_to_collection(1001, 999)
            await db.add_to_collection(9999, 101)

        with (
            patch.object(gacha_db, "get_character_by_id", side_effect=fake_get_character),
            patch.object(gacha_db, "get_character_types", side_effect=fake_get_types),
            patch.object(gacha_db, "get_character_ability", side_effect=fake_get_ability),
        ):
            asyncio.run(scenario())

        raw = self._fetchone("SELECT gacha_collection FROM players WHERE player_id = 1001")[0]
        collection = json.loads(raw)
        self.assertEqual(set(collection.keys()), {"101", "102", "103"})

        char_101 = collection["101"]
        expected_power = min(5 * STAR_POWER_PER_RARITY[3], MAX_STARS * STAR_POWER_PER_STAR)
        expected_stars = min(expected_power // STAR_POWER_PER_STAR, MAX_STARS)
        self.assertEqual(char_101["pulls"], 5)
        self.assertEqual(char_101["star_power"], expected_power)
        self.assertEqual(char_101["stars"], expected_stars)
        self.assertEqual(char_101["type_count"], 2)
        self.assertEqual(char_101["ability"]["effects"], '{"bonus":1}')
        self.assertEqual(collection["102"]["pulls"], 1)
        self.assertEqual(collection["103"]["pulls"], 1)

    def test_restock_negative_amount_clamps_stock_at_zero(self):
        cog = object.__new__(shop_mod.Shop)
        cog.bot = None

        async def scenario():
            # Contract starts at stock=2; subtracting 10 must clamp to 0
            inter = _make_rich_interaction(1001)
            await shop_mod.Shop.restock.callback(
                cog, inter, SimpleNamespace(value="Contract"), -10
            )
            self.assertEqual(
                self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0],
                0,
            )

            # Positive restock increments normally, smaller negative subtracts normally
            inter2 = _make_rich_interaction(1001)
            await shop_mod.Shop.restock.callback(
                cog, inter2, SimpleNamespace(value="Contract"), 5
            )
            inter3 = _make_rich_interaction(1001)
            await shop_mod.Shop.restock.callback(
                cog, inter3, SimpleNamespace(value="Contract"), -2
            )
            self.assertEqual(
                self._fetchone("SELECT stock FROM shop WHERE item_name = 'Contract'")[0],
                3,
            )

            # Infinite stock (NULL) remains NULL
            inter4 = _make_rich_interaction(1001)
            await shop_mod.Shop.restock.callback(
                cog, inter4, SimpleNamespace(value="Faction Transfer Ticket"), -5
            )
            self.assertIsNone(
                self._fetchone(
                    "SELECT stock FROM shop WHERE item_name = 'Faction Transfer Ticket'"
                )[0]
            )

        with patch.object(shop_mod, "in_faction_category", return_value=True):
            asyncio.run(scenario())

    def test_money_steal_rejects_stale_and_concurrent_double_use(self):
        cog = object.__new__(fote_mod.FOTECog)
        self._exec(
            """
            INSERT INTO players (
                player_id, username, faction, private_points, items,
                ace_cards, stardust, has_freebie, gauntlet_points
            ) VALUES (1003, 'victim', 'Ayanokoji', 10000, '{}', 0, 500, 1, 3)
            """
        )

        async def open_steal_select(user_id: int):
            open_inter = _make_rich_interaction(user_id)
            await fote_mod.FOTECog.item.callback(cog, open_inter)
            item_select = open_inter.response.sent_view.children[0]
            item_select._values = ["Money Steal"]
            choose_inter = _make_rich_interaction(user_id)
            await item_select.callback(choose_inter)
            return choose_inter.response.sent_view.children[0]

        async def scenario():
            # Part 1: Stale item consumed after opening /item must be rejected
            self._exec(
                "UPDATE players SET items = ?, private_points = 10000 WHERE player_id = 1001",
                (json.dumps({"Money Steal": 1}),),
            )
            steal_select = await open_steal_select(1001)
            self._exec("UPDATE players SET items = '{}' WHERE player_id = 1001")
            target = SimpleNamespace(id=1002, mention="<@1002>", send=AsyncMock())
            si = _make_rich_interaction(1001)
            with patch.object(
                steal_select.__class__,
                "values",
                new_callable=PropertyMock,
                return_value=[target],
            ):
                await steal_select.callback(si)
            self.assertIn("no longer have", si.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 10_000)
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1002")[0], 10_000)

            # Part 2: Concurrent double-use with 1 ticket must only steal once
            self._exec(
                "UPDATE players SET items = ?, private_points = 10000 WHERE player_id = 1001",
                (json.dumps({"Money Steal": 1}),),
            )
            steal_select = await open_steal_select(1001)
            si1 = _make_rich_interaction(1001)
            si2 = _make_rich_interaction(1001)
            with patch.object(
                steal_select.__class__,
                "values",
                new_callable=PropertyMock,
                return_value=[target],
            ):
                await asyncio.gather(steal_select.callback(si1), steal_select.callback(si2))
            msgs = [si1.response.messages[-1][0], si2.response.messages[-1][0]]
            self.assertEqual(len([m for m in msgs if "successfully stolen" in m]), 1)
            self.assertEqual(len([m for m in msgs if "no longer have" in m]), 1)
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1001")[0], 15_000)
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1002")[0], 5_000)
            self.assertEqual(json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1001")[0]), {})

            # Part 3: Two attackers stealing concurrently compute live stolen amounts sequentially
            self._exec(
                "UPDATE players SET items = ?, private_points = 1000 WHERE player_id IN (1001, 1002)",
                (json.dumps({"Money Steal": 1}),),
            )
            sel1 = await open_steal_select(1001)
            sel2 = await open_steal_select(1002)
            victim = SimpleNamespace(id=1003, mention="<@1003>", send=AsyncMock())
            a1 = _make_rich_interaction(1001)
            a2 = _make_rich_interaction(1002)
            with (
                patch.object(sel1.__class__, "values", new_callable=PropertyMock, return_value=[victim]),
                patch.object(sel2.__class__, "values", new_callable=PropertyMock, return_value=[victim]),
            ):
                await asyncio.gather(sel1.callback(a1), sel2.callback(a2))
            self.assertIn("successfully stolen", a1.response.messages[-1][0])
            self.assertIn("successfully stolen", a2.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT private_points FROM players WHERE player_id = 1003")[0], 2_500)
            total_attackers = self._fetchone(
                "SELECT SUM(private_points) FROM players WHERE player_id IN (1001, 1002)"
            )[0]
            self.assertEqual(total_attackers, 9_500)

        with (
            patch.object(fote_mod, "in_faction_category", return_value=True),
            patch.object(fote_mod, "log_event", new=AsyncMock()),
        ):
            asyncio.run(scenario())

    def test_faction_transfer_rejects_stale_face_card_cap_and_concurrent_double_use(self):
        cog = object.__new__(fote_mod.FOTECog)
        self._exec(
            """
            INSERT INTO factions (
                faction_name, role_id, channel_id, member_count, member_cap,
                faction_points, income_multiplier, face_card_count, upgrade_level, upgrade_progress
            ) VALUES ('Suzune', 222, 333, 0, 1, 500, 1.0, 0, 0, 0)
            """
        )

        async def open_faction_select(user_id: int):
            open_inter = _make_rich_interaction(user_id)
            await fote_mod.FOTECog.item.callback(cog, open_inter)
            item_select = open_inter.response.sent_view.children[0]
            item_select._values = ["Faction Transfer Ticket"]
            choose_inter = _make_rich_interaction(user_id)
            await item_select.callback(choose_inter)
            return open_inter, choose_inter.response.sent_view.children[0]

        async def scenario():
            # Part 1: Stale ticket consumed after opening /item must be rejected
            self._exec(
                "UPDATE players SET items = ? WHERE player_id = 1001",
                (json.dumps({"Faction Transfer Ticket": 1}),),
            )
            open_inter, faction_select = await open_faction_select(1001)
            self._exec("UPDATE players SET items = '{}' WHERE player_id = 1001")
            faction_select._values = ["Suzune"]
            fi = _make_rich_interaction(1001)
            await faction_select.callback(fi)
            self.assertIn("no longer have", fi.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1001")[0], "Ayanokoji")
            self.assertEqual(self._fetchone("SELECT member_count FROM factions WHERE faction_name = 'Suzune'")[0], 0)
            open_inter.user.remove_roles.assert_not_awaited()
            open_inter.user.add_roles.assert_not_awaited()

            # Part 2: Face card acquired after opening /item blocks transfer and keeps ticket
            self._exec(
                "UPDATE players SET items = ?, has_face_card = 0 WHERE player_id = 1001",
                (json.dumps({"Faction Transfer Ticket": 1}),),
            )
            _, faction_select = await open_faction_select(1001)
            self._exec("UPDATE players SET has_face_card = 1 WHERE player_id = 1001")
            faction_select._values = ["Suzune"]
            fi = _make_rich_interaction(1001)
            await faction_select.callback(fi)
            self.assertIn("Face card holders", fi.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1001")[0], "Ayanokoji")
            self.assertEqual(
                json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1001")[0]),
                {"Faction Transfer Ticket": 1},
            )

            # Part 3: Concurrent double-use with 1 ticket transfers once
            self._exec("UPDATE players SET has_face_card = 0 WHERE player_id = 1001")
            open_inter, faction_select = await open_faction_select(1001)
            faction_select._values = ["Suzune"]
            fi1 = _make_rich_interaction(1001)
            fi2 = _make_rich_interaction(1001)
            await asyncio.gather(faction_select.callback(fi1), faction_select.callback(fi2))
            msgs = [fi1.response.messages[-1][0], fi2.response.messages[-1][0]]
            self.assertEqual(len([m for m in msgs if "You have joined **Suzune**" in m]), 1)
            self.assertEqual(len([m for m in msgs if "no longer have" in m]), 1)
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1001")[0], "Suzune")
            self.assertEqual(self._fetchone("SELECT member_count FROM factions WHERE faction_name = 'Ayanokoji'")[0], 0)
            self.assertEqual(self._fetchone("SELECT member_count FROM factions WHERE faction_name = 'Suzune'")[0], 1)
            self.assertEqual(json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1001")[0]), {})
            self.assertEqual(open_inter.user.remove_roles.await_count, 1)
            self.assertEqual(open_inter.user.add_roles.await_count, 1)

            # Part 4: Target faction at member_cap rejects transfer and retains ticket
            self._exec(
                "UPDATE players SET items = ? WHERE player_id = 1002",
                (json.dumps({"Faction Transfer Ticket": 1}),),
            )
            _, faction_select = await open_faction_select(1002)
            faction_select._values = ["Suzune"]
            fi = _make_rich_interaction(1002)
            await faction_select.callback(fi)
            self.assertIn("currently full", fi.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1002")[0], "Ayanokoji")
            self.assertEqual(
                json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1002")[0]),
                {"Faction Transfer Ticket": 1},
            )

        with (
            patch.object(fote_mod, "in_faction_category", return_value=True),
            patch.object(fote_mod, "log_event", new=AsyncMock()),
        ):
            asyncio.run(scenario())

    def test_faction_swap_accept_rejects_stale_and_concurrent_double_accept(self):
        cog = object.__new__(fote_mod.FOTECog)
        self._exec(
            """
            INSERT INTO factions (
                faction_name, role_id, channel_id, member_count, member_cap,
                faction_points, income_multiplier, face_card_count, upgrade_level, upgrade_progress
            ) VALUES ('Suzune', 222, 333, 1, 2, 500, 1.0, 0, 0, 0)
            """
        )
        self._exec(
            "UPDATE players SET faction = 'Suzune', items = ? WHERE player_id = 1002",
            (json.dumps({"Faction Swap Ticket": 1}),),
        )
        self._exec(
            "UPDATE players SET faction = 'Ayanokoji', items = ? WHERE player_id = 1001",
            (json.dumps({"Faction Swap Ticket": 1}),),
        )

        async def open_swap_view():
            open_inter = _make_rich_interaction(1001)
            await fote_mod.FOTECog.item.callback(cog, open_inter)
            item_select = open_inter.response.sent_view.children[0]
            item_select._values = ["Faction Swap Ticket"]
            choose_inter = _make_rich_interaction(1001)
            await item_select.callback(choose_inter)
            swap_select = choose_inter.response.sent_view.children[0]
            target = SimpleNamespace(id=1002, mention="<@1002>")
            send_inter = _make_rich_interaction(1001)
            with patch.object(
                swap_select.__class__,
                "values",
                new_callable=PropertyMock,
                return_value=[target],
            ):
                await swap_select.callback(send_inter)
            return send_inter.response.sent_view

        async def scenario():
            # Part 1: Target acquires face card before Accept -> swap blocked
            swap_view = await open_swap_view()
            accept_btn = swap_view.children[0]
            self._exec("UPDATE players SET has_face_card = 1 WHERE player_id = 1002")
            bi = _make_rich_interaction(1002)
            await accept_btn.callback(bi)
            self.assertIn("Swap not possible", bi.response.messages[-1][0])
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1001")[0], "Ayanokoji")
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1002")[0], "Suzune")

            # Part 2: Concurrent double Accept completes swap once and consumes each ticket once
            self._exec("UPDATE players SET has_face_card = 0 WHERE player_id = 1002")
            swap_view = await open_swap_view()
            accept_btn = swap_view.children[0]
            bi1 = _make_rich_interaction(1002)
            bi2 = _make_rich_interaction(1002)
            await asyncio.gather(accept_btn.callback(bi1), accept_btn.callback(bi2))
            msgs = [bi1.response.messages[-1][0], bi2.response.messages[-1][0]]
            self.assertEqual(len([m for m in msgs if "Faction swap completed" in m]), 1)
            self.assertEqual(len([m for m in msgs if "Swap not possible" in m]), 1)
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1001")[0], "Suzune")
            self.assertEqual(self._fetchone("SELECT faction FROM players WHERE player_id = 1002")[0], "Ayanokoji")
            self.assertEqual(json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1001")[0]), {})
            self.assertEqual(json.loads(self._fetchone("SELECT items FROM players WHERE player_id = 1002")[0]), {})

        with (
            patch.object(fote_mod, "in_faction_category", return_value=True),
            patch.object(fote_mod, "log_event", new=AsyncMock()),
        ):
            asyncio.run(scenario())
