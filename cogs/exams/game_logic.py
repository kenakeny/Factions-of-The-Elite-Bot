"""
Game logic for The Dragon's Awakening
Handles grid generation, scoring, and game state management
"""

import random
from collections import deque
from enum import Enum
from dataclasses import dataclass, field
from typing import List, Tuple, Optional, Dict
from collections import defaultdict

MAX_BOARDS = 5  # Maximum number of boards a player can play per game session


class TileType(Enum):
    """Tile types available in the grid"""
    FARMLAND = 1
    BORDER_CITY = 2
    MAJOR_CITY = 3
    DISASTER = 0


@dataclass
class Tile:
    """Represents a single tile on the grid"""
    tile_type: TileType
    revealed: bool = False

    def get_wealth(self) -> int:
        """Returns wealth value of the tile"""
        if self.tile_type == TileType.FARMLAND:
            return 1
        elif self.tile_type == TileType.BORDER_CITY:
            return 2
        elif self.tile_type == TileType.MAJOR_CITY:
            return 3
        else:  # DISASTER
            return 0

    def is_disaster(self) -> bool:
        return self.tile_type == TileType.DISASTER


@dataclass
class Grid:
    """5x5 grid for a prince's territory"""
    grid: List[List[Tile]] = field(default_factory=list)

    def __init__(self, wealth_count: Optional[int] = None, disaster_count: Optional[int] = None):
        self.grid = [[None for _ in range(5)] for _ in range(5)]

        if wealth_count is None:
            wealth_count = random.randint(8, 14)
        if disaster_count is None:
            disaster_count = random.randint(2, 5)

        self._generate_grid(wealth_count, disaster_count)

    # Soft anti-clustering weight: each orthogonal disaster neighbour multiplies
    # the candidate cell's selection probability by this factor.  0.35^1 ≈ 35 %,
    # 0.35^2 ≈ 12 %.  Adjacent disasters are still possible — just less likely.
    _ADJACENCY_PENALTY = 0.35
    _MAX_GRID_RETRIES = 30   # budget-regeneration attempts before giving up on forced-tile check

    # ── Grid generation helpers ───────────────────────────────────────────────

    @staticmethod
    def _random_budgets_with_sum(n: int, target: int, lo: int, hi: int) -> Optional[List[int]]:
        """
        Generate n integers in [lo, hi] that sum exactly to target.
        Returns None if infeasible.  Uniform-ish distribution via sequential clamping.
        """
        budgets: List[int] = []
        remaining = target
        for k in range(n):
            slots_left = n - k - 1
            v_lo = max(lo, remaining - slots_left * hi)
            v_hi = min(hi, remaining - slots_left * lo)
            if v_lo > v_hi:
                return None
            v = random.randint(v_lo, v_hi)
            budgets.append(v)
            remaining -= v
        return budgets

    @staticmethod
    def _max_flow_feasible(row_q: List[int], col_q: List[int], excluded: set) -> bool:
        """
        Check whether a 5×5 0-1 matrix exists with given row/column sums,
        excluding the cells in `excluded` (which are forced to 0).
        Uses Edmonds-Karp max-flow on a 12-node graph.
        Nodes: 0=source, 1-5=rows, 6-10=cols, 11=sink.
        """
        N = 12
        cap = [[0] * N for _ in range(N)]
        src, snk = 0, 11
        for i in range(5):
            cap[src][i + 1] = row_q[i]
            for j in range(5):
                if (i, j) not in excluded:
                    cap[i + 1][j + 6] = 1
        for j in range(5):
            cap[j + 6][snk] = col_q[j]

        flow = 0
        while True:
            parent = [-1] * N
            parent[src] = src
            q = deque([src])
            while q and parent[snk] == -1:
                u = q.popleft()
                for v in range(N):
                    if parent[v] == -1 and cap[u][v] > 0:
                        parent[v] = u
                        q.append(v)
            if parent[snk] == -1:
                break
            # Trace path and find bottleneck
            path_flow, v = float("inf"), snk
            while v != src:
                u = parent[v]
                path_flow = min(path_flow, cap[u][v])
                v = u
            # Apply flow
            v = snk
            while v != src:
                u = parent[v]
                cap[u][v] -= path_flow
                cap[v][u] += path_flow
                v = u
            flow += path_flow
        return flow == sum(row_q)

    def _has_forced_tile(self, row_q: List[int], col_q: List[int]) -> bool:
        """
        Return True if any cell's outcome is determined in ALL valid completions.
        • forced-safe   → row/col quotas can't be met if (i,j) must be a disaster
        • forced-disaster → row/col quotas can't be met if (i,j) must be safe
        Either case makes the board informationally trivial — reject it.
        """
        for i in range(5):
            for j in range(5):
                # Can (i,j) be safe?  Check feasibility without using it as a disaster.
                can_be_safe = self._max_flow_feasible(row_q, col_q, excluded={(i, j)})
                # Can (i,j) be a disaster?  Reduce quotas and check the rest.
                r_q = list(row_q)
                c_q = list(col_q)
                r_q[i] -= 1
                c_q[j] -= 1
                if r_q[i] < 0 or c_q[j] < 0:
                    can_be_disaster = False
                else:
                    can_be_disaster = self._max_flow_feasible(r_q, c_q, excluded={(i, j)})
                if not can_be_safe or not can_be_disaster:
                    return True   # this tile is forced → reject board
        return False

    def _generate_grid(self, wealth_count: int, disaster_count: int):
        """
        Generate grid with:
          • Every row and column has exactly 1-3 disasters (hard constraint).
          • Row/col sums always match (consistent assignment guaranteed).
          • Soft anti-clustering via weighted random placement.
          • Boards where any tile is forced in all valid completions are rejected.
        """
        self.grid = [[None for _ in range(5)] for _ in range(5)]

        # ── Budget generation — retry until no forced tiles ───────────────────
        # Distribution weights [1, 2, 3]: equal probability → more spread/randomness.
        row_disasters = [1, 2, 1, 2, 1]   # safe fallback (5 rows × ≥1 each)
        col_disasters = [1, 2, 1, 2, 1]

        for _attempt in range(self._MAX_GRID_RETRIES):
            row_q = [random.choices([1, 2, 3], weights=[3, 4, 3], k=1)[0] for _ in range(5)]
            col_q = self._random_budgets_with_sum(5, sum(row_q), 1, 3)
            if col_q is None:
                continue
            if not self._has_forced_tile(row_q, col_q):
                row_disasters = row_q
                col_disasters = col_q
                break

        # ── Weighted random placement with anti-clustering bias ───────────────
        disaster_positions: set = set()
        row_used = [0] * 5
        col_used = [0] * 5
        all_cells = [(i, j) for i in range(5) for j in range(5)]
        target_disasters = sum(row_disasters)  # row and col sums are guaranteed equal

        while len(disaster_positions) < target_disasters:
            weights = []
            for (i, j) in all_cells:
                if (i, j) in disaster_positions:
                    weights.append(0.0)
                    continue
                if row_used[i] >= row_disasters[i] or col_used[j] >= col_disasters[j]:
                    weights.append(0.0)
                    continue
                neighbours = sum(
                    1 for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                    if 0 <= i + dr < 5 and 0 <= j + dc < 5
                    and (i + dr, j + dc) in disaster_positions
                )
                weights.append(self._ADJACENCY_PENALTY ** neighbours)

            if sum(weights) == 0.0:
                break  # budgets exhausted — stop early

            chosen = random.choices(all_cells, weights=weights, k=1)[0]
            ci, cj = chosen
            disaster_positions.add((ci, cj))
            row_used[ci] += 1
            col_used[cj] += 1

        non_disaster_count = 25 - len(disaster_positions)

        if wealth_count > non_disaster_count:
            wealth_count = non_disaster_count

        wealth_tiles = []
        major_cities = max(1, wealth_count // 5)
        border_cities = max(1, (wealth_count - major_cities) // 2)
        farmlands = wealth_count - major_cities - border_cities

        for _ in range(major_cities):
            wealth_tiles.append(Tile(TileType.MAJOR_CITY))
        for _ in range(border_cities):
            wealth_tiles.append(Tile(TileType.BORDER_CITY))
        for _ in range(farmlands):
            wealth_tiles.append(Tile(TileType.FARMLAND))

        while len(wealth_tiles) < non_disaster_count:
            wealth_tiles.append(Tile(TileType.FARMLAND))

        random.shuffle(wealth_tiles)

        wealth_idx = 0
        for i in range(5):
            for j in range(5):
                if (i, j) in disaster_positions:
                    self.grid[i][j] = Tile(TileType.DISASTER)
                else:
                    self.grid[i][j] = wealth_tiles[wealth_idx]
                    wealth_idx += 1

    def get_row_total(self, row: int) -> Tuple[int, int]:
        """Returns (wealth, disaster_count) for a row"""
        wealth = 0
        disasters = 0
        for tile in self.grid[row]:
            if tile.is_disaster():
                disasters += 1
            else:
                wealth += tile.get_wealth()
        return wealth, disasters

    def get_col_total(self, col: int) -> Tuple[int, int]:
        """Returns (wealth, disaster_count) for a column"""
        wealth = 0
        disasters = 0
        for row in range(5):
            tile = self.grid[row][col]
            if tile.is_disaster():
                disasters += 1
            else:
                wealth += tile.get_wealth()
        return wealth, disasters

    def reveal_tile(self, row: int, col: int) -> Tile:
        """Reveal a tile and return it"""
        tile = self.grid[row][col]
        tile.revealed = True
        return tile

    def get_unrevealed_tiles(self) -> List[Tuple[int, int]]:
        """Get list of unrevealed tile coordinates"""
        unrevealed = []
        for i in range(5):
            for j in range(5):
                if not self.grid[i][j].revealed:
                    unrevealed.append((i, j))
        return unrevealed

    def is_fully_revealed(self) -> bool:
        """Returns True if every tile on this board has been revealed"""
        return len(self.get_unrevealed_tiles()) == 0

    def get_tile_display(self, row: int, col: int) -> str:
        """Get display string for a tile"""
        tile = self.grid[row][col]
        if not tile.revealed:
            return "❓"
        elif tile.is_disaster():
            return "💥"
        elif tile.tile_type == TileType.FARMLAND:
            return "🌾"
        elif tile.tile_type == TileType.BORDER_CITY:
            return "🏛️"
        else:
            return "🏰"


@dataclass
class GameState:
    """Tracks the state of a player's full game session (up to MAX_BOARDS boards)."""
    user_id: int
    grid: Grid
    current_wealth: int = 0
    total_influence: int = 0
    round_number: int = 1
    flips_this_round: int = 0
    active_items: Dict[str, int] = field(default_factory=dict)
    board_cashed_out: bool = False

    # How much of this session's influence has already been written to
    # stats.total_influence via add_influence(). Needed so disaster penalties
    # can correctly deduct from the persistent store when they eat into
    # already-synced influence.
    influence_synced: int = 0

    # Face card state
    queen_mode_active: bool = False         # Queen of Spades board buff
    total_disaster_penalty: int = 0         # Cumulative penalty (for Hated by Karma accolade)
    jack_partner_id: Optional[int] = None   # Jack of Clubs linked partner
    face_card_ability_used: bool = False    # Persisted so PrinceProfile survives bot restarts

    # Locked hoard offers — regenerated each board so spamming /hoard gives same options
    offered_contracts: List[str] = field(default_factory=list)    # Contract.value strings
    offered_hoard_items: List[str] = field(default_factory=list)  # HoardItem.value strings

    # Discord thread ID for per-player session logging (None if not created yet)
    log_thread_id: Optional[int] = None

    DISASTER_INFLUENCE_PENALTY = 2

    def add_wealth(self, amount: int):
        self.current_wealth += amount

    def lose_wealth_to_disaster(self) -> Tuple[int, int]:
        """
        Zero round wealth AND deduct influence (floored at 0).

        Returns:
            (nominal_penalty, actual_deduction)

            nominal_penalty  — the raw computed penalty, used for display
            actual_deduction — how much total_influence actually decreased
        """
        self.current_wealth = 0

        penalty = self.DISASTER_INFLUENCE_PENALTY

        # Dragon's Greed Seal doubles the disaster penalty
        if HoardItem.DRAGONS_GREED_SEAL.value in self.active_items:
            penalty *= 2

        # Imperial Debt Injection contract doubles the penalty (one-shot)
        if "debt_penalty" in self.active_items:
            penalty *= 2
            del self.active_items["debt_penalty"]

        # Queen of Spades halves the penalty for this board
        if self.queen_mode_active:
            penalty = max(1, penalty // 2)

        self.total_influence -= penalty          # no floor — disasters can make influence negative
        self.total_disaster_penalty += penalty

        return penalty, penalty

    # ── Hoard item helpers ────────────────────────────────────────────────

    def has_item(self, item: "HoardItem") -> bool:
        return item.value in self.active_items

    def consume_item(self, item: "HoardItem"):
        """Remove a one-shot item after use."""
        self.active_items.pop(item.value, None)

    def is_shielded(self) -> bool:
        """True if Dragon's Qi Shield has been deployed and has charges remaining."""
        return self.active_items.get("qi_shield_active", 0) > 0

    def use_shield_charge(self):
        """Consume one deployed shield charge."""
        key = "qi_shield_active"
        if self.active_items.get(key, 0) > 1:
            self.active_items[key] -= 1
        else:
            self.active_items.pop(key, None)

    def greed_multiplier(self) -> float:
        """Wealth multiplier from Dragon's Greed Seal (1.0 = none)."""
        return 1.5 if HoardItem.DRAGONS_GREED_SEAL.value in self.active_items else 1.0

    def boards_remaining(self) -> int:
        return MAX_BOARDS - self.round_number + 1

    def is_last_board(self) -> bool:
        return self.round_number >= MAX_BOARDS

    def is_game_over(self) -> bool:
        return self.board_cashed_out and self.round_number > MAX_BOARDS

    def cash_out(self) -> int:
        """
        Convert current wealth to influence and mark this board as cashed out.
        Returns the influence gained this cash-out.
        """
        if self.board_cashed_out:
            raise RuntimeError("Already cashed out this board.")

        influence_gained = self.current_wealth
        self.total_influence += influence_gained
        self.current_wealth = 0
        self.flips_this_round = 0
        self.board_cashed_out = True
        self.queen_mode_active = False  # Queen buff is per-board only
        self.offered_contracts = []     # Contracts reset each board

        # All items and contracts are wiped on board advance.
        # Exception: karma_tainted persists because its curse carries over.
        PERSIST_ACROSS_BOARDS = {"karma_tainted"}
        for key in [k for k in self.active_items if k not in PERSIST_ACROSS_BOARDS]:
            del self.active_items[key]

        return influence_gained

    def advance_to_next_board(self, new_grid: Grid):
        """Move to the next board after cashing out."""
        if self.round_number >= MAX_BOARDS:
            raise ValueError("No boards remaining — the game should be ended instead.")
        self.round_number += 1
        self.grid = new_grid
        self.board_cashed_out = False
        self.offered_hoard_items = []   # Pre-game hoard offer resets for the new board window

    def serialize_grid(self) -> list:
        """Serialize the grid to JSON format"""
        grid_data = []
        for i in range(5):
            row = []
            for j in range(5):
                tile = self.grid.grid[i][j]
                row.append({
                    "type": tile.tile_type.name,
                    "revealed": tile.revealed
                })
            grid_data.append(row)
        return grid_data

    @staticmethod
    def deserialize_grid(grid_data: list) -> Grid:
        """Deserialize grid from JSON format"""
        new_grid = Grid.__new__(Grid)
        new_grid.grid = [[None for _ in range(5)] for _ in range(5)]
        for i in range(5):
            for j in range(5):
                tile_data = grid_data[i][j]
                tile_type = TileType[tile_data["type"]]
                new_grid.grid[i][j] = Tile(
                    tile_type=tile_type,
                    revealed=tile_data["revealed"]
                )
        return new_grid


class FaceCardAbilities(Enum):
    """Face card special abilities"""
    KING_OF_DIAMONDS = "King of Diamonds"
    QUEEN_OF_SPADES = "Queen of Spades"
    JACK_OF_CLUBS = "Jack of Clubs"


@dataclass
class PrinceProfile:
    """Stores face card, ability tracking, and pre-game hoard item."""
    user_id: int
    face_card: Optional[FaceCardAbilities] = None
    ability_used: bool = False
    pending_hoard_item: Optional["HoardItem"] = None

    def use_ability(self) -> bool:
        if not self.ability_used:
            self.ability_used = True
            return True
        return False


class HoardItem(Enum):
    """Items from the Flood Dragon's Hoard"""
    IMPERIAL_COMMISSIONER_LENS = "Imperial Commissioner's Lens"
    EMPERORS_SURVEY = "Emperor's Survey"
    EMPERORS_GOWN = "Emperor's Gown"
    DRAGON_QI_SHIELD = "Dragon's Qi Shield"
    DRAGONS_GREED_SEAL = "Dragon's Greed Seal"
    FORBIDDEN_HOARD_TOKEN = "Forbidden Hoard Token"


class Contract(Enum):
    """Risky contracts available during rounds"""
    IMPERIAL_DEBT_INJECTION = "Imperial Debt Injection"
    IMPERIAL_FAVOR_FORGERY = "Imperial Favor Forgery"
    DIVINE_INSPECTION_OVERRIDE = "Divine Inspection Override"


@dataclass
class ExamSession:
    """Tracks a live multi-player Dragon's Awakening exam within a guild."""
    guild_id: int
    started_by: int
    started_at: str
    active: bool = True
    # user_id (str) -> faction name
    participants: Dict[str, str] = field(default_factory=dict)
    # user_id (str) -> display name
    usernames: Dict[str, str] = field(default_factory=dict)
    # user_id (str) -> cumulative disaster penalty across all boards
    disaster_totals: Dict[str, int] = field(default_factory=dict)
    # user_id (str) -> influence at game end (0 until game complete)
    final_influence: Dict[str, int] = field(default_factory=dict)

    def register_player(self, user_id: int, username: str, faction: str) -> bool:
        key = str(user_id)
        if key in self.participants:
            return False
        self.participants[key] = faction
        self.usernames[key] = username
        self.disaster_totals[key] = 0
        self.final_influence[key] = 0
        return True

    def record_result(self, user_id: int, influence: int, disaster_penalty: int):
        key = str(user_id)
        self.final_influence[key] = influence
        self.disaster_totals[key] = self.disaster_totals.get(key, 0) + disaster_penalty

    def get_sorted_standings(self) -> List[Tuple[int, str, int, str]]:
        """Returns (user_id, username, influence, faction) sorted by influence desc."""
        rows = []
        for uid_str, faction in self.participants.items():
            rows.append((
                int(uid_str),
                self.usernames.get(uid_str, f"Player {uid_str}"),
                self.final_influence.get(uid_str, 0),
                faction,
            ))
        rows.sort(key=lambda x: x[2], reverse=True)
        return rows

    def get_karma_leader(self) -> Optional[Tuple[int, str, int]]:
        """Returns (user_id, username, penalty) for the player with highest disaster total."""
        if not self.disaster_totals:
            return None
        uid_str = max(self.disaster_totals, key=lambda k: self.disaster_totals[k])
        return (
            int(uid_str),
            self.usernames.get(uid_str, f"Player {uid_str}"),
            self.disaster_totals[uid_str],
        )