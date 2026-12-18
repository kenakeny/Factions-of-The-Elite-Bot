import random

import pytest

from cogs.exams.advanced_features import AdvancedFeatures
from cogs.exams.data_manager import DataManager
from cogs.exams.game_logic import (
    MAX_BOARDS,
    Contract,
    ExamSession,
    FaceCardAbilities,
    GameState,
    Grid,
    HoardItem,
    PrinceProfile,
)


def test_grid_generation_respects_row_col_constraints_and_no_forced_tiles():
    random.seed(42)
    for _ in range(15):
        grid = Grid()
        assert len(grid.grid) == 5
        assert all(len(row) == 5 for row in grid.grid)

        row_disasters = [grid.get_row_total(r)[1] for r in range(5)]
        col_disasters = [grid.get_col_total(c)[1] for c in range(5)]

        # Every row and column has 1-3 disasters and totals match
        assert all(1 <= d <= 3 for d in row_disasters)
        assert all(1 <= d <= 3 for d in col_disasters)
        assert sum(row_disasters) == sum(col_disasters)
        assert grid._has_forced_tile(row_disasters, col_disasters) is False


def test_max_flow_feasibility_and_forced_tile_detection():
    grid = Grid.__new__(Grid)
    assert grid._max_flow_feasible([1, 1, 1, 1, 1], [1, 1, 1, 1, 1], set()) is True
    # Excluding an entire row makes row quota 1 infeasible
    excluded_row0 = {(0, j) for j in range(5)}
    assert grid._max_flow_feasible([1, 1, 1, 1, 1], [1, 1, 1, 1, 1], excluded_row0) is False

    # A row with 0 disasters forces all 5 cells in that row to be safe
    assert grid._has_forced_tile([0, 2, 2, 2, 2], [2, 2, 2, 1, 1]) is True
    # Balanced [1,2,1,2,1] has no forced tiles
    assert grid._has_forced_tile([1, 2, 1, 2, 1], [1, 2, 1, 2, 1]) is False


def test_tile_reveal_and_display_states():
    random.seed(7)
    grid = Grid()
    assert len(grid.get_unrevealed_tiles()) == 25
    assert grid.is_fully_revealed() is False
    assert grid.get_tile_display(0, 0) == "❓"

    tile = grid.reveal_tile(0, 0)
    assert tile.revealed is True
    assert len(grid.get_unrevealed_tiles()) == 24
    assert grid.get_tile_display(0, 0) in {"💥", "🌾", "🏛️", "🏰"}


def test_gamestate_cashout_board_progression_and_serialization():
    random.seed(123)
    grid = Grid()
    gs = GameState(user_id=1001, grid=grid)
    gs.add_wealth(9)
    gs.queen_mode_active = True
    gs.offered_contracts = [Contract.IMPERIAL_DEBT_INJECTION.value]
    gs.active_items["karma_tainted"] = 1
    gs.active_items[HoardItem.DRAGONS_GREED_SEAL.value] = 2

    gained = gs.cash_out()
    assert gained == 9
    assert gs.total_influence == 9
    assert gs.current_wealth == 0
    assert gs.board_cashed_out is True
    assert gs.queen_mode_active is False
    assert gs.offered_contracts == []
    # karma_tainted persists across boards; regular items are cleared
    assert gs.active_items == {"karma_tainted": 1}

    with pytest.raises(RuntimeError):
        gs.cash_out()

    # Grid serialization round-trip preserves tile types and revealed flags
    gs.grid.reveal_tile(2, 3)
    serialized = gs.serialize_grid()
    restored = GameState.deserialize_grid(serialized)
    for r in range(5):
        for c in range(5):
            assert restored.grid[r][c].tile_type == gs.grid.grid[r][c].tile_type
            assert restored.grid[r][c].revealed == gs.grid.grid[r][c].revealed

    # Advance through remaining boards up to MAX_BOARDS
    for expected_round in range(2, MAX_BOARDS + 1):
        gs.advance_to_next_board(Grid())
        assert gs.round_number == expected_round
        assert gs.board_cashed_out is False

    assert gs.is_last_board() is True
    with pytest.raises(ValueError):
        gs.advance_to_next_board(Grid())


def test_disaster_penalties_stack_modifiers_and_allow_negative_influence():
    gs = GameState(user_id=1001, grid=Grid())
    gs.add_wealth(7)
    gs.total_influence = 3
    gs.active_items[HoardItem.DRAGONS_GREED_SEAL.value] = 1
    gs.active_items["debt_penalty"] = 1

    # Base 2 * 2 (Greed Seal) * 2 (Debt Penalty) = 8; debt_penalty consumed
    nominal, actual = gs.lose_wealth_to_disaster()
    assert (nominal, actual) == (8, 8)
    assert gs.current_wealth == 0
    assert gs.total_influence == -5
    assert gs.total_disaster_penalty == 8
    assert "debt_penalty" not in gs.active_items

    # Queen mode halves remaining Greed Seal penalty: (2 * 2) // 2 = 2
    gs.queen_mode_active = True
    nominal2, actual2 = gs.lose_wealth_to_disaster()
    assert (nominal2, actual2) == (2, 2)
    assert gs.total_influence == -7
    assert gs.total_disaster_penalty == 10


