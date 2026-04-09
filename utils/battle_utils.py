"""
Battle Utilities
Contains utility functions and constants for battle systems
"""

import random
import json
import copy
from typing import List, Dict, Any, Optional, TYPE_CHECKING
from data_utils.gacha_database import get_type_info, get_move_by_id, get_move_by_name
import inspect
from effects.move_effects import EffectFactory
from effects import hazard_effects, status_effects

from config import (
    STATUS_MULTIPLIERS,
    DAMAGE_CONSTANT,
    DAMAGE_CYCLE,
    TRAINING_DIFFICULTY_BUFFS,
    TRAINING_STAT_GAINS,
    STAT_NAME_MAP,
)


TRAINING_SUPPORT_NEUTRAL_STAT_KEYS: Dict[str, tuple[str, ...]] = {
    "hp": ("base_hp", "raw_hp", "hp_base", "hp_without_support", "hp_pre_support"),
    "initiative": ("base_initiative", "raw_initiative", "initiative_base", "initiative_without_support", "initiative_pre_support"),
    "physical": ("base_physical", "raw_physical", "physical_base", "physical_without_support", "physical_pre_support"),
    "mental": ("base_mental", "raw_mental", "mental_base", "mental_without_support", "mental_pre_support"),
    "social": ("base_social", "raw_social", "social_base", "social_without_support", "social_pre_support"),
    "manipulation": ("base_manipulation", "raw_manipulation", "manipulation_base", "manipulation_without_support", "manipulation_pre_support"),
    "adaptability": ("base_adaptability", "raw_adaptability", "adaptability_base", "adaptability_without_support", "adaptability_pre_support"),
}

CHARACTER_OWNER_KEYS: tuple[str, ...] = ("user_id", "owner_user_id", "owner_id", "player_id", "_owner_token")


def _normalize_owner_token(raw_owner: Any, *, side_hint: str | None = None) -> str:
    if raw_owner not in (None, ""):
        return str(raw_owner)

    normalized_side = str(side_hint or "").strip().lower()
    if normalized_side in {"player", "opponent"}:
        return f"cpu:{normalized_side}"
    return "cpu"


def resolve_character_owner_token(character: Dict[str, Any], *, side_hint: str | None = None) -> str:
    if not isinstance(character, dict):
        return _normalize_owner_token(None, side_hint=side_hint)

    for key in CHARACTER_OWNER_KEYS:
        candidate = character.get(key)
        if candidate not in (None, ""):
            return _normalize_owner_token(candidate, side_hint=side_hint)

    return _normalize_owner_token(None, side_hint=side_hint)


def character_combat_key(character: Dict[str, Any], *, side_hint: str | None = None) -> str:
    owner_token = resolve_character_owner_token(character, side_hint=side_hint)
    char_id = character.get("id") if isinstance(character, dict) else None
    if char_id is not None:
        return f"{owner_token}:id:{char_id}"
    return f"{owner_token}:runtime:{id(character)}"

if TYPE_CHECKING:
    from effects.ability_effects import BaseAbility
    from effects.move_effects import BaseEffect

if TYPE_CHECKING:
    from typing import Protocol
    
    class Character(Protocol):
        """Type hint for character object"""
        hp: int
        max_hp: int
        initiative: int
        mental: int
        physical: int
        social: int
        manipulation: int
        adaptability: int
        types: str | List[int]
        tags: str | List[int]
        active_status: str | None

