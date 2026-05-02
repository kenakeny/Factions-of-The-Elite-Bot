"""
Data Manager for The Dragon's Awakening Discord Bot
Handles persistent data storage, leaderboards, and game history.

Admin activation: a server admin must run /activate_game in a channel
before any player can start a session. The activation state is stored
in dragon_data/server_config.json keyed by guild_id.
"""

import json
import os
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, asdict


@dataclass
class PlayerStats:
    """Player statistics tracking"""
    user_id: int
    username: str
    total_games: int = 0
    games_won: int = 0
    highest_influence: int = 0
    total_influence: int = 0   # Cumulative spendable influence across all sessions
    total_rounds_played: int = 0
    created_at: str = None
    last_played: str = None
    pending_hoard_item: Optional[str] = None  # Item bought pre-game, applied on next start
    session_completed: bool = False            # Set after all 5 boards are done; admin must reset

    def __post_init__(self):
        if self.created_at is None:
            self.created_at = datetime.now().isoformat()


class DataManager:
    """Manages persistent game data"""

    def __init__(self, data_dir: str = "dragon_data"):
        self.data_dir = data_dir
        self.stats_file = os.path.join(data_dir, "player_stats.json")
        self.games_file = os.path.join(data_dir, "game_history.json")
        self.leaderboard_file = os.path.join(data_dir, "leaderboard.json")
        self.active_games_file = os.path.join(data_dir, "active_games.json")
        self.server_config_file = os.path.join(data_dir, "server_config.json")
        self.exam_file = os.path.join(data_dir, "exam_sessions.json")
        self.links_file = os.path.join(data_dir, "jack_links.json")

        os.makedirs(data_dir, exist_ok=True)
        self._initialize_files()

    def _initialize_files(self):
        """Create empty files if they don't exist"""
        defaults = {
            self.stats_file: {},
            self.games_file: [],
            self.leaderboard_file: [],
            self.active_games_file: {},
            self.server_config_file: {},
            self.exam_file: {},
            self.links_file: {},
        }
        for path, empty in defaults.items():
            if not os.path.exists(path):
                self._save_json(path, empty)

    # ── Admin / Server Activation ──────────────────────────────────────────

    def is_game_activated(self, guild_id: int) -> bool:
        """Return True if an admin has activated the game in this guild."""
        config = self._load_json(self.server_config_file)
        entry = config.get(str(guild_id), {})
        return bool(entry.get("activated", False))

    def activate_game(self, guild_id: int, admin_id: int) -> bool:
        """
        Mark the game as activated for a guild.
        Returns True on success, False if already activated.
        """
        config = self._load_json(self.server_config_file)
        key = str(guild_id)
        if config.get(key, {}).get("activated"):
            return False
        config[key] = {
            "activated": True,
            "activated_by": admin_id,
            "activated_at": datetime.now().isoformat(),
        }
        self._save_json(self.server_config_file, config)
        return True

    def deactivate_game(self, guild_id: int) -> bool:
        """
        Deactivate the game for a guild (admin reset).
        Returns True on success, False if not currently activated.
        """
        config = self._load_json(self.server_config_file)
        key = str(guild_id)
        if not config.get(key, {}).get("activated"):
            return False
        config[key]["activated"] = False
        self._save_json(self.server_config_file, config)
        return True

    # ── Player Stats ───────────────────────────────────────────────────────

    def get_player_stats(self, user_id: int) -> PlayerStats:
        """Get or create player stats"""
        stats_data = self._load_json(self.stats_file)
        user_key = str(user_id)
        if user_key not in stats_data:
            return PlayerStats(user_id=user_id, username=f"Player {user_id}")
        return PlayerStats(**stats_data[user_key])

    def update_player_stats(self, stats: PlayerStats):
        """Save player statistics"""
        stats_data = self._load_json(self.stats_file)
        stats.last_played = datetime.now().isoformat()
        stats_data[str(stats.user_id)] = asdict(stats)
        self._save_json(self.stats_file, stats_data)

    def spend_influence(self, user_id: int, amount: int) -> bool:
        """Deduct influence from a player's persistent total. Returns False if insufficient."""
        stats = self.get_player_stats(user_id)
        if stats.total_influence < amount:
            return False
        stats.total_influence -= amount
        self.update_player_stats(stats)
        return True

    def mark_session_completed(self, user_id: int):
        """Lock the player from starting a new game until an admin resets them."""
        stats = self.get_player_stats(user_id)
        stats.session_completed = True
        self.update_player_stats(stats)

    def reset_player_session(self, user_id: int):
        """Allow a player to start a new game session (admin action)."""
        stats = self.get_player_stats(user_id)
        stats.session_completed = False
        self.update_player_stats(stats)

    def reset_all_sessions(self):
        """Unlock all players for a new event (admin action)."""
        stats_data = self._load_json(self.stats_file)
        for data in stats_data.values():
            data["session_completed"] = False
        self._save_json(self.stats_file, stats_data)

    def reset_all_game_states(self):
        """Wipe all persisted active game states (companion to reset_all_sessions)."""
        self._save_json(self.active_games_file, {})

    def save_pending_hoard_item(self, user_id: int, item_value: str):
        """Persist a pre-game hoard item purchase so it survives bot restarts."""
        stats = self.get_player_stats(user_id)
        stats.pending_hoard_item = item_value
        self.update_player_stats(stats)

    def clear_pending_hoard_item(self, user_id: int):
        """Remove the pending hoard item after it has been applied to active_items."""
        stats = self.get_player_stats(user_id)
        if stats.pending_hoard_item is not None:
            stats.pending_hoard_item = None
            self.update_player_stats(stats)

    def apply_disaster_penalty(self, user_id: int, amount: int):
        """Deduct a disaster penalty — no floor, influence may go negative."""
        stats = self.get_player_stats(user_id)
        stats.total_influence -= amount
        self.update_player_stats(stats)

    def add_influence(self, user_id: int, amount: int):
        """
        Add influence earned on a single board to persistent storage immediately.
        Called after each non-final cashout so the /hoard shop reflects
        influence the player earned mid-session without waiting for game end.
        """
        stats = self.get_player_stats(user_id)
        stats.total_influence += amount
        self.update_player_stats(stats)

    def record_game_completion(
        self,
        user_id: int,
        username: str,
        last_board_influence: int,
        rounds_played: int,
        total_influence_earned: int,
        face_card: Optional[str] = None,
    ):
        """
        Record a completed game and update player stats.

        last_board_influence  — influence gained on the final board only
                                (boards 1-4 were already synced via add_influence)
        total_influence_earned — the full session total, used only for
                                 highest_influence tracking
        """
        stats = self.get_player_stats(user_id)
        stats.username = username
        stats.total_games += 1
        stats.total_rounds_played += rounds_played

        # Add only the last board's influence — the rest was already persisted
        # board-by-board via add_influence() during the session.
        stats.total_influence += last_board_influence

        if total_influence_earned > stats.highest_influence:
            stats.highest_influence = total_influence_earned

        self.update_player_stats(stats)

        game_record = {
            "user_id": user_id,
            "username": username,
            "final_influence": total_influence_earned,
            "rounds_played": rounds_played,
            "face_card": face_card,
            "completed_at": datetime.now().isoformat(),
        }
        games = self._load_json(self.games_file)
        games.append(game_record)
        self._save_json(self.games_file, games)

    # ── Game State Persistence ─────────────────────────────────────────────

    def save_game_state(self, user_id: int, game_state) -> bool:
        """Save a game state to disk"""
        try:
            active_games = self._load_json(self.active_games_file)
            active_games[str(user_id)] = {
                "user_id": game_state.user_id,
                "grid": game_state.serialize_grid(),
                "current_wealth": game_state.current_wealth,
                "total_influence": game_state.total_influence,
                "round_number": game_state.round_number,
                "flips_this_round": game_state.flips_this_round,
                "active_items": game_state.active_items,
                "board_cashed_out": game_state.board_cashed_out,
                "influence_synced": game_state.influence_synced,
                "queen_mode_active": game_state.queen_mode_active,
                "total_disaster_penalty": game_state.total_disaster_penalty,
                "jack_partner_id": game_state.jack_partner_id,
                "face_card_ability_used": game_state.face_card_ability_used,
                "offered_contracts": game_state.offered_contracts,
                "offered_hoard_items": game_state.offered_hoard_items,
                "log_thread_id": game_state.log_thread_id,
            }
            self._save_json(self.active_games_file, active_games)
            return True
        except Exception as e:
            print(f"❌ Error saving game state: {e}")
            return False

    def load_game_state(self, user_id: int):
        """Load a game state from disk"""
        try:
            from cogs.exams.game_logic import GameState

            active_games = self._load_json(self.active_games_file)
            user_key = str(user_id)
            if user_key not in active_games:
                return None

            game_data = active_games[user_key]
            grid = GameState.deserialize_grid(game_data["grid"])

            game_state = GameState(
                user_id=game_data["user_id"],
                grid=grid,
                current_wealth=game_data["current_wealth"],
                total_influence=game_data["total_influence"],
                round_number=game_data["round_number"],
                flips_this_round=game_data["flips_this_round"],
                active_items=game_data["active_items"],
                board_cashed_out=game_data.get("board_cashed_out", False),
                influence_synced=game_data.get("influence_synced", 0),
                queen_mode_active=game_data.get("queen_mode_active", False),
                total_disaster_penalty=game_data.get("total_disaster_penalty", 0),
                jack_partner_id=game_data.get("jack_partner_id"),
                face_card_ability_used=game_data.get("face_card_ability_used", False),
                offered_contracts=game_data.get("offered_contracts", []),
                offered_hoard_items=game_data.get("offered_hoard_items", []),
                log_thread_id=game_data.get("log_thread_id"),
            )
            return game_state
        except Exception as e:
            print(f"❌ Error loading game state: {e}")
            return None

    def delete_game_state(self, user_id: int) -> bool:
        """Delete a saved game state"""
        try:
            active_games = self._load_json(self.active_games_file)
            user_key = str(user_id)
            if user_key in active_games:
                del active_games[user_key]
                self._save_json(self.active_games_file, active_games)
                return True
            return False
        except Exception as e:
            print(f"❌ Error deleting game state: {e}")
            return False

    # ── Leaderboard ────────────────────────────────────────────────────────

    def get_dragonleaderboard(self, limit: int = 10) -> List[Tuple[int, str, int]]:
        """Get top players by total influence. Returns (user_id, username, influence).
        Negative influence counts — no floor applied."""
        stats_data = self._load_json(self.stats_file)
        players = [
            (int(uid), data["username"], data.get("total_influence", 0))
            for uid, data in stats_data.items()
            if data.get("username")   # only exclude entries with no username at all
        ]
        players.sort(key=lambda x: x[2], reverse=True)
        return players[:limit]

    def get_leaderboard_by_games_won(self, limit: int = 10) -> List[Tuple[str, int]]:
        """Get top players by games won"""
        stats_data = self._load_json(self.stats_file)
        players = [
            (data["username"], data["games_won"])
            for data in stats_data.values()
        ]
        players.sort(key=lambda x: x[1], reverse=True)
        return players[:limit]

    # ── FOTE DB Integration ────────────────────────────────────────────────

    async def get_fote_face_card(self, user_id: int) -> Optional[str]:
        """
        Query the main FOTE DB for the player's face card.
        Returns the card name string (e.g. 'King of Diamonds') or None.
        """
        try:
            from data.fote_database import FOTE_DB
            import aiosqlite
            async with aiosqlite.connect(FOTE_DB, timeout=10.0) as db:
                async with db.execute(
                    "SELECT face_card, has_face_card FROM players WHERE player_id = ?",
                    (user_id,),
                ) as cursor:
                    row = await cursor.fetchone()
            if row and row[1]:  # has_face_card = 1
                return row[0]   # face_card TEXT, e.g. "King of Diamonds"
            return None
        except Exception as e:
            print(f"⚠️ Could not query FOTE DB for face card: {e}")
            return None

    # ── Exam Session ───────────────────────────────────────────────────────

    def is_exam_active(self, guild_id: int) -> bool:
        """Return True if there's an active exam in this guild."""
        exams = self._load_json(self.exam_file)
        return bool(exams.get(str(guild_id), {}).get("active", False))

    def start_exam(self, guild_id: int, admin_id: int) -> bool:
        """Start a new exam for the guild. Returns False if one is already running."""
        exams = self._load_json(self.exam_file)
        key = str(guild_id)
        if exams.get(key, {}).get("active"):
            return False
        exams[key] = {
            "active": True,
            "started_by": admin_id,
            "started_at": datetime.now().isoformat(),
            "ended_at": None,
            "participants": {},   # uid_str -> faction
            "usernames": {},      # uid_str -> display name
            "disaster_totals": {},
            "final_influence": {},
        }
        self._save_json(self.exam_file, exams)
        return True

    def end_exam(self, guild_id: int) -> Optional[dict]:
        """Close the active exam and return its data dict. None if no active exam."""
        exams = self._load_json(self.exam_file)
        key = str(guild_id)
        if not exams.get(key, {}).get("active"):
            return None
        exams[key]["active"] = False
        exams[key]["ended_at"] = datetime.now().isoformat()
        self._save_json(self.exam_file, exams)
        return exams[key]

    def get_exam_session(self, guild_id: int) -> Optional[dict]:
        """Return the raw exam dict for a guild, or None."""
        exams = self._load_json(self.exam_file)
        return exams.get(str(guild_id))

    def register_exam_player(
        self, guild_id: int, user_id: int, username: str, faction: str
    ) -> bool:
        """Register a player for the active exam. Returns False if already registered."""
        exams = self._load_json(self.exam_file)
        key = str(guild_id)
        uid_str = str(user_id)
        session = exams.get(key, {})
        if not session.get("active"):
            return False
        if uid_str in session["participants"]:
            return False
        session["participants"][uid_str] = faction
        session["usernames"][uid_str] = username
        session["disaster_totals"][uid_str] = 0
        session["final_influence"][uid_str] = 0
        exams[key] = session
        self._save_json(self.exam_file, exams)
        return True

    def update_exam_result(
        self, guild_id: int, user_id: int, influence: int, disaster_penalty: int
    ):
        """Record a player's completed game result in the exam."""
        exams = self._load_json(self.exam_file)
        key = str(guild_id)
        uid_str = str(user_id)
        session = exams.get(key, {})
        if not session or uid_str not in session.get("participants", {}):
            return
        session["final_influence"][uid_str] = influence
        session["disaster_totals"][uid_str] = (
            session["disaster_totals"].get(uid_str, 0) + disaster_penalty
        )
        exams[key] = session
        self._save_json(self.exam_file, exams)

    def get_exam_standings(self, guild_id: int) -> List[Tuple[str, int, str]]:
        """Return (username, influence, faction) sorted by influence desc."""
        session = self.get_exam_session(guild_id) or {}
        participants = session.get("participants", {})
        usernames = session.get("usernames", {})
        final_influence = session.get("final_influence", {})
        rows = [
            (usernames.get(uid, f"Player {uid}"), final_influence.get(uid, 0), participants[uid])
            for uid in participants
        ]
        rows.sort(key=lambda x: x[1], reverse=True)
        return rows

    def get_exam_karma_leader(self, guild_id: int) -> Optional[Tuple[str, int]]:
        """Return (username, disaster_total) for the player with the most disaster penalties."""
        session = self.get_exam_session(guild_id) or {}
        totals = session.get("disaster_totals", {})
        usernames = session.get("usernames", {})
        if not totals:
            return None
        uid_str = max(totals, key=lambda k: totals[k])
        return usernames.get(uid_str, f"Player {uid_str}"), totals[uid_str]

    # ── Jack of Clubs Board Links ──────────────────────────────────────────

    def create_link_request(
        self, initiator_id: int, partner_id: int, grid_data: list
    ) -> bool:
        """
        Store a board-link request. Both users share the same entry.
        Returns False if either user already has a pending link.
        """
        links = self._load_json(self.links_file)
        if str(initiator_id) in links or str(partner_id) in links:
            return False
        entry = {
            "initiator_id": initiator_id,
            "partner_id": partner_id,
            "grid_data": grid_data,
            "initiator_wealth": 0,
            "partner_wealth": 0,
            "initiator_accepted": False,
            "partner_accepted": False,
            "created_at": datetime.now().isoformat(),
        }
        links[str(initiator_id)] = entry
        links[str(partner_id)] = entry
        self._save_json(self.links_file, links)
        return True

    LINK_EXPIRY_HOURS = 48  # Unaccepted links expire after this many hours

    def get_pending_link(self, user_id: int) -> Optional[dict]:
        """Return the link entry for a user, or None. Auto-clears expired links."""
        links = self._load_json(self.links_file)
        entry = links.get(str(user_id))
        if entry:
            created = entry.get("created_at")
            if created:
                age_hours = (datetime.now() - datetime.fromisoformat(created)).total_seconds() / 3600
                if age_hours > self.LINK_EXPIRY_HOURS and not entry.get("partner_accepted"):
                    links.pop(str(entry["initiator_id"]), None)
                    links.pop(str(entry["partner_id"]), None)
                    self._save_json(self.links_file, links)
                    return None
        return entry

    def accept_link(self, user_id: int) -> bool:
        """Mark the user as having accepted the link. Returns False if no link found."""
        links = self._load_json(self.links_file)
        entry = links.get(str(user_id))
        if not entry:
            return False
        if entry["initiator_id"] == user_id:
            entry["initiator_accepted"] = True
        else:
            entry["partner_accepted"] = True
        links[str(entry["initiator_id"])] = entry
        links[str(entry["partner_id"])] = entry
        self._save_json(self.links_file, links)
        return True

    def is_link_ready(self, user_id: int) -> bool:
        """True if both players have accepted the link."""
        entry = self.get_pending_link(user_id)
        return bool(entry and entry["initiator_accepted"] and entry["partner_accepted"])

    def update_link_wealth(self, user_id: int, wealth: int):
        """Sync a user's current wealth into their link entry (called after each flip)."""
        links = self._load_json(self.links_file)
        entry = links.get(str(user_id))
        if not entry:
            return
        if entry["initiator_id"] == user_id:
            entry["initiator_wealth"] = wealth
        else:
            entry["partner_wealth"] = wealth
        links[str(entry["initiator_id"])] = entry
        links[str(entry["partner_id"])] = entry
        self._save_json(self.links_file, links)

    def get_link_combined_wealth(self, user_id: int) -> int:
        """Return initiator_wealth + partner_wealth for the linked board."""
        entry = self.get_pending_link(user_id)
        if not entry:
            return 0
        return entry["initiator_wealth"] + entry["partner_wealth"]

    def clear_link(self, user_id: int):
        """Remove the link entries for both players."""
        links = self._load_json(self.links_file)
        entry = links.get(str(user_id))
        if entry:
            links.pop(str(entry["initiator_id"]), None)
            links.pop(str(entry["partner_id"]), None)
        self._save_json(self.links_file, links)

    # ── Utility ────────────────────────────────────────────────────────────

    @staticmethod
    def _load_json(filepath: str) -> dict | list:
        try:
            with open(filepath, "r") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {} if filepath.endswith((".json",)) else []

    @staticmethod
    def _save_json(filepath: str, data: dict | list):
        with open(filepath, "w") as f:
            json.dump(data, f, indent=2)

    def get_total_players(self) -> int:
        stats_data = self._load_json(self.stats_file)
        return len(stats_data)

    def get_total_games_played(self) -> int:
        stats_data = self._load_json(self.stats_file)
        return sum(data.get("total_games", 0) for data in stats_data.values())

    def get_total_rounds_played(self) -> int:
        stats_data = self._load_json(self.stats_file)
        return sum(data.get("total_rounds_played", 0) for data in stats_data.values())