def test_shield_charges_and_contracts():
    gs = GameState(user_id=1001, grid=Grid())
    assert gs.is_shielded() is False
    gs.active_items["qi_shield_active"] = 2
    assert gs.is_shielded() is True
    gs.use_shield_charge()
    assert gs.is_shielded() is True
    gs.use_shield_charge()
    assert gs.is_shielded() is False

    # Imperial Debt Injection requires 2 wealth -> net +4 wealth + debt_penalty
    with pytest.raises(ValueError):
        AdvancedFeatures.apply_contract(gs, Contract.IMPERIAL_DEBT_INJECTION)

    gs.add_wealth(3)
    res = AdvancedFeatures.apply_contract(gs, Contract.IMPERIAL_DEBT_INJECTION)
    assert res["contract"] == Contract.IMPERIAL_DEBT_INJECTION
    assert gs.current_wealth == 7
    assert gs.active_items["debt_penalty"] == 1

    # Imperial Favor Forgery requires 3 influence -> sets karma_tainted
    with pytest.raises(ValueError):
        AdvancedFeatures.apply_contract(gs, Contract.IMPERIAL_FAVOR_FORGERY)

    gs.total_influence = 5
    AdvancedFeatures.apply_contract(gs, Contract.IMPERIAL_FAVOR_FORGERY)
    assert gs.total_influence == 2
    assert gs.active_items["karma_tainted"] == 1


def test_prince_profile_and_exam_session_standings():
    profile = PrinceProfile(user_id=1001, face_card=FaceCardAbilities.KING_OF_DIAMONDS)
    assert profile.use_ability() is True
    assert profile.use_ability() is False

    session = ExamSession(guild_id=555, started_by=1, started_at="2026-01-01T00:00:00")
    assert session.register_player(1, "Alice", "Ayanokoji") is True
    assert session.register_player(1, "Alice", "Ayanokoji") is False
    assert session.register_player(2, "Bob", "Ryuuen") is True

    session.record_result(1, influence=12, disaster_penalty=4)
    session.record_result(2, influence=20, disaster_penalty=8)

    standings = session.get_sorted_standings()
    assert [row[1] for row in standings] == ["Bob", "Alice"]
    assert session.get_karma_leader() == (2, "Bob", 8)


def test_data_manager_persistence_and_activation(tmp_path):
    dm = DataManager(data_dir=str(tmp_path / "dragon_data"))

    # Guild activation / deactivation
    assert dm.is_game_activated(900) is False
    assert dm.activate_game(900, admin_id=1) is True
    assert dm.activate_game(900, admin_id=1) is False
    assert dm.is_game_activated(900) is True
    assert dm.deactivate_game(900) is True
    assert dm.is_game_activated(900) is False

    # Influence economy & pending hoard item
    dm.add_influence(1001, 10)
    assert dm.spend_influence(1001, 11) is False
    assert dm.spend_influence(1001, 4) is True
    assert dm.get_player_stats(1001).total_influence == 6

    dm.apply_disaster_penalty(1001, 10)
    assert dm.get_player_stats(1001).total_influence == -4

    dm.save_pending_hoard_item(1001, HoardItem.DRAGON_QI_SHIELD.value)
    assert dm.get_player_stats(1001).pending_hoard_item == HoardItem.DRAGON_QI_SHIELD.value
    dm.clear_pending_hoard_item(1001)
    assert dm.get_player_stats(1001).pending_hoard_item is None

    # Save & reload GameState
    random.seed(99)
    gs = GameState(user_id=1001, grid=Grid(), current_wealth=5, total_influence=14, round_number=3)
    gs.active_items["karma_tainted"] = 1
    assert dm.save_game_state(1001, gs) is True
    loaded = dm.load_game_state(1001)
    assert loaded is not None
    assert loaded.current_wealth == 5
    assert loaded.total_influence == 14
    assert loaded.round_number == 3
    assert loaded.active_items == {"karma_tainted": 1}

    # Record game completion
    dm.record_game_completion(
        user_id=1001,
        username="tester",
        last_board_influence=6,
        rounds_played=5,
        total_influence_earned=22,
        face_card=FaceCardAbilities.QUEEN_OF_SPADES.value,
    )
    stats = dm.get_player_stats(1001)
    assert stats.total_games == 1
    assert stats.highest_influence == 22
    assert stats.total_influence == 2  # -4 + 6