class BattleState:
    """
    Represents the complete state of an active battle.
    
    Attributes:
        battle_format: "single" or "double"
        player_active: List of active characters on player's side (1 for singles, 2 for doubles)
        opponent_active: List of active characters on opponent's side (1 for singles, 2 for doubles)
        player_bench: List of inactive player characters (for switching)
        opponent_bench: List of inactive opponent characters (for switching)
        turn_count: Current turn number (starts at 1)
        move_history: List of past moves in format:
            [
                {
                    "turn": int,
                    "actor_side": "player" | "opponent",
                    "actor": Character dict,
                    "move": Move dict,
                    "targets": List[Character],
                    "damage_result": Dict or None,
                    "effects_applied": List[str]
                },
                ...
            ]
        last_move_by_character: Dict mapping character id/name to their last move (for cooldowns/consecutive checks)
        consecutive_move_count: Dict mapping move id to count of consecutive uses
    """
    
    def __init__(
        self,
        battle_format: str,  # "single" or "double"
        player_active: List[Dict[str, Any]],
        opponent_active: List[Dict[str, Any]],
        player_bench: List[Dict[str, Any]] = None,
        opponent_bench: List[Dict[str, Any]] = None,
    ):
        self.battle_format = battle_format
        assert battle_format in ("single", "double"), "battle_format must be 'single' or 'double'"
        assert len(player_active) == (1 if battle_format == "single" else 2)
        assert len(opponent_active) == (1 if battle_format == "single" else 2)

        self.player_active = player_active
        self.opponent_active = opponent_active
        self.player_bench = player_bench or []
        self.opponent_bench = opponent_bench or []

        self._stamp_and_validate_side_roster("player", [*self.player_active, *self.player_bench])
        self._stamp_and_validate_side_roster("opponent", [*self.opponent_active, *self.opponent_bench])

        self.turn_count = 1
        self.move_history: List[Dict[str, Any]] = []
        self.last_move_by_character: Dict[str, Dict[str, Any]] = {}
        self.consecutive_move_count: Dict[int, int] = {}
        self.move_runtime_state: Dict[str, Dict[int, Dict[str, Any]]] = {}
        self.ability_runtime_state: Dict[int, Any] = {}
        # Character state snapshots: List of {"turn": int, "states": {character_id: deep_copy_of_state}}
        self.character_state_history: List[Dict[str, Any]] = []

        # Battlefield hazards and field effects
        self.battlefield = {
            "hazards": {"player": [], "opponent": []},
            "hazard_data": {"player": {}, "opponent": {}},
        }

        # Redirects for attack redirection effects
        self.redirects = {}
        
        # Queue for extra turn effects
        self.extra_turn_queue = []
        
        # Track which characters just switched in (for on_switch_in trigger)
        self.just_switched_in = set()

        # Queue for delayed effects
        self.delayed_effects: List[Dict[str, Any]] = []

        # Queue for revive effects that resolve at end of turn (e.g., Simulation).
        self.pending_revives: List[Dict[str, Any]] = []
    
    def get_all_characters(self) -> List[Dict[str, Any]]:
        """Get all characters in the battle (active + bench)."""
        return self.player_active + self.opponent_active + self.player_bench + self.opponent_bench

    def _stamp_and_validate_side_roster(self, side: str, roster: List[Dict[str, Any]]) -> None:
        """Annotate owner tokens and reject duplicate char IDs for one owner."""
        default_owner = _normalize_owner_token(
            self._resolve_side_user_id(roster, default_id=None),
            side_hint=side,
        )

        seen_owner_char: set[tuple[str, str]] = set()
        for character in roster:
            if not isinstance(character, dict):
                continue

            owner_token = resolve_character_owner_token(character, side_hint=side)
            if owner_token == _normalize_owner_token(None, side_hint=side):
                owner_token = default_owner
            character["_owner_token"] = owner_token

            char_id = character.get("id")
            if char_id is None:
                continue

            dup_key = (owner_token, str(char_id))
            if dup_key in seen_owner_char:
                raise ValueError(f"Duplicate character id '{char_id}' for owner '{owner_token}' is not allowed.")
            seen_owner_char.add(dup_key)

    @staticmethod
    def _resolve_side_user_id(characters: List[Dict[str, Any]], default_id: Any = "cpu") -> Any:
        """Resolve a side owner id from character payloads, falling back to CPU."""
        owner_keys = ("user_id", "owner_user_id", "owner_id", "player_id")
        for character in characters:
            if not isinstance(character, dict):
                continue
            for key in owner_keys:
                candidate = character.get(key)
                if candidate not in (None, ""):
                    return candidate
        return default_id

    def resolve_battle_outcome(self) -> Optional[Dict[str, Any]]:
        """Return winner/loser identity once either side has no remaining living characters."""
        player_team = [*self.player_active, *self.player_bench]
        opponent_team = [*self.opponent_active, *self.opponent_bench]

        player_alive = any(
            isinstance(character, dict) and character.get("hp", 0) > 0
            for character in player_team
        )
        opponent_alive = any(
            isinstance(character, dict) and character.get("hp", 0) > 0
            for character in opponent_team
        )

        if player_alive and opponent_alive:
            return None

        player_wins = player_alive and not opponent_alive
        winner_side = "player" if player_wins else "opponent"
        loser_side = "opponent" if player_wins else "player"
        winner_pool = player_team if player_wins else opponent_team
        loser_pool = opponent_team if player_wins else player_team

        winner_id = self._resolve_side_user_id(winner_pool, default_id="cpu")
        loser_id = self._resolve_side_user_id(loser_pool, default_id="cpu")

        return {
            "winner_id": winner_id,
            "loser_id": loser_id,
            "winner_side": winner_side,
            "loser_side": loser_side,
        }
    
    def get_targets(
        self,
        target_strings: List[str],
        user: Dict[str, Any],
        user_side: str,  # "player" or "opponent"
    ) -> List[Dict[str, Any]]:
        """
        Resolve target strings to actual character dicts.
        
        Args:
            target_strings: List like ["self"], ["target"], ["allies"], ["enemies"], ["all"]
                           Can be combined: ["self", "allies"]
            user: The character using the move
            user_side: "player" or "opponent"
        
        Returns:
            List of target character dicts (no duplicates)
        """
        resolved = {}

        def _is_live_target(character: Any) -> bool:
            return isinstance(character, dict) and int(character.get("hp", 0) or 0) > 0 and not bool(character.get("ko", False))
        
        for target_str in target_strings:
            target_str = target_str.strip().lower()
            
            if target_str == "self":
                resolved[id(user)] = user
            
            elif target_str == "target":
                # In singles, resolve the current primary target.
                # In doubles, return both live active enemies so callers can present slot choice.
                opponent_active = self.opponent_active if user_side == "player" else self.player_active
                if str(getattr(self, "battle_format", "single")).strip().lower() == "double":
                    for char in opponent_active:
                        if _is_live_target(char):
                            resolved[id(char)] = char
                elif opponent_active:
                    primary_target = opponent_active[0]
                    if _is_live_target(primary_target):
                        resolved[id(primary_target)] = primary_target
            
            elif target_str == "allies":
                # Only active teammates (not the user)
                user_active = self.player_active if user_side == "player" else self.opponent_active
                for char in user_active:
                    if char is not user and _is_live_target(char):
                        resolved[id(char)] = char
            
            elif target_str == "enemies":
                # All active opponents
                opponent_active = self.opponent_active if user_side == "player" else self.player_active
                for char in opponent_active:
                    if _is_live_target(char):
                        resolved[id(char)] = char
            
            elif target_str == "all":
                # All active except user
                all_active = self.player_active + self.opponent_active
                for char in all_active:
                    if char is not user and _is_live_target(char):
                        resolved[id(char)] = char
        
        return list(resolved.values())
    
    def record_move_history(
        self,
        actor: Dict[str, Any],
        actor_side: str,
        move: Dict[str, Any],
        targets: List[Dict[str, Any]],
        damage_result: Dict[str, Any] = None,
        effects_applied: List[str] = None,
    ) -> None:
        """
        Record a move used in battle history.
        
        Args:
            actor: Character dict using the move
            actor_side: "player" or "opponent"
            move: Move dict
            targets: List of target character dicts
            damage_result: Optional damage calculation result dict
            effects_applied: List of effect type strings that were applied
        """
        self.move_history.append({
            "turn": self.turn_count,
            "actor_side": actor_side,
            "actor": actor,
            "move": move,
            "targets": targets,
            "damage_result": damage_result,
            "effects_applied": effects_applied or []
        })
    
    def update_consecutive_move_count(self, actor: Dict[str, Any], move: Dict[str, Any]) -> None:
        """
        Update the consecutive move counter for a character's move.
        Used for tracking repeated moves (e.g., Protect can fail on consecutive use).
        
        Args:
            actor: Character dict
            move: Move dict
        """
        move_id = move.get("id")
        if move_id is None:
            return
        
        # Check if this is the same move by the same character as last turn
        actor_key = self.get_character_key(actor)
        last_move_info = self.last_move_by_character.get(actor_key)
        
        if last_move_info and last_move_info.get("id") == move_id:
            # Consecutive use of same move
            self.consecutive_move_count[move_id] = self.consecutive_move_count.get(move_id, 1) + 1
        else:
            # Different move or first move by this character
            self.consecutive_move_count[move_id] = 1
            self.last_move_by_character[actor_key] = move
    
    def get_consecutive_move_count(self, move_id: int) -> int:
        """Get how many times a move has been used consecutively."""
        return self.consecutive_move_count.get(move_id, 0)

    def get_character_key(self, character: Dict[str, Any]) -> str:
        """Return an owner-aware key for a battle character."""
        if any(isinstance(active_char, dict) and active_char is character for active_char in self.player_active):
            side = "player"
        elif any(isinstance(bench_char, dict) and bench_char is character for bench_char in self.player_bench):
            side = "player"
        elif any(isinstance(active_char, dict) and active_char is character for active_char in self.opponent_active):
            side = "opponent"
        elif any(isinstance(bench_char, dict) and bench_char is character for bench_char in self.opponent_bench):
            side = "opponent"
        else:
            side = "unknown"

        return character_combat_key(character, side_hint=side)

    def ensure_move_runtime_state(self, character: Dict[str, Any], move: Dict[str, Any]) -> Dict[str, Any]:
        """Create or retrieve the runtime state bucket for a character's move."""
        move_id = move.get("id")
        if move_id is None:
            return {
                "revealed": False,
                "cooldown_remaining": 0,
                "cooldown_max": 0,
                "last_used_turn": None,
                "used_on_turn": None,
                "disabled": False,
                "disabled_reason": None,
                "disabled_turns_remaining": None,
                "disabled_set_on_turn": None,
            }

        try:
            cooldown_max = max(0, int(move.get("cooldown", 0) or 0))
        except (TypeError, ValueError):
            cooldown_max = 0

        # Some synthetic actions (e.g. manual Switch) may use string IDs.
        # Keep runtime-state key stable without forcing numeric conversion.
        try:
            runtime_move_key: int | str = int(move_id)
        except (TypeError, ValueError):
            runtime_move_key = str(move_id)

        character_key = self.get_character_key(character)
        per_character_state = self.move_runtime_state.setdefault(character_key, {})
        state = per_character_state.setdefault(
            runtime_move_key,
            {
                "revealed": False,
                "cooldown_remaining": 0,
                "cooldown_max": cooldown_max,
                "last_used_turn": None,
                "used_on_turn": None,
                "disabled": False,
                "disabled_reason": None,
                "disabled_turns_remaining": None,
                "disabled_set_on_turn": None,
            },
        )
        state["cooldown_max"] = cooldown_max
        return state

    def get_move_runtime_state(self, character: Dict[str, Any], move: Dict[str, Any]) -> Dict[str, Any]:
        """Return a copy of the runtime state for a character's move."""
        return copy.deepcopy(self.ensure_move_runtime_state(character, move))

    def reveal_move(self, character: Dict[str, Any], move: Dict[str, Any]) -> None:
        """Mark a move as revealed for stats and UI surfaces."""
        state = self.ensure_move_runtime_state(character, move)
        state["revealed"] = True

    def record_move_use(self, character: Dict[str, Any], move: Dict[str, Any]) -> None:
        """Record that a move was used this turn and start its cooldown."""
        state = self.ensure_move_runtime_state(character, move)
        state["revealed"] = True
        state["last_used_turn"] = self.turn_count
        state["used_on_turn"] = self.turn_count
        state["cooldown_remaining"] = max(0, int(state.get("cooldown_max", 0) or 0))

    def set_move_disabled(
        self,
        character: Dict[str, Any],
        move: Dict[str, Any],
        disabled: bool,
        reason: Optional[str] = None,
        turns_remaining: Optional[int] = None,
    ) -> None:
        """Set or clear runtime disabled state for a move."""
        state = self.ensure_move_runtime_state(character, move)
        state["disabled"] = bool(disabled)
        if not disabled:
            state["disabled_reason"] = None
            state["disabled_turns_remaining"] = None
            state["disabled_set_on_turn"] = None
            return

        state["disabled_reason"] = reason
        if turns_remaining is None:
            state["disabled_turns_remaining"] = None
        else:
            try:
                state["disabled_turns_remaining"] = max(0, int(turns_remaining))
            except (TypeError, ValueError):
                state["disabled_turns_remaining"] = None
        state["disabled_set_on_turn"] = self.turn_count

    def is_move_available(self, character: Dict[str, Any], move: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """Return whether a move is currently usable."""
        state = self.ensure_move_runtime_state(character, move)
        if state.get("disabled"):
            return False, state.get("disabled_reason") or "Disabled"

        cooldown_remaining = int(state.get("cooldown_remaining", 0) or 0)
        if cooldown_remaining > 0:
            return False, f"Cooldown {cooldown_remaining}"

        return True, None

    def decrement_move_runtime_state(self) -> None:
        """Advance cooldowns and temporary move disables at turn end."""
        for per_character_state in self.move_runtime_state.values():
            for state in per_character_state.values():
                cooldown_remaining = int(state.get("cooldown_remaining", 0) or 0)
                if cooldown_remaining > 0 and state.get("used_on_turn") != self.turn_count:
                    state["cooldown_remaining"] = max(0, cooldown_remaining - 1)

                disabled_turns_remaining = state.get("disabled_turns_remaining")
                if (
                    state.get("disabled")
                    and isinstance(disabled_turns_remaining, int)
                    and disabled_turns_remaining > 0
                    and state.get("disabled_set_on_turn") != self.turn_count
                ):
                    disabled_turns_remaining -= 1
                    state["disabled_turns_remaining"] = disabled_turns_remaining
                    if disabled_turns_remaining <= 0:
                        state["disabled"] = False
                        state["disabled_reason"] = None
                        state["disabled_turns_remaining"] = None
                        state["disabled_set_on_turn"] = None
    
    def advance_turn(self) -> None:
        """Increment turn counter and reset consecutive move counters."""
        self.decrement_move_runtime_state()
        self.turn_count += 1
        self.consecutive_move_count.clear()
    
    def get_aoe_override(self, character: Dict[str, Any]) -> Dict[str, Any] | None:
        """
        Check if a character has an active AOE toggle from ability effects.
        
        Args:
            character: Character dict to check
        
        Returns:
            Dict with toggle info if active:
            {
                "is_aoe": bool,         # True = enable AOE, False = disable AOE
                "turns_remaining": int  # How many turns left
            }
            OR None if no active toggle
        """
        direct_toggle = character.get("aoe_toggle")
        if isinstance(direct_toggle, dict):
            turns_remaining = direct_toggle.get("turns_remaining", -1)
            if not isinstance(turns_remaining, int):
                try:
                    turns_remaining = int(turns_remaining)
                except (TypeError, ValueError):
                    turns_remaining = -1
            if turns_remaining != 0:
                return {
                    "is_aoe": bool(direct_toggle.get("is_aoe", True)),
                    "aoe_type": str(direct_toggle.get("aoe_type", "enemies")).strip().lower() or "enemies",
                    "turns_remaining": turns_remaining,
                }

        active_effects = character.get("active_effects", [])
        
        # Check active_effects for AOE override (e.g., from ability effects)
        for effect in active_effects:
            if effect.get("type") == "aoe_toggle":
                # Check if still active
                turns_remaining = effect.get("turns_remaining", -1)
                if not isinstance(turns_remaining, int):
                    try:
                        turns_remaining = int(turns_remaining)
                    except (TypeError, ValueError):
                        turns_remaining = -1
                if turns_remaining != 0:
                    return {
                        "is_aoe": bool(effect.get("is_aoe", True)),
                        "aoe_type": str(effect.get("aoe_type", "enemies")).strip().lower() or "enemies",
                        "turns_remaining": turns_remaining,
                    }
        
        return None
    
    def snapshot_character_state(self) -> None:
        """
        Capture a deep copy of all character states at the current turn.
        Should be called at the start of each turn before any actions are taken.
        """
        states = {}
        for character in self.get_all_characters():
            states[self.get_character_key(character)] = copy.deepcopy(character)
        
        self.character_state_history.append({
            "turn": self.turn_count,
            "states": states
        })
    
    def get_character_state_from_turns_ago(self, character: Dict[str, Any], turns_ago: int) -> Dict[str, Any] | None:
        """
        Retrieve a character's state from N turns ago.
        If not enough turns have passed, returns the earliest available state.
        
        Args:
            character: Character dict to find state for
            turns_ago: How many turns back to look (1 = last turn, 2 = two turns ago, etc.)
        
        Returns:
            Deep copy of character state from that turn, or None if no history exists
        """
        if not self.character_state_history:
            return None
        
        # Find the target turn number
        target_turn = self.turn_count - turns_ago
        
        # Find the snapshot for that turn (or earliest if target_turn is before first snapshot)
        snapshot = None
        for history_entry in reversed(self.character_state_history):
            if history_entry["turn"] <= target_turn:
                snapshot = history_entry
                break
        
        # If no snapshot found even for early turns, use earliest
        if snapshot is None:
            snapshot = self.character_state_history[0]
        
        # Get character's state from that snapshot
        char_key = self.get_character_key(character)
        if char_key in snapshot["states"]:
            return copy.deepcopy(snapshot["states"][char_key])
        
        return None
    
    def decrement_active_effects(self, character: Dict[str, Any]) -> None:
        """
        Decrement turns_remaining for all active effects on a character.
        Removes expired effects (turns_remaining == 0).
        
        Args:
            character: Character dict to process
        """
        active_effects = character.get("active_effects", [])
        
        # Decrement all effects
        for effect in active_effects:
            turns_remaining = effect.get("turns_remaining")
            if turns_remaining is not None and turns_remaining > 0:
                effect["turns_remaining"] -= 1
        
        # Remove expired effects (turns_remaining == 0)
        # Keep effects with turns_remaining = None (permanent) or < 0 (infinite)
        character["active_effects"] = [
            effect for effect in active_effects
            if effect.get("turns_remaining") is None or effect.get("turns_remaining") != 0
        ]
    
    def set_just_switched_in(self, character: Dict[str, Any]) -> None:
        """
        Mark a character as having just switched in this turn.
        Used for on_switch_in trigger detection.
        
        Args:
            character: Character dict that switched in
        """
        # Use object identity so mirrored units with the same DB id are tracked independently.
        self.just_switched_in.add(id(character))
    
    def clear_just_switched_in(self) -> None:
        """
        Clear the just_switched_in set (call at end of turn).
        """
        self.just_switched_in.clear()
    
    def is_just_switched_in(self, character: Dict[str, Any]) -> bool:
        """
        Check if a character just switched in.
        
        Args:
            character: Character dict to check
        
        Returns:
            True if character switched in this turn, False otherwise
        """
        return id(character) in self.just_switched_in


def calculate_cpu_training_stats(character: dict, selected_stat: str, difficulty: str) -> dict:
    """
    Calculate CPU training opponent stats based on character, trained stat, and difficulty.
    
    Args:
        character: The player's character dict containing all stats
        selected_stat: The stat being trained (hp, initiative, mental, etc.)
        difficulty: Training difficulty (easy, medium, hard)
    
    Returns:
        Dict containing all CPU stats with difficulty buffs applied
    """
    buffs = TRAINING_DIFFICULTY_BUFFS.get(difficulty, {"other": 0, "trained": 0})
    
    # Get base stats from character
    cpu_stats = {
        "hp": character.get('hp', 100),
        "initiative": character.get('initiative', 0),
        "mental": character.get('mental', 0),
        "physical": character.get('physical', 0),
        "social": character.get('social', 0),
        "manipulation": character.get('manipulation', 0),
        "adaptability": character.get('adaptability', 0)
    }
    
    # Apply difficulty buffs: trained stat gets larger buff, others get smaller buff
    for stat in cpu_stats:
        if stat == selected_stat:
            cpu_stats[stat] += buffs["trained"]
        else:
            cpu_stats[stat] += buffs["other"]
    
    return cpu_stats


def get_support_neutral_stat(character: Dict[str, Any], stat: str, default: int = 0) -> int:
    """Resolve stat values while ignoring support-overlay fields when available."""
    for key in TRAINING_SUPPORT_NEUTRAL_STAT_KEYS.get(stat, ()):  # Prefer explicit pre-support keys.
        if key in character and character.get(key) is not None:
            try:
                return int(character.get(key, default))
            except (TypeError, ValueError):
                break

    try:
        return int(character.get(stat, default))
    except (TypeError, ValueError):
        return default


def calculate_training_gain(
    selected_stat: str,
    selected_difficulty: str,
    source_character: Dict[str, Any],
    party_member: Dict[str, Any],
) -> Dict[str, Any]:
    """Calculate training gain payload used by post-battle stat progression."""
    stat = str(selected_stat)
    difficulty = str(selected_difficulty)

    base_gain = int(TRAINING_STAT_GAINS.get(difficulty, 0) or 0)
    scaling = int(source_character.get(f"{stat}_scaling", 0) or 0)
    raw_gain = max(0, base_gain * scaling)

    # Training cap is based on trained amount over DB base stats, not total stat.
    db_base_stat = int(source_character.get(stat, 0) or 0)
    party_current_stat = int(party_member.get(stat, db_base_stat) or db_base_stat)
    current_boost = max(0, party_current_stat - db_base_stat)
    room_to_cap = max(0, 99 - current_boost)
    applied_gain = min(raw_gain, room_to_cap)
    refund = max(0, raw_gain - applied_gain)
    cap_hit = refund > 0

    scaling_cost = int(TRAINING_STAT_GAINS.get(difficulty, 0) or 0)
    current_party_scaling_points = int(
        party_member.get("scaling_points", source_character.get("scaling_points", 0)) or 0
    )

    return {
        "stat": stat,
        "stat_display": STAT_NAME_MAP.get(stat, stat.title()),
        "base_gain": base_gain,
        "scaling": scaling,
        "raw_gain": raw_gain,
        "gain": applied_gain,
        "refund": refund,
        "cap_hit": cap_hit,
        "db_base_stat": db_base_stat,
        "party_current_stat": party_current_stat,
        "new_party_stat": party_current_stat + applied_gain,
        "scaling_cost": scaling_cost,
        "current_party_scaling_points": current_party_scaling_points,
        "new_party_scaling_points": max(0, current_party_scaling_points - scaling_cost),
    }


async def select_training_cpu_action(
    *,
    battle_state: "BattleState",
    opponent: Dict[str, Any],
    cpu_moves: List[Dict[str, Any]],
    all_basic_moves: List[Dict[str, Any]],
    user_side: str = "opponent",
) -> tuple[bool, Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Select a CPU move/target for training battles and return a ready action payload."""
    cpu_available_moves = [
        move for move in cpu_moves
        if battle_state.is_move_available(opponent, move)[0]
    ]

    if cpu_available_moves:
        cpu_move = select_ai_move(cpu_available_moves, ai_actor=opponent)
    else:
        cpu_all_moves_disabled = False
        if cpu_moves:
            disabled_states = []
            for move in cpu_moves:
                move_state = battle_state.get_move_runtime_state(opponent, move)
                disabled_states.append(bool(move_state.get("disabled")))
            cpu_all_moves_disabled = bool(disabled_states) and all(disabled_states)

        if cpu_all_moves_disabled:
            cpu_move = cpu_moves[0] if cpu_moves else None
        else:
            cpu_move = next(
                (move for move in all_basic_moves if str(move.get("name", "")).strip().lower() == "struggle"),
                None,
            )

        if cpu_move is None:
            return False, "❌ No usable CPU moves available.", None, None

    cpu_target = await select_ai_target(
        attacker=opponent,
        move=cpu_move,
        battle_state=battle_state,
        user_side=user_side,
    )

    resolved_target = cpu_target if isinstance(cpu_target, dict) else opponent
    return True, None, cpu_move, resolved_target


async def apply_training_gain_and_persist(
    *,
    user_id: int,
    stat: str,
    selected_difficulty: str,
    source_character: Dict[str, Any],
    party_member: Dict[str, Any],
    party_slot: Optional[int] = None,
    fallback_character: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply training gain to a party member and persist the result to the player's party data."""
    gain_payload = calculate_training_gain(
        selected_stat=stat,
        selected_difficulty=selected_difficulty,
        source_character=source_character,
        party_member=party_member,
    )

    applied_gain = int(gain_payload.get("gain", 0) or 0)
    scaling_cost = int(gain_payload.get("scaling_cost", 0) or 0)
    db_base_stat = int(gain_payload.get("db_base_stat", 0) or 0)
    current_party_scaling_points = int(gain_payload.get("current_party_scaling_points", 0) or 0)

    # Safety guard: do not apply gain if scaling points are insufficient.
    if current_party_scaling_points < scaling_cost:
        return {
            "stat": stat,
            "stat_display": gain_payload.get("stat_display", STAT_NAME_MAP.get(stat, stat.title())),
            "base_gain": int(gain_payload.get("base_gain", 0) or 0),
            "scaling": int(gain_payload.get("scaling", 0) or 0),
            "gain": 0,
            "refund": 0,
            "cap_hit": False,
            "scaling_cost": scaling_cost,
            "insufficient_scaling": True,
        }

    party_member[stat] = int(gain_payload.get("new_party_stat", party_member.get(stat, db_base_stat)) or 0)
    party_member["scaling_points"] = int(
        gain_payload.get("new_party_scaling_points", party_member.get("scaling_points", 0)) or 0
    )

    try:
        from data_utils.fote_database import get_async_connection

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()

            if row and row[0]:
                parties_data = json.loads(row[0])
                parties_list = parties_data.get("parties", [])

                fallback_character = fallback_character or {}
                target_char_id = str(
                    party_member.get("character_id")
                    or source_character.get("id")
                    or fallback_character.get("id")
                )
                target_position = party_member.get("position")

                updated = False
                candidate_indices: List[int] = []
                if isinstance(party_slot, int) and party_slot > 0:
                    candidate_indices.append(party_slot - 1)
                candidate_indices.extend(i for i in range(len(parties_list)) if i not in candidate_indices)

                for party_index in candidate_indices:
                    if not (0 <= party_index < len(parties_list)):
                        continue

                    party = parties_list[party_index]
                    team = party.get("team", [])

                    for db_member in team:
                        member_char_id = str(db_member.get("character_id", ""))
                        same_char = member_char_id == target_char_id

                        db_position_raw = db_member.get("position")
                        try:
                            db_position = int(db_position_raw) if db_position_raw is not None else None
                        except (TypeError, ValueError):
                            db_position = db_position_raw

                        try:
                            normalized_target_position = int(target_position) if target_position is not None else None
                        except (TypeError, ValueError):
                            normalized_target_position = target_position

                        same_position = (
                            normalized_target_position is not None
                            and db_position == normalized_target_position
                        )
                        if same_char and (same_position or target_position is None):
                            current_member_stat = int(db_member.get(stat, db_base_stat) or db_base_stat)
                            db_member[stat] = current_member_stat + applied_gain
                            party_member[stat] = db_member[stat]

                            current_member_scaling_points = int(
                                db_member.get("scaling_points", current_party_scaling_points) or 0
                            )
                            db_member["scaling_points"] = max(0, current_member_scaling_points - scaling_cost)
                            party_member["scaling_points"] = db_member["scaling_points"]
                            updated = True
                            break

                    if updated:
                        party["team"] = team
                        parties_list[party_index] = party
                        break

                if updated:
                    parties_data["parties"] = parties_list
                    await conn.execute(
                        "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                        (json.dumps(parties_data, indent=2), user_id),
                    )
                    await conn.commit()
                else:
                    print(
                        f"Training stat gain not persisted: could not find member "
                        f"char_id={target_char_id}, position={target_position}, user_id={user_id}."
                    )
        finally:
            await conn.close()
    except Exception as e:
        print(f"Error updating training stat gain: {e}")

    return {
        "stat": stat,
        "stat_display": gain_payload.get("stat_display", STAT_NAME_MAP.get(stat, stat.title())),
        "base_gain": int(gain_payload.get("base_gain", 0) or 0),
        "scaling": int(gain_payload.get("scaling", 0) or 0),
        "gain": applied_gain,
        "refund": int(gain_payload.get("refund", 0) or 0),
        "cap_hit": bool(gain_payload.get("cap_hit", False)),
        "scaling_cost": scaling_cost,
    }


async def refresh_training_seed_character_and_member(
    *,
    user_id: int,
    seed_character: Dict[str, Any],
    seed_member: Dict[str, Any],
    party_slot: Optional[int] = None,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Refresh cached training seed character/member from live party and gacha sources."""
    character = copy.deepcopy(seed_character)
    member = copy.deepcopy(seed_member)

    target_char_id = str(member.get("character_id") or character.get("id", ""))
    target_position = member.get("position")

    if isinstance(party_slot, int) and party_slot > 0:
        try:
            from data_utils.fote_database import get_async_connection

            conn = await get_async_connection()
            try:
                async with conn.execute(
                    "SELECT gacha_parties FROM players WHERE player_id = ?",
                    (user_id,),
                ) as cursor:
                    row = await cursor.fetchone()

                if row and row[0]:
                    parties_data = json.loads(row[0])
                    parties_list = parties_data.get("parties", [])
                    if 0 <= (party_slot - 1) < len(parties_list):
                        party = parties_list[party_slot - 1]
                        team = party.get("team", [])
                        for db_member in team:
                            member_char_id = str(db_member.get("character_id", ""))
                            same_char = member_char_id == target_char_id
                            same_position = target_position is not None and db_member.get("position") == target_position
                            if same_char and (same_position or target_position is None):
                                member = copy.deepcopy(db_member)
                                break
            finally:
                await conn.close()
        except Exception:
            pass

    try:
        from data_utils import gacha_database as gacha_db

        all_chars = await gacha_db.get_all_characters()
        refreshed_character = next(
            (c for c in all_chars if str(c.get("id", "")) == str(target_char_id)),
            None,
        )
        if isinstance(refreshed_character, dict):
            character = refreshed_character
    except Exception:
        pass

    return character, member


async def build_training_battle_setup_payload(
    *,
    user_id: int,
    character: Dict[str, Any],
    member: Dict[str, Any],
) -> Dict[str, Any]:
    """Build move/type/ability setup payload used to initialize a training battle view."""
    from data_utils import gacha_database as gacha_db
    from data_utils.fote_database import get_character_equipped_moves

    char_id = int(character.get("id", 0) or 0)
    type_ids = await gacha_db.get_character_type_ids(char_id)
    unique_moves = await gacha_db.get_character_specific_moves(char_id)
    all_basic_moves = await gacha_db.get_basic_moves()
    moveslots = character.get("moveslots", 1)

    move_lookup_by_id = {
        move.get("id"): move
        for move in [*unique_moves, *all_basic_moves]
        if move.get("id") is not None
    }
    move_lookup_by_name = {
        move.get("name"): move
        for move in [*unique_moves, *all_basic_moves]
        if move.get("name")
    }

    equipped_move_ids: List[int] = []
    try:
        equipped_move_ids = await get_character_equipped_moves(user_id, char_id)
    except Exception:
        equipped_move_ids = []

    if not equipped_move_ids:
        for member_move in member.get("moves", []):
            if isinstance(member_move, int):
                if member_move in move_lookup_by_id:
                    equipped_move_ids.append(member_move)
                continue

            if isinstance(member_move, str):
                move_data = move_lookup_by_name.get(member_move)
                if move_data and move_data.get("id") is not None:
                    equipped_move_ids.append(move_data["id"])

    character_abilities: List[Dict[str, Any]] = []
    try:
        raw_abilities = await gacha_db.get_character_ability(char_id)
        if isinstance(raw_abilities, list):
            character_abilities = [ability for ability in raw_abilities if isinstance(ability, dict)]
    except Exception:
        character_abilities = []

    return {
        "type_ids": type_ids,
        "unique_moves": unique_moves,
        "all_basic_moves": all_basic_moves,
        "moveslots": moveslots,
        "equipped_move_ids": equipped_move_ids,
        "character_abilities": character_abilities,
    }


def build_training_battle_runtime_state(
    *,
    character: Dict[str, Any],
    member: Dict[str, Any],
    selected_stat: str,
    selected_difficulty: str,
    type_ids: List[int],
    unique_moves: List[Dict[str, Any]],
    all_basic_moves: List[Dict[str, Any]],
    moveslots: int,
    equipped_move_ids: Optional[List[int]] = None,
    character_abilities: Optional[List[Dict[str, Any]]] = None,
    user_id: Any = None,
    cpu_strategy: str = "random",
) -> Dict[str, Any]:
    """Build runtime player/opponent state and battle container for training battles."""
    move_lookup_by_id = {
        move.get("id"): move
        for move in [*unique_moves, *all_basic_moves]
        if move.get("id") is not None
    }
    player_equipped_move_ids = [
        move_id
        for move_id in (equipped_move_ids or [])
        if move_id in move_lookup_by_id
    ]
    player_moves = [
        move_lookup_by_id[move_id]
        for move_id in player_equipped_move_ids
    ]

    cpu_moves = generate_cpu_moves(
        type_ids=type_ids,
        moveslots=moveslots,
        unique_moves=unique_moves,
        all_basic_moves=all_basic_moves,
    )

    cpu_base_character = dict(character)
    for stat_name in ("hp", "initiative", "physical", "mental", "social", "manipulation", "adaptability"):
        cpu_base_character[stat_name] = get_support_neutral_stat(character, stat_name, 0 if stat_name != "hp" else 100)
        cpu_base_character[f"base_{stat_name}"] = cpu_base_character[stat_name]

    player_battle_character = dict(character)
    for stat_name in ("hp", "initiative", "physical", "mental", "social", "manipulation", "adaptability"):
        base_value = int(cpu_base_character.get(stat_name, 0 if stat_name != "hp" else 100))
        try:
            party_value = int(member.get(stat_name, base_value) or base_value)
        except (TypeError, ValueError):
            party_value = base_value
        stat_value = max(1, party_value) if stat_name == "hp" else max(0, party_value)
        player_battle_character[f"base_{stat_name}"] = stat_value
        player_battle_character[f"db_base_{stat_name}"] = base_value
        player_battle_character[stat_name] = stat_value

    try:
        member_scaling_points = int(member.get("scaling_points", character.get("scaling_points", 0)) or 0)
    except (TypeError, ValueError):
        member_scaling_points = int(character.get("scaling_points", 0) or 0)
    player_battle_character["scaling_points"] = max(0, member_scaling_points)
    player_battle_character.setdefault("max_hp", player_battle_character.get("hp", 1))
    player_battle_character["user_id"] = user_id

    cpu_stats = calculate_cpu_training_stats(cpu_base_character, selected_stat, selected_difficulty)
    opponent = {
        "name": player_battle_character.get("name", "Unknown"),
        "hp": cpu_stats["hp"],
        "max_hp": cpu_stats["hp"],
        "status": None,
        "ko": False,
        "active_slot": 1,
        "initiative": cpu_stats["initiative"],
        "physical": cpu_stats["physical"],
        "mental": cpu_stats["mental"],
        "social": cpu_stats["social"],
        "manipulation": cpu_stats["manipulation"],
        "adaptability": cpu_stats["adaptability"],
        "types": player_battle_character.get("types", ""),
        "tags": player_battle_character.get("tags", ""),
        "ai_strategy": str(cpu_strategy).strip().lower() or "random",
        "user_id": "cpu",
    }

    clean_abilities = [ability for ability in (character_abilities or []) if isinstance(ability, dict)]
    if clean_abilities:
        apply_character_abilities_to_active_effects(player_battle_character, clean_abilities)
        apply_character_abilities_to_active_effects(opponent, clean_abilities)

    battle_state = BattleState(
        battle_format="single",
        player_active=[player_battle_character],
        opponent_active=[opponent],
        player_bench=[],
        opponent_bench=[],
    )
    battle_state.set_just_switched_in(player_battle_character)
    battle_state.set_just_switched_in(opponent)

    return {
        "move_lookup_by_id": move_lookup_by_id,
        "player_equipped_move_ids": player_equipped_move_ids,
        "player_moves": player_moves,
        "cpu_moves": cpu_moves,
        "character": player_battle_character,
        "opponent": opponent,
        "battle_state": battle_state,
    }


async def bootstrap_training_turn_zero_effects(
    *,
    battle_state: "BattleState",
) -> List[str]:
    """Run initial switch/field/HP triggers and return visible log lines for turn zero."""
    log_lines: List[str] = []

    try:
        initial_switch_results: List[Dict[str, Any]] = []
        for character in battle_state.player_active + battle_state.opponent_active:
            if isinstance(character, dict):
                initial_switch_results.extend(await call_switch_in_triggers(character, battle_state))

        for entry in initial_switch_results:
            if not isinstance(entry, dict):
                continue
            message = str(entry.get("message", "")).strip()
            if message:
                log_lines.append(message)

        battle_state.clear_just_switched_in()
    except Exception:
        pass

    try:
        await call_field_triggers(battle_state)
        for character in battle_state.player_active + battle_state.opponent_active:
            if isinstance(character, dict):
                await call_hp_requirement_triggers(character, battle_state)
    except Exception:
        pass

    return log_lines


def resolve_training_battle_outcome_payload(
    *,
    turn_results: Dict[str, Any],
    current_turn: int,
    battle_log_entries: List[str],
    challenger_name: str,
    challenged_name: str,
) -> Optional[Dict[str, Any]]:
    """Resolve winner/loser names and terminal log lines from turn results for training battles."""
    outcome = turn_results.get("battle_outcome_pre_revive") if isinstance(turn_results, dict) else None
    if not isinstance(outcome, dict):
        return None

    winner_side = str(outcome.get("winner_side", "")).strip().lower()
    loser_side = str(outcome.get("loser_side", "")).strip().lower()
    winner_id = outcome.get("winner_id")
    loser_id = outcome.get("loser_id")

    def _resolve_owner_name(side: str, side_id: Any) -> str:
        normalized_side = str(side).strip().lower()
        if normalized_side == "player":
            return challenger_name or "Player"
        if normalized_side == "opponent":
            return challenged_name or "CPU"
        if isinstance(side_id, str) and side_id.strip().lower() == "cpu":
            return "CPU"
        return "CPU"

    winner_name = _resolve_owner_name(winner_side, winner_id)
    loser_name = _resolve_owner_name(loser_side, loser_id)
    is_forfeit = bool(outcome.get("is_forfeit", False))

    try:
        normalized_turn = max(1, int(current_turn))
    except (TypeError, ValueError):
        normalized_turn = 1

    lines_to_append: List[str] = []
    if is_forfeit:
        has_turn_header = any(
            isinstance(entry, str) and entry.startswith("**Turn ")
            for entry in battle_log_entries
        )
        if not has_turn_header:
            lines_to_append.append(f"**Turn {normalized_turn}**")
        lines_to_append.append(f"🏳️ **Battle Over!** {winner_name} wins! {loser_name} forfeited the battle!")
    else:
        lines_to_append.append(f"**Battle Over!** {winner_name} wins! {loser_name} is out of characters!")

    return {
        "winner_side": winner_side,
        "loser_side": loser_side,
        "winner_name": winner_name,
        "loser_name": loser_name,
        "player_won": winner_side == "player",
        "is_forfeit": is_forfeit,
        "lines_to_append": lines_to_append,
    }


def generate_cpu_moves(
    type_ids: List[int],
    moveslots: int,
    unique_moves: List[Dict[str, Any]],
    all_basic_moves: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """
    Generate CPU opponent's move list following the same rules as players.
    
    Rules:
    - One move covering each type (up to available moveslots)
    - Unique moves always take priority
    - Remaining slots filled with random basic moves
    - No duplicate moves
    
    Args:
        type_ids: List of character's type IDs
        moveslots: Number of move slots available
        unique_moves: List of character's unique moves
        all_basic_moves: List of all basic moves available
    
    Returns:
        List of move dicts selected for CPU
    """
    selected_moves = []
    selected_ids = set()
    
    # Step 1: Fill required type slots
    # For each type, try to use a unique move first, then fall back to basic moves
    for type_id in type_ids:
        if len(selected_moves) >= moveslots:
            break
        
        # Check if there's a unique move for this type
        unique_candidates = [m for m in unique_moves if m['type_id'] == type_id and m['id'] not in selected_ids]
        if unique_candidates:
            # Always use unique move if available
            move = unique_candidates[0]
            selected_moves.append(move)
            selected_ids.add(move['id'])
        else:
            # Get basic moves for this type (exclude type_id = 0)
            basic_candidates = [m for m in all_basic_moves if m['type_id'] == type_id and m['type_id'] != 0 and m['id'] not in selected_ids]
            if basic_candidates:
                # Random selection for basic moves
                move = random.choice(basic_candidates)
                selected_moves.append(move)
                selected_ids.add(move['id'])
    
    # Step 2: Fill remaining moveslots with random moves (unique moves prioritized)
    while len(selected_moves) < moveslots:
        # Check if there are unused unique moves
        unused_unique = [m for m in unique_moves if m['id'] not in selected_ids]
        if unused_unique:
            # Always use remaining unique moves
            move = unused_unique[0]
            selected_moves.append(move)
            selected_ids.add(move['id'])
        else:
            # Fill with random basic moves (exclude type_id = 0)
            unused_basic = [m for m in all_basic_moves if m['type_id'] != 0 and m['id'] not in selected_ids]
            if not unused_basic:
                # No more moves available
                break
            move = random.choice(unused_basic)
            selected_moves.append(move)
            selected_ids.add(move['id'])
    
    return selected_moves


def determine_turn_order(actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Determine turn order based on priority and initiative stats.
    
    Sort order:
    1. Priority value (highest first, from move effects)
    2. Initiative stat (highest first, tiebreaker for same priority)
    3. Random tiebreaker (if both priority and initiative are equal)
    
    Args:
        actions: List of action dicts, each containing:
            - character: Dict with character data (must have 'initiative' stat)
            - move: Dict with move data (may have 'effects' JSON string)
            - target: Target identifier
            - actor_id: Identifier for the actor (e.g., "player", "cpu")
    
    Returns:
        Same list sorted by (priority desc, initiative desc, random), with temp fields cleaned
    
    Example:
        actions = [
            {"character": player_char, "move": player_move, "target": "cpu", "actor_id": "player"},
            {"character": cpu_char, "move": cpu_move, "target": "player", "actor_id": "cpu"}
        ]
        sorted_actions = determine_turn_order(actions)
    """
    
    def _get_effective_initiative(character: Dict[str, Any]) -> float:
        """Resolve initiative after active stat_boost modifiers."""
        try:
            base_initiative = float(character.get("initiative", 0) or 0)
        except (TypeError, ValueError):
            base_initiative = 0.0

        initiative_boost = 0.0
        stat_boosts = character.get("stat_boosts", {})
        if isinstance(stat_boosts, dict):
            try:
                initiative_boost = float(stat_boosts.get("initiative", 0) or 0)
            except (TypeError, ValueError):
                initiative_boost = 0.0

        return max(0.0, base_initiative * (1.0 + initiative_boost))

    # Extract priority from move effects and add tiebreaker
    for action in actions:
        move = action.get('move', {})
        effects_json = move.get('effects', '[]')
        
        # Parse effects to find priority
        priority = 0
        try:
            effects = json.loads(effects_json)
            if isinstance(effects, list):
                for effect in effects:
                    if effect.get('type') == 'priority':
                        priority = effect.get('priority', 0)
                        break
        except (json.JSONDecodeError, TypeError):
            priority = 0
        
        action['_priority'] = priority
        action['_effective_initiative'] = _get_effective_initiative(action.get('character', {}))
        action['_tiebreaker'] = random.random()
    
    # Sort by priority (descending), then initiative (descending), then random tiebreaker
    sorted_actions = sorted(
        actions,
        key=lambda x: (
            x['_priority'],
            x['_effective_initiative'],
            x['_tiebreaker']
        ),
        reverse=True
    )
    
    # Remove temporary fields
    for action in sorted_actions:
        action.pop('_priority', None)
        action.pop('_effective_initiative', None)
        action.pop('_tiebreaker', None)
    
    return sorted_actions


def _resolve_ai_strategy(
    strategy: Optional[str] = None,
    ai_actor: Optional[Dict[str, Any]] = None,
) -> str:
    """Resolve strategy with per-call override first, then actor config, then default."""
    if isinstance(strategy, str) and strategy.strip():
        return strategy.strip().lower()

    if isinstance(ai_actor, dict):
        actor_strategy = ai_actor.get("ai_strategy")
        if isinstance(actor_strategy, str) and actor_strategy.strip():
            return actor_strategy.strip().lower()

    return "random"


def select_ai_move(
    moves: List[Dict[str, Any]],
    strategy: Optional[str] = None,
    ai_actor: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Select a move for AI/CPU to use.
    
    Args:
        moves: List of available moves for the AI
        strategy: Optional selection strategy override.
        ai_actor: Optional actor dict containing an "ai_strategy" value.
    
    Returns:
        Selected move dict
    """
    if not moves:
        raise ValueError("AI has no moves available")

    resolved_strategy = _resolve_ai_strategy(strategy=strategy, ai_actor=ai_actor)
    return select_ai_strategy(moves, strategy=resolved_strategy)


def select_ai_strategy(options: List[Any], strategy: str = "random") -> Any:
    """Select one option using a named AI strategy.

    Current supported strategies:
    - random

    Unknown strategies currently fall back to random selection.
    """
    if not options:
        raise ValueError("AI strategy selection requires at least one option")

    if strategy == "random":
        return random.choice(options)

    # TODO: Implement other shared strategies here as needed.
    # - aggressive
    # - defensive
    # - balanced
    return random.choice(options)


def _extract_primary_target_tokens(move: Dict[str, Any]) -> List[str]:
    """Extract primary target tokens from move effects, defaulting to single-target enemy."""
    effects_json = move.get("effects", "[]")
    effects_payload: Any = []

    if isinstance(effects_json, str):
        try:
            effects_payload = json.loads(effects_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            effects_payload = []
    elif isinstance(effects_json, list):
        effects_payload = effects_json

    raw_primary_targets: Any = None
    if isinstance(effects_payload, list):
        for effect_entry in effects_payload:
            if not isinstance(effect_entry, dict):
                continue
            if "targets" in effect_entry:
                raw_primary_targets = effect_entry.get("targets")
                break

    tokens: List[str] = []
    if isinstance(raw_primary_targets, list):
        for token in raw_primary_targets:
            if isinstance(token, str) and token.strip():
                tokens.append(token.strip().lower())
    elif isinstance(raw_primary_targets, str) and raw_primary_targets.strip():
        tokens.append(raw_primary_targets.strip().lower())

    normalization = {
        "user": "self",
        "ally": "allies",
        "enemy": "target",
        "opponent": "target",
    }
    normalized_tokens = [normalization.get(token, token) for token in tokens]

    if not normalized_tokens and isinstance(effects_payload, list):
        # Certain effects default to self-targeting even when `targets` is omitted.
        for effect_entry in effects_payload:
            if not isinstance(effect_entry, dict):
                continue
            effect_type = str(effect_entry.get("type", "")).strip().lower()
            if effect_type in {"stat_boost", "heal", "extra_turn"}:
                return ["self"]

    # Attack-tagged moves should not inherit self/allies targeting solely from
    # secondary utility effects (e.g., drain heal on Healing Blow).
    if normalized_tokens and _move_has_attack_tag(move):
        normalized_token_set = set(normalized_tokens)
        has_enemy_scope = bool(
            normalized_token_set & {"target", "enemies", "attacker", "all"}
        )
        if not has_enemy_scope and normalized_token_set.issubset({"self", "allies"}):
            return ["target"]

    if not normalized_tokens:
        return ["target"]

    return list(dict.fromkeys(normalized_tokens))


def _move_has_tag(move: Dict[str, Any], tag_name: str) -> bool:
    """Check if a move has the provided tag in CSV or list shape."""
    raw_tags = move.get("tags")
    normalized_tag = str(tag_name).strip().lower()

    if isinstance(raw_tags, str):
        return normalized_tag in {
            token.strip().lower()
            for token in raw_tags.split(",")
            if token and token.strip()
        }

    if isinstance(raw_tags, list):
        return any(
            isinstance(token, str) and token.strip().lower() == normalized_tag
            for token in raw_tags
        )

    return False


def _move_has_attack_tag(move: Dict[str, Any]) -> bool:
    """Convenience helper for enforcing attack-target legality rules."""
    return _move_has_tag(move, "attack")


def extract_primary_target_tokens(move: Dict[str, Any]) -> List[str]:
    """Public wrapper for resolving a move's primary targeting tokens."""
    return _extract_primary_target_tokens(move)


def move_has_tag(move: Dict[str, Any], tag_name: str) -> bool:
    """Public wrapper for checking move tags in CSV or list shape."""
    return _move_has_tag(move, tag_name)


def move_has_attack_tag(move: Dict[str, Any]) -> bool:
    """Public wrapper for checking attack-tag legality rules."""
    return _move_has_attack_tag(move)


def _resolve_ai_target_candidates(
    attacker: Dict[str, Any],
    move: Dict[str, Any],
    battle_state,
    user_side: str,
) -> List[Dict[str, Any]]:
    """Resolve and sanitize live target candidates for AI targeting."""
    target_tokens = _extract_primary_target_tokens(move)
    candidates = battle_state.get_targets(target_tokens, attacker, user_side)
    # Disallow self-targeting for attack moves or any move that targets enemies
    targets_enemies = "target" in target_tokens
    disallow_self = _move_has_attack_tag(move) or targets_enemies

    live_candidates = [
        target for target in candidates
        if (
            isinstance(target, dict)
            and target.get("hp", 0) > 0
            and not (disallow_self and target is attacker)
        )
    ]

    if live_candidates:
        return live_candidates

    # Keep fallback constrained to legal attack recipients.
    fallback_pool = battle_state.opponent_active if user_side == "player" else battle_state.player_active
    fallback_candidates = [
        target for target in fallback_pool
        if isinstance(target, dict) and target.get("hp", 0) > 0
    ]

    if fallback_candidates:
        return fallback_candidates

    # Last-resort fallback: only moves that explicitly target self can self-target.
    targets_self = "self" in target_tokens
    if targets_self and isinstance(attacker, dict) and attacker.get("hp", 0) > 0:
        return [attacker]

    return []


async def select_ai_target(
    attacker: Dict[str, Any],
    move: Dict[str, Any],
    battle_state,
    user_side: str,
    strategy: Optional[str] = None,
) -> Dict[str, Any]:
    """Select a target for AI, preferring strongest effectiveness for attack moves."""
    candidates = _resolve_ai_target_candidates(attacker, move, battle_state, user_side)
    if not candidates:
        return attacker

    resolved_strategy = _resolve_ai_strategy(strategy=strategy, ai_actor=attacker)

    # For damaging attack moves, rank targets by calculated effectiveness so
    # defender-side type overrides (e.g., Adaptation) are honored.
    if _move_has_attack_tag(move) and len(candidates) > 1:
        try:
            move_type_id = move.get("type_id")
            move_type_info = await get_type_info(int(move_type_id)) if move_type_id is not None else {}

            scored: List[tuple[Dict[str, Any], float, float]] = []
            for target in candidates:
                preview = await calculate_damage(
                    attacker=attacker,
                    defender=target,
                    move=move,
                    move_type_info=move_type_info or {},
                )
                breakdown = preview.get("breakdown", {}) if isinstance(preview, dict) else {}
                try:
                    effectiveness = float(breakdown.get("type_effectiveness_multiplier", 1.0) or 1.0)
                except (TypeError, ValueError):
                    effectiveness = 1.0
                try:
                    expected_damage = float(preview.get("damage", 0) or 0)
                except (TypeError, ValueError):
                    expected_damage = 0.0
                scored.append((target, effectiveness, expected_damage))

            if scored:
                best_eff = max(entry[1] for entry in scored)
                best_pool = [entry for entry in scored if abs(entry[1] - best_eff) < 1e-9]
                best_damage = max(entry[2] for entry in best_pool)
                best_targets = [entry[0] for entry in best_pool if abs(entry[2] - best_damage) < 1e-9]
                if best_targets:
                    return select_ai_strategy(best_targets, strategy=resolved_strategy)
        except Exception:
            pass

    return select_ai_strategy(candidates, strategy=resolved_strategy)


def process_turn_start_effects(character: Dict[str, Any], battle_state) -> None:
    """
    Process effects at the start of a turn to set dynamic flags.
    Called before action filtering to update prevents_action flags.
    
    Args:
        character: Character dict
        battle_state: Current battle state
    """
    current_turn = battle_state.turn_count
    active_effects = character.get("active_effects", [])
    
    for effect in active_effects:
        # Truant: Set prevents_action flag based on turn math
        if effect.get("type") == "truant":
            try:
                restriction = int(effect.get("restriction", 2) or 2)
            except (TypeError, ValueError):
                restriction = 2
            if restriction <= 0:
                restriction = 2

            raw_last_acted_turn = effect.get("last_acted_turn")
            if raw_last_acted_turn is None:
                # Initialize once so turn tracking persists across turns.
                last_acted_turn = current_turn - 1
                effect["last_acted_turn"] = last_acted_turn
            else:
                try:
                    # Preserve turn 0; avoid truthy fallback that forced permanent skipping.
                    last_acted_turn = int(raw_last_acted_turn)
                except (TypeError, ValueError):
                    last_acted_turn = current_turn - 1

            turns_since_action = max(0, current_turn - last_acted_turn)
            
            # Can only act when turns_since_action % restriction == 0
            if turns_since_action % restriction != 0:
                effect["prevents_action"] = True
                effect["restriction_message"] = "Truant"
            else:
                # Clear flag when character can act
                effect["prevents_action"] = False
                effect["restriction_message"] = None


def can_character_act(character: Dict[str, Any], battle_state) -> tuple[bool, Optional[str]]:
    """
    Check if a character can act this turn based on active effects and status.
    
    Status Integration:
    - Expected status_info structure:
        {
            "prevents_action": bool,      # True if status prevents action (e.g., flinch)
            "status_name": str,           # Display name of status
            ...other status fields...
        }
    
    Active Effects Integration:
    - Effects can set "prevents_action": True to block actions
    - Example use cases:
      - Truant: Flinch status prevents action
      - Other abilities: Can set prevents_action flag directly
    
    Args:
        character: Character dict
        battle_state: Current battle state
    
    Returns:
        Tuple of (can_act: bool, reason: str or None)
        If can_act is False, reason contains explanation.
    """
    if character.get("hp", 0) <= 0:
        return False, "KO"

    # Check active_status for prevents_action (e.g., flinch)
    status_info = character.get("status_info", {})
    if status_info.get("prevents_action"):
        status_name = character.get("active_status", "status")
        return False, f"{status_name.replace('_', ' ').title()}"

    # Freeze can block action each turn.
    active_status = character.get("active_status")
    if isinstance(active_status, str) and active_status.strip().lower() == "freeze":
        turn_count = getattr(battle_state, "turn_count", 1)
        if isinstance(status_info, dict):
            last_roll_turn = status_info.get("_freeze_roll_turn")
            if last_roll_turn != turn_count:
                try:
                    fail_chance = float(status_info.get("attack_fail_chance", 0.75))
                except (TypeError, ValueError):
                    fail_chance = 0.75
                fail_chance = max(0.0, min(1.0, fail_chance))
                status_info["_freeze_roll_turn"] = turn_count
                status_info["_freeze_blocked"] = random.random() < fail_chance

            if status_info.get("_freeze_blocked"):
                return False, "Freeze"
            else:
                # Character successfully acted while frozen, so freeze thaws
                status_info["_freeze_thawed"] = True
    
    # Check active_effects for prevents_action flag
    active_effects = character.get("active_effects", [])
    for effect in active_effects:
        if effect.get("prevents_action"):
            # Use custom message if available, otherwise use source
            reason = effect.get("restriction_message") or effect.get("source", "effect")
            return False, reason
    
    return True, None


def get_ability_damage_multiplier(character: Dict[str, Any]) -> float:
    """
    Get combined damage multiplier from all ability effects.
    Multiplies all damage_multiplier values from active_effects.
    
    Args:
        character: Character dict
    
    Returns:
        Combined damage multiplier (float, default 1.0)
    """
    multiplier = 1.0
    active_effects = character.get("active_effects", [])
    
    for effect in active_effects:
        # Check if effect has a damage_multiplier field
        effect_mult = effect.get("damage_multiplier", effect.get("multiplier"))
        if effect_mult is not None:
            multiplier *= effect_mult
    
    return multiplier


def update_truant_tracking(character: Dict[str, Any], battle_state) -> None:
    """
    Update truant effect tracking after character acts.
    Sets last_acted_turn to current turn.
    
    Args:
        character: Character dict
        battle_state: Current battle state
    """
    current_turn = battle_state.turn_count
    active_effects = character.get("active_effects", [])
    
    for effect in active_effects:
        if effect.get("type") == "truant":
            effect["last_acted_turn"] = current_turn


def _parse_json_effect_payload(raw_effects: Any) -> List[Dict[str, Any]]:
    """Parse effect payloads that may be JSON strings, dicts, or lists."""
    parsed: Any = raw_effects

    if isinstance(raw_effects, str):
        effect_str = raw_effects.strip()
        if not effect_str:
            return []
        try:
            parsed = json.loads(effect_str)
        except json.JSONDecodeError:
            return []

    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [entry for entry in parsed if isinstance(entry, dict)]
    return []


def build_active_effects_from_abilities(abilities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert DB ability rows into active_effects entries, preserving trigger metadata."""
    active_effects: List[Dict[str, Any]] = []

    for ability in abilities:
        if not isinstance(ability, dict):
            continue

        trigger = ability.get("trigger")
        ability_id = ability.get("id")
        ability_name = ability.get("name")
        effects = _parse_json_effect_payload(ability.get("effects", "[]"))

        for effect in effects:
            effect_entry = dict(effect)
            if "type" not in effect_entry and isinstance(effect_entry.get("effect_type"), str):
                effect_entry["type"] = effect_entry["effect_type"]
            if trigger is not None and "trigger" not in effect_entry:
                effect_entry["trigger"] = trigger
            if ability_id is not None:
                effect_entry.setdefault("source_ability_id", ability_id)
            if ability_name:
                effect_entry.setdefault("source_ability_name", ability_name)
                effect_entry.setdefault("name", ability_name)
            active_effects.append(effect_entry)

    return active_effects


def apply_character_abilities_to_active_effects(
    character: Dict[str, Any],
    abilities: List[Dict[str, Any]],
) -> None:
    """Attach parsed innate ability effects onto a character's active_effects list."""
    ability_effects = build_active_effects_from_abilities(abilities)
    if not ability_effects:
        return

    existing_effects = character.get("active_effects", [])
    if not isinstance(existing_effects, list):
        existing_effects = []

    # Keep existing non-innate effects; replace prior innate ability entries.
    existing_effects = [
        effect for effect in existing_effects
        if not (isinstance(effect, dict) and effect.get("source_ability_id") is not None)
    ]
    character["active_effects"] = [*existing_effects, *ability_effects]


def _resolve_runtime_ability_instance(effect: Dict[str, Any], battle_state) -> Optional[Any]:
    """Resolve and cache an ability class instance for an active effect entry."""
    from effects.ability_effects import AbilityFactory

    effect_type = effect.get("type") or effect.get("effect_type")
    if not effect_type or effect_type not in AbilityFactory.EFFECT_REGISTRY:
        return None

    effect_key = id(effect)
    cached_instance = getattr(battle_state, "ability_runtime_state", {}).get(effect_key)
    if cached_instance is not None:
        return cached_instance

    ability_class = AbilityFactory.EFFECT_REGISTRY[effect_type]
    ability_instance = ability_class(effect)
    battle_state.ability_runtime_state[effect_key] = ability_instance
    return ability_instance


def _iter_character_ability_instances(character: Dict[str, Any], battle_state) -> List[Any]:
    """Build ability instances from active_effects, reusing battle runtime cache."""
    active_effects = character.get("active_effects", [])
    if not isinstance(active_effects, list):
        return []
    
    resolved_instances: List[Any] = []
    for effect in active_effects:
        if not isinstance(effect, dict):
            continue

        # Only innate ability entries should be executed as abilities.
        if effect.get("source_ability_id") is None and "trigger" not in effect:
            continue

        effect_type = effect.get("type") or effect.get("effect_type")
        ability_instance = _resolve_runtime_ability_instance(effect, battle_state)
        if ability_instance is not None:
            resolved_instances.append(ability_instance)
    
    return resolved_instances

async def call_ability_trigger(
    trigger_name: str,
    ability_instance: "BaseAbility",
    character: Dict[str, Any],
    battle_state,
    **kwargs
) -> Optional[Dict[str, Any]]:
    """
    Call an ability trigger with error handling.
    
    Returns a structured dict if the ability applied an effect or triggered, otherwise None.
    """
    ability_name = ability_instance.data.get("name", "Unknown")
    character_name = character.get("name", "Unknown")
    try:
        should_trigger_method = getattr(ability_instance, "should_trigger", None)
        if should_trigger_method and callable(should_trigger_method):
            should_trigger = should_trigger_method(trigger_name, character, battle_state, **kwargs)
        else:
            should_trigger = True

        if should_trigger:
            apply_method = getattr(ability_instance, "apply", None)
            if apply_method and callable(apply_method):
                apply_result = None
                is_async = inspect.iscoroutinefunction(apply_method)
                if kwargs:
                    result = apply_method(character, battle_state, **kwargs)
                else:
                    result = apply_method(character, battle_state)

                if is_async or inspect.iscoroutine(result):
                    apply_result = await result
                else:
                    apply_result = result

                result_dict = {
                    "type": "ability_trigger",
                    "triggered": True,
                    "ability_name": ability_name,
                    "trigger_type": trigger_name,
                    "character_name": character_name,
                    "message": f"{character_name}'s **{ability_name}** activated!",
                }

                if isinstance(apply_result, dict):
                    if apply_result.get("suppress_log"):
                        return None
                    result_dict["effect_result"] = apply_result
                    if "message" in apply_result and apply_result.get("message"):
                        result_dict["message"] = apply_result["message"]

                return result_dict
    except Exception:
        # Swallow errors silently per project preference (no logging)
        pass

    return None


async def call_field_triggers(battle_state) -> List[Dict[str, Any]]:
    """
    Call on_field triggers for all active characters (once per turn).
    Checks active_effects for any ability effects and calls their on_field triggers.
    Only logs entry flavor messages for characters that just switched in.
    
    Args:
        battle_state: Current battle state
    """    
    results: List[Dict[str, Any]] = []
    for character in [*getattr(battle_state, "player_active", []), *getattr(battle_state, "opponent_active", [])]:
        just_switched = battle_state.is_just_switched_in(character)
        for ability_instance in _iter_character_ability_instances(character, battle_state):
            result = await call_ability_trigger("on_field", ability_instance, character, battle_state, context={"just_switched_in": just_switched})
            if result is not None:
                # Suppress entry flavor messages on on_field triggers unless the character just switched in
                if not just_switched and result.get("trigger_type") == "on_field":
                    ability_name = str(result.get("ability_name", "")).strip().lower()
                    if ability_name in {"overwhelming presence", "ice queen", "team-up", "oni mode"}:
                        continue

                    character_name = str(character.get("name") or "Unknown")
                    result_message = str(result.get("message") or "").strip()
                    get_entry_flavor = getattr(ability_instance, "get_entry_flavor_message", None)
                    if callable(get_entry_flavor):
                        try:
                            entry_flavor = str(get_entry_flavor(character_name, character) or "").strip()
                        except Exception:
                            entry_flavor = ""
                        if entry_flavor and result_message == entry_flavor:
                            continue
                results.append(result)
    return results


async def call_switch_in_triggers(character: Dict[str, Any], battle_state) -> List[Dict[str, Any]]:
    """
    Call on_switch_in triggers when a character enters the field.
    Checks active_effects for any ability effects and calls their on_switch_in triggers.
    
    Args:
        character: Character that switched in
        battle_state: Current battle state
    """
    if not battle_state.is_just_switched_in(character):
        return []

    # If character dicts are reused across battles, clear stale entry-flavor dedup state.
    battle_key = getattr(battle_state, "entry_flavor_battle_key", id(battle_state))
    if character.get("_entry_flavor_battle_key") != battle_key:
        character["_entry_flavor_battle_key"] = battle_key
        character.pop("_entry_flavor_logged", None)

    # Remove effects that are configured to expire on switch events.
    active_effects = character.get("active_effects", [])
    character["active_effects"] = [
        effect for effect in active_effects
        if not effect.get("remove_on_switch")
    ]

    # Remove only buffs that expire on switch; keep persistent tracked buffs.
    active_buffs = character.get("active_buffs", [])
    if isinstance(active_buffs, list):
        filtered_buffs = [
            buff for buff in active_buffs
            if isinstance(buff, dict) and not buff.get("remove_on_switch")
        ]
        if len(filtered_buffs) != len(active_buffs):
            character["active_buffs"] = filtered_buffs
            _rebuild_stat_boosts_from_active_buffs(character)
    else:
        character.pop("active_buffs", None)
        character.pop("stat_boosts", None)
        
    ability_instances = _iter_character_ability_instances(character, battle_state)
    # Build one-time entry flavor messages for innate abilities
    def _resolve_ability_entry_key(ability_instance: Any) -> Optional[str]:
        data = ability_instance.data if hasattr(ability_instance, "data") else {}
        ability_id = data.get("source_ability_id")
        if ability_id is not None:
            return f"id:{ability_id}"
        ability_name = str(data.get("source_ability_name", data.get("name", ""))).strip()
        if ability_name:
            return f"name:{ability_name.lower()}"
        return None

    def _build_entry_flavor_results(character: Dict[str, Any], ability_instances: List[Any]) -> List[Dict[str, Any]]:
        raw_logged = character.get("_entry_flavor_logged", [])
        if isinstance(raw_logged, list):
            logged_keys = {str(item) for item in raw_logged}
        else:
            logged_keys = set()

        seen_this_call: set[str] = set()
        results: List[Dict[str, Any]] = []
        character_name = character.get("name", "Unknown")

        for ability_instance in ability_instances:
            ability_key = _resolve_ability_entry_key(ability_instance)
            if not ability_key:
                continue

            repeat_each_switch = False
            repeat_method = getattr(ability_instance, "should_repeat_entry_flavor_on_switch", None)
            if callable(repeat_method):
                try:
                    repeat_each_switch = bool(repeat_method())
                except Exception:
                    repeat_each_switch = False

            if ability_key in seen_this_call:
                continue
            if (not repeat_each_switch) and ability_key in logged_keys:
                continue
            flavor_method = getattr(ability_instance, "get_entry_flavor_message", None)
            entry_message = ""
            if callable(flavor_method):
                try:
                    resolved_message = flavor_method(character_name, character=character)
                    if isinstance(resolved_message, str):
                        entry_message = resolved_message.strip()
                except Exception:
                    entry_message = ""

            if not entry_message:
                continue

            seen_this_call.add(ability_key)
            if not repeat_each_switch:
                logged_keys.add(ability_key)
            results.append({
                "type": "ability_flavor",
                "triggered": True,
                "message": entry_message,
            })

        character["_entry_flavor_logged"] = sorted(logged_keys)
        return results

    results: List[Dict[str, Any]] = _build_entry_flavor_results(character, ability_instances)

    for ability_instance in ability_instances:
        result = await call_ability_trigger(
            "on_switch_in",
            ability_instance,
            character,
            battle_state,
            just_switched_in=True,
        )
        if result is not None:
            results.append(result)
    return results

def _get_character_side(character: Dict[str, Any], battle_state) -> Optional[str]:
    """Return 'player' or 'opponent' for a character currently active in battle."""
    if any(isinstance(active_char, dict) and active_char is character for active_char in getattr(battle_state, "player_active", [])):
        return "player"
    if any(isinstance(active_char, dict) and active_char is character for active_char in getattr(battle_state, "opponent_active", [])):
        return "opponent"
    return None


def _resolve_action_targets(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    parsed_effects: List[Any],
    battle_state,
    user_side: str,
) -> List[Dict[str, Any]]:
    """Resolve targets for this action, honoring explicit move targeting and aoe effects."""
    default_targets = [defender] if isinstance(defender, dict) else []

    target_tokens = extract_primary_target_tokens(move) if isinstance(move, dict) else ["target"]
    if not isinstance(target_tokens, list):
        target_tokens = ["target"]

    aoe_effect = next((effect for effect in parsed_effects if getattr(effect, "type", None) == "aoe"), None)
    if aoe_effect is None:
        aoe_override = battle_state.get_aoe_override(attacker)
        if not isinstance(aoe_override, dict) or not aoe_override.get("is_aoe", False):
            # In runtime battle execution, explicit selected defender should be honored
            # for single-target moves in doubles.
            normalized_tokens = {
                str(token).strip().lower()
                for token in target_tokens
                if isinstance(token, str)
            }
            is_single_target = normalized_tokens == {"target"} or (
                "target" in normalized_tokens
                and not (normalized_tokens & {"all", "allies", "enemies", "self"})
            )
            if is_single_target and isinstance(defender, dict):
                return [defender]

            resolved_targets = battle_state.get_targets(target_tokens, attacker, user_side)
            if not isinstance(resolved_targets, list) or not resolved_targets:
                return default_targets
            return [target for target in resolved_targets if isinstance(target, dict)]

        aoe_type = str(aoe_override.get("aoe_type", "enemies")).strip().lower()
        if aoe_type == "all":
            target_tokens = ["all"]
        else:
            target_tokens = ["enemies"]

        resolved_targets = battle_state.get_targets(target_tokens, attacker, user_side)
        if not isinstance(resolved_targets, list) or not resolved_targets:
            return default_targets

        return [target for target in resolved_targets if isinstance(target, dict)]

    target_tokens = getattr(aoe_effect, "targets", ["target"])
    if not isinstance(target_tokens, list):
        target_tokens = ["target"]

    resolved_targets = battle_state.get_targets(target_tokens, attacker, user_side)
    if not isinstance(resolved_targets, list) or not resolved_targets:
        return default_targets

    return [target for target in resolved_targets if isinstance(target, dict)]


def _get_active_opponents(attacker: Dict[str, Any], battle_state) -> List[Dict[str, Any]]:
    """Return active opposing characters for a given attacker."""
    side = _get_character_side(attacker, battle_state)
    if side == "player":
        pool = battle_state.opponent_active
    elif side == "opponent":
        pool = battle_state.player_active
    else:
        pool = []

    return [target for target in pool if isinstance(target, dict) and target.get("hp", 0) > 0]


def _apply_action_status_modifiers(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    battle_state,
    available_moves: Optional[List[Dict[str, Any]]] = None,
) -> tuple[Dict[str, Any], Dict[str, Any], bool, Optional[str], List[str]]:
    """Apply action-time status behavior (confusion outcomes, charm fail)."""
    status_messages: List[str] = []
    forced_fail = False
    fail_reason: Optional[str] = None
    adjusted_defender = defender
    adjusted_move = move

    active_status_raw = attacker.get("active_status")
    active_status = str(active_status_raw).strip().lower() if isinstance(active_status_raw, str) else ""
    raw_status_info = attacker.get("status_info")
    status_info: Dict[str, Any] = raw_status_info if isinstance(raw_status_info, dict) else {}

    # Confusion: exactly one 25% outcome per action.
    if active_status == "confusion":
        outcome = random.randint(0, 3)

        # 1) Hit yourself for 1/10 max HP and lose the action.
        if outcome == 0:
            try:
                max_hp = int(attacker.get("max_hp", attacker.get("hp", 1)) or 1)
            except (TypeError, ValueError):
                max_hp = 1
            max_hp = max(1, max_hp)
            self_damage = max(1, int(max_hp / 10))
            attacker["hp"] = max(0, int(attacker.get("hp", 0) or 0) - self_damage)

            forced_fail = True
            fail_reason = "confusion_self_hit"
            status_messages.append(
                f"{attacker.get('name', 'Attacker')} is confused and hurt themselves for {self_damage} HP!"
            )

        # 2) Use a random attacking move on a random opponent.
        elif outcome == 1:
            opponents = _get_active_opponents(attacker, battle_state)
            candidate_moves: List[Dict[str, Any]] = []
            for candidate in (available_moves or []):
                if not isinstance(candidate, dict):
                    continue
                try:
                    candidate_power = float(candidate.get("power", 0) or 0)
                except (TypeError, ValueError):
                    candidate_power = 0.0
                if candidate_power <= 0:
                    continue
                if not battle_state.is_move_available(attacker, candidate)[0]:
                    continue
                candidate_moves.append(candidate)

            if opponents and candidate_moves:
                adjusted_defender = random.choice(opponents)
                adjusted_move = random.choice(candidate_moves)
                status_messages.append(
                    f"{attacker.get('name', 'Attacker')} is confused and used a random move on a random opponent!"
                )

        # 3) Nothing happens (action proceeds normally).
        elif outcome == 2:
            pass

        # 4) Shake off confusion (action proceeds normally).
        else:
            _clear_character_status(attacker)
            status_messages.append(
                f"{attacker.get('name', 'Attacker')} shook off their confusion!"
            )

    # Charm: 30% chance to fail when attacking the charmer.
    if active_status == "charm" and isinstance(adjusted_defender, dict):
        charmer_id = status_info.get("charmer_id") or status_info.get("source_id")
        defender_key = _character_action_key(adjusted_defender)
        defender_id = adjusted_defender.get("id", id(adjusted_defender))
        if charmer_id is not None and (defender_id == charmer_id or defender_key == str(charmer_id)):
            try:
                fail_chance = float(status_info.get("charmer_fail_chance", 0.3))
            except (TypeError, ValueError):
                fail_chance = 0.3

            fail_chance = max(0.0, min(1.0, fail_chance))
            if random.random() < fail_chance:
                forced_fail = True
                fail_reason = "Charmed"
                charmer_name = adjusted_defender.get("name", "the charmer")
                status_messages.append(
                    f"{attacker.get('name', 'Attacker')} was charmed by {charmer_name} and could not act!"
                )

    return adjusted_defender, adjusted_move, forced_fail, fail_reason, status_messages


def _extract_bypass_types(parsed_effects: List[Any]) -> set[str]:
    """Extract active bypass flags from parsed move effects."""
    bypass_types: set[str] = set()
    for effect in parsed_effects:
        if getattr(effect, "type", None) != "bypass":
            continue
        raw_bypass = getattr(effect, "bypass_type", None)
        if isinstance(raw_bypass, str):
            bypass_types.add(raw_bypass)
        elif isinstance(raw_bypass, list):
            for entry in raw_bypass:
                if isinstance(entry, str):
                    bypass_types.add(entry)
    return bypass_types


def _move_has_never_miss_effect(move: Dict[str, Any]) -> bool:
    """Return True when the move itself grants guaranteed hit resolution."""
    effects_json = move.get("effects", "[]")
    try:
        effects = json.loads(effects_json)
    except Exception:
        return False

    if not isinstance(effects, list):
        return False

    return any(isinstance(effect, dict) and effect.get("type") == "never_miss" for effect in effects)


def _apply_protection_to_damage(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    damage: int,
    bypass_types: set[str],
) -> tuple[int, bool, Optional[str]]:
    """Apply defender protection state to an incoming damage number."""
    if damage <= 0:
        return 0, False, None

    ignore_protection = "protection" in bypass_types
    has_move_never_miss = _move_has_never_miss_effect(move)
    has_attacker_never_miss = any(
        isinstance(effect, dict) and effect.get("type") == "never_miss"
        for effect in attacker.get("active_effects", [])
    )

    guard_info = defender.get("protect_guard")
    if not ignore_protection and isinstance(guard_info, dict):
        guard_source = str(guard_info.get("source_move_name", "") or "").strip().lower()
        if guard_source == "plead" and (has_move_never_miss or has_attacker_never_miss):
            pass
        elif int(guard_info.get("duration", 0)) > 0:
            return 0, True, "guard"

    reduction_info = defender.get("protect_damage_reduction")
    if not ignore_protection and isinstance(reduction_info, dict):
        if int(reduction_info.get("duration", 0)) > 0:
            try:
                percent = float(reduction_info.get("percent", 0))
            except (TypeError, ValueError):
                percent = 0.0
            if abs(percent) <= 1.0:
                percent *= 100.0
            percent = max(0.0, min(100.0, percent))
            reduced = int(damage * (1.0 - (percent / 100.0)))
            return max(0, reduced), False, "damage_reduction"

    return max(0, damage), False, None


def _resolve_character_side(character: Dict[str, Any], battle_state) -> str:
    """Resolve runtime side ownership for a character."""
    if any(isinstance(active_char, dict) and active_char is character for active_char in getattr(battle_state, "player_active", [])):
        return "player"
    if any(isinstance(active_char, dict) and active_char is character for active_char in getattr(battle_state, "opponent_active", [])):
        return "opponent"
    return "player"


def _has_active_protection_state(character: Dict[str, Any]) -> bool:
    """Return True when a character currently has any active protect-family state."""
    if not isinstance(character, dict):
        return False

    for key in ("protect_guard", "protect_damage_reduction", "protect_redirection"):
        state = character.get(key)
        if not isinstance(state, dict):
            continue
        try:
            duration = int(state.get("duration", 0) or 0)
        except (TypeError, ValueError):
            duration = 0
        if duration > 0:
            return True

    return False


def _side_has_active_protection_state(battle_state, side: str) -> bool:
    """Return True when any active ally on the side has a protect-family state."""
    side_key = str(side or "player").strip().lower()
    if side_key == "opponent":
        roster = getattr(battle_state, "opponent_active", [])
    else:
        roster = getattr(battle_state, "player_active", [])

    return any(_has_active_protection_state(character) for character in roster if isinstance(character, dict))


def _normalize_guard_on_fail_effects(raw_on_fail: Any) -> List[Dict[str, Any]]:
    """Normalize guard on-fail payload to effect dicts targeting the attacker runtime user."""
    if isinstance(raw_on_fail, dict):
        effect_entries = [dict(raw_on_fail)]
    elif isinstance(raw_on_fail, list):
        effect_entries = [dict(entry) for entry in raw_on_fail if isinstance(entry, dict)]
    else:
        return []

    normalized: List[Dict[str, Any]] = []
    for effect in effect_entries:
        target_tokens = effect.get("targets")
        if isinstance(target_tokens, list):
            updated_tokens = []
            for token in target_tokens:
                token_text = str(token).strip().lower()
                updated_tokens.append("self" if token_text == "attacker" else token)
            effect["targets"] = updated_tokens
        elif isinstance(target_tokens, str):
            token_text = target_tokens.strip().lower()
            if token_text == "attacker":
                effect["targets"] = ["self"]
        normalized.append(effect)

    return normalized


async def _apply_guard_on_fail_effects(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    guard_info: Dict[str, Any],
    battle_state,
    move: Dict[str, Any],
    move_type_info: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Apply guard retaliation effects to the attacker that made contact with guard."""
    on_fail_effects = _normalize_guard_on_fail_effects(guard_info.get("on_fail"))
    if not on_fail_effects:
        return []

    attacker_side = _resolve_character_side(attacker, battle_state)
    attacker_id = attacker.get("id") if isinstance(attacker, dict) else None
    defender_id = defender.get("id") if isinstance(defender, dict) else None
    is_same_combatant = False
    if attacker_id is not None and defender_id is not None:
        is_same_combatant = attacker_id == defender_id
    else:
        is_same_combatant = attacker is defender

    # Only suppress self-origin interactions; ally-origin interactions should proc on_fail.
    if is_same_combatant:
        return []

    parsed_effects = EffectFactory.parse(json.dumps(on_fail_effects))
    results: List[Dict[str, Any]] = []
    defender_name = defender.get("name", "Defender") if isinstance(defender, dict) else "Defender"
    attacker_name = attacker.get("name", "Attacker") if isinstance(attacker, dict) else "Attacker"
    source_move_name = str(guard_info.get("source_move_name", "Plead") or "Plead")

    for effect in parsed_effects:
        try:
            effect_result = await effect.apply(
                attacker,
                battle_state,
                {
                    "user_side": attacker_side,
                    "target": attacker,
                    "attacker": attacker,
                    "defender": defender,
                    "move": move,
                    "move_type_info": move_type_info or {},
                },
            )
        except Exception:
            continue

        if isinstance(effect_result, dict):
            if str(effect_result.get("type", "")).strip().lower() == "recoil":
                recoil_results = effect_result.get("results")
                if isinstance(recoil_results, list):
                    custom_lines: List[str] = []
                    for recoil_entry in recoil_results:
                        if not isinstance(recoil_entry, dict):
                            continue
                        try:
                            recoil_amount = int(recoil_entry.get("amount", 0) or 0)
                        except (TypeError, ValueError):
                            recoil_amount = 0
                        custom_line = f"{defender_name}'s {source_move_name} did {recoil_amount} damage to {attacker_name}!"
                        recoil_entry["message"] = custom_line
                        custom_lines.append(custom_line)
                    if custom_lines:
                        effect_result["message"] = " ".join(custom_lines)
            results.append(effect_result)

    return results


def _decrement_protection_states(battle_state) -> None:
    """Tick temporary protect states and remove expired entries."""
    for character in battle_state.get_all_characters():
        guard_info = character.get("protect_guard")
        if isinstance(guard_info, dict):
            try:
                guard_info["duration"] = int(guard_info.get("duration", 0)) - 1
            except (TypeError, ValueError):
                guard_info["duration"] = -1
            if guard_info.get("duration", 0) <= 0:
                character.pop("protect_guard", None)

        reduction_info = character.get("protect_damage_reduction")
        if isinstance(reduction_info, dict):
            try:
                reduction_info["duration"] = int(reduction_info.get("duration", 0)) - 1
            except (TypeError, ValueError):
                reduction_info["duration"] = -1
            if reduction_info.get("duration", 0) <= 0:
                character.pop("protect_damage_reduction", None)

        redirect_info = character.get("protect_redirection")
        if isinstance(redirect_info, dict):
            try:
                redirect_info["duration"] = int(redirect_info.get("duration", 0)) - 1
            except (TypeError, ValueError):
                redirect_info["duration"] = -1
            if redirect_info.get("duration", 0) <= 0:
                character.pop("protect_redirection", None)


def _rebuild_stat_boosts_from_active_buffs(character: Dict[str, Any]) -> None:
    """Recompute aggregate stat_boosts from active_buffs entries."""
    active_buffs = character.get("active_buffs", [])
    if not isinstance(active_buffs, list):
        return

    totals: Dict[str, float] = {}
    for buff in active_buffs:
        if not isinstance(buff, dict):
            continue
        stat_changes = buff.get("stat_changes", {})
        if not isinstance(stat_changes, dict):
            continue
        for stat, amount in stat_changes.items():
            try:
                amount_value = float(amount)
            except (TypeError, ValueError):
                continue
            totals[stat] = totals.get(stat, 0.0) + amount_value

    if totals:
        character["stat_boosts"] = totals
    else:
        character.pop("stat_boosts", None)


def _decrement_active_buffs(battle_state) -> None:
    """Tick active buffs each turn and remove expired entries."""
    for character in battle_state.get_all_characters():
        active_buffs = character.get("active_buffs", [])
        if not isinstance(active_buffs, list) or not active_buffs:
            continue

        updated_buffs: List[Dict[str, Any]] = []
        changed = False

        for buff in active_buffs:
            if not isinstance(buff, dict):
                changed = True
                continue

            if bool(buff.get("remove_when_source_leaves")):
                source_still_active = False
                source_runtime_id = buff.get("source_runtime_id")
                if isinstance(source_runtime_id, int):
                    source_still_active = any(
                        isinstance(active_char, dict) and id(active_char) == source_runtime_id
                        for active_char in (battle_state.player_active + battle_state.opponent_active)
                    )
                else:
                    source_character_id = buff.get("source_character_id")
                    if source_character_id is not None:
                        source_still_active = _is_character_active_by_id(battle_state, source_character_id)

                if not source_still_active:
                    changed = True
                    continue

            turns_remaining = buff.get("turns_remaining", -1)
            if not isinstance(turns_remaining, int):
                try:
                    turns_remaining = int(turns_remaining)
                except (TypeError, ValueError):
                    turns_remaining = -1

            if turns_remaining >= 0:
                turns_remaining -= 1
                buff["turns_remaining"] = turns_remaining
                if turns_remaining < 0:
                    changed = True
                    continue

            updated_buffs.append(buff)

        if changed or len(updated_buffs) != len(active_buffs):
            character["active_buffs"] = updated_buffs
            _rebuild_stat_boosts_from_active_buffs(character)

def _reset_character_on_defeat(character: Dict[str, Any]) -> None:
    """Clear transient combat state that should not persist through defeat."""
    # Reset all move-based stat buffs.
    character.pop("active_buffs", None)
    character.pop("stat_boosts", None)

    # Reset status containers.
    character.pop("statuses", None)
    character["active_status"] = None
    if isinstance(character.get("status_info"), dict):
        character["status_info"] = {}


def _clear_character_status(character: Dict[str, Any]) -> None:
    """Remove the current major status from a character."""
    character["active_status"] = None
    if "status" in character:
        character["status"] = None
    character["status_info"] = {}
    character["statuses"] = []


def _normalize_status_name(raw_status: Any) -> Optional[str]:
    """Normalize status aliases to StatusFactory keys."""
    if not isinstance(raw_status, str):
        return None

    status_name = raw_status.strip().lower()
    alias_map = {
        "confused": "confusion",
        "trapped": "trap",
        "flinched": "flinch",
    }
    return alias_map.get(status_name, status_name)


def _format_cleared_status_label(status_name: str) -> str:
    """Return a player-facing adjective label for a cleared status."""
    label_map = {
        "trap": "Trapped",
        "burn": "Burned",
        "charm": "Charmed",
        "poison": "Poisoned",
        "toxic": "Toxic Poisoned",
        "freeze": "Frozen",
        "confusion": "Confused",
        "flinch": "Flinched",
        "stun": "Stunned",
        "sleep": "Asleep",
    }
    normalized = _normalize_status_name(status_name) or str(status_name).strip().lower()
    if normalized in label_map:
        return label_map[normalized]

    fallback = str(normalized).replace("_", " ").strip().title()
    return fallback if fallback else "Affected"


def _is_character_active_by_id(battle_state, character_id: Any) -> bool:
    """Check whether a character id is currently active in battle."""
    for character in battle_state.player_active + battle_state.opponent_active:
        if not isinstance(character, dict):
            continue
        if character.get("id", id(character)) == character_id:
            return True
        if _character_action_key(character) == str(character_id):
            return True
    return False


def _build_status_instance(status_info: Dict[str, Any]) -> tuple[Optional[str], Any]:
    """Create a status object from stored status_info data."""
    status_name = _normalize_status_name(status_info.get("status"))
    if not status_name:
        return None, None

    duration_raw = status_info.get("duration", -1)
    try:
        duration = int(duration_raw)
    except (TypeError, ValueError):
        duration = -1

    try:
        if status_name == "trap":
            trap_obj = status_effects.TrapStatus(duration=duration, setter_id=status_info.get("setter_id"))
            return status_name, trap_obj

        status_obj = status_effects.StatusFactory.create(status_name, duration=duration)
        if status_name == "toxic" and isinstance(status_obj, status_effects.ToxicStatus):
            poison_counter_raw = status_info.get("poison_counter")
            if poison_counter_raw is not None:
                try:
                    status_obj.poison_counter = max(1, int(poison_counter_raw))
                except (TypeError, ValueError):
                    status_obj.poison_counter = 1
        return status_name, status_obj
    except Exception:
        return status_name, None


async def _process_turn_start_status_effects(battle_state) -> List[Dict[str, Any]]:
    """Apply start-of-turn status effects to active characters."""
    results: List[Dict[str, Any]] = []
    processed_ids: set[str] = set()

    try:
        current_turn = int(getattr(battle_state, "turn_count", 0) or 0)
    except (TypeError, ValueError):
        current_turn = 0

    for character in battle_state.player_active + battle_state.opponent_active:
        if not isinstance(character, dict):
            continue

        # Process per runtime instance, not per DB id (mirror doubles can share ids).
        char_key = str(id(character))
        if char_key in processed_ids:
            continue
        processed_ids.add(char_key)

        if character.get("hp", 0) <= 0:
            continue

        status_info = character.get("status_info")
        if not isinstance(status_info, dict):
            active_status = character.get("active_status")
            normalized = _normalize_status_name(active_status)
            if not normalized:
                continue
            status_info = {"status": normalized, "duration": -1}

        try:
            starting_duration = int(status_info.get("duration", -1))
        except (TypeError, ValueError):
            starting_duration = -1

        status_name, status_obj = _build_status_instance(status_info)
        if not status_name or status_obj is None:
            continue

        # DOT statuses can be resolved once at apply-time in the same turn.
        # Skip duplicate same-turn processing in the end-of-turn status pass.
        if status_name in {"burn", "poison", "toxic"}:
            try:
                dot_applied_turn = int(status_info.get("_dot_applied_turn", 0) or 0)
            except (TypeError, ValueError):
                dot_applied_turn = 0
            if current_turn > 0 and dot_applied_turn == current_turn:
                status_info.pop("_dot_applied_turn", None)
                character["status_info"] = status_info
                continue

        # Status durations are decremented during end-of-turn cleanup.
        if status_name == "flinch":
            continue

        if isinstance(status_obj, status_effects.TrapStatus):
            setter_id = status_info.get("setter_id")
            setter_active = _is_character_active_by_id(battle_state, setter_id) if setter_id is not None else None
            turn_result = status_obj.on_turn_start(character, setter_active=setter_active)
        elif isinstance(status_obj, status_effects.CharmStatus):
            turn_result = status_obj.on_turn_start(character, status_info=status_info)
        else:
            turn_result = status_obj.on_turn_start(character)

        if not isinstance(turn_result, dict):
            turn_result = {"status": status_name, "damage": 0}

        damage = int(max(0, turn_result.get("damage", 0) or 0))
        if damage > 0:
            character["hp"] = max(0, character.get("hp", 0) - damage)

        status_info["status"] = status_name
        resolved_duration = getattr(status_obj, "duration", starting_duration)
        # Keep turn-start processing side effects, but move duration countdown to end-of-turn.
        if starting_duration > 0 and resolved_duration == starting_duration - 1:
            resolved_duration = starting_duration
        status_info["duration"] = resolved_duration
        if isinstance(status_obj, status_effects.ToxicStatus):
            status_info["poison_counter"] = status_obj.poison_counter

        expired = bool(getattr(status_obj, "is_expired", lambda: False)())
        if expired:
            _clear_character_status(character)
        else:
            character["active_status"] = status_name
            character["status_info"] = status_info
            character["statuses"] = [dict(status_info)]

        status_message = turn_result.get("message")
        if not status_message and damage > 0:
            status_message = f"{character.get('name', 'Target')} took {damage} damage from {status_name}."
        if expired and not status_message:
            cleared_label = _format_cleared_status_label(status_name)
            status_message = f"{character.get('name', 'Target')} is no {cleared_label}!"

        results.append(
            {
                "type": "status_turn",
                "triggered": True,
                "target_id": _character_action_key(character),
                "target_name": character.get("name", "Target"),
                "status": status_name,
                "damage": damage,
                "expired": expired,
                "ko": character.get("hp", 0) <= 0,
                "message": status_message,
            }
        )

        if character.get("hp", 0) <= 0:
            await call_defeat_triggers(character, battle_state)
            _reset_character_on_defeat(character)

    return results


async def _process_newly_inflicted_dot_statuses(battle_state) -> List[Dict[str, Any]]:
    """Apply same-turn DOT for statuses inflicted during the current turn."""
    results: List[Dict[str, Any]] = []
    processed_ids: set[str] = set()

    try:
        current_turn = int(getattr(battle_state, "turn_count", 0) or 0)
    except (TypeError, ValueError):
        current_turn = 0

    if current_turn <= 0:
        return results

    dot_statuses = {"burn", "poison", "toxic"}

    for character in battle_state.player_active + battle_state.opponent_active:
        if not isinstance(character, dict):
            continue

        # Process per runtime instance, not per DB id (mirror doubles can share ids).
        char_key = str(id(character))
        if char_key in processed_ids:
            continue
        processed_ids.add(char_key)

        if character.get("hp", 0) <= 0:
            continue

        status_info = character.get("status_info")
        if not isinstance(status_info, dict):
            continue

        status_name = _normalize_status_name(status_info.get("status"))
        if not status_name or status_name not in dot_statuses:
            continue

        try:
            inflicted_turn = int(status_info.get("inflicted_turn", 0) or 0)
        except (TypeError, ValueError):
            inflicted_turn = 0

        if inflicted_turn != current_turn:
            continue

        try:
            starting_duration = int(status_info.get("duration", -1))
        except (TypeError, ValueError):
            starting_duration = -1

        resolved_status_name, status_obj = _build_status_instance(status_info)
        if not resolved_status_name or status_obj is None:
            continue

        turn_result = status_obj.on_turn_start(character)
        if not isinstance(turn_result, dict):
            turn_result = {"status": resolved_status_name, "damage": 0}

        damage = int(max(0, turn_result.get("damage", 0) or 0))
        if damage > 0:
            character["hp"] = max(0, character.get("hp", 0) - damage)

        status_info["status"] = resolved_status_name
        resolved_duration = getattr(status_obj, "duration", starting_duration)
        # Duration countdown happens in end-of-turn cleanup; avoid double decrement.
        if starting_duration > 0 and resolved_duration == starting_duration - 1:
            resolved_duration = starting_duration
        status_info["duration"] = resolved_duration
        status_info["_dot_applied_turn"] = current_turn

        if isinstance(status_obj, status_effects.ToxicStatus):
            status_info["poison_counter"] = status_obj.poison_counter

        expired = bool(getattr(status_obj, "is_expired", lambda: False)())
        if expired:
            _clear_character_status(character)
        else:
            character["active_status"] = resolved_status_name
            character["status_info"] = status_info
            character["statuses"] = [dict(status_info)]

        status_message = turn_result.get("message")
        if not status_message and damage > 0:
            status_message = f"{character.get('name', 'Target')} took {damage} damage from {resolved_status_name}."
        if expired and not status_message:
            cleared_label = _format_cleared_status_label(resolved_status_name)
            status_message = f"{character.get('name', 'Target')} is no {cleared_label}!"

        results.append(
            {
                "type": "status_turn",
                "triggered": True,
                "target_id": _character_action_key(character),
                "target_name": character.get("name", "Target"),
                "status": resolved_status_name,
                "damage": damage,
                "expired": expired,
                "ko": character.get("hp", 0) <= 0,
                "message": status_message,
            }
        )

        if character.get("hp", 0) <= 0:
            await call_defeat_triggers(character, battle_state)
            _reset_character_on_defeat(character)

    return results


def _update_turns_on_field(battle_state) -> None:
    """Track how many turns each active character has remained on the field."""
    for character in battle_state.player_active + battle_state.opponent_active:
        if not isinstance(character, dict):
            continue

        if battle_state.is_just_switched_in(character):
            character["turns_on_field"] = 1
            continue

        raw_turns = character.get("turns_on_field")
        if isinstance(raw_turns, (int, float)):
            character["turns_on_field"] = max(1, int(raw_turns) + 1)
        else:
            character["turns_on_field"] = 1


def _decrement_end_of_turn_statuses(battle_state) -> None:
    """Tick status durations at turn end and clear expired statuses."""
    for character in battle_state.get_all_characters():
        if not isinstance(character, dict):
            continue

        raw_status_info = character.get("status_info")
        active_status = _normalize_status_name(character.get("active_status"))
        if isinstance(raw_status_info, dict):
            status_info = dict(raw_status_info)
        elif active_status:
            status_info = {"status": active_status, "duration": -1}
        else:
            continue

        status_name = _normalize_status_name(status_info.get("status")) or active_status
        if not status_name:
            continue
        status_info["status"] = status_name

        try:
            duration = int(status_info.get("duration", -1))
        except (TypeError, ValueError):
            duration = -1

        if duration <= 0:
            character["active_status"] = status_name
            character["status_info"] = status_info
            character["statuses"] = [dict(status_info)]
            continue

        duration -= 1
        if duration <= 0:
            _clear_character_status(character)
            continue

        status_info["duration"] = duration
        character["active_status"] = status_name
        character["status_info"] = status_info
        character["statuses"] = [dict(status_info)]


def _apply_switch_in_hazards(character: Dict[str, Any], battle_state) -> List[Dict[str, Any]]:
    """Apply hazard on-entry effects to a just-switched-in character."""
    if not battle_state.is_just_switched_in(character):
        return []

    side = _get_character_side(character, battle_state)
    if side is None:
        return []

    battlefield = battle_state.battlefield
    hazards_by_side = battlefield.get("hazards", {})
    if not isinstance(hazards_by_side, dict):
        return []

    side_hazards = hazards_by_side.get(side, [])
    if not isinstance(side_hazards, list) or not side_hazards:
        return []

    hazard_data = battlefield.get("hazard_data", {}).get(side, {})
    if not isinstance(hazard_data, dict):
        hazard_data = {}

    results: List[Dict[str, Any]] = []
    for hazard_name in side_hazards:
        if not isinstance(hazard_name, str):
            continue

        layer_info = hazard_data.get(hazard_name, {})
        layers = layer_info.get("layers", 1) if isinstance(layer_info, dict) else 1
        owner_id = layer_info.get("owner_id") if isinstance(layer_info, dict) else None

        try:
            hazard_obj = hazard_effects.HazardFactory.create(hazard_name, layers, owner_id)
            hazard_result = hazard_obj.on_entry(character, battlefield)
        except Exception as exc:
            results.append({
                "hazard": hazard_name,
                "triggered": False,
                "error": str(exc),
                "message": "error applying switch-in hazard"
            })
            continue

        if not isinstance(hazard_result, dict):
            continue

        damage = hazard_result.get("damage")
        if isinstance(damage, (int, float)):
            character["hp"] = max(0, character.get("hp", 0) - int(max(0, damage)))

        status = hazard_result.get("status")
        if isinstance(status, str) and status.strip():
            status_name = status.strip().lower()
            status_info = {
                "status": status_name,
                "duration": -1,
                "source": "hazard",
                "hazard": hazard_name,
                "owner_id": owner_id,
            }
            character["active_status"] = status_name
            character["status_info"] = dict(status_info)
            character["statuses"] = [dict(status_info)]

        hazard_result.setdefault("hazard", hazard_name)
        hazard_result.setdefault("triggered", True)
        results.append(hazard_result)

    return results


async def call_attack_triggers(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    battle_state
 ) -> List[Dict[str, Any]]:
    """
    Call on_attack triggers when a character uses a move.
    Checks active_effects for any ability effects and calls their on_attack triggers.
    
    Args:
        attacker: Character using the move
        defender: Target of the move
        move: Move being used
        battle_state: Current battle state
    """        
    results: List[Dict[str, Any]] = []
    for ability_instance in _iter_character_ability_instances(attacker, battle_state):
        result = await call_ability_trigger("on_attack", ability_instance, attacker, battle_state, defender=defender, move=move)
        if result is not None:
            results.append(result)
    return results


async def call_attacked_triggers(
    defender: Dict[str, Any],
    attacker: Dict[str, Any],
    move: Dict[str, Any],
    battle_state
 ) -> List[Dict[str, Any]]:
    """
    Call on_attacked triggers when a character is targeted by a move.
    Checks active_effects for any ability effects and calls their on_attacked triggers.
    
    Args:
        defender: Character being attacked
        attacker: Character using the move
        move: Move being used
        battle_state: Current battle state
    """        
    results: List[Dict[str, Any]] = []
    for ability_instance in _iter_character_ability_instances(defender, battle_state):
        result = await call_ability_trigger("on_attacked", ability_instance, defender, battle_state, attacker=attacker, move=move, targets=[defender])
        if result is not None:
            results.append(result)
    return results


async def call_defeat_triggers(defeated_character: Dict[str, Any], battle_state) -> None:
    """
    Call on_defeat triggers when a character reaches 0 HP.
    Checks active_effects for any ability effects and calls their on_defeat triggers.
    
    Args:
        defeated_character: Character that was defeated
        battle_state: Current battle state
    """        
    results: List[Dict[str, Any]] = []
    for ability_instance in _iter_character_ability_instances(defeated_character, battle_state):
        result = await call_ability_trigger("on_defeat", ability_instance, defeated_character, battle_state)
        if result is not None:
            results.append(result)
    return results


async def call_hp_requirement_triggers(character: Dict[str, Any], battle_state) -> List[Dict[str, Any]]:
    """
    Call hp_requirement triggers when a character's HP changes.
    Allows abilities to check if HP falls below certain thresholds.
    Checks active_effects for any ability effects and calls their hp_requirement triggers.
    
    Args:
        character: Character whose HP changed
        battle_state: Current battle state
    """        
    results: List[Dict[str, Any]] = []
    for ability_instance in _iter_character_ability_instances(character, battle_state):
        result = await call_ability_trigger("hp_requirement", ability_instance, character, battle_state)
        if result is not None:
            results.append(result)
    return results


def _process_pending_revives(battle_state) -> List[Dict[str, Any]]:
    """Resolve queued revive effects at end of turn and emit battle-log entries."""
    pending = getattr(battle_state, "pending_revives", [])
    if not isinstance(pending, list) or not pending:
        return []

    results: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []

    for entry in pending:
        if not isinstance(entry, dict):
            continue

        if entry.get("type") != "simulation":
            remaining.append(entry)
            continue

        character_id = entry.get("character_id")
        saved_state = entry.get("saved_state")
        if character_id is None or not isinstance(saved_state, dict):
            continue

        character_obj = None
        for candidate in battle_state.get_all_characters():
            if not isinstance(candidate, dict):
                continue
            if candidate.get("id", id(candidate)) == character_id or _character_action_key(candidate) == str(character_id):
                character_obj = candidate
                break

        if character_obj is None:
            continue

        # If already revived by another effect, consume the pending simulation silently.
        if character_obj.get("hp", 0) > 0:
            continue

        usage_key = str(entry.get("usage_key", "_revive_usage_count"))
        usage_value_raw = entry.get("usage_value", 1)
        try:
            usage_value = int(usage_value_raw)
        except (TypeError, ValueError):
            usage_value = 1

        character_obj.clear()
        character_obj.update(copy.deepcopy(saved_state))
        character_obj[usage_key] = max(usage_value, int(character_obj.get(usage_key, 0) or 0))

        character_name = str(character_obj.get("name", "Unknown"))
        results.append(
            {
                "type": "ability_trigger",
                "triggered": True,
                "message": f"**{character_name}** has exited the **Simulation**!",
            }
        )

    battle_state.pending_revives = remaining
    return results


async def execute_battle_turn(actions: List[Dict[str, Any]], battle_state) -> Dict[str, Any]:
    """
    Execute a complete battle turn and return results.
    
    Flow:
    1. Snapshot character states
    2. Call on_switch_in triggers for characters that switched in
    3. Call on_field triggers for all active characters
    4. Process turn-start effects (update prevents_action flags)
    5. Filter actions for characters that can act
    6. For each action:
       - Call on_attack trigger
       - Call on_attacked trigger
       - Calculate damage
       - Apply damage and check for defeat
       - Call on_defeat triggers if KO'd
       - Call hp_requirement triggers
    7. Decrement active effects at turn end
    8. Clear just_switched_in flags
    
    Args:
        actions: List of action dicts, each containing:
            - character: Dict with character data
            - move: Dict with move data
            - target: Target character dict
            - actor_id: Identifier for the actor
    
    Returns:
        Dict with:
        - turn_order: List of actions in execution order
        - results: List of result dicts for each action with:
            - actor_id: Who acted
            - move: Move used
            - target_id: Target identifier
            - damage: Damage dealt
            - ko: Whether target was KO'd
            - effectiveness: Type effectiveness message
    
    Example:
        actions = [
            {
                "character": player_char, 
                "move": player_move, 
                "target": cpu_char,
                "actor_id": "player"
            },
            {
                "character": cpu_char,
                "move": cpu_move,
                "target": player_char,
                "actor_id": "cpu"
            }
        ]
        turn_results = await execute_battle_turn(actions)
    """
    # STEP 1: Snapshot character states at turn start
    battle_state.snapshot_character_state()
    delayed_effect_results: List[Dict[str, Any]] = []
    battle_outcome_pre_revive: Optional[Dict[str, Any]] = None

    # STEP 2: Call on_switch_in triggers for characters that switched in
    hazard_results: List[Dict[str, Any]] = []
    switch_in_results: List[Dict[str, Any]] = []
    processed_switch_in_ids: set[int] = set()
    for character in battle_state.get_all_characters():
        # Process per instance, not per DB id, to support mirror battles.
        char_key = id(character)
        if char_key in processed_switch_in_ids:
            continue
        processed_switch_in_ids.add(char_key)

        switch_in_results.extend(await call_switch_in_triggers(character, battle_state))
        hazard_results.extend(_apply_switch_in_hazards(character, battle_state))

    # STEP 3: Call on_field triggers for all active characters
    field_results: List[Dict[str, Any]] = await call_field_triggers(battle_state)

    # STEP 3.25: Refresh hp-threshold abilities for all active characters.
    hp_turn_start_results: List[Dict[str, Any]] = []
    for character in battle_state.player_active + battle_state.opponent_active:
        if not isinstance(character, dict):
            continue
        hp_turn_start_results.extend(await call_hp_requirement_triggers(character, battle_state))

    # STEP 3.5: Initialize status turn results (will be populated at end of turn)
    status_turn_results: List[Dict[str, Any]] = []
    battle_outcome_pre_revive = battle_state.resolve_battle_outcome()
    
    # Determine turn order by initiative
    sorted_actions = determine_turn_order(actions)

    def _resolve_live_actor_for_action(action: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        actor_id = str(action.get("actor_id", "")).strip().lower()
        submitted_character = action.get("character")

        if actor_id == "player":
            active_roster = [character for character in battle_state.player_active if isinstance(character, dict)]
        elif actor_id == "cpu":
            active_roster = [character for character in battle_state.opponent_active if isinstance(character, dict)]
        else:
            active_roster = [
                character
                for character in (battle_state.player_active + battle_state.opponent_active)
                if isinstance(character, dict)
            ]

        if isinstance(submitted_character, dict):
            for character in active_roster:
                if character is submitted_character:
                    return character

        if isinstance(submitted_character, dict):
            submitted_key = _character_action_key(submitted_character)
            for character in active_roster:
                if _character_action_key(character) == submitted_key:
                    return character

        if len(active_roster) == 1:
            return active_roster[0]

        return None
    
    # STEP 4: Process turn-start effects for all characters to update prevents_action flags
    _update_turns_on_field(battle_state)
    # Clear just-switched-in flags AFTER updating turns_on_field, so characters who switched in
    # mid-turn keep their "first turn" status through this turn start, allowing moves like Fake Out to work.
    battle_state.clear_just_switched_in()
    for action in sorted_actions:
        live_actor = _resolve_live_actor_for_action(action)
        if isinstance(live_actor, dict):
            action["character"] = live_actor
            process_turn_start_effects(live_actor, battle_state)
    
    # STEP 5: Filter out actions from characters that cannot act
    filtered_actions = []
    skipped_actions = []
    
    for action in sorted_actions:
        character = _resolve_live_actor_for_action(action)
        if not isinstance(character, dict):
            skipped_actions.append({
                "actor_id": action.get("actor_id", ""),
                "character": action.get("character"),
                "move": action.get("move", {}),
                "reason": "Not active",
                "skipped": True,
            })
            continue

        action["character"] = character
        move = action.get('move', {})
        can_act, reason = can_character_act(character, battle_state)

        if can_act:
            can_use_move, move_reason = battle_state.is_move_available(character, move)
            if not can_use_move:
                skipped_actions.append({
                    "actor_id": action['actor_id'],
                    "character": character,
                    "move": move,
                    "reason": move_reason,
                    "skipped": True,
                })
                continue
            filtered_actions.append(action)
        else:
            # Track skipped actions for results
            skipped_actions.append({
                "actor_id": action['actor_id'],
                "character": character,
                "reason": reason,
                "skipped": True
            })
    
    results = []
    action_template_map = _build_action_template_map(filtered_actions)
    granted_extra_turns: Dict[str, int] = {}
    planned_moves_by_character: Dict[str, Dict[str, Any]] = {}
    for queued_action in filtered_actions:
        if not isinstance(queued_action, dict):
            continue
        queued_character = queued_action.get("character")
        queued_move = queued_action.get("move")
        if not isinstance(queued_character, dict) or not isinstance(queued_move, dict):
            continue
        planned_moves_by_character[battle_state.get_character_key(queued_character)] = queued_move
    

    # STEP 6: Execute each action in order
    action_index = 0
    while action_index < len(filtered_actions):
        if battle_outcome_pre_revive is not None:
            break
        action = filtered_actions[action_index]
        action_index += 1
        attacker = action['character']
        defender = action['target']
        move = action['move']
        actor_id = action['actor_id']
        attacker_side = _resolve_character_side(attacker, battle_state)
        action_status_messages: List[str] = []

        # Re-check right before execution so newly applied statuses (e.g. flinch)
        # can prevent a later action in the same turn order.
        can_act_now, reason_now = can_character_act(attacker, battle_state)
        if not can_act_now:
            results.append({
                "actor_id": actor_id,
                "character": attacker,
                "move": move,
                "reason": reason_now,
                "skipped": True,
            })
            continue

        can_use_move_now, move_reason_now = battle_state.is_move_available(attacker, move)
        if not can_use_move_now:
            results.append({
                "actor_id": actor_id,
                "character": attacker,
                "move": move,
                "reason": move_reason_now,
                "skipped": True,
            })
            continue

        defender, move, forced_status_fail, forced_status_reason, action_status_messages = _apply_action_status_modifiers(
            attacker=attacker,
            defender=defender,
            move=move,
            battle_state=battle_state,
            available_moves=action.get("available_moves"),
        )

        # If a prior action switched a selected enemy target out, retarget to a
        # current active opponent. Do not retarget ally/self-targeting moves.
        move_target_tokens = {
            str(token).strip().lower()
            for token in extract_primary_target_tokens(move)
            if isinstance(token, str)
        }
        targets_opponents = bool(
            move_target_tokens & {"target", "enemy", "opponent", "enemies", "opponents", "all_enemies", "all_opponents"}
        )
        targets_allies_or_self = bool(move_target_tokens & {"self", "user", "ally", "allies", "all_allies"})
        should_retarget_enemy = targets_opponents and not targets_allies_or_self

        if should_retarget_enemy:
            expected_targets = battle_state.opponent_active if attacker_side == "player" else battle_state.player_active
            defender_is_expected = any(
                isinstance(target, dict) and target is defender
                for target in expected_targets
            )
            if isinstance(defender, dict) and not defender_is_expected:
                live_expected_targets = [
                    target for target in expected_targets
                    if isinstance(target, dict) and int(target.get("hp", 0) or 0) > 0
                ]
                if live_expected_targets:
                    defender = live_expected_targets[0]

        action["target"] = defender
        action["move"] = move

        # Call on_attack trigger before move is executed
        await call_attack_triggers(attacker, defender, move, battle_state)

        team_up_repeat_count = 1
        team_up_power_modifier = 1.0
        move_repeat_info = attacker.get("multi_hit_override")
        if isinstance(move_repeat_info, dict) and _move_has_attack_tag(move):
            applies_to_raw = move_repeat_info.get("application", "all")
            applies_token = str(applies_to_raw).strip().lower()
            applies_tokens = {applies_token} if applies_token else {"all"}

            if "all" in applies_tokens or "attack" in applies_tokens:
                try:
                    team_up_repeat_count = max(1, int(move_repeat_info.get("hits", 1) or 1))
                except (TypeError, ValueError):
                    team_up_repeat_count = 1

                try:
                    team_up_power_modifier = float(
                        move_repeat_info.get("hit_modifier", 1.0) or 1.0
                    )
                except (TypeError, ValueError):
                    team_up_power_modifier = 1.0

                team_up_power_modifier = max(0.0, team_up_power_modifier)

        move_type_info = await get_type_info(move['type_id']) or {}

        # Prepare contexts for damage/effect calculation.
        move_context = {
            "user_side": attacker_side,
            "move": move,
            "attacker": attacker,
            "defender": defender,
            "target": defender,
            "move_type_info": move_type_info,
            "battle_state": battle_state,
            "planned_moves_by_character": planned_moves_by_character,
            "action_type": action.get("action_type"),
            "switch_target": action.get("switch_target"),
            "switch_target_id": action.get("switch_target_id"),
            "owner_name": action.get("owner_name"),
        }
        if team_up_repeat_count > 1 and _move_has_attack_tag(move):
            move_context["team_up_damage_multiplier"] = team_up_power_modifier
        ability_context = {}
        status_context = {}

        # Resolve effect metadata from move JSON so class-specific logic executes.
        parsed_effects = []
        effects_json = move.get("effects", "[]")
        if isinstance(effects_json, str):
            parsed_effects = EffectFactory.parse(effects_json)
        elif isinstance(effects_json, list):
            parsed_effects = EffectFactory.parse(json.dumps(effects_json))
        move_context["parsed_effects"] = parsed_effects
        has_pivot_effect = any(getattr(effect, "type", None) == "pivot" for effect in parsed_effects)
        has_self_ko_conditional = _move_has_self_ko_conditional(parsed_effects)
        has_retaliation_conditional = _move_has_retaliation_conditional(parsed_effects)
        ignores_type_immunity_for_conditional_ko = has_self_ko_conditional or has_retaliation_conditional
        try:
            move_has_attack_component = float(move.get("power", 0) or 0) > 0
        except (TypeError, ValueError):
            move_has_attack_component = False
        bypass_types = _extract_bypass_types(parsed_effects)
        delayed_damage_move = _is_delayed_damage_move(parsed_effects)

        # Multihit count defaults to 1 and can be overridden by Multihit.apply().
        hit_count = 1
        move_context["hit_count"] = hit_count

        move_failed = False
        move_missed = False
        fail_reason = None
        effect_types_applied: List[str] = []
        pre_effect_results: List[Dict[str, Any]] = []

        if forced_status_fail:
            move_failed = True
            fail_reason = forced_status_reason or "status_restriction"

        # Only one protect-family state can be active per side at once.
        if not move_failed:
            move_has_protect_effect = any(getattr(effect, "type", None) == "protect" for effect in parsed_effects)
            if move_has_protect_effect and _side_has_active_protection_state(battle_state, move_context.get("user_side", "player")):
                move_failed = True
                fail_reason = "existing_protection"

        for effect in parsed_effects:
            effect_type = getattr(effect, "type", None)
            if effect_type not in {"multihit", "conditional_fail", "type_change", "scaling_damage"}:
                continue

            effect_result = await effect.apply(attacker, battle_state, move_context)
            if isinstance(effect_result, dict):
                effect_result.setdefault("type", effect_type)
                effect_result.setdefault("triggered", False)
                pre_effect_results.append(effect_result)
            if effect_result.get("triggered"):
                effect_types_applied.append(effect_type)

            if effect_type == "multihit":
                raw_count = effect_result.get("count", 1)
                if isinstance(raw_count, (int, float)):
                    hit_count = max(1, int(raw_count))
                    move_context["hit_count"] = hit_count
            if effect_type == "conditional_fail" and effect_result.get("triggered"):
                move_failed = True
                fail_reason = effect_result.get("reason") or "conditional_fail"
                break

        base_hit_count = hit_count
        effective_hit_count = base_hit_count * max(1, team_up_repeat_count)
        move_context["hit_count"] = effective_hit_count

        if has_retaliation_conditional and not move_failed and not move_missed:
            current_turn = int(getattr(battle_state, "turn_count", 1) or 1)
            active_effects = attacker.get("active_effects", [])
            if not isinstance(active_effects, list):
                active_effects = []
            active_effects = [
                entry for entry in active_effects
                if not (isinstance(entry, dict) and entry.get("type") == "retaliation_ready")
            ]
            active_effects.append(
                {
                    "type": "retaliation_ready",
                    "turns_remaining": 1,
                    "created_turn": current_turn,
                    "expires_turn": current_turn,
                    "move_name": str(move.get("name", "Sacrifice") or "Sacrifice"),
                    "source_id": _character_action_key(attacker),
                }
            )
            attacker["active_effects"] = active_effects
            pre_effect_results.append(
                {
                    "type": "retaliation_ready",
                    "triggered": True,
                    "message": f"{attacker.get('name', 'User')} is preparing to take their attacker down with them!",
                }
            )
            effect_types_applied.append("retaliation_ready")

        total_damage = 0
        landed_hits = 0
        action_targets = _resolve_action_targets(
            attacker=attacker,
            defender=defender,
            move=move,
            parsed_effects=parsed_effects,
            battle_state=battle_state,
            user_side=move_context["user_side"],
        )
        if not action_targets:
            action_targets = [defender]

        # Preserve initial resolved targets for downstream log effects (e.g., AOE)
        # so messaging reflects the actual hit set even if targets are KO'd later.
        move_context["action_targets_for_log"] = [
            target for target in action_targets if isinstance(target, dict)
        ]

        # If an ability-provided AOE override expanded targets (without an
        # explicit move-level AOE effect), emit the same inline AOE log payload
        # shape used by standard AOE move effects.
        explicit_aoe_effect = any(getattr(effect, "type", None) == "aoe" for effect in parsed_effects)
        aoe_override = battle_state.get_aoe_override(attacker)
        aoe_override_active = (
            isinstance(aoe_override, dict)
            and bool(aoe_override.get("is_aoe", False))
        )
        if aoe_override_active and not explicit_aoe_effect:
            scope_token = str(aoe_override.get("aoe_type", "enemies")).strip().lower()
            scope_text = "all enemies" if scope_token == "enemies" else "everyone"
            pre_effect_results.append(
                {
                    "type": "aoe",
                    "triggered": True,
                    "targets": action_targets,
                    "results": [
                        {
                            "target": target,
                            "hit": True,
                            "type": "aoe",
                        }
                        for target in action_targets
                        if isinstance(target, dict)
                    ],
                    "message": f"{attacker.get('name', 'User')} hit {scope_text}!",
                }
            )
            effect_types_applied.append("aoe")

        bypass_log_results: List[Dict[str, Any]] = []
        if "protection" in bypass_types:
            attacker_name = attacker.get("name", "Attacker")
            for current_target in action_targets:
                if not isinstance(current_target, dict):
                    continue

                had_guard = False
                guard_info = current_target.get("protect_guard")
                if isinstance(guard_info, dict):
                    try:
                        had_guard = int(guard_info.get("duration", 0)) > 0
                    except (TypeError, ValueError):
                        had_guard = False

                had_reduction = False
                reduction_info = current_target.get("protect_damage_reduction")
                if isinstance(reduction_info, dict):
                    try:
                        had_reduction = int(reduction_info.get("duration", 0)) > 0
                    except (TypeError, ValueError):
                        had_reduction = False

                if had_guard or had_reduction:
                    target_name = current_target.get("name", "Target")
                    bypass_log_results.append(
                        {
                            "type": "bypass_protection",
                            "triggered": True,
                            "message": f"{attacker_name} broke through {target_name}'s protection!",
                        }
                    )

        target_summaries: List[Dict[str, Any]] = []
        last_damage_result = {"damage": 0, "breakdown": {}, "is_immune": False}
        retaliation_results: List[Dict[str, Any]] = []
        attacker_ko_from_retaliation_conditional = False

        guard_on_fail_results: List[Dict[str, Any]] = []
        if not move_failed and not delayed_damage_move:
            move_accuracy_passed = True if has_pivot_effect else accuracy_check(attacker, defender, move)
            blocked_by_guard = False
            for current_target in action_targets:
                target_damage = 0
                target_landed_hits = 0
                target_hit_damages: List[int] = []
                target_hit_conditional_multipliers: List[float] = []
                target_blocked = False
                target_block_reason: Optional[str] = None
                target_effectiveness_reason = "normal"
                target_effectiveness_multiplier = 1.0
                target_effectiveness_tag: Optional[str] = None

                guard_info = current_target.get("protect_guard") if isinstance(current_target, dict) else None
                has_active_guard = False
                if isinstance(guard_info, dict):
                    try:
                        has_active_guard = int(guard_info.get("duration", 0)) > 0
                    except (TypeError, ValueError):
                        has_active_guard = False

                if has_active_guard and "protection" not in bypass_types:
                    blocked_by_guard = True
                    if move_has_attack_component and isinstance(current_target, dict):
                        guard_info = current_target.get("protect_guard")
                        if isinstance(guard_info, dict):
                            guard_on_fail_results.extend(
                                await _apply_guard_on_fail_effects(
                                    attacker=attacker,
                                    defender=current_target,
                                    guard_info=guard_info,
                                    battle_state=battle_state,
                                    move=move,
                                    move_type_info=move_type_info,
                                )
                            )
                    target_summaries.append(
                        {
                            "target_id": _character_action_key(current_target),
                            "damage": 0,
                            "hit_count": 0,
                            "hit_damages": [],
                            "hit_conditional_multipliers": [],
                            "blocked": True,
                            "block_reason": "guard",
                            "ko": current_target.get("hp", 0) <= 0,
                            "type_effectiveness_reason": target_effectiveness_reason,
                            "type_effectiveness_multiplier": target_effectiveness_multiplier,
                            "type_effectiveness_tag": target_effectiveness_tag,
                        }
                    )
                    continue

                if not move_accuracy_passed:
                    continue

                per_target_context = dict(move_context)
                per_target_context["defender"] = current_target
                per_target_context["target"] = current_target

                for _ in range(base_hit_count):
                    damage_result = await calculate_damage(
                        attacker,
                        current_target,
                        move,
                        move_type_info,
                        num_targets=len(action_targets),
                        move_context=per_target_context,
                        ability_context=ability_context,
                        status_context=status_context,
                    )
                    last_damage_result = damage_result
                    breakdown = damage_result.get("breakdown", {}) if isinstance(damage_result, dict) else {}
                    target_effectiveness_reason = str(breakdown.get("type_effectiveness_reason", target_effectiveness_reason))
                    target_effectiveness_tag = breakdown.get("type_effectiveness_tag")
                    try:
                        target_effectiveness_multiplier = float(
                            breakdown.get("type_effectiveness_multiplier", target_effectiveness_multiplier)
                        )
                    except (TypeError, ValueError):
                        target_effectiveness_multiplier = 1.0
                    if ignores_type_immunity_for_conditional_ko:
                        target_effectiveness_reason = "normal"
                        target_effectiveness_multiplier = 1.0
                        target_effectiveness_tag = None
                    raw_damage = int(damage_result.get("damage", 0))

                    conditional_mult = 1.0
                    breakdown_effect_multipliers = breakdown.get("move_effect_multipliers")
                    if isinstance(breakdown_effect_multipliers, list):
                        for multiplier_entry in breakdown_effect_multipliers:
                            if not isinstance(multiplier_entry, dict):
                                continue
                            if str(multiplier_entry.get("type", "")).strip().lower() != "conditional_power":
                                continue
                            try:
                                conditional_mult *= float(multiplier_entry.get("multiplier", 1.0) or 1.0)
                            except (TypeError, ValueError):
                                continue

                    mitigated_damage, blocked, block_reason = _apply_protection_to_damage(
                        attacker=attacker,
                        defender=current_target,
                        move=move,
                        damage=raw_damage,
                        bypass_types=bypass_types,
                    )
                    if blocked:
                        target_blocked = True
                        target_block_reason = block_reason
                        if block_reason == "guard" and isinstance(current_target, dict):
                            guard_info = current_target.get("protect_guard")
                            if isinstance(guard_info, dict):
                                guard_on_fail_results.extend(
                                    await _apply_guard_on_fail_effects(
                                        attacker=attacker,
                                        defender=current_target,
                                        guard_info=guard_info,
                                        battle_state=battle_state,
                                        move=move,
                                        move_type_info=move_type_info
                                    )
                                )
                        if raw_damage > 0:
                            target_landed_hits += 1
                            landed_hits += 1
                        break

                    target_landed_hits += 1
                    landed_hits += 1
                    applied_damage = max(0, mitigated_damage)
                    target_hit_damages.append(applied_damage)
                    target_hit_conditional_multipliers.append(conditional_mult)
                    target_damage += applied_damage
                    total_damage += applied_damage
                    current_target["hp"] = max(0, current_target.get("hp", 0) - applied_damage)
                    if current_target.get("hp", 0) <= 0:
                        target_active_effects = current_target.get("active_effects", []) if isinstance(current_target, dict) else []
                        if isinstance(target_active_effects, list):
                            ready_effect = None
                            ready_index = None
                            current_turn = int(getattr(battle_state, "turn_count", 1) or 1)
                            for idx, effect_entry in enumerate(target_active_effects):
                                if not isinstance(effect_entry, dict):
                                    continue
                                if effect_entry.get("type") != "retaliation_ready":
                                    continue
                                try:
                                    expires_turn = int(effect_entry.get("expires_turn", effect_entry.get("created_turn", current_turn)))
                                except (TypeError, ValueError):
                                    expires_turn = current_turn
                                if expires_turn != current_turn:
                                    continue
                                ready_effect = effect_entry
                                ready_index = idx
                                break

                            if ready_effect is not None and ready_index is not None:
                                target_name = current_target.get("name", "Target")
                                attacker_name = attacker.get("name", "Attacker")
                                source_move = str(ready_effect.get("move_name", "Sacrifice") or "Sacrifice")
                                retaliation_damage = int(max(0, attacker.get("hp", 0) or 0))

                                retaliation_results.append(
                                    {
                                        "type": "retaliation_highlight",
                                        "triggered": True,
                                        "message": f"**{attacker_name}** was brought down by **{target_name}'s {source_move}**!",
                                    }
                                )

                                if retaliation_damage > 0:
                                    attacker["hp"] = max(0, attacker.get("hp", 0) - retaliation_damage)
                                    retaliation_results.append(
                                        {
                                            "type": "retaliation",
                                            "triggered": True,
                                            "message": f"{attacker_name} took {retaliation_damage} damage!",
                                        }
                                    )

                                if attacker.get("hp", 0) <= 0:
                                    attacker_ko_from_retaliation_conditional = True
                                    retaliation_results.append(
                                        {
                                            "type": "retaliation",
                                            "triggered": True,
                                            "message": f"{attacker_name} was KO'd!",
                                        }
                                    )

                                del target_active_effects[ready_index]
                                current_target["active_effects"] = target_active_effects

                        break

                target_summaries.append({
                    "target_id": _character_action_key(current_target),
                    "damage": target_damage,
                    "hit_count": target_landed_hits,
                    "hit_damages": target_hit_damages,
                    "hit_conditional_multipliers": target_hit_conditional_multipliers,
                    "blocked": target_blocked,
                    "block_reason": target_block_reason,
                    "ko": current_target.get("hp", 0) <= 0,
                    "type_effectiveness_reason": target_effectiveness_reason,
                    "type_effectiveness_multiplier": target_effectiveness_multiplier,
                    "type_effectiveness_tag": target_effectiveness_tag,
                })

            if not move_accuracy_passed and not blocked_by_guard:
                move_missed = True

        if ignores_type_immunity_for_conditional_ko:
            all_targets_immune = False
        else:
            all_targets_immune = True if target_summaries else False
            for summary in target_summaries:
                if not isinstance(summary, dict):
                    continue
                reason = str(summary.get("type_effectiveness_reason", "")).strip().lower()
                is_immune_reason = reason in {
                    "immune",
                    "auto_immune",
                    "tag_immune",
                    "ability_attribute_immunity",
                    "ability_type_immunity",
                }
                try:
                    multiplier_value = float(summary.get("type_effectiveness_multiplier", 1.0) or 1.0)
                except (TypeError, ValueError):
                    multiplier_value = 1.0
                is_immune_multiplier = abs(multiplier_value) < 1e-9
                if not (is_immune_reason or is_immune_multiplier):
                    all_targets_immune = False
                    break

        move_context["target_summaries"] = target_summaries
        move_context["target_ko"] = any(summary.get("ko") for summary in target_summaries)
        blocked_target_ids = {
            str(summary.get("target_id"))
            for summary in target_summaries
            if isinstance(summary, dict) and summary.get("blocked") and summary.get("target_id") is not None
        }
        immune_target_ids: set[str] = set()
        if not ignores_type_immunity_for_conditional_ko:
            for summary in target_summaries:
                if not isinstance(summary, dict):
                    continue
                target_id_value = summary.get("target_id")
                if target_id_value is None:
                    continue

                reason = str(summary.get("type_effectiveness_reason", "")).strip().lower()
                is_immune_reason = reason in {
                    "immune",
                    "auto_immune",
                    "tag_immune",
                    "ability_attribute_immunity",
                    "ability_type_immunity",
                }
                try:
                    multiplier_value = float(summary.get("type_effectiveness_multiplier", 1.0) or 1.0)
                except (TypeError, ValueError):
                    multiplier_value = 1.0
                is_immune_multiplier = abs(multiplier_value) < 1e-9

                if is_immune_reason or is_immune_multiplier:
                    immune_target_ids.add(str(target_id_value))
        ko_target_ids = {
            str(summary.get("target_id"))
            for summary in target_summaries
            if isinstance(summary, dict) and summary.get("ko") and summary.get("target_id") is not None
        }
        move_context["blocked_target_ids"] = blocked_target_ids
        move_context["immune_target_ids"] = immune_target_ids
        move_context["ko_target_ids"] = ko_target_ids
        move_context["all_targets_immune"] = all_targets_immune
        move_context["last_damage"] = total_damage
        move_context["damage_dealt"] = total_damage

        # Collect on_attacked trigger results (run after damage resolves)
        attacked_trigger_results: List[Dict[str, Any]] = []

        # Call on_attacked triggers for any target that took damage (>0)
        try:
            for idx, summary in enumerate(target_summaries):
                if not isinstance(summary, dict):
                    continue
                try:
                    dmg = float(summary.get("damage", 0) or 0)
                except Exception:
                    dmg = 0
                if dmg <= 0:
                    continue

                target_obj = None
                if isinstance(action_targets, list) and idx < len(action_targets):
                    target_obj = action_targets[idx]
                else:
                    for t in action_targets:
                        if _character_action_key(t) == str(summary.get("target_id")):
                            target_obj = t
                            break
                if target_obj is None:
                    continue

                try:
                    res = await call_attacked_triggers(target_obj, attacker, move, battle_state)
                    if isinstance(res, list):
                        attacked_trigger_results.extend(res)
                    elif isinstance(res, dict):
                        attacked_trigger_results.append(res)
                except Exception:
                    # Swallow trigger exceptions to avoid breaking turn execution
                    pass
        except Exception:
            pass

        all_targets_blocked = bool(target_summaries) and all(
            isinstance(summary, dict) and summary.get("blocked")
            for summary in target_summaries
        )
        if all_targets_blocked and "protection" not in bypass_types and move_has_attack_component:
            # Only attack moves fully fail into guard. Non-attack effects are
            # resolved downstream and pruned per blocked target id.
            move_failed = True
            fail_reason = "protected"
            pre_effect_results = []
            effect_types_applied = []

        # Self-sacrifice guard: if this is a non-attacking self-KO move and the
        # user is the last living teammate, fail instead of allowing self-KO.
        if has_self_ko_conditional and not move_failed and not move_missed:
            user_side = str(move_context.get("user_side", "player"))
            alive_on_side = _count_alive_characters_on_side(battle_state, user_side)
            if alive_on_side <= 1 and not move_has_attack_component:
                move_failed = True
                fail_reason = "self_sacrifice_last_alive"
                move_context["self_ko"] = False
            else:
                attacker["hp"] = 0
                move_context["self_ko"] = True

        post_effect_results: List[Dict[str, Any]] = []
        # Non-damaging moves (e.g., Protect, buffs, utility) should still resolve
        # their effects even if the damage simulation marks targets as immune.
        should_apply_post_effects = not all_targets_immune or not move_has_attack_component
        if not move_failed and not move_missed and should_apply_post_effects:
            repeat_pass_count = max(1, team_up_repeat_count)
            for pass_index in range(repeat_pass_count):
                if pass_index > 0:
                    for current_target in action_targets:
                        if not isinstance(current_target, dict) or current_target.get("hp", 0) <= 0:
                            continue

                        matching_summary = next(
                            (
                                summary for summary in target_summaries
                                if isinstance(summary, dict)
                                and str(summary.get("target_id")) == _character_action_key(current_target)
                            ),
                            None,
                        )
                        if matching_summary is None:
                            continue

                        pass_damage = 0
                        pass_hits = 0
                        pass_hit_damages: List[int] = []
                        pass_hit_conditional_multipliers: List[float] = []

                        for _ in range(base_hit_count):
                            pass_context = dict(move_context)
                            pass_context["defender"] = current_target
                            pass_context["target"] = current_target

                            damage_result = await calculate_damage(
                                attacker,
                                current_target,
                                move,
                                move_type_info,
                                num_targets=len(action_targets),
                                move_context=pass_context,
                                ability_context=ability_context,
                                status_context=status_context,
                            )
                            last_damage_result = damage_result
                            raw_damage = int(damage_result.get("damage", 0) or 0)

                            breakdown = damage_result.get("breakdown", {}) if isinstance(damage_result, dict) else {}
                            conditional_mult = 1.0
                            breakdown_effect_multipliers = breakdown.get("move_effect_multipliers")
                            if isinstance(breakdown_effect_multipliers, list):
                                for multiplier_entry in breakdown_effect_multipliers:
                                    if not isinstance(multiplier_entry, dict):
                                        continue
                                    if str(multiplier_entry.get("type", "")).strip().lower() != "conditional_power":
                                        continue
                                    try:
                                        conditional_mult *= float(multiplier_entry.get("multiplier", 1.0) or 1.0)
                                    except (TypeError, ValueError):
                                        continue

                            mitigated_damage, blocked, block_reason = _apply_protection_to_damage(
                                attacker=attacker,
                                defender=current_target,
                                move=move,
                                damage=raw_damage,
                                bypass_types=bypass_types,
                            )
                            if blocked:
                                break

                            applied_damage = max(0, mitigated_damage)
                            pass_hit_damages.append(applied_damage)
                            pass_hit_conditional_multipliers.append(conditional_mult)
                            pass_damage += applied_damage
                            pass_hits += 1
                            landed_hits += 1
                            total_damage += applied_damage
                            current_target["hp"] = max(0, current_target.get("hp", 0) - applied_damage)
                            if current_target.get("hp", 0) <= 0:
                                break

                        if pass_hits > 0:
                            matching_summary["damage"] = int(matching_summary.get("damage", 0) or 0) + pass_damage
                            matching_summary["hit_count"] = int(matching_summary.get("hit_count", 0) or 0) + pass_hits
                            existing_hit_damages = matching_summary.get("hit_damages", [])
                            if isinstance(existing_hit_damages, list):
                                existing_hit_damages.extend(pass_hit_damages)
                                matching_summary["hit_damages"] = existing_hit_damages
                            existing_conditional_multipliers = matching_summary.get("hit_conditional_multipliers", [])
                            if isinstance(existing_conditional_multipliers, list):
                                existing_conditional_multipliers.extend(pass_hit_conditional_multipliers)
                                matching_summary["hit_conditional_multipliers"] = existing_conditional_multipliers
                            matching_summary["ko"] = current_target.get("hp", 0) <= 0

                _, repeated_post_effect_results = await _apply_selected_move_effects(
                    effects=parsed_effects,
                    allowed_types={
                        "aoe",
                        "bypass",
                        "conditional_boost",
                        "conditional_effect",
                        "cure_status",
                        "delayed",
                        "extra_turn",
                        "hazard",
                        "heal",
                        "ko",
                        "omni_boost",
                        "pivot",
                        "protect",
                        "recoil",
                        "remove_hazards",
                        "stat_boost",
                        "status",
                        "switch_ally",
                    },
                    attacker=attacker,
                    battle_state=battle_state,
                    move_context=move_context,
                )

                delayed_failure = next(
                    (
                        result for result in repeated_post_effect_results
                        if isinstance(result, dict)
                        and result.get("type") == "delayed"
                        and result.get("failed")
                    ),
                    None,
                )
                if delayed_failure is not None:
                    move_failed = True
                    fail_reason = str(delayed_failure.get("reason") or "delayed")

                repeated_post_effect_results = _prune_blocked_target_effect_results(repeated_post_effect_results, blocked_target_ids)
                repeated_post_effect_results = _prune_immune_target_effect_results(repeated_post_effect_results, immune_target_ids)
                repeated_post_effect_results = _prune_ko_target_effect_results(repeated_post_effect_results, ko_target_ids)

                if repeat_pass_count > 1:
                    for repeated_entry in repeated_post_effect_results:
                        if not isinstance(repeated_entry, dict):
                            continue
                        repeated_entry["_allow_duplicate_log"] = True
                        repeated_entry["_repeat_pass"] = pass_index + 1

                post_effect_results.extend(repeated_post_effect_results)

                repeated_effect_types = [
                    str(result.get("type"))
                    for result in repeated_post_effect_results
                    if isinstance(result, dict) and result.get("triggered")
                ]
                effect_types_applied.extend(repeated_effect_types)

        if all_targets_immune and move_has_attack_component:
            bypass_log_results = []

        # Insert attacked-trigger results immediately after damage and before post-move effects
        all_effect_results = pre_effect_results + attacked_trigger_results + post_effect_results + bypass_log_results + guard_on_fail_results + retaliation_results

        # Resolve immediate switch-in consequences for pivot/switch effects.
        pivot_switch_in_targets = [
            effect.get("switched_in")
            for effect in all_effect_results
            if isinstance(effect, dict)
            and effect.get("type") == "pivot"
            and effect.get("triggered")
            and isinstance(effect.get("switched_in"), dict)
        ]
        for switched_in_character in pivot_switch_in_targets:
            all_effect_results.extend(await call_switch_in_triggers(switched_in_character, battle_state))
            all_effect_results.extend(_apply_switch_in_hazards(switched_in_character, battle_state))

        # Mid-turn switches must refresh persistent on-field effects immediately
        # so newly active targets inherit aura-based modifiers before later actions.
        if pivot_switch_in_targets:
            all_effect_results.extend(await call_field_triggers(battle_state))
            processed_hp_refresh_ids: set[int] = set()
            for switched_in_character in pivot_switch_in_targets:
                if not isinstance(switched_in_character, dict):
                    continue
                char_key = id(switched_in_character)
                if char_key in processed_hp_refresh_ids:
                    continue
                processed_hp_refresh_ids.add(char_key)
                all_effect_results.extend(await call_hp_requirement_triggers(switched_in_character, battle_state))

        # Snapshot whether the move's damage phase already KO'd at least one target.
        # This is used to break simultaneous KO outcomes (e.g., recoil trades).
        defender_ko_from_damage_phase = any(
            isinstance(summary, dict) and bool(summary.get("ko"))
            for summary in target_summaries
        )
        defender_ko = any(target.get("hp", 0) <= 0 for target in action_targets)
        attacker_ko = attacker.get("hp", 0) <= 0

        # Conditional KO effects evaluate after base + post effects establish KO state.
        move_context["target_ko"] = defender_ko
        move_context["self_ko"] = attacker_ko
        if not move_failed and not move_missed and (not all_targets_immune or ignores_type_immunity_for_conditional_ko):
            conditional_ko_types, conditional_ko_results = await _apply_selected_move_effects(
                effects=parsed_effects,
                allowed_types={"conditional_ko"},
                attacker=attacker,
                battle_state=battle_state,
                move_context=move_context,
            )
            effect_types_applied.extend(conditional_ko_types)
            all_effect_results.extend(conditional_ko_results)

        defender_ko = defender.get("hp", 0) <= 0
        attacker_ko = attacker.get("hp", 0) <= 0

        # Extra turns are appended immediately so they can execute in the same turn.
        extra_turn_queue = getattr(battle_state, "extra_turn_queue", [])
        if isinstance(extra_turn_queue, list) and extra_turn_queue:
            _enqueue_extra_turn_actions(
                action_queue=filtered_actions,
                template_map=action_template_map,
                extra_turn_queue=extra_turn_queue,
                granted_counts=granted_extra_turns,
                max_extra_turns_per_character=1,
            )

        ko_targets = [target for target in action_targets if target.get("hp", 0) <= 0]
        for ko_target in ko_targets:
            await call_defeat_triggers(ko_target, battle_state)
            _reset_character_on_defeat(ko_target)
        if attacker_ko:
            await call_defeat_triggers(attacker, battle_state)
            _reset_character_on_defeat(attacker)

        # Resolve win/loss immediately after KO processing and before any revive handling.
        # If both sides are wiped in the same action, favor conditional retaliation
        # outcomes first, then fall back to damage-phase-first (e.g., recoil trades).
        player_alive_after_action = any(
            isinstance(character, dict) and character.get("hp", 0) > 0
            for character in [*battle_state.player_active, *battle_state.player_bench]
        )
        opponent_alive_after_action = any(
            isinstance(character, dict) and character.get("hp", 0) > 0
            for character in [*battle_state.opponent_active, *battle_state.opponent_bench]
        )

        if (
            not player_alive_after_action
            and not opponent_alive_after_action
            and attacker_ko_from_retaliation_conditional
        ):
            acting_side = str(move_context.get("user_side", "")).strip().lower()
            if acting_side in {"player", "opponent"}:
                winner_side = "opponent" if acting_side == "player" else "player"
                loser_side = acting_side
                winner_pool = (
                    [*battle_state.player_active, *battle_state.player_bench]
                    if winner_side == "player"
                    else [*battle_state.opponent_active, *battle_state.opponent_bench]
                )
                loser_pool = (
                    [*battle_state.opponent_active, *battle_state.opponent_bench]
                    if winner_side == "player"
                    else [*battle_state.player_active, *battle_state.player_bench]
                )
                battle_outcome_pre_revive = {
                    "winner_id": battle_state._resolve_side_user_id(winner_pool, default_id="cpu"),
                    "loser_id": battle_state._resolve_side_user_id(loser_pool, default_id="cpu"),
                    "winner_side": winner_side,
                    "loser_side": loser_side,
                }
            else:
                battle_outcome_pre_revive = battle_state.resolve_battle_outcome()
        elif not player_alive_after_action and not opponent_alive_after_action and defender_ko_from_damage_phase:
            acting_side = str(move_context.get("user_side", "")).strip().lower()
            if acting_side in {"player", "opponent"}:
                winner_side = acting_side
                loser_side = "opponent" if winner_side == "player" else "player"
                winner_pool = (
                    [*battle_state.player_active, *battle_state.player_bench]
                    if winner_side == "player"
                    else [*battle_state.opponent_active, *battle_state.opponent_bench]
                )
                loser_pool = (
                    [*battle_state.opponent_active, *battle_state.opponent_bench]
                    if winner_side == "player"
                    else [*battle_state.player_active, *battle_state.player_bench]
                )
                battle_outcome_pre_revive = {
                    "winner_id": battle_state._resolve_side_user_id(winner_pool, default_id="cpu"),
                    "loser_id": battle_state._resolve_side_user_id(loser_pool, default_id="cpu"),
                    "winner_side": winner_side,
                    "loser_side": loser_side,
                }
            else:
                battle_outcome_pre_revive = battle_state.resolve_battle_outcome()
        else:
            battle_outcome_pre_revive = battle_state.resolve_battle_outcome()

        hp_requirement_results: List[Dict[str, Any]] = []
        hp_requirement_processed: set[str] = set()
        hp_requirement_targets = [attacker, *action_targets]
        for hp_character in hp_requirement_targets:
            if not isinstance(hp_character, dict):
                continue
            hp_char_key = _character_action_key(hp_character)
            if hp_char_key in hp_requirement_processed:
                continue
            hp_requirement_processed.add(hp_char_key)
            hp_results = await call_hp_requirement_triggers(hp_character, battle_state)
            if isinstance(hp_results, list):
                hp_requirement_results.extend(hp_results)

        if hp_requirement_results:
            all_effect_results.extend(hp_requirement_results)

        # Surface innate damage multipliers (e.g., Truant) in battle log text.
        # This mirrors scaling-damage style messaging so players can verify boosts.
        if move_has_attack_component and not move_failed and not move_missed and landed_hits > 0:
            try:
                ability_multiplier_for_log = float(get_ability_damage_multiplier(attacker) or 1.0)
            except (TypeError, ValueError):
                ability_multiplier_for_log = 1.0

            if ability_multiplier_for_log > 1.0 + 1e-9:
                move_name = str(move.get("name") or "Move")
                multiplier_text = f"{ability_multiplier_for_log:.2f}".rstrip("0").rstrip(".")
                action_status_messages.append(
                    f"{move_name}'s power was increased by {multiplier_text}x!"
                )

        # Record move use to mark it revealed, but if all targets were immune, clear the cooldown
        battle_state.record_move_use(attacker, move)
        if all_targets_immune and move_has_attack_component:
            state = battle_state.ensure_move_runtime_state(attacker, move)
            state["cooldown_remaining"] = 0

        battle_state.record_move_history(
            actor=attacker,
            actor_side=move_context["user_side"],
            move=move,
            targets=action_targets,
            damage_result={
                "damage": total_damage,
                "ko": defender_ko,
                "ko_by": _character_action_key(attacker) if defender_ko else None,
                "hit_count": landed_hits,
                "attempted_hit_count": effective_hit_count,
                "missed": move_missed,
                "failed": move_failed,
                "fail_reason": fail_reason,
                "breakdown": last_damage_result.get("breakdown", {}),
                "effect_results": all_effect_results,
                "target_summaries": target_summaries,
                "status_messages": action_status_messages,
            },
            effects_applied=effect_types_applied
        )

        results.append({
            "actor_id": actor_id,
            "character": attacker,
            "move": move,
            "target_id": action.get("target_id", _character_action_key(defender)),
            "target_ids": [_character_action_key(target) for target in action_targets],
            "damage": total_damage,
            "ko": defender_ko,
            "self_ko": attacker_ko,
            "hit_count": landed_hits,
            "attempted_hit_count": effective_hit_count,
            "missed": move_missed,
            "failed": move_failed,
            "fail_reason": fail_reason,
            "effectiveness": last_damage_result.get("breakdown", {}).get("type_effectiveness_reason", "normal"),
            "breakdown": last_damage_result.get("breakdown", {}),
            "effect_results": all_effect_results,
            "target_summaries": target_summaries,
            "deferred_damage": delayed_damage_move,
            "status_messages": action_status_messages,
        })
        
        # Check if attacker's freeze thawed (they successfully acted while frozen)
        attacker_status_info = attacker.get("status_info", {})
        if isinstance(attacker_status_info, dict) and attacker_status_info.get("_freeze_thawed"):
            attacker_name = attacker.get("name", "Attacker")
            _clear_character_status(attacker)
            action_status_messages.append(f"{attacker_name} thawed out!")
            attacker_status_info.pop("_freeze_thawed", None)
        
        # Update truant tracking for this character
        update_truant_tracking(attacker, battle_state)
    
    # Resolve delayed effects only if battle has not already ended.
    if battle_outcome_pre_revive is None:
        delayed_effect_results = await _process_delayed_effects(battle_state)
        if battle_outcome_pre_revive is None:
            battle_outcome_pre_revive = battle_state.resolve_battle_outcome()

    # Apply same-turn DOT for statuses inflicted during this turn.
    if battle_outcome_pre_revive is None:
        newly_inflicted_status_results = await _process_newly_inflicted_dot_statuses(battle_state)
        if newly_inflicted_status_results:
            status_turn_results.extend(newly_inflicted_status_results)

        if battle_outcome_pre_revive is None:
            battle_outcome_pre_revive = battle_state.resolve_battle_outcome()

    # STEP: Apply end-of-turn status effects (burn/poison/toxic/etc.)
    # This happens after all character actions, so damage is logged after actions.
    end_of_turn_status_results = await _process_turn_start_status_effects(battle_state)
    status_turn_results.extend(end_of_turn_status_results)

    # Decrement active effects for all characters at turn end
    for character in battle_state.get_all_characters():
        battle_state.decrement_active_effects(character)
    _decrement_end_of_turn_statuses(battle_state)
    _decrement_active_buffs(battle_state)
    _decrement_protection_states(battle_state)

    # End-of-turn statuses (burn/poison/toxic) can KO combatants.
    # Re-resolve outcome here so status KOs terminate the battle immediately.
    if battle_outcome_pre_revive is None:
        battle_outcome_pre_revive = battle_state.resolve_battle_outcome()

    # Simulation-style revives resolve at the very end of the turn.
    # If battle is already over, skip revives and return terminal outcome.
    revive_results: List[Dict[str, Any]] = []
    if battle_outcome_pre_revive is None:
        revive_results = _process_pending_revives(battle_state)

    battle_state.advance_turn()
    
    # Add skipped actions to results
    for skipped in skipped_actions:
        results.append(skipped)
    
    return {
        "turn_order": sorted_actions,
        "results": results,
        "switch_in_results": switch_in_results,
        "field_results": field_results,
        "hp_turn_start_results": hp_turn_start_results,
        "delayed_effect_results": delayed_effect_results,
        "revive_results": revive_results,
        "hazard_results": hazard_results,
        "status_turn_results": status_turn_results,
        "battle_outcome_pre_revive": battle_outcome_pre_revive,
    }

def accuracy_check(attacker: Dict[str, Any], defender: Dict[str, Any], move: Dict[str, Any]) -> bool:
    """
    Determines if a move hits based on its accuracy and effects.
    Returns True if the move hits, False if it misses.
    Supports 'never_miss' effect.
    """
    # Treat NULL accuracy as an implicit never-miss tag for status/support moves.
    raw_accuracy = move.get("accuracy", 100)
    if raw_accuracy is None:
        return True

    # Default to 100 only when accuracy is missing or invalid (non-NULL).
    try:
        accuracy = float(raw_accuracy)
    except (TypeError, ValueError):
        accuracy = 100.0

    # Keep accuracy in a sane range.
    accuracy = max(0.0, min(100.0, accuracy))

    # Move-level never_miss always guarantees hit.
    has_move_never_miss = _move_has_never_miss_effect(move)
    if has_move_never_miss:
        return True

    # If either side has an active never_miss effect, this move cannot miss.
    attacker_effects = attacker.get("active_effects", [])
    defender_effects = defender.get("active_effects", [])
    has_attacker_never_miss = any(effect.get("type") == "never_miss" for effect in attacker_effects)
    if has_attacker_never_miss:
        return True
    if any(effect.get("type") == "never_miss" for effect in defender_effects):
        return True

    # Hardcoded: Plead (protect_guard with name "Plead") is bypassed by Never Miss moves
    # This is special - Plead forces misses, but Never Miss moves still hit through it
    guard_info = defender.get("protect_guard")
    if isinstance(guard_info, dict):
        # If the move or attacker has Never Miss, bypass Plead specifically
        if has_move_never_miss or has_attacker_never_miss:
            # Don't apply Plead's forced miss - the move hits
            pass
        else:
            # Check if this guard is from Plead (hardcoded by move name)
            guard_source = guard_info.get("source_move_name", "")
            if str(guard_source).strip().lower() == "plead":
                # Plead forces a miss (unlike other protective moves that block damage)
                try:
                    if int(guard_info.get("duration", 0)) > 0:
                        return False
                except (TypeError, ValueError):
                    pass

    # Here you could add logic using attacker/defender for accuracy/evasion modifiers
    # For now, just use base accuracy
    if accuracy >= 100.0:
        return True
    return random.uniform(0.0, 100.0) < accuracy


def _resolve_types_from_value(types_value: Any) -> List[int]:
    """Normalize raw type data to a list of integer type IDs."""
    resolved: List[int] = []
    if isinstance(types_value, str):
        resolved = [int(t.strip()) for t in types_value.split(",") if t.strip().isdigit()]
    elif isinstance(types_value, list):
        resolved = [int(t) for t in types_value if isinstance(t, int)]
    elif isinstance(types_value, int):
        resolved = [types_value]
    return resolved

def _get_effective_defender_types(defender: Dict[str, Any]) -> List[int]:
    """
    Return defender type IDs, including active type_change(targets) overrides.

    The latest non-attack_type override wins.
    """
    default_types = _resolve_types_from_value(defender.get("types", ""))
    active_effects = defender.get("active_effects", [])

    for effect in reversed(active_effects):
        if effect.get("type") != "type_change" or effect.get("change") != "targets":
            continue
        if effect.get("type_spec") == "attack_type":
            continue

        override = effect.get("resolved_type_spec", effect.get("type_spec"))
        overridden_types = _resolve_types_from_value(override)
        if overridden_types:
            return overridden_types

    return default_types


def _get_defender_auto_effectiveness_override(defender: Dict[str, Any], move_type_id: Any) -> Optional[str]:
    """Return defender-side auto_effectiveness override for this incoming type, if present."""
    if not isinstance(move_type_id, int):
        return None

    active_effects = defender.get("active_effects", [])
    for effect in reversed(active_effects):
        if effect.get("type") != "type_change" or effect.get("change") != "targets":
            continue
        if effect.get("type_spec") != "attack_type":
            continue
        forced_type_id = effect.get("forced_type_id")
        if forced_type_id != move_type_id:
            continue

        auto_effectiveness = str(effect.get("auto_effectiveness", "resistant")).strip().lower()
        if auto_effectiveness in {"resistant", "super_effective", "immune"}:
            return auto_effectiveness
        return "resistant"
    return None


def _collect_attacker_status_entries(attacker: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect attacker statuses from supported storage shapes."""
    collected: List[Dict[str, Any]] = []

    statuses = attacker.get("statuses", [])
    if isinstance(statuses, list):
        for entry in statuses:
            if isinstance(entry, dict):
                collected.append(entry)

    active_status = attacker.get("active_status") or attacker.get("status")
    if isinstance(active_status, str) and active_status.strip():
        collected.append({"status": active_status.strip()})

    status_info = attacker.get("status_info")
    if isinstance(status_info, dict):
        info_status = status_info.get("status")
        if isinstance(info_status, str) and info_status.strip():
            collected.append({"status": info_status.strip()})

    return collected


def _is_defender_immune_from_active_immunity(
    defender: Dict[str, Any],
    move_type_id: Any,
    move_attribute: Any,
) -> tuple[bool, Optional[str]]:
    """Return whether defender has an active immunity matching move type or attribute."""
    move_attribute_norm = str(move_attribute or "").strip().lower()

    try:
        move_type_id_int = int(move_type_id)
    except (TypeError, ValueError):
        move_type_id_int = None

    def _matches_immunity_spec(immune_to: Any) -> tuple[bool, Optional[str]]:
        if not isinstance(immune_to, dict):
            return (False, None)

        attr_value = immune_to.get("attribute")
        if attr_value is not None:
            attr_norm = str(attr_value).strip().lower()
            if attr_norm and attr_norm == move_attribute_norm:
                return (True, "attribute")

        type_value = immune_to.get("type")
        if type_value is not None and move_type_id_int is not None:
            try:
                if int(type_value) == move_type_id_int:
                    return (True, "type")
            except (TypeError, ValueError):
                pass

        return (False, None)

    active_immunities = defender.get("active_immunities", [])
    if isinstance(active_immunities, list):
        for immunity_entry in active_immunities:
            if not isinstance(immunity_entry, dict):
                continue

            turns_remaining = immunity_entry.get("turns_remaining", -1)
            if isinstance(turns_remaining, (int, float)) and turns_remaining == 0:
                continue

            matched, _ = _matches_immunity_spec(immunity_entry.get("immune_to", {}))
            if matched:
                return (True, "immune")

    active_effects = defender.get("active_effects", [])
    if isinstance(active_effects, list):
        for effect in reversed(active_effects):
            if not isinstance(effect, dict):
                continue

            effect_type = str(effect.get("type", effect.get("effect_type", ""))).strip().lower()
            if effect_type != "immunity":
                continue

            matched, _ = _matches_immunity_spec(effect.get("immune_to", {}))
            if matched:
                return (True, "immune")

    return (False, None)


def _calculate_status_multiplier(
    attacker: Dict[str, Any],
    move_attribute: str,
) -> tuple[float, List[Dict[str, Any]]]:
    """Calculate outgoing status multiplier for the attacker and current move attribute."""
    multiplier = 1.0
    applied: List[Dict[str, Any]] = []

    for status_entry in _collect_attacker_status_entries(attacker):
        status_name_raw = status_entry.get("status")
        if not isinstance(status_name_raw, str):
            continue

        status_name = status_name_raw.strip().lower()
        if status_name == "confusion":
            status_name = "confused"

        status_cfg = STATUS_MULTIPLIERS.get(status_name)
        if not status_cfg:
            continue

        affected_stat = str(status_cfg.get("stat", "")).strip().lower()
        if affected_stat != move_attribute:
            continue

        try:
            status_mult = float(status_cfg.get("multiplier", 1.0))
        except (TypeError, ValueError):
            status_mult = 1.0

        multiplier *= status_mult
        applied.append(
            {
                "status": status_name,
                "stat": affected_stat,
                "multiplier": status_mult,
            }
        )

    return multiplier, applied


def _resolve_move_effects_for_damage(
    move: Dict[str, Any],
    move_context: Dict[str, Any],
) -> List[Any]:
    """Resolve parsed move effects for damage calculation."""
    parsed_effects = move_context.get("parsed_effects")
    if isinstance(parsed_effects, list) and parsed_effects:
        return parsed_effects

    raw_effects = move.get("effects", "[]")
    if isinstance(raw_effects, str):
        return EffectFactory.parse(raw_effects)
    if isinstance(raw_effects, list):
        return EffectFactory.parse(json.dumps(raw_effects))
    return []


def _calculate_move_effect_multiplier(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    move_context: Dict[str, Any],
) -> tuple[float, List[Dict[str, Any]]]:
    """Calculate multiplier contributions from move effects that modify damage."""
    multiplier = 1.0
    applied: List[Dict[str, Any]] = []

    battle_state_obj = move_context.get("battle_state")
    if battle_state_obj is None:
        return multiplier, applied

    parsed_effects = _resolve_move_effects_for_damage(move, move_context)
    for effect in parsed_effects:
        get_mult = getattr(effect, "get_damage_multiplier", None)
        if not callable(get_mult):
            continue

        try:
            raw_effect_mult = get_mult(battle_state=battle_state_obj, user=attacker, target=defender)
            if not isinstance(raw_effect_mult, (int, float, str)):
                continue
            effect_mult = float(raw_effect_mult)
        except Exception:
            continue

        multiplier *= effect_mult
        applied.append(
            {
                "type": getattr(effect, "type", "unknown"),
                "multiplier": effect_mult,
            }
        )

    return multiplier, applied

async def _apply_selected_move_effects(
    effects: List[Any],
    allowed_types: set[str],
    attacker: Dict[str, Any],
    battle_state,
    move_context: Dict[str, Any],
) -> tuple[List[str], List[Dict[str, Any]]]:
    """Apply a selected subset of move effects and collect their outcomes."""
    triggered_types: List[str] = []
    effect_results: List[Dict[str, Any]] = []

    for effect in effects:
        effect_type = getattr(effect, "type", None)
        if effect_type not in allowed_types:
            continue

        # Share same-move effect state for conditional effects (e.g., status_success).
        move_context["_triggered_effect_types_so_far"] = list(triggered_types)
        move_context["_effect_results_so_far"] = list(effect_results)

        try:
            result = await effect.apply(attacker, battle_state, move_context)
            if not isinstance(result, dict):
                result = {
                    "type": effect_type,
                    "triggered": False,
                    "message": "effect returned non-dict result"
                }
        except Exception as exc:
            result = {
                "type": effect_type,
                "triggered": False,
                "error": str(exc),
                "message": f"Error applying effect '{effect_type}'"
            }

        result.setdefault("type", effect_type)
        result.setdefault("triggered", False)
        effect_results.append(result)

        if result.get("triggered"):
            triggered_types.append(effect_type)

    return triggered_types, effect_results

def _prune_ko_target_effect_result(effect_result: Any, ko_target_ids: set[str]) -> Any:
    """Remove/suppress effect payloads that only apply to targets already KO'd by damage."""
    if not isinstance(effect_result, dict):
        return effect_result

    pruned = dict(effect_result)

    raw_targets = pruned.get("targets")
    if isinstance(raw_targets, list):
        kept_targets = []
        for target in raw_targets:
            if not isinstance(target, dict):
                kept_targets.append(target)
                continue
            target_id = _character_action_key(target)
            if target_id in ko_target_ids:
                continue
            kept_targets.append(target)
        pruned["targets"] = kept_targets

    raw_results = pruned.get("results")
    if isinstance(raw_results, list):
        kept_results = []
        for nested in raw_results:
            nested_pruned = _prune_ko_target_effect_result(nested, ko_target_ids)
            if nested_pruned is not None:
                kept_results.append(nested_pruned)
        pruned["results"] = kept_results

    direct_target = pruned.get("target")
    if isinstance(direct_target, dict):
        direct_target_id = _character_action_key(direct_target)
        if direct_target_id in ko_target_ids:
            return None

    direct_target_id = pruned.get("target_id")
    if isinstance(direct_target_id, (int, str)) and str(direct_target_id) in ko_target_ids:
        return None

    nested_after = pruned.get("results")
    targets_after = pruned.get("targets")
    if not pruned.get("error") and pruned.get("type") in {
        "status",
        "stat_boost",
        "omni_boost",
        "heal",
        "protect",
        "extra_turn",
        "switch_ally",
        "ko",
        "pivot",
        "cure_status",
        "conditional_effect",
    }:
        if isinstance(nested_after, list) and not nested_after:
            pruned["triggered"] = False
            pruned["message"] = ""
        if isinstance(targets_after, list) and not targets_after:
            pruned["triggered"] = False
            pruned["message"] = ""

    return pruned

def _prune_ko_target_effect_results(effect_results: List[Dict[str, Any]], ko_target_ids: set[str]) -> List[Dict[str, Any]]:
    """Prune effect results for KO'd targets so post-damage logs remain meaningful."""
    if not ko_target_ids:
        return effect_results

    pruned_results: List[Dict[str, Any]] = []
    for result in effect_results:
        pruned = _prune_ko_target_effect_result(result, ko_target_ids)
        if isinstance(pruned, dict):
            pruned_results.append(pruned)
    return pruned_results


def _prune_blocked_target_effect_result(effect_result: Any, blocked_target_ids: set[str]) -> Any:
    """Remove/suppress effect payloads that target guard-blocked characters."""
    if not isinstance(effect_result, dict):
        return effect_result

    pruned = dict(effect_result)

    raw_targets = pruned.get("targets")
    if isinstance(raw_targets, list):
        kept_targets = []
        for target in raw_targets:
            if not isinstance(target, dict):
                kept_targets.append(target)
                continue
            target_id = _character_action_key(target)
            if target_id in blocked_target_ids:
                continue
            kept_targets.append(target)
        pruned["targets"] = kept_targets

    raw_results = pruned.get("results")
    if isinstance(raw_results, list):
        kept_results = []
        for nested in raw_results:
            nested_pruned = _prune_blocked_target_effect_result(nested, blocked_target_ids)
            if nested_pruned is not None:
                kept_results.append(nested_pruned)
        pruned["results"] = kept_results

    direct_target = pruned.get("target")
    if isinstance(direct_target, dict):
        direct_target_id = _character_action_key(direct_target)
        if direct_target_id in blocked_target_ids:
            return None

    direct_target_id = pruned.get("target_id")
    if isinstance(direct_target_id, (int, str)) and str(direct_target_id) in blocked_target_ids:
        return None

    nested_after = pruned.get("results")
    targets_after = pruned.get("targets")
    if not pruned.get("error") and pruned.get("type") in {
        "status",
        "stat_boost",
        "omni_boost",
        "heal",
        "protect",
        "extra_turn",
        "switch_ally",
        "ko",
        "pivot",
        "cure_status",
        "conditional_effect",
    }:
        if isinstance(nested_after, list) and not nested_after:
            pruned["triggered"] = False
            pruned["message"] = ""
        if isinstance(targets_after, list) and not targets_after:
            pruned["triggered"] = False
            pruned["message"] = ""

    return pruned


def _prune_blocked_target_effect_results(effect_results: List[Dict[str, Any]], blocked_target_ids: set[str]) -> List[Dict[str, Any]]:
    """Prune effect results for guard-blocked targets so blocked hits apply no on-hit effects."""
    if not blocked_target_ids:
        return effect_results

    pruned_results: List[Dict[str, Any]] = []
    for result in effect_results:
        pruned = _prune_blocked_target_effect_result(result, blocked_target_ids)
        if isinstance(pruned, dict):
            pruned_results.append(pruned)
    return pruned_results


def _prune_immune_target_effect_results(effect_results: List[Dict[str, Any]], immune_target_ids: set[str]) -> List[Dict[str, Any]]:
    """Prune effect results for type-immune targets so immune hits apply no on-hit effects."""
    if not immune_target_ids:
        return effect_results

    pruned_results: List[Dict[str, Any]] = []
    for result in effect_results:
        pruned = _prune_blocked_target_effect_result(result, immune_target_ids)
        if isinstance(pruned, dict):
            pruned_results.append(pruned)
    return pruned_results


def _character_action_key(character: Dict[str, Any]) -> str:
    """Build a stable key for action lookup."""
    return character_combat_key(character)


def _build_action_template_map(actions: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Map actor identity to its action template for extra-turn scheduling."""
    templates: Dict[str, Dict[str, Any]] = {}
    for action in actions:
        character = action.get("character")
        if isinstance(character, dict):
            templates[_character_action_key(character)] = action
    return templates


def _enqueue_extra_turn_actions(
    action_queue: List[Dict[str, Any]],
    template_map: Dict[str, Dict[str, Any]],
    extra_turn_queue: List[Dict[str, Any]],
    granted_counts: Dict[str, int],
    max_extra_turns_per_character: int = 1,
) -> int:
    """Convert queued extra-turn targets into executable actions."""
    appended = 0
    while extra_turn_queue:
        target = extra_turn_queue.pop(0)
        if not isinstance(target, dict):
            continue

        target_key = _character_action_key(target)
        if granted_counts.get(target_key, 0) >= max_extra_turns_per_character:
            continue

        template = template_map.get(target_key)
        if not template:
            continue

        extra_action = dict(template)
        extra_action["_extra_turn"] = True
        action_queue.append(extra_action)
        granted_counts[target_key] = granted_counts.get(target_key, 0) + 1
        appended += 1


def _count_alive_characters_on_side(battle_state, user_side: str) -> int:
    """Count living characters (active + bench) on the attacker's side."""
    if str(user_side).strip().lower() == "player":
        roster = list(getattr(battle_state, "player_active", [])) + list(getattr(battle_state, "player_bench", []))
    else:
        roster = list(getattr(battle_state, "opponent_active", [])) + list(getattr(battle_state, "opponent_bench", []))

    alive_count = 0
    for character in roster:
        if isinstance(character, dict) and character.get("hp", 0) > 0:
            alive_count += 1
    return alive_count


def _move_has_self_ko_conditional(parsed_effects: List[Any]) -> bool:
    """True when the move includes a conditional_ko effect with knockout=self."""
    for effect in parsed_effects:
        if getattr(effect, "type", None) != "conditional_ko":
            continue
        if str(getattr(effect, "knockout", "")).strip().lower() == "self":
            return True
    return False


def _move_has_retaliation_conditional(parsed_effects: List[Any]) -> bool:
    """True when the move includes a conditional_ko effect with knockout=others."""
    for effect in parsed_effects:
        if getattr(effect, "type", None) != "conditional_ko":
            continue
        if str(getattr(effect, "knockout", "")).strip().lower() == "others":
            return True
    return False


def _resolve_scaling_damage_bonus(move_context: Dict[str, Any]) -> float:
    """Resolve scaling_damage context payload to a numeric bonus."""
    raw_bonus = move_context.get("scaling_damage", 0)
    if isinstance(raw_bonus, (int, float)):
        return float(raw_bonus)

    if isinstance(raw_bonus, str):
        try:
            return float(raw_bonus)
        except ValueError:
            return 0.0

    if isinstance(raw_bonus, dict) and raw_bonus:
        first_value = next(iter(raw_bonus.values()))
        if isinstance(first_value, (int, float)):
            return float(first_value)

    return 0.0


def _resolve_effective_stat_value(character: Dict[str, Any], stat_name: str) -> float:
    """Resolve stat value with flat and percent boosts.

    Convention:
    - abs(boost) <= 5.0 => percent modifier (e.g. 0.3 means +30%, 3.0 means +300%)
    - abs(boost) > 5.0 => flat modifier (e.g. damage-dealt boosts)
    """
    raw_base = character.get(stat_name, 0)
    try:
        base_value = 0.0 if raw_base is None else float(raw_base)
    except (TypeError, ValueError):
        base_value = 0.0

    raw_boosts = character.get("stat_boosts")
    if not isinstance(raw_boosts, dict):
        return base_value

    raw_boost = raw_boosts.get(stat_name, 0)
    try:
        boost_value = 0.0 if raw_boost is None else float(raw_boost)
    except (TypeError, ValueError):
        boost_value = 0.0

    if abs(boost_value) <= 5.0:
        return base_value + (base_value * boost_value)
    return base_value + boost_value


def _is_delayed_damage_move(parsed_effects: List[Any]) -> bool:
    """Return True when a move defers its damage via delayed effect."""
    for effect in parsed_effects:
        if getattr(effect, "type", None) != "delayed":
            continue
        nested_effects = getattr(effect, "effects", None)
        if not nested_effects:
            return True
    return False


async def _process_delayed_effects(battle_state) -> List[Dict[str, Any]]:
    """Tick delayed effects and execute those due on this turn."""
    delayed_entries = getattr(battle_state, "delayed_effects", [])
    if not isinstance(delayed_entries, list) or not delayed_entries:
        return []

    pending: List[Dict[str, Any]] = []
    executed_results: List[Dict[str, Any]] = []

    for scheduled in delayed_entries:
        if not isinstance(scheduled, dict):
            continue

        created_turn_raw = scheduled.get("created_turn")
        current_turn_raw = getattr(battle_state, "turn_count", 1)
        created_turn: Optional[int] = None
        if isinstance(created_turn_raw, (int, float, str)):
            try:
                created_turn = int(created_turn_raw)
            except (TypeError, ValueError):
                created_turn = None
        try:
            current_turn = int(current_turn_raw)
        except (TypeError, ValueError):
            current_turn = 1

        # Do not tick newly-scheduled entries on the same turn they were created.
        if created_turn is not None and created_turn == current_turn:
            pending.append(scheduled)
            source_move = scheduled.get("source_move")
            user = scheduled.get("user")
            user_name = user.get("name", "User") if isinstance(user, dict) else "User"
            move_name = source_move.get("name") if isinstance(source_move, dict) else "Delayed effect"
            try:
                initial_turns = int(scheduled.get("turns_remaining", 1))
            except (TypeError, ValueError):
                initial_turns = 1
            turn_label = "turn" if initial_turns == 1 else "turns"
            executed_results.append({
                "type": "delayed_countdown",
                "triggered": True,
                "turns_remaining": initial_turns,
                "message": f"**{user_name}'s {move_name}** resolves in **{initial_turns}** {turn_label}.",
            })
            continue

        try:
            turns_remaining = int(scheduled.get("turns_remaining", 0)) - 1
        except (TypeError, ValueError):
            turns_remaining = -1

        if turns_remaining > 0:
            scheduled["turns_remaining"] = turns_remaining
            pending.append(scheduled)

            source_move = scheduled.get("source_move")
            user = scheduled.get("user")
            user_name = user.get("name", "User") if isinstance(user, dict) else "User"
            move_name = source_move.get("name") if isinstance(source_move, dict) else "Delayed effect"
            if turns_remaining == 1:
                countdown = f"**{user_name}'s {move_name}** resolves **next** turn."
            else:
                countdown = f"**{user_name}'s {move_name}** resolves in **{turns_remaining}** turns."
            executed_results.append({
                "type": "delayed_countdown",
                "triggered": True,
                "turns_remaining": turns_remaining,
                "message": countdown,
            })
            continue

        user = scheduled.get("user")
        if not isinstance(user, dict):
            continue

        base_context = scheduled.get("context")
        context = dict(base_context) if isinstance(base_context, dict) else {}
        context["battle_state"] = battle_state

        raw_effect = scheduled.get("effects")
        source_move = scheduled.get("source_move")
        source_target = scheduled.get("source_target")

        # Delayed moves without nested effect payloads execute their stored strike now.
        has_nested_effects = not (
            raw_effect is None
            or (isinstance(raw_effect, list) and not raw_effect)
            or (isinstance(raw_effect, str) and not raw_effect.strip())
        )

        if not has_nested_effects and isinstance(source_move, dict):
            user_name = user.get("name", "User")
            move_name = source_move.get("name", "delayed move")

            target_side_raw = scheduled.get("target_side")
            target_side = str(target_side_raw).strip().lower() if isinstance(target_side_raw, str) else ""
            if target_side not in {"player", "opponent"}:
                user_side = str(context.get("user_side", "player")).strip().lower()
                target_side = "opponent" if user_side == "player" else "player"

            if target_side == "opponent":
                target_pool = battle_state.opponent_active
            else:
                target_pool = battle_state.player_active

            live_targets = [
                target for target in target_pool
                if isinstance(target, dict) and target.get("hp", 0) > 0
            ]

            if live_targets:
                source_target = live_targets[0]
            elif not (isinstance(source_target, dict) and source_target.get("hp", 0) > 0):
                executed_results.append({
                    "type": "delayed_notice",
                    "triggered": False,
                    "message": f"**{user_name}'s {move_name}** failed.",
                })
                continue

            if not accuracy_check(user, source_target, source_move):
                executed_results.append({
                    "type": "delayed_damage",
                    "triggered": False,
                    "missed": True,
                    "message": f"{user_name}'s {move_name} missed {source_target.get('name', 'target')}!"
                })
                continue

            context["move"] = source_move
            context["attacker"] = user
            context["defender"] = source_target
            context["target"] = source_target

            move_type_id = source_move.get("type_id")
            move_type_info = await get_type_info(move_type_id) if isinstance(move_type_id, int) else {}

            damage_result = await calculate_damage(
                user,
                source_target,
                source_move,
                move_type_info or {},
                num_targets=1,
                move_context=context,
                ability_context={},
                status_context={},
            )
            raw_damage = int(damage_result.get("damage", 0) or 0)
            damage_breakdown = damage_result.get("breakdown", {}) if isinstance(damage_result, dict) else {}
            effectiveness_reason = str(damage_breakdown.get("type_effectiveness_reason", "normal") or "normal").strip().lower()
            try:
                effectiveness_multiplier = float(damage_breakdown.get("type_effectiveness_multiplier", 1.0) or 1.0)
            except (TypeError, ValueError):
                effectiveness_multiplier = 1.0

            is_immune = bool(damage_result.get("is_immune", False)) or effectiveness_reason in {
                "immune",
                "auto_immune",
                "tag_immune",
                "ability_attribute_immunity",
                "ability_type_immunity",
            } or abs(effectiveness_multiplier) < 1e-9

            parsed_source_effects = _resolve_move_effects_for_damage(source_move, context)
            bypass_types = _extract_bypass_types(parsed_source_effects)
            mitigated_damage, blocked, block_reason = _apply_protection_to_damage(
                attacker=user,
                defender=source_target,
                move=source_move,
                damage=raw_damage,
                bypass_types=bypass_types,
            )

            source_target["hp"] = max(0, source_target.get("hp", 0) - max(0, mitigated_damage))
            if blocked:
                message = f"{user_name}'s {move_name} was blocked ({block_reason})."
            elif is_immune:
                message = f"{move_name} had no effect on {source_target.get('name', 'target')}!"
            else:
                message = (
                    f"**{source_target.get('name', 'Target')}** took {max(0, mitigated_damage)} damage "
                    f"from **{move_name}**!"
                )

            executed_results.append({
                "type": "delayed_impact",
                "triggered": True,
                "damage": max(0, mitigated_damage),
                "blocked": blocked,
                "block_reason": block_reason,
                "type_effectiveness_reason": effectiveness_reason,
                "type_effectiveness_multiplier": effectiveness_multiplier,
                "immune": is_immune,
                "ko": source_target.get("hp", 0) <= 0,
                "message": message,
            })

            if source_target.get("hp", 0) <= 0:
                executed_results.append({
                    "type": "delayed_damage",
                    "triggered": True,
                    "ko": True,
                    "message": f"{source_target.get('name', 'Target')} was KO'd!",
                })
            continue

        if raw_effect is None:
            continue

        if isinstance(raw_effect, str):
            effects = EffectFactory.parse(raw_effect)
        elif isinstance(raw_effect, list):
            effects = EffectFactory.parse(json.dumps(raw_effect))
        elif isinstance(raw_effect, dict):
            effects = EffectFactory.parse(json.dumps([raw_effect]))
        else:
            effects = []

        for effect in effects:
            try:
                result = await effect.apply(user, battle_state, context)
                if not isinstance(result, dict):
                    result = {
                        "type": getattr(effect, "type", "unknown"),
                        "triggered": False,
                        "message": "delayed effect returned non-dict result"
                    }
            except Exception as exc:
                result = {
                    "type": getattr(effect, "type", "unknown"),
                    "triggered": False,
                    "error": str(exc),
                    "message": "error applying delayed effect"
                }

            executed_results.append(result)

    battle_state.delayed_effects = pending
    return executed_results


async def calculate_damage(
    attacker: Dict[str, Any],
    defender: Dict[str, Any],
    move: Dict[str, Any],
    move_type_info: Dict[str, Any],
    num_targets: int = 1,
    move_context: Dict[str, Any] | None = None,
    ability_context: Dict[str, Any] | None = None,
    status_context: Dict[str, Any] | None = None
) -> Dict[str, Any]:
    """
    Calculate damage.
    
    Formula: Damage = (DAMAGE_CONSTANT × Power × Attack/Defense) × Modifiers
    
    Modifier order:
    1. Targets: 1 / number_of_targets
    2. Weather: 1.0 or weather-based modifier
    3. Random: uniform(0.85, 1.0)
    4. STAB: 1.5 or 1.0
    5. Type Effectiveness: 2.0, 0.5, or 0.0
    6. Status: based on status effect
    7. Move Modifiers: 1.0 or modifier from move effects
    8. Ability: 1.0 or modifier from abilities
    9. Item: 1.0 or modifier from held items
    
    Args:
        attacker: Dict with stats, types, current_hp, max_hp, active_status
        defender: Dict with stats, types, current_hp, max_hp, active_status, weaknesses, resistances, immunities
        move: Dict with power, type_id, effects, etc.
        move_type_info: Dict with type attribute
        num_targets: Number of targets (default 1). Damage reduced for multiple targets.
        move_context: Optional context dict for move effects with:
            - auto_effectiveness: override type effectiveness to "super_effective", "resistant", or "immune"
        ability_context: Optional context dict for ability effects (isolated from move context)
        status_context: Optional context dict for status effects (isolated from move context)
    
    Returns:
        Dict with:
        - damage: Final calculated damage (int)
        - breakdown: Dict with all multipliers applied for debugging/display
        - is_immune: Bool if defender is immune (damage = 0)
    """
    
    # Initialize contexts if not provided
    if move_context is None:
        move_context = {}
    if ability_context is None:
        ability_context = {}
    if status_context is None:
        status_context = {}
    
    breakdown = {}

    # SECTION 1: MOVE DATA
    raw_move_power = move.get("power", 0)

    # If a move payload loses its power value in transit, rehydrate from DB.
    if raw_move_power is None:
        canonical_move = None
        move_id = move.get("id")
        if isinstance(move_id, int):
            canonical_move = await get_move_by_id(move_id)

        if canonical_move is None:
            move_name = move.get("name")
            if isinstance(move_name, str) and move_name.strip():
                canonical_move = await get_move_by_name(move_name)

        if canonical_move is not None:
            raw_move_power = canonical_move.get("power", raw_move_power)
            # Preserve hydrated power on the in-memory move object for later calls.
            move["power"] = raw_move_power

    try:
        move_power = 0.0 if raw_move_power is None else float(raw_move_power)
    except (TypeError, ValueError):
        move_power = 0.0
    move_power = max(0.0, move_power)

    scaling_damage_bonus = _resolve_scaling_damage_bonus(move_context)
    team_up_damage_multiplier = 1.0
    if isinstance(move_context, dict):
        try:
            team_up_damage_multiplier = float(move_context.get("team_up_damage_multiplier", 1.0) or 1.0)
        except (TypeError, ValueError):
            team_up_damage_multiplier = 1.0
    team_up_damage_multiplier = max(0.0, team_up_damage_multiplier)

    effective_move_power = max(0.0, (move_power + scaling_damage_bonus) * team_up_damage_multiplier)

    is_damaging_move = move_power > 0.0
    
    # Move's type attribute (physical, mental, social, manipulation, adaptability)
    move_attribute = move_type_info.get("attribute", "physical")

    # SECTION 2: ATTACKER DATA
    attack_stat = _resolve_effective_stat_value(attacker, move_attribute)
    attack_stat = max(0.0, attack_stat)

    has_ability_immunity, ability_immunity_reason = _is_defender_immune_from_active_immunity(
        defender,
        move.get("type_id"),
        move_attribute,
    )
    if has_ability_immunity:
        breakdown["effectiveness_override_source"] = "defense_ability"
        breakdown["type_effectiveness_multiplier"] = 0.0
        breakdown["type_effectiveness_reason"] = ability_immunity_reason or "ability_immunity"
        breakdown["status_multiplier"] = 1.0
        breakdown["move_multiplier"] = 1.0
        breakdown["ability_multiplier"] = 1.0
        breakdown["item_multiplier"] = 1.0
        breakdown["final_damage"] = 0
        return {
            "damage": 0,
            "breakdown": breakdown,
            "is_immune": True
        }
    
    # Get attacker's types for STAB calculation
    # Types come from database as comma-separated string or list
    attacker_types = []
    attacker_types_raw = attacker.get("types", "")
    if isinstance(attacker_types_raw, str):
        attacker_types = [int(t.strip()) for t in attacker_types_raw.split(",") if t.strip().isdigit()]
    elif isinstance(attacker_types_raw, list):
        attacker_types = attacker_types_raw

    # SECTION 3: DEFENDER DATA
    defense_attribute = DAMAGE_CYCLE.get(move_attribute, "physical")
    defense_stat = _resolve_effective_stat_value(defender, defense_attribute)
    defender_types = _get_effective_defender_types(defender)

    # BASE CALCULATION
    if defense_stat <= 0:
        defense_stat = 1
    
    if is_damaging_move:
        base_damage = ((DAMAGE_CONSTANT * effective_move_power * (attack_stat / defense_stat)) / 50) + 2
    else:
        base_damage = 0.0
    breakdown["base_damage"] = base_damage
    breakdown["damage_constant"] = DAMAGE_CONSTANT
    breakdown["move_power"] = move_power
    breakdown["scaling_damage_bonus"] = scaling_damage_bonus
    breakdown["team_up_damage_multiplier"] = team_up_damage_multiplier
    breakdown["effective_move_power"] = effective_move_power
    breakdown["is_damaging_move"] = is_damaging_move
    breakdown["attack_stat"] = attack_stat
    breakdown["defense_stat"] = defense_stat
    breakdown["move_attribute"] = move_attribute
    breakdown["defense_attribute"] = defense_attribute

    # SECTION 4: TARGETS MODIFIER
    targets_multiplier = 1.0 / num_targets if num_targets > 0 else 1.0
    breakdown["targets_multiplier"] = targets_multiplier

    # SECTION 5: WEATHER/FIELD EFFECTS
    # TODO: weather doesn't currently exist.
    weather_multiplier = 1.0
    breakdown["weather_multiplier"] = weather_multiplier

    # SECTION 6: RANDOM FACTOR
    random_multiplier = random.uniform(0.85, 1.0)
    breakdown["random_multiplier"] = random_multiplier

    # SECTION 7: STAB
    stab_multiplier = 1.0
    move_type_id = move.get("type_id")
    if move_type_id in attacker_types:
        stab_multiplier = 1.5
    breakdown["stab_multiplier"] = stab_multiplier
    breakdown["stab_active"] = stab_multiplier > 1.0

    # SECTION 8: TYPE EFFECTIVENESS
    # Check for auto_effectiveness override from either:
    # 1) offensive move context (move effects), or
    # 2) defender's active type_change(attack_type) entries.
    auto_eff = move_context.get("auto_effectiveness")
    override_source = "offense"
    if auto_eff not in {"super_effective", "resistant", "immune"}:
        auto_eff = _get_defender_auto_effectiveness_override(defender, move_type_id)
        override_source = "defense" if auto_eff in {"super_effective", "resistant", "immune"} else "none"

    type_effectiveness_multiplier = 1.0
    type_effectiveness_reason = "normal"

    if auto_eff == "super_effective":
        type_effectiveness_multiplier = 2.0
        type_effectiveness_reason = "auto_super_effective"
    elif auto_eff == "resistant":
        type_effectiveness_multiplier = 0.5
        type_effectiveness_reason = "auto_resistant"
    elif auto_eff == "immune":
        type_effectiveness_multiplier = 0.0
        type_effectiveness_reason = "auto_immune"
    else:
        for def_type_id in defender_types:
            # Fetch type data for this defender type from database
            type_data = await get_type_info(def_type_id)
            if not type_data:
                continue
            weak_types = [int(t.strip()) for t in (type_data.get("weaknesses") or "").split(",") if t.strip().isdigit()]
            resist_types = [int(t.strip()) for t in (type_data.get("resistances") or "").split(",") if t.strip().isdigit()]
            immune_types = [int(t.strip()) for t in (type_data.get("immunities") or "").split(",") if t.strip().isdigit()]
            if move_type_id in immune_types:
                type_effectiveness_multiplier = 0.0
                type_effectiveness_reason = "immune"
                break
            elif move_type_id in weak_types:
                type_effectiveness_multiplier *= 2.0
                type_effectiveness_reason = "weak"
            elif move_type_id in resist_types:
                type_effectiveness_multiplier *= 0.5
                type_effectiveness_reason = "resistant"

    # Offensive tag-based overrides (e.g., super-effective against a specific target tag)
    tag_override_mode: Optional[str] = None
    tag_override_value: Optional[str] = None
    raw_tag_overrides = move_context.get("tag_effectiveness_overrides", []) if isinstance(move_context, dict) else []
    tag_overrides = raw_tag_overrides if isinstance(raw_tag_overrides, list) else []
    defender_tags = defender.get("tags", []) if isinstance(defender, dict) else []
    if isinstance(defender_tags, str):
        defender_tags = [token.strip() for token in defender_tags.split(",") if token.strip()]
    defender_tag_set = {str(tag).strip().lower() for tag in defender_tags if str(tag).strip()}
    for override_entry in tag_overrides:
        if not isinstance(override_entry, dict):
            continue
        mode = str(override_entry.get("mode", "")).strip().lower()
        tag = str(override_entry.get("tag", "")).strip().lower()
        if mode not in {"super_effective", "resistant", "immune"} or not tag:
            continue
        if tag not in defender_tag_set:
            continue
        tag_override_mode = mode
        tag_override_value = tag
        break

    if tag_override_mode == "super_effective":
        type_effectiveness_multiplier = 2.0
        type_effectiveness_reason = "tag_super_effective"
        override_source = "offense_tag"
    elif tag_override_mode == "resistant":
        type_effectiveness_multiplier = 0.5
        type_effectiveness_reason = "tag_resistant"
        override_source = "offense_tag"
    elif tag_override_mode == "immune":
        type_effectiveness_multiplier = 0.0
        type_effectiveness_reason = "tag_immune"
        override_source = "offense_tag"

    breakdown["effectiveness_override_source"] = override_source

    breakdown["type_effectiveness_multiplier"] = type_effectiveness_multiplier
    breakdown["type_effectiveness_reason"] = type_effectiveness_reason
    if tag_override_value:
        breakdown["type_effectiveness_tag"] = tag_override_value
    if type_effectiveness_multiplier == 0.0:
        breakdown["status_multiplier"] = 1.0
        breakdown["move_multiplier"] = 1.0
        breakdown["ability_multiplier"] = 1.0
        breakdown["item_multiplier"] = 1.0
        breakdown["final_damage"] = 0
        return {
            "damage": 0,
            "breakdown": breakdown,
            "is_immune": True
        }

    # SECTION 9: STATUS EFFECTS
    status_multiplier, status_breakdown = _calculate_status_multiplier(attacker, move_attribute)

    breakdown["status_multiplier"] = status_multiplier
    breakdown["status_effects_applied"] = status_breakdown

    # SECTION 10: MOVE MODIFIERS
    move_multiplier, move_effect_breakdown = _calculate_move_effect_multiplier(
        attacker=attacker,
        defender=defender,
        move=move,
        move_context=move_context,
    )

    breakdown["move_multiplier"] = move_multiplier
    breakdown["move_effect_multipliers"] = move_effect_breakdown

    # SECTION 11: ABILITY MODIFIERS (from active_effects)
    ability_multiplier = get_ability_damage_multiplier(attacker)
    breakdown["ability_multiplier"] = ability_multiplier

    # SECTION 12: HELD ITEM MODIFIERS
    item_multiplier = 1.0
    # TODO: Items not yet implementted.
    breakdown["item_multiplier"] = item_multiplier

    # APPLY ALL MODIFIERS
    final_damage = base_damage
    final_damage *= targets_multiplier
    final_damage *= weather_multiplier
    final_damage *= random_multiplier
    final_damage *= stab_multiplier
    final_damage *= type_effectiveness_multiplier
    final_damage *= status_multiplier
    final_damage *= move_multiplier
    final_damage *= ability_multiplier
    final_damage *= item_multiplier
    
    # Round to integer
    final_damage = int(final_damage)
    
    # Minimum 1 damage if not immune
    if is_damaging_move and final_damage < 1 and type_effectiveness_multiplier > 0:
        final_damage = 1
    
    breakdown["final_damage"] = final_damage
    breakdown["total_multiplier"] = (
        targets_multiplier * weather_multiplier * random_multiplier *
        stab_multiplier * type_effectiveness_multiplier * status_multiplier *
        move_multiplier * ability_multiplier * item_multiplier
    )
    
    return {
        "damage": final_damage,
        "breakdown": breakdown,
        "is_immune": False
    }