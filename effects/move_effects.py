"""
Move Effects System

This module handles all move effects in the battle system.
Effects are parsed from JSON and applied during battle.
"""

import re
import json
import random
from . import hazard_effects
from . import status_effects
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, TYPE_CHECKING
from config import STAT_NAME_MAP, MAX_ACTIVE_BUFFS

if TYPE_CHECKING:
    from utils.battle_utils import BattleState
else:
    BattleState = Any


CHARACTER_OWNER_KEYS: tuple[str, ...] = ("user_id", "owner_user_id", "owner_id", "player_id", "_owner_token")


def _character_combat_key(character: Dict[str, Any], *, side_hint: str | None = None) -> str:
    if not isinstance(character, dict):
        side_token = str(side_hint or "").strip().lower()
        owner_token = f"cpu:{side_token}" if side_token in {"player", "opponent"} else "cpu"
        return f"{owner_token}:runtime:unknown"

    owner_token = None
    for key in CHARACTER_OWNER_KEYS:
        raw_owner = character.get(key)
        if raw_owner not in (None, ""):
            owner_token = str(raw_owner)
            break

    if owner_token is None:
        side_token = str(side_hint or "").strip().lower()
        owner_token = f"cpu:{side_token}" if side_token in {"player", "opponent"} else "cpu"

    char_id = character.get("id")
    if char_id is not None:
        return f"{owner_token}:id:{char_id}"
    return f"{owner_token}:runtime:{id(character)}"

class BaseEffect(ABC):
    """
    Abstract base class for all move effects.
    
    Subclasses implement specific effect logic
    """

    def __init__(self, effect_data: Dict[str, Any]):
        self.type = effect_data.get("type")
        self.targets = effect_data.get("targets", ["target"])
        self.chance = float(effect_data.get("chance", 1.0))
        self.raw_data = effect_data

    def resolve_duration(
        self,
        default: int = -1,
        duration_value: Any = None,
    ) -> Dict[str, Any]:
        """Normalize move effect duration declarations.

        Supported values:
        - int / numeric str: finite duration
        - "while_on_field" / "until_switch": expires on switch event
        - everything else: indefinite (-1)
        """
        duration = self.raw_data.get("duration", default) if duration_value is None else duration_value
        remove_on_switch = False
        turns_remaining = -1

        if isinstance(duration, bool):
            duration = default

        if isinstance(duration, int):
            turns_remaining = duration
        elif isinstance(duration, float) and duration.is_integer():
            turns_remaining = int(duration)
        elif isinstance(duration, str):
            duration_key = duration.strip().lower()
            if duration_key in {"while_on_field", "until_switch"}:
                remove_on_switch = True
                turns_remaining = -1
            else:
                try:
                    turns_remaining = int(duration_key)
                except ValueError:
                    turns_remaining = -1

        return {
            "duration": duration,
            "turns_remaining": turns_remaining,
            "remove_on_switch": remove_on_switch,
        }

    @abstractmethod
    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Apply the effect to targets and return a result payload.
        
        Args:
            user: Character dict using the move
            battle_state: The BattleState object
            context: Optional dict with user_side, move, and other context
        
        Returns:
            Dict with effect results, e.g.:
            {
                "type": "stat_boost",
                "triggered": True,
                "message": "Effect applied!"
            }
        """
        raise NotImplementedError
    
    @staticmethod
    def get_name(obj):
        if isinstance(obj, dict):
            return obj.get("name", "Unknown")
        return str(obj)

    @staticmethod
    def get_names(objs):
        if isinstance(objs, list):
            return ", ".join([BaseEffect.get_name(obj) for obj in objs])
        return BaseEffect.get_name(objs)

    @staticmethod
    def resolve_amount(amount, user, context=None):
        """
        Universal helper to resolve variable/complex amount logic, supports +, -, *, /, and dict-based logic.
        """

        def _resolve_context_damage() -> float:
            """Resolve last damage dealt from live move context or move history fallback."""
            last_damage = 0.0
            if context:
                raw_damage = context.get("last_damage", context.get("damage_dealt", 0))
                if isinstance(raw_damage, (int, float)):
                    last_damage = float(raw_damage)
                else:
                    battle_state = context.get("battle_state")
                    if battle_state and getattr(battle_state, "move_history", None):
                        last_entry = battle_state.move_history[-1]
                        raw_history_damage = (last_entry.get("damage_result") or {}).get("damage", 0)
                        if isinstance(raw_history_damage, (int, float)):
                            last_damage = float(raw_history_damage)
            return last_damage

        def _get_effective_user_stat(stat_name: str) -> float:
            """Immediately return the effective stat value for the user, including boosts."""
            raw_value = user.get(stat_name, 0)
            try:
                base_value = float(raw_value)
            except (TypeError, ValueError):
                base_value = 0.0

            raw_boosts = user.get("stat_boosts")
            if not isinstance(raw_boosts, dict):
                return base_value

            boost_raw = raw_boosts.get(stat_name, 0)
            try:
                boost_value = float(boost_raw)
            except (TypeError, ValueError):
                boost_value = 0.0

            if abs(boost_value) <= 5.0:
                return base_value + (base_value * boost_value)
            return base_value + boost_value
        
        amt = amount
        if isinstance(amt, dict):
            key, value = next(iter(amt.items()))
            if key == "per_shared_tag":
                shared_tags = set(user.get("tags", []))
                if isinstance(user.get("tags", []), str):
                    shared_tags = {t.strip() for t in user["tags"].split(",") if t.strip()}
                return value * len(shared_tags)
            elif key == "lowest_stat":
                stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
                min_stat = min(stat_names, key=lambda s: user.get(s, 0))
                return {min_stat: value}
            elif key == "per_hit":
                hits = 1
                if context:
                    raw_hits = context.get("hit_count")
                    if isinstance(raw_hits, (int, float)):
                        hits = max(1, int(raw_hits))
                    else:
                        battle_state = context.get("battle_state")
                        if battle_state and getattr(battle_state, "move_history", None):
                            last_entry = battle_state.move_history[-1]
                            raw_history_hits = (last_entry.get("damage_result") or {}).get("hit_count", 1)
                            if isinstance(raw_history_hits, (int, float)):
                                hits = max(1, int(raw_history_hits))
                return value * hits
            elif key == "highest_stat":
                stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
                max_stat = max(stat_names, key=lambda s: user.get(s, 0))
                return {max_stat: value}
            elif key == "attack_stat":
                # Get move attribute from move_type_info (physical, mental, social, manipulation, adaptability)
                stat = context.get("move_type_info", {}).get("attribute", "physical") if context else "physical"
                return {stat: value}
            elif key == "damage_dealt":
                last_damage = _resolve_context_damage()
                return {"damage": last_damage * value}
            else:
                # Assume key is a stat name
                return {key: value}
        elif isinstance(amt, str):
            amt_key = amt.strip().lower()
            if amt_key in {"damage_dealt", "last_damage"}:
                return _resolve_context_damage()
            # Math expression: stat1-stat2, stat1+stat2, stat1*stat2, stat1/stat2
            math_pattern = r"([a-zA-Z_]+)\s*([\+\-\*/])\s*([a-zA-Z_]+)"
            match = re.match(math_pattern, amt)
            if match:
                stat1, op, stat2 = match.groups()
                val1 = _get_effective_user_stat(stat1.strip())
                val2 = _get_effective_user_stat(stat2.strip())
                if op == "+":
                    return val1 + val2
                elif op == "-":
                    return val1 - val2
                elif op == "*":
                    return val1 * val2
                elif op == "/":
                    return val1 / val2 if val2 != 0 else 0
            else:
                return _get_effective_user_stat(amt.strip())
        return amt
    
    @staticmethod
    def filter_effects(effects):
        """
        Filter out None, 'None', and {"None": ...} from a list or single effect.
        Returns a filtered list or empty list if nothing valid.
        """
        if isinstance(effects, list):
            return [e for e in effects if e is not None and e != "None" and not (isinstance(e, dict) and list(e.keys()) == ["None"])]
        else:
            if effects is None or effects == "None" or (isinstance(effects, dict) and list(effects.keys()) == ["None"]):
                return []
            else:
                return [effects]

    def should_trigger(self) -> bool:
        """Check if effect triggers based on chance."""
        return random.random() < self.chance

    def get_damage_multiplier(
        self,
        battle_state: BattleState,
        user: Dict[str, Any],
        target: Dict[str, Any],
    ) -> float:
        """
        Override in subclasses that modify damage (e.g., conditional_power).
        Returns a multiplier to apply to base damage.
        """
        return 1.0
    
def _ensure_active_buffs(target: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Ensure character has a mutable active_buffs list."""
    buffs = target.get("active_buffs")
    if not isinstance(buffs, list):
        target["active_buffs"] = []
    return target["active_buffs"]


def _clear_switch_out_stat_buffs(target: Dict[str, Any]) -> None:
    """Reset move-applied stat boosts when a unit leaves the field."""
    target.pop("active_buffs", None)
    target.pop("stat_boosts", None)


def _rebuild_stat_boosts_from_active_buffs(target: Dict[str, Any]) -> None:
    """Recompute aggregate stat boosts from active buff entries."""
    active_buffs = target.get("active_buffs", [])
    if not isinstance(active_buffs, list):
        target.pop("stat_boosts", None)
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
        target["stat_boosts"] = totals
    else:
        target.pop("stat_boosts", None)


def _remove_source_bound_buffs_on_switch_out(battle_state: BattleState, source: Dict[str, Any]) -> None:
    """Drop buffs that are configured to expire when their source leaves the field."""
    source_runtime_id = id(source)
    source_character_id = source.get("id") if isinstance(source, dict) else None

    for target in battle_state.get_all_characters():
        if not isinstance(target, dict):
            continue
        active_buffs = target.get("active_buffs", [])
        if not isinstance(active_buffs, list) or not active_buffs:
            continue

        updated_buffs: List[Dict[str, Any]] = []
        changed = False
        for buff in active_buffs:
            if not isinstance(buff, dict):
                changed = True
                continue

            if not bool(buff.get("remove_when_source_leaves")):
                updated_buffs.append(buff)
                continue

            buff_runtime_id = buff.get("source_runtime_id")
            buff_character_id = buff.get("source_character_id")
            runtime_match = isinstance(buff_runtime_id, int) and buff_runtime_id == source_runtime_id
            character_match = (source_character_id is not None) and (buff_character_id == source_character_id)
            if runtime_match or character_match:
                changed = True
                continue

            updated_buffs.append(buff)

        if changed or len(updated_buffs) != len(active_buffs):
            target["active_buffs"] = updated_buffs
            _rebuild_stat_boosts_from_active_buffs(target)


def _normalize_stat_changes(raw_changes: Dict[str, Any]) -> Dict[str, float]:
    """Normalize stat change payload to non-zero numeric values only."""
    normalized: Dict[str, float] = {}
    for stat, amount in raw_changes.items():
        try:
            val = float(amount)
        except (TypeError, ValueError):
            continue
        if val != 0.0:
            normalized[stat] = val
    return normalized


def _format_effect_duration_suffix(turns_remaining: int, remove_on_switch: bool) -> str:
    """Return a friendly duration suffix for battle text."""
    if remove_on_switch:
        return " until they switch out"
    if isinstance(turns_remaining, int) and turns_remaining > 0:
        turn_label = "turn" if turns_remaining == 1 else "turns"
        return f" for {turns_remaining} {turn_label}"
    return ""


def format_switch_log_line(
    *,
    owner_name: str,
    switched_in_name: str,
    switched_out_name: str | None = None,
    is_manual_switch: bool = False,
) -> str:
    """Format switch/send-out log lines in one place for battle systems."""
    owner = str(owner_name).strip() or "Unknown"
    switched_in = str(switched_in_name).strip() or "Unknown"

    if is_manual_switch and switched_out_name is not None:
        switched_out = str(switched_out_name).strip() or "Unknown"
        return f"**{owner}** switched out **{switched_out}** for **{switched_in}**!"

    return f"**{owner}** sent out **{switched_in}**!"


def _describe_aoe_scope(target_tokens: Any) -> str:
    """Map target tokens to a short natural-language scope phrase."""
    if isinstance(target_tokens, str):
        tokens = [target_tokens]
    elif isinstance(target_tokens, list):
        tokens = [str(token).strip().lower() for token in target_tokens if str(token).strip()]
    else:
        tokens = []

    token_set = set(tokens)
    if token_set & {"everyone", "all", "all_characters"}:
        return "everyone"
    if token_set & {"all_enemies", "enemies", "opponents", "all_opponents"}:
        return "all enemies"
    if token_set & {"all_allies", "allies"}:
        return "all allies"
    if token_set & {"self", "user"}:
        return "themselves"
    return "the target"


def _format_effect_number(value: Any) -> str:
    """Round effect numbers to hundredths and hide trailing .00."""
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "0"

    rounded = round(numeric, 2)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def _format_stat_change_phrase(stat_changes: Dict[str, Any]) -> str:
    """Build a concise, flavor-style stat change phrase."""
    normalized = _normalize_stat_changes(stat_changes)
    if not normalized:
        return "stats shifted"

    if len(normalized) == 1:
        stat, amount = next(iter(normalized.items()))
        stat_name = str(STAT_NAME_MAP.get(stat, stat)).lower()
        verb = "rose" if amount > 0 else "fell"
        return f"{stat_name} {verb} by {_format_stat_amount_text(abs(amount))}"

    positive_values = [value for value in normalized.values() if value > 0]
    negative_values = [value for value in normalized.values() if value < 0]
    if positive_values and not negative_values and len({round(v, 6) for v in positive_values}) == 1:
        return f"stats rose by {_format_stat_amount_text(abs(positive_values[0]))}"
    if negative_values and not positive_values and len({round(v, 6) for v in negative_values}) == 1:
        return f"stats fell by {_format_stat_amount_text(abs(negative_values[0]))}"
    return "stats changed"


def _format_stat_amount_text(amount: Any) -> str:
    """Format a stat delta in player-facing form.

    Convention:
    - |amount| <= 5 => percentage-style boost (0.3 => 30%, 3.0 => 300%)
    - |amount| > 5 => flat-style boost (e.g., damage-dealt boosts)
    """
    try:
        numeric = abs(float(amount))
    except (TypeError, ValueError):
        return "0"

    if numeric <= 5.0:
        return f"{_format_effect_number(numeric * 100)}%"
    return _format_effect_number(numeric)


def _format_stat_label(stat: Any) -> str:
    """Return title-cased stat label for logs."""
    return str(STAT_NAME_MAP.get(stat, stat)).title()


def _resolve_attack_attribute_stat(context: Optional[Dict[str, Any]]) -> str:
    """Resolve the attacking move's attribute into a concrete stat key."""
    default_stat = "physical"
    if not isinstance(context, dict):
        return default_stat

    move_type_info = context.get("move_type_info")
    if not isinstance(move_type_info, dict):
        return default_stat

    attribute_raw = move_type_info.get("attribute", default_stat)
    attribute = str(attribute_raw).strip().lower()
    valid_stats = {str(name).strip().lower() for name in STAT_NAME_MAP.keys()}
    if attribute in valid_stats:
        return attribute

    return default_stat


def _format_stat_label_list(stats: List[Any]) -> str:
    """Return a natural-language list of stat labels."""
    labels = [_format_stat_label(stat) for stat in stats]
    if not labels:
        return "stats"
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return f"{labels[0]} and {labels[1]}"
    return f"{', '.join(labels[:-1])}, and {labels[-1]}"


def _format_multi_stat_change_message(
    user_name: str,
    target_name: str,
    boost_stats: Dict[str, Any],
    duration_suffix: str,
    same_target: bool = False,
) -> Optional[str]:
    """Format explicit multi-stat change text when all deltas share one value/sign."""
    normalized = _normalize_stat_changes(boost_stats)
    if len(normalized) < 2:
        return None

    unique_values = {round(float(value), 6) for value in normalized.values()}
    if len(unique_values) != 1:
        return None

    amount = float(next(iter(normalized.values())))
    amount_text = _format_stat_amount_text(amount)
    # Keep insertion order from original effect payload (JSON order).
    stat_list = _format_stat_label_list(list(normalized.keys()))

    if amount > 0:
        if same_target:
            return f"{target_name}'s {stat_list} stats were raised by {amount_text}{duration_suffix}!"
        return f"{user_name} raised {target_name}'s {stat_list} by {amount_text}{duration_suffix}!"
    if amount < 0:
        if same_target:
            return f"{target_name}'s {stat_list} stats were lowered by {amount_text}{duration_suffix}!"
        return f"{user_name} lowered {target_name}'s {stat_list} by {amount_text}{duration_suffix}!"
    return None


def _format_mixed_stat_change_message(
    user_name: str,
    target_name: str,
    boost_stats: Dict[str, Any],
    duration_suffix: str,
    same_target: bool = False,
) -> Optional[str]:
    """Format explicit mixed multi-stat text (different amounts and/or directions)."""
    normalized = _normalize_stat_changes(boost_stats)
    if len(normalized) < 2:
        return None

    parts: List[str] = []
    for stat, amount in normalized.items():
        stat_label = _format_stat_label(stat)
        amount_text = _format_stat_amount_text(amount)
        try:
            amount_numeric = float(amount)
        except (TypeError, ValueError):
            amount_numeric = 0.0

        if amount_numeric >= 0:
            parts.append(f"{stat_label} was raised by {amount_text}")
        else:
            parts.append(f"{stat_label} was lowered by {amount_text}")

    if not parts:
        return None

    joined_parts = ", ".join(parts[:-1]) + f", and {parts[-1]}" if len(parts) > 2 else " and ".join(parts)
    if same_target:
        return f"{target_name}'s stats changed: {joined_parts}{duration_suffix}!"
    return f"{user_name} changed {target_name}'s stats: {joined_parts}{duration_suffix}!"


def _resolve_variable_stat_key(stat_key: Any, user: Dict[str, Any], context: Optional[Dict[str, Any]]) -> str:
    """Resolve variable stat tokens (lowest/highest/attack_stat) to concrete stat keys."""
    if not isinstance(stat_key, str):
        return str(stat_key)

    key_text = stat_key.strip().lower()
    if key_text not in {"lowest_stat", "highest_stat", "attack_stat"}:
        return stat_key

    resolved = BaseEffect.resolve_amount({key_text: 1.0}, user, context)
    if isinstance(resolved, dict) and resolved:
        resolved_key = next(iter(resolved.keys()))
        return str(resolved_key)

    return stat_key


def _resolve_character_owner_key(character: Any, battle_state: Any) -> Any:
    """Resolve an owner/side key for a character when possible."""
    if not isinstance(character, dict):
        return None

    # Prefer authoritative battle-side membership when available.
    if battle_state is not None:
        if character in getattr(battle_state, "player_active", []) or character in getattr(battle_state, "player_bench", []):
            return "player"
        if character in getattr(battle_state, "opponent_active", []) or character in getattr(battle_state, "opponent_bench", []):
            return "opponent"

    # Fallbacks for any explicit owner/controller metadata.
    for key in ("owner_user_id", "owner_id", "user_id", "player_id", "controller_id", "owner", "side", "team"):
        value = character.get(key)
        if value is not None:
            return value
    return None


def _is_same_character_same_owner(user: Any, target: Any, battle_state: Any) -> bool:
    """True only when user/target represent the same character AND same owner side."""
    if not isinstance(user, dict) or not isinstance(target, dict):
        return False

    # Same runtime object is always same character + owner.
    if target is user:
        return True

    user_id = user.get("id")
    target_id = target.get("id")
    if user_id is None or target_id is None or user_id != target_id:
        return False

    user_owner = _resolve_character_owner_key(user, battle_state)
    target_owner = _resolve_character_owner_key(target, battle_state)
    if user_owner is None or target_owner is None:
        return False

    return user_owner == target_owner


def _extract_tag_set(character: Any) -> set[str]:
    """Normalize a character's tags into a comparable set of strings."""
    if not isinstance(character, dict):
        return set()

    raw_tags = character.get("tags", [])
    if isinstance(raw_tags, str):
        values = [tag.strip() for tag in raw_tags.split(",")]
    elif isinstance(raw_tags, list):
        values = [str(tag).strip() for tag in raw_tags]
    else:
        values = []

    return {tag for tag in values if tag and tag.lower() != "none"}


def _apply_tracked_stat_buff(
    target: Dict[str, Any],
    buff_type: str,
    stat_changes: Dict[str, Any],
    turns_remaining: int,
    remove_on_switch: bool,
    move_name: Optional[str],
) -> tuple[bool, str]:
    """Apply one buff entry to a target if buff-cap allows it."""
    active_buffs = _ensure_active_buffs(target)
    cap_count = sum(
        1
        for buff in active_buffs
        if isinstance(buff, dict) and buff.get("count_toward_buff_cap", True)
    )
    if cap_count >= MAX_ACTIVE_BUFFS:
        return False, "buff_cap_reached"

    normalized_changes = _normalize_stat_changes(stat_changes)
    if not normalized_changes:
        return False, "invalid_stat_changes"

    if "stat_boosts" not in target or not isinstance(target.get("stat_boosts"), dict):
        target["stat_boosts"] = {}

    for stat, amount in normalized_changes.items():
        target["stat_boosts"][stat] = target["stat_boosts"].get(stat, 0) + amount

    active_buffs.append(
        {
            "type": buff_type,
            "stat_changes": normalized_changes,
            "turns_remaining": turns_remaining,
            "remove_on_switch": bool(remove_on_switch),
            "source_move": move_name,
        }
    )
    return True, "applied"

class AOE(BaseEffect):
    """
    Area-of-effect move effect. Applies to all specified targets.
    """
    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        # context should contain 'user_side' ("player" or "opponent")
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)

        # Use pre-resolved action targets for log phrasing when available.
        # This prevents false "hit no one" text when targets were KO'd later
        # in execution order before post-move effect logging runs.
        log_targets = []
        if isinstance(context, dict):
            raw_log_targets = context.get("action_targets_for_log")
            if isinstance(raw_log_targets, list):
                log_targets = [target for target in raw_log_targets if isinstance(target, dict)]
        if not log_targets:
            log_targets = targets

        results = []
        for target in targets:
            # For AOE, just record the target hit.
            results.append({
                "target": target,
                "hit": True,
                "type": "aoe"
            })
        user_name = self.get_name(user)
        return {
            "type": "aoe",
            "triggered": True,
            "targets": targets,
            "results": results,
            "message": (
                f"{user_name} hit {_describe_aoe_scope(self.targets)}!"
                if log_targets
                else f"{user_name}'s move hit no one!"
            )
        }

class Bypass(BaseEffect):
    """
    Bypass effect: allows moves to ignore protection and/or stat changes.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.bypass_type = effect_data.get("bypass")

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        # Bypass can be 'protection', 'stat_changes', or both if effect is stacked
        bypass_types = self.bypass_type
        if isinstance(bypass_types, str):
            bypass_types = [bypass_types]
        elif not isinstance(bypass_types, list):
            bypass_types = []

        return {
            "type": "bypass",
            "triggered": False,
            "bypass_types": bypass_types,
            "message": "",
        }

class ConditionalBoost(BaseEffect):
    """
    Conditional stat boost effect. Applies boost if condition is met.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.condition = effect_data.get("condition")
        self.stat = effect_data.get("stat")
        self.amount = effect_data.get("amount")
        self.stats = effect_data.get("stats")
        duration_meta = self.resolve_duration(default=-1)
        self.duration = duration_meta["duration"]
        self.duration_turns = duration_meta["turns_remaining"]
        self.remove_on_switch = duration_meta["remove_on_switch"]
        self.boost_targets = effect_data.get("targets", ["self"])  # Who gets the boost

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_side = str(context.get("user_side")) if context and context.get("user_side") is not None else "player"
        triggered = False
        trigger_reason = ""

        # Condition evaluation
        if self.condition == "ko_target":
            ko_target_reason = "KO'd target"
            # Prefer current move context; fallback to last move history for legacy callers.
            if context and isinstance(context, dict) and context.get("target_ko"):
                triggered = True
                trigger_reason = ko_target_reason
            else:
                target_summaries = context.get("target_summaries") if isinstance(context, dict) else None
                if isinstance(target_summaries, list) and any(isinstance(s, dict) and s.get("ko") for s in target_summaries):
                    triggered = True
                    trigger_reason = ko_target_reason
                else:
                    move_history = battle_state.move_history[-1] if battle_state.move_history else {}
                    damage_result = move_history.get("damage_result", {})
                    if damage_result.get("ko", False):
                        triggered = True
                        trigger_reason = ko_target_reason
        elif self.condition == "status_success":
            # Prefer current-move context so this check isn't polluted by prior turns.
            context_has_current_effects = bool(context and "_triggered_effect_types_so_far" in context)
            if context_has_current_effects:
                context_effects = context.get("_triggered_effect_types_so_far", [])
                if isinstance(context_effects, list) and "status" in context_effects:
                    triggered = True
                    trigger_reason = "Status applied"
            else:
                # Fallback only for callers that don't pass execution context.
                move_history = battle_state.move_history[-1] if battle_state.move_history else {}
                effects_applied = move_history.get("effects_applied", [])
                if "status" in effects_applied:
                    triggered = True
                    trigger_reason = "Status applied"
        elif self.condition == "target_has_status":
            targets = battle_state.get_targets(self.targets, user, user_side)
            for target in targets:
                # Check for any status key present and not None/empty
                status = target.get("status")
                if status:
                    triggered = True
                    trigger_reason = "Target has status"
                    break
        elif isinstance(self.condition, dict) and "target_has_tag" in self.condition:
            tag = self.condition["target_has_tag"]
            targets = battle_state.get_targets(self.targets, user, user_side)
            for target in targets:
                target_tags = target.get("tags", [])
                if isinstance(target_tags, str):
                    target_tags = [t.strip() for t in target_tags.split(",") if t.strip()]
                if tag in target_tags:
                    triggered = True
                    trigger_reason = f"Target has tag '{tag}'"
                    break

        # If not triggered, return early
        if not triggered:
            return {
                "type": "conditional_boost",
                "triggered": False,
                "message": f"{self.get_name(user)} couldn't trigger the boost effect."
            }

        # Determine boost amount
        boost_stats = {}
        if self.stats:
            boost_stats = self.stats
        elif self.stat and self.amount is not None:
            resolved = BaseEffect.resolve_amount(self.amount, user, context)
            if isinstance(resolved, dict):
                boost_stats = resolved
            else:
                boost_stats = {self.stat: resolved}

        # Apply boost to targets
        boost_targets = self.boost_targets if isinstance(self.boost_targets, list) else ["self"]
        boost_targets = ["self" if str(token).strip().lower() == "user" else token for token in boost_targets]
        targets = battle_state.get_targets(boost_targets, user, user_side)
        if not targets:
            return {
                "type": "conditional_boost",
                "triggered": False,
                "condition": self.condition,
                "reason": "no_boost_targets",
                "message": f"{self.get_name(user)} triggered the boost condition, but no target could be affected."
            }
        results = []
        for target in targets:
            for stat, amt in boost_stats.items():
                # Apply stat boost (add to stat, or record for later turn-based effects)
                if "stat_boosts" not in target:
                    target["stat_boosts"] = {}
                target["stat_boosts"][stat] = target["stat_boosts"].get(stat, 0) + amt
            results.append({
                "target": target,
                "boost_stats": boost_stats,
                "duration": self.duration,
                "type": "conditional_boost"
            })

        target_names = self.get_names(targets)
        user_name = self.get_name(user)
        duration_suffix = _format_effect_duration_suffix(self.duration_turns, self.remove_on_switch)
        if len(targets) == 1 and len(boost_stats) == 1:
            stat_name, stat_amount = next(iter(boost_stats.items()))
            stat_label = _format_stat_label(stat_name)
            amount_text = _format_stat_amount_text(stat_amount)
            target_name = self.get_name(targets[0])
            try:
                amount_numeric = float(stat_amount)
            except (TypeError, ValueError):
                amount_numeric = 0.0
            if amount_numeric >= 0:
                message = f"{target_name}'s {stat_label} stat was raised by {amount_text}{duration_suffix}!"
            else:
                same_target = _is_same_character_same_owner(user, targets[0], battle_state)
                if same_target:
                    message = f"{target_name}'s {stat_label} stat was lowered by {amount_text}{duration_suffix}!"
                else:
                    message = f"{user_name} lowered {target_name}'s {stat_label} stat by {amount_text}{duration_suffix}!"
        else:
            explicit_multi_message = None
            mixed_multi_message = None
            target_name = target_names
            same_target = False
            if len(targets) == 1:
                target_name = self.get_name(targets[0])
                same_target = _is_same_character_same_owner(user, targets[0], battle_state)
                explicit_multi_message = _format_multi_stat_change_message(
                    user_name=user_name,
                    target_name=target_name,
                    boost_stats=boost_stats,
                    duration_suffix=duration_suffix,
                    same_target=same_target,
                )
            if explicit_multi_message:
                message = explicit_multi_message
            else:
                if len(targets) == 1:
                    mixed_multi_message = _format_mixed_stat_change_message(
                        user_name=user_name,
                        target_name=target_name,
                        boost_stats=boost_stats,
                        duration_suffix=duration_suffix,
                        same_target=same_target,
                    )
                if mixed_multi_message:
                    message = mixed_multi_message
                else:
                    stat_phrase = _format_stat_change_phrase(boost_stats)
                    message = f"{target_names}'s {stat_phrase}{duration_suffix} thanks to {user_name}!"
        return {
            "type": "conditional_boost",
            "triggered": True,
            "condition": self.condition,
            "reason": trigger_reason,
            "targets": targets,
            "results": results,
            "message": message
        }

class ConditionalEffect(BaseEffect):
    """
    Conditional effect: applies nested effects based on condition (enemy, ally, random, alternating).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.condition = effect_data.get("condition")
        self.effects = BaseEffect.filter_effects(effect_data.get("effects"))
        self._alternating_index = 0  # For alternating condition

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        applied_results = []

        if not self.effects:
            return {
                "type": "conditional_effect",
                "triggered": False,
                "condition": self.condition,
                "targets": targets,
                "results": [],
                "message": ""
            }

        def _parse_effect_choice(choice: Any) -> List[BaseEffect]:
            if isinstance(choice, list):
                effect_defs = [entry for entry in choice if isinstance(entry, dict)]
            elif isinstance(choice, dict):
                effect_defs = [choice]
            else:
                effect_defs = []

            if not effect_defs:
                return []

            return EffectFactory.parse(json.dumps(effect_defs))

        def _is_enemy_target(target: Dict[str, Any]) -> bool:
            if user_side == "player":
                return target in battle_state.opponent_active or target in battle_state.opponent_bench
            return target in battle_state.player_active or target in battle_state.player_bench

        if self.condition in ("enemy", "ally"):
            for target in targets:
                is_enemy = _is_enemy_target(target)
                if self.condition == "enemy" and not is_enemy:
                    continue
                if self.condition == "ally" and is_enemy:
                    continue

                for eff in self.effects:
                    effect_objs = _parse_effect_choice(eff)
                    for effect_obj in effect_objs:
                        result = await effect_obj.apply(
                            user,
                            battle_state,
                            {**(context or {}), "target": target, "user_side": user_side}
                        )
                        applied_results.append(result)
        elif self.condition == "random":
            # Randomly select one effect to apply to all targets
            if isinstance(self.effects, list) and self.effects:
                eff = random.choice(self.effects)
            else:
                eff = self.effects
            effect_objs = _parse_effect_choice(eff)
            for effect_obj in effect_objs:
                for target in targets:
                    result = await effect_obj.apply(user, battle_state, {**(context or {}), "target": target, "user_side": user_side})
                    applied_results.append(result)
        elif self.condition == "alternating":
            # Alternate between effects each time
            if isinstance(self.effects, list) and self.effects:
                idx = getattr(self, "_alternating_index", 0)
                eff = self.effects[idx % len(self.effects)]
                self._alternating_index = idx + 1
            else:
                eff = self.effects
            effect_objs = _parse_effect_choice(eff)
            for effect_obj in effect_objs:
                for target in targets:
                    result = await effect_obj.apply(user, battle_state, {**(context or {}), "target": target, "user_side": user_side})
                    applied_results.append(result)
        else:
            # Default: apply all effects to all targets
            chosen_effects = self.effects if isinstance(self.effects, list) else [self.effects]
            for eff in chosen_effects:
                effect_objs = _parse_effect_choice(eff)
                for effect_obj in effect_objs:
                    for target in targets:
                        result = await effect_obj.apply(user, battle_state, {**(context or {}), "target": target, "user_side": user_side})
                        applied_results.append(result)

        nested_triggered = any(
            isinstance(result, dict) and result.get("triggered")
            for result in applied_results
        )
        condition_key = str(self.condition or "").strip().lower()
        if nested_triggered and condition_key not in {"random", "alternating"}:
            target_names = self.get_names(targets)
            user_name = self.get_name(user)
            message = f"{user_name} triggered conditional effect ({self.condition}) on {target_names}."
        else:
            message = ""
        return {
            "type": "conditional_effect",
            "triggered": nested_triggered,
            "condition": self.condition,
            "targets": targets,
            "results": applied_results,
            "message": message
        }

class ConditionalFail(BaseEffect):
    """
    Conditional fail effect: determines if a move fails based on various conditions.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.condition = effect_data.get("condition")
        self.chance = float(effect_data.get("chance", 1.0))

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        move = context.get("move") if context else None
        triggered = False
        fail_reason = ""

        def _normalize_tags(raw_tags: Any) -> set[str]:
            normalized_tags: set[str] = set()
            if isinstance(raw_tags, str):
                normalized_tags = {
                    token.strip().lower()
                    for token in raw_tags.split(",")
                    if isinstance(token, str) and token.strip()
                }
            elif isinstance(raw_tags, list):
                normalized_tags = {
                    str(token).strip().lower()
                    for token in raw_tags
                    if str(token).strip()
                }
            return normalized_tags

        def _get_move_family_key(move_data: Optional[Dict[str, Any]]) -> tuple[str, str] | None:
            if not isinstance(move_data, dict):
                return None

            move_tags = _normalize_tags(move_data.get("tags", []))
            if "protect" in move_tags:
                return ("protect_family", "protect")

            move_id = move_data.get("id")
            if move_id is not None:
                return ("move_id", str(move_id))

            move_name = str(move_data.get("name") or "").strip().lower()
            if move_name:
                return ("move_name", move_name)

            return None

        def _get_consecutive_use_streak() -> int:
            if not isinstance(move, dict):
                return 0

            current_family_key = _get_move_family_key(move)
            if current_family_key is None:
                return 0

            user_key = battle_state.get_character_key(user)

            try:
                current_turn = int(getattr(battle_state, "turn_count", 1) or 1)
            except (TypeError, ValueError):
                current_turn = 1

            expected_turn = current_turn - 1
            streak = 0

            for history_entry in reversed(getattr(battle_state, "move_history", [])):
                if not isinstance(history_entry, dict):
                    continue

                actor = history_entry.get("actor")
                if not isinstance(actor, dict):
                    continue
                if battle_state.get_character_key(actor) != user_key:
                    continue

                history_turn = history_entry.get("turn")
                if not isinstance(history_turn, int) or history_turn != expected_turn:
                    break

                history_move = history_entry.get("move")
                if _get_move_family_key(history_move) != current_family_key:
                    break

                streak += 1
                expected_turn -= 1

            return streak

        if self.condition == "consecutive":
            # Consecutive use means the same move family was used on immediately
            # previous turns by this character. The fail chance is applied
            # multiplicatively for each consecutive repeat.
            if move:
                consecutive_streak = _get_consecutive_use_streak()
                if consecutive_streak > 0:
                    try:
                        base_chance = float(self.chance)
                    except (TypeError, ValueError):
                        base_chance = 1.0
                    base_chance = max(0.0, min(1.0, base_chance))
                    effective_chance = base_chance ** consecutive_streak

                    if random.random() < effective_chance:
                        triggered = True
                        fail_reason = (
                            f"Consecutive use: failed with chance {effective_chance:.2f} "
                            f"(streak {consecutive_streak})"
                        )
                        
        elif self.condition == "target_attacked":
            # Fail when the target is not using an attack/damaging move.
            # Prefer this turn's planned move when available, with last-move fallback.
            target = context.get("target") if context else None
            if target:
                target_key = battle_state.get_character_key(target)

                planned_moves = context.get("planned_moves_by_character") if isinstance(context, dict) else None
                candidate_move = None
                if isinstance(planned_moves, dict):
                    raw_planned_move = planned_moves.get(target_key)
                    if isinstance(raw_planned_move, dict):
                        candidate_move = raw_planned_move

                if candidate_move is None:
                    raw_last_move = battle_state.last_move_by_character.get(target_key)
                    if isinstance(raw_last_move, dict):
                        candidate_move = raw_last_move

                has_attack_intent = False
                if isinstance(candidate_move, dict):
                    raw_tags = candidate_move.get("tags", [])
                    normalized_tags: set[str] = set()
                    if isinstance(raw_tags, str):
                        normalized_tags = {
                            token.strip().lower()
                            for token in raw_tags.split(",")
                            if isinstance(token, str) and token.strip()
                        }
                    elif isinstance(raw_tags, list):
                        normalized_tags = {
                            str(token).strip().lower()
                            for token in raw_tags
                            if str(token).strip()
                        }

                    try:
                        move_power = float(candidate_move.get("power", 0) or 0)
                    except (TypeError, ValueError):
                        move_power = 0.0

                    has_attack_intent = ("attack" in normalized_tags) or (move_power > 0)

                if not has_attack_intent:
                    triggered = True
                    fail_reason = "Target did not use a damaging move"
        elif self.condition == "already_used":
            # Move was used by the user previously during the battle
            if move:
                move_id = move.get("id")
                for hist in battle_state.move_history:
                    hist_actor = hist.get("actor") if isinstance(hist, dict) else None
                    same_actor = isinstance(hist_actor, dict) and _character_combat_key(hist_actor) == _character_combat_key(user)
                    if same_actor and hist.get("move", {}).get("id") == move_id:
                        triggered = True
                        fail_reason = "Move already used by user in battle"
                        break
        elif self.condition == "first_turn":
            # Fake Out-style behavior: fail when NOT on the first turn on field.
            turns_on_field = user.get("turns_on_field", 1)
            if isinstance(turns_on_field, (int, float)) and int(turns_on_field) > 1:
                triggered = True
                fail_reason = "Not first turn on field"

        user_name = self.get_name(user)
        target_name = self.get_name(context.get("target", {})) if context else "Unknown"
        return {
            "type": "conditional_fail",
            "triggered": triggered,
            "condition": self.condition,
            "reason": fail_reason,
            "message": f"Conditional fail for {user_name} (target: {target_name}): {fail_reason if triggered else 'No fail'}"
        }

class ConditionalKO(BaseEffect):
    """
    Conditional KO effect: applies nested effects based on knockout scenario (self or others).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.knockout = effect_data.get("knockout")
        self.targets = effect_data.get("targets", ["target"])
        self.effects = BaseEffect.filter_effects(effect_data.get("effects"))

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        applied_results = []
        triggered = False
        trigger_reason = ""

        if self.knockout == "self":
            # User KO's themselves to apply effect to targets
            if user.get("hp", 1) <= 0 or context.get("self_ko", False):
                triggered = True
                trigger_reason = "User KO'd themselves"
                targets = battle_state.get_targets(self.targets, user, context.get("user_side", "player"))
                for eff in (self.effects if isinstance(self.effects, list) else [self.effects]):
                    effect_objs = EffectFactory.parse(json.dumps([eff]))
                    for effect_obj in effect_objs:
                        for target in targets:
                            result = await effect_obj.apply(user, battle_state, {**(context or {}), "target": target})
                            applied_results.append(result)
        elif self.knockout == "others":
            # If someone KOs the user the turn they used the move, apply effect to them
            move_history = battle_state.move_history[-1] if battle_state.move_history else {}
            damage_result = move_history.get("damage_result", {})
            ko_by = damage_result.get("ko_by")
            if ko_by:
                triggered = True
                trigger_reason = "User KO'd by another"
                ko_target = ko_by
                if not isinstance(ko_target, dict):
                    for character in battle_state.get_all_characters():
                        if _character_combat_key(character) == str(ko_by) or character.get("id", id(character)) == ko_by:
                            ko_target = character
                            break
                for eff in (self.effects if isinstance(self.effects, list) else [self.effects]):
                    effect_objs = EffectFactory.parse(json.dumps([eff]))
                    for effect_obj in effect_objs:
                        result = await effect_obj.apply(user, battle_state, {**(context or {}), "target": ko_target})
                        applied_results.append(result)

        user_name = self.get_name(user)
        target_names = ""
        if applied_results:
            # Try to extract target names from results
            target_names = self.get_names([r.get("target", {}) for r in applied_results if r.get("target")])
        return {
            "type": "conditional_ko",
            "triggered": triggered,
            "knockout": self.knockout,
            "reason": trigger_reason,
            "results": applied_results,
            "message": f"Conditional KO effect applied by {user_name} to {target_names}: {trigger_reason if triggered else 'Not triggered'}"
        }

class ConditionalPower(BaseEffect):
    """
    Conditional power effect: applies a multiplier to move power if condition is met.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.condition = effect_data.get("condition")
        self.multiplier = float(effect_data.get("multiplier", 1.0))

    def get_damage_multiplier(
        self,
        battle_state: "BattleState",
        user: Dict[str, Any],
        target: Dict[str, Any],
    ) -> float:
        triggered = False
        if self.condition == "move_after_target":
            # Target moved first (priority or faster)
            move_history = battle_state.move_history[-1] if battle_state.move_history else {}
            actor = move_history.get("actor")
            if isinstance(actor, dict) and isinstance(target, dict) and _character_combat_key(actor) == _character_combat_key(target):
                triggered = True
        elif self.condition == "target_has_item":
            if target and target.get("item"):
                triggered = True
        elif self.condition == "target_has_status":
            if target:
                active_status = target.get("active_status") or target.get("status")
                if active_status:
                    triggered = True
                else:
                    status_info = target.get("status_info")
                    if isinstance(status_info, dict) and status_info.get("status"):
                        triggered = True
                    else:
                        statuses = target.get("statuses", [])
                        if isinstance(statuses, list):
                            for entry in statuses:
                                if isinstance(entry, dict) and entry.get("status"):
                                    triggered = True
                                    break
                                
        elif isinstance(self.condition, dict) and "target_has_tag" in self.condition:
            tag = self.condition["target_has_tag"]
            target_tags = target.get("tags", []) if target else []
            if isinstance(target_tags, str):
                target_tags = [t.strip() for t in target_tags.split(",") if t.strip()]
            if tag in target_tags:
                triggered = True
        return self.multiplier if triggered else 1.0
    
    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        target = context.get("target") if context else None
        multiplier = self.get_damage_multiplier(battle_state, user, target)
        triggered = multiplier != 1.0
        user_name = self.get_name(user)
        target_name = self.get_name(target)
        trigger_reason = ""
        if triggered:
            trigger_reason = f"{user_name} triggered conditional power against {target_name} (multiplier: {multiplier})"
        else:
            trigger_reason = f"{user_name} did not trigger conditional power against {target_name}"
        return {
            "type": "conditional_power",
            "triggered": triggered,
            "condition": self.condition,
            "multiplier": multiplier,
            "reason": trigger_reason,
            "message": trigger_reason
        }

class CureStatus(BaseEffect):
    """
    Cure status effect: removes status from targets with optional chance (defaults to 100%).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.chance = float(effect_data.get("chance", 1.0))
        self.targets = effect_data.get("targets", ["self"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)

        # CureStatus semantic: "all" means all characters on the field, including the user.
        # Keep global BattleState target behavior unchanged and handle this effect locally.
        target_tokens: set[str] = set()
        if isinstance(self.targets, list):
            target_tokens = {
                str(token).strip().lower()
                for token in self.targets
                if isinstance(token, str)
            }
        elif isinstance(self.targets, str):
            target_tokens = {self.targets.strip().lower()}

        includes_all_scope = bool(target_tokens & {"all", "everyone", "all_characters"})
        if includes_all_scope and isinstance(user, dict):
            user_runtime_id = id(user)
            if all(not (isinstance(target, dict) and id(target) == user_runtime_id) for target in targets):
                targets = [user] + [target for target in targets if isinstance(target, dict)]

        results = []
        for target in targets:
            triggered = random.random() < self.chance
            clear_result = status_effects.clear_status_from_character(target) if triggered else {"cured": False}
            status_before = clear_result.get("status_before")

            if clear_result.get("cured"):
                target_name = self.get_name(target)
                same_user_target = _is_same_character_same_owner(user, target, battle_state)
                results.append({
                    "target": target,
                    "cured": True,
                    "status_before": status_before,
                    "type": "cure_status",
                    "message": status_effects.build_status_cure_message(
                        user_name=user_name,
                        target_name=target_name,
                        status_value=status_before,
                        same_user_target=same_user_target,
                    ),
                })
            else:
                results.append({
                    "target": target,
                    "cured": False,
                    "status_before": status_before,
                    "type": "cure_status"
                })

        cure_messages = [
            entry.get("message")
            for entry in results
            if entry.get("cured") and isinstance(entry.get("message"), str)
        ]

        return {
            "type": "cure_status",
            "triggered": any(r["cured"] for r in results),
            "targets": targets,
            "results": results,
            "message": cure_messages[0] if cure_messages else None
        }

class Delayed(BaseEffect):
    """
    Delayed effect: schedules effect application after a specified number of turns.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        duration_meta = self.resolve_duration(default=1)
        self.duration = duration_meta["turns_remaining"] if isinstance(duration_meta["turns_remaining"], int) else 1
        if self.duration < 1:
            self.duration = 1
        self.effects = BaseEffect.filter_effects(effect_data.get("effects"))

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        user_key = battle_state.get_character_key(user) if isinstance(user, dict) else None
        delayed_entries = getattr(battle_state, "delayed_effects", [])
        if isinstance(delayed_entries, list):
            for scheduled in delayed_entries:
                if not isinstance(scheduled, dict):
                    continue

                pending_turns = scheduled.get("turns_remaining", 0)
                try:
                    pending_turns_int = int(pending_turns)
                except (TypeError, ValueError):
                    pending_turns_int = 0
                if pending_turns_int <= 0:
                    continue

                scheduled_user = scheduled.get("user")
                same_user = (
                    user_key is not None
                    and isinstance(scheduled_user, dict)
                    and battle_state.get_character_key(scheduled_user) == user_key
                )

                if same_user:
                    return {
                        "type": "delayed",
                        "triggered": False,
                        "failed": True,
                        "reason": "delayed_already_pending",
                        "message": f"{user_name} already has a delayed move pending!",
                    }

        # Schedule the effect for future application
        scheduled_effect = {
            "turns_remaining": self.duration,
            "effects": self.effects,
            "user": user,
            "context": context,
            "source_move": context.get("move") if isinstance(context, dict) else None,
            "source_target": context.get("target") if isinstance(context, dict) else None,
            "target_side": (
                "opponent"
                if isinstance(context, dict) and str(context.get("user_side", "player")).strip().lower() == "player"
                else "player"
            ),
            "created_turn": getattr(battle_state, "turn_count", 1),
        }
        # Add to battle_state (assume a delayed_effects queue exists or create one)
        if not hasattr(battle_state, "delayed_effects"):
            battle_state.delayed_effects = []
        battle_state.delayed_effects.append(scheduled_effect)
        move_name = "Delayed effect"
        if isinstance(context, dict) and isinstance(context.get("move"), dict):
            move_name = str(context["move"].get("name") or move_name)
        turn_label = "turn" if self.duration == 1 else "turns"
        return {
            "type": "delayed",
            "triggered": True,
            "duration": self.duration,
            "effects": self.effects,
            "message": f"{user_name}'s {move_name} resolves in {self.duration} {turn_label}."
        }

class ExtraTurn(BaseEffect):
    """
    Extra turn effect: allows targets to use their selected move twice in the same turn.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.targets = effect_data.get("targets", ["self"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        for target in targets:
            # Add target to extra_turn_queue for this turn
            if not hasattr(battle_state, "extra_turn_queue"):
                battle_state.extra_turn_queue = []
            battle_state.extra_turn_queue.append(target)
            results.append({
                "target": target,
                "extra_turn": True,
                "type": "extra_turn"
            })
        target_names = self.get_names(targets)
        return {
            "type": "extra_turn",
            "triggered": True,
            "targets": targets,
            "results": results,
            "message": f"{user_name} granted an extra turn to {target_names}."
        }

class Hazard(BaseEffect):
    """
    Hazard effect: applies battlefield hazards using hazard_effects.HazardFactory.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.name = effect_data.get("name")
        self.count = int(effect_data.get("count", 1))
        self.side = effect_data.get("side", "opponent")  # Default to opponent side

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        # Determine which side to apply hazard to
        side = self.side
        if context and "user_side" in context:
            # If user_side is "player", hazard applies to "opponent"; vice versa
            side = "opponent" if context["user_side"] == "player" else "player"
        battlefield = battle_state.battlefield
        # Create hazard instance
        hazard = hazard_effects.HazardFactory.create(self.name, self.count, _character_combat_key(user))
        result = hazard.apply(battlefield, side)
        hazard_display = self.name.replace("_", " ").title()
        count_str = f"{self.count} layer" + ("s" if self.count != 1 else "")
        return {
            "type": "hazard",
            "triggered": True,
            "hazard": self.name,
            "count": self.count,
            "side": side,
            "result": result,
            "user_name": user_name,
            "message": f"{user_name} applied {count_str} of {hazard_display}!"
        }

class Heal(BaseEffect):
    """
    Heal effect: heals targets by percent of user's max HP or drains percent of damage dealt.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.heal_type = effect_data.get("heal_type")
        self.percent = float(effect_data.get("percent", 0.0))
        self.targets = effect_data.get("targets", ["self"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        if self.heal_type == "max_hp":
            for target in targets:
                old_hp = int(target.get("hp", 0) or 0)
                max_hp = int(target.get("max_hp", 100) or 100)
                theoretical_heal = int(user.get("max_hp", 100) * self.percent)
                new_hp = min(old_hp + theoretical_heal, max_hp)
                actual_heal = new_hp - old_hp
                target["hp"] = new_hp
                
                results.append({
                    "target": target,
                    "old_hp": old_hp,
                    "new_hp": new_hp,
                    "actual_healed": actual_heal,
                    "type": "heal",
                    "heal_type": "max_hp"
                })
        elif self.heal_type == "drain":
            # Heal user by percent of damage dealt to targets
            # Damage should be passed in context as "last_damage" from battle system
            old_hp = int(user.get("hp", 0) or 0)
            max_hp = int(user.get("max_hp", 100) or 100)
            total_damage = context.get("last_damage", 0) if context else 0
            theoretical_heal = int(total_damage * self.percent)
            new_hp = min(old_hp + theoretical_heal, max_hp)
            actual_heal = new_hp - old_hp
            user["hp"] = new_hp
            
            results.append({
                "target": user,
                "old_hp": old_hp,
                "new_hp": new_hp,
                "actual_healed": actual_heal,
                "type": "heal",
                "heal_type": "drain"
            })
        
        # Build message(s) based on results
        messages = []
        for r in results:
            r_target = r.get("target")
            actual_heal = r.get("actual_healed", 0)
            old_hp = r.get("old_hp", 0)
            max_hp = int(r_target.get("max_hp", 100) or 100) if isinstance(r_target, dict) else 100
            target_name = self.get_name(r_target)
            same = _is_same_character_same_owner(user, r_target, battle_state)
            by_suffix = "" if same else f" (by {user_name})"
            
            # Check if HP was already full
            if old_hp >= max_hp:
                messages.append(f"{target_name}'s HP was already full!")
            elif actual_heal > 0:
                messages.append(f"{target_name} had their HP restored by {actual_heal}{by_suffix}!")
            else:
                # No healing occurred (shouldn't happen often, but handle it)
                messages.append(f"{target_name}'s HP was already full!")
        
        message = " ".join(messages) if messages else f"Healing had no effect!"
        
        return {
            "type": "heal",
            "triggered": True,
            "heal_type": self.heal_type,
            "percent": self.percent,
            "targets": targets,
            "results": results,
            "message": message
        }
    
class KO(BaseEffect):
    """
    KO effect: instantly knocks out targets, ignoring protection and immunities.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.targets = effect_data.get("targets", ["target"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        for target in targets:
            target["hp"] = 0  # Set HP to 0 to KO
            results.append({
                "target": target,
                "koed": True,
                "type": "ko"
            })
        target_names = self.get_names(targets)
        return {
            "type": "ko",
            "triggered": True,
            "targets": targets,
            "results": results,
            "message": f"{user_name} instantly KO'd {target_names}."
        }

class Multihit(BaseEffect):
    """
    Multihit effect: applies move multiple times based on count (integer, variable, or math).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.count = effect_data.get("count", 1)

    def _resolve_count(self, battle_state, user, context):
        c = self.count
        if isinstance(c, int):
            return c
        if isinstance(c, str):
            # Variable or math
            def get_var(var):
                if var == "active_members":
                    # Count only the user's active side members that are still alive.
                    user_side = context.get("user_side") if isinstance(context, dict) else None
                    if user_side not in {"player", "opponent"}:
                        if user in battle_state.player_active:
                            user_side = "player"
                        elif user in battle_state.opponent_active:
                            user_side = "opponent"
                        else:
                            user_side = "player"

                    active_pool = battle_state.player_active if user_side == "player" else battle_state.opponent_active
                    return sum(1 for member in active_pool if isinstance(member, dict) and member.get("hp", 0) > 0)
                elif var == "alive_members":
                    return sum(1 for m in battle_state.get_all_characters() if m.get("hp", 0) > 0)
                elif var == "dead_members":
                    return sum(1 for m in battle_state.get_all_characters() if m.get("hp", 0) <= 0)
                return 0
            math_pattern = r"([a-zA-Z_]+)\s*([\+\-\*/])\s*([a-zA-Z_]+)"
            match = re.match(math_pattern, c)
            if match:
                left, op, right = match.groups()
                val1 = get_var(left.strip())
                val2 = get_var(right.strip())
                if op == "+":
                    return val1 + val2
                elif op == "-":
                    return val1 - val2
                elif op == "*":
                    return val1 * val2
                elif op == "/":
                    return val1 / val2 if val2 != 0 else 0
            else:
                return get_var(c.strip())
        return 1

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        hits = self._resolve_count(battle_state, user, context)
        return {
            "type": "multihit",
            "triggered": True,
            "count": hits,
            "message": f"{user_name} used multihit ({hits} times)."
        }

class NeverMiss(BaseEffect):
    """
    Never miss effect: moves with this effect never miss under any circumstance.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_name = self.get_name(user)
        return {
            "type": "never_miss",
            "triggered": True,
            "message": f"{user_name}'s move cannot miss!"
        }

class OmniBoost(BaseEffect):
    """
    Omni Boost effect: boosts all stats of the target(s) by amount.
    Supports variable/math amount, chance, and duration.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.amount = effect_data.get("amount", 1)
        self.targets = effect_data.get("targets", ["self"])
        self.chance = float(effect_data.get("chance", 1.0))
        duration_meta = self.resolve_duration(default=-1)
        self.duration = duration_meta["duration"]
        self.duration_turns = duration_meta["turns_remaining"]
        self.remove_on_switch = duration_meta["remove_on_switch"]


    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        amount = BaseEffect.resolve_amount(self.amount, user, context)
        try:
            amount_value = float(amount)
        except (TypeError, ValueError):
            amount_value = 0.0

        buff_stats = {stat: amount_value for stat in STAT_NAME_MAP.keys() if stat != "hp"}
        move_name = None
        if context and isinstance(context.get("move"), dict):
            move_name = context["move"].get("name")
        blocked_target_ids: set = set(context.get("blocked_target_ids", set())) if isinstance(context, dict) else set()

        results = []
        for target in targets:
            if isinstance(target, dict) and _character_combat_key(target) in blocked_target_ids:
                continue
            if random.random() < self.chance:
                applied, reason = _apply_tracked_stat_buff(
                    target=target,
                    buff_type="omni_boost",
                    stat_changes=buff_stats,
                    turns_remaining=self.duration_turns,
                    remove_on_switch=self.remove_on_switch,
                    move_name=move_name,
                )
                results.append({
                    "target": target,
                    "boosted_stats": [stat for stat in STAT_NAME_MAP.keys() if stat != "hp"],
                    "amount": amount_value,
                    "duration": self.duration,
                    "type": "omni_boost",
                    "success": applied,
                    "reason": reason,
                })
            else:
                results.append({
                    "target": target,
                    "boosted_stats": [],
                    "amount": 0,
                    "duration": self.duration,
                    "type": "omni_boost",
                    "success": False
                })
        user_name = self.get_name(user)
        duration_suffix = _format_effect_duration_suffix(self.duration_turns, self.remove_on_switch)
        amount_text = _format_stat_amount_text(amount_value)
        verb = "raised" if amount_value >= 0 else "lowered"
        if len(targets) == 1:
            target = targets[0]
            target_name = self.get_name(target)
            same = _is_same_character_same_owner(user, target, battle_state)
            by_suffix = "" if same else f" (by {user_name})"
            message = f"All of {target_name}'s stats were {verb} by {amount_text}{duration_suffix}{by_suffix}!"
        else:
            target_names = self.get_names(targets)
            message = f"All of {target_names}'s stats were {verb} by {amount_text}{duration_suffix} thanks to {user_name}!"
        return {
            "type": "omni_boost",
            "triggered": any(r["success"] for r in results),
            "targets": targets,
            "results": results,
            "message": message
        }

class Pivot(BaseEffect):
    """
    Pivot effect: user is sent to the bench, and the player must select a new character to send out (besides the user).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.targets = effect_data.get("targets", ["self"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        owner_name = ""
        if isinstance(context, dict):
            owner_name = str(context.get("owner_name", "")).strip()
        if not owner_name:
            owner_name = self.get_name(user)

        user_side = context.get("user_side") if context else "player"
        preferred_switch_target_id = None
        if isinstance(context, dict):
            preferred_switch_target_id = context.get("switch_target_id")
            if preferred_switch_target_id is None and isinstance(context.get("switch_target"), dict):
                preferred_switch_target_id = _character_combat_key(context["switch_target"])

        if user_side == "player":
            active_roster = battle_state.player_active
            bench_roster = battle_state.player_bench
        else:
            active_roster = battle_state.opponent_active
            bench_roster = battle_state.opponent_bench

        selectable = [
            c for c in bench_roster
            if c is not user and isinstance(c, dict) and int(c.get("hp", 0) or 0) > 0 and not bool(c.get("ko", False))
        ]

        if not selectable:
            message = f"{self.get_name(user)} tried to pivot, but no replacements are available!"
            triggered = False
            return {
                "type": "pivot",
                "triggered": triggered,
                "user": user,
                "message": message
            }

        preferred_target = None
        preferred_key = str(preferred_switch_target_id) if preferred_switch_target_id is not None else ""
        if preferred_key:
            preferred_target = next(
                (candidate for candidate in selectable if _character_combat_key(candidate) == preferred_key),
                None,
            )

        new_active = preferred_target or selectable[0]
        switched_out_name = self.get_name(user)

        # Switching out clears temporary stat boosts on the leaving unit.
        _clear_switch_out_stat_buffs(user)

        if user in active_roster:
            active_roster.remove(user)
        if user not in bench_roster:
            bench_roster.append(user)

        if new_active in bench_roster:
            bench_roster.remove(new_active)
        if new_active not in active_roster:
            active_roster.append(new_active)

        _remove_source_bound_buffs_on_switch_out(battle_state, user)

        battle_state.set_just_switched_in(new_active)
        message = format_switch_log_line(
            owner_name=owner_name,
            switched_in_name=self.get_name(new_active),
            switched_out_name=switched_out_name,
            is_manual_switch=True,
        )
        triggered = True
        return {
            "type": "pivot",
            "triggered": triggered,
            "user": user,
            "switched_out": user,
            "switched_in": new_active,
            "message": message
        }

class Protect(BaseEffect):
    """
    Protect effect: two types - 'guard' (all damage reduced to 0, on_fail effects apply to attackers),
    and 'damage_reduction' (all incoming damage reduced by percent for N turns).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.protection = effect_data.get("protection")  # 'guard', 'damage_reduction', or 'redirection'
        self.on_fail = effect_data.get("on_fail", [])  # Only for guard
        self.percent = effect_data.get("percent", 0)  # Only for damage_reduction
        duration_meta = self.resolve_duration(default=1)
        self.duration = duration_meta["turns_remaining"]
        self.targets = effect_data.get("targets", ["self"])
        self.targeting = effect_data.get("targeting")  # Only for redirection; Who to redirect moves from
        self.recipient = effect_data.get("recipient")  # Only for redirection; Who to redirect moves to

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        move_name = None
        if isinstance(context, dict):
            move_payload = context.get("move")
            if isinstance(move_payload, dict):
                move_name = str(move_payload.get("name", "")).strip() or None

        if self.protection == "guard":
            duration = self.duration if self.duration is not None else 1
            for target in targets:
                # Mark the target as protected for N turns
                target["protect_guard"] = {
                    "duration": duration,
                    "on_fail": self.on_fail,
                    "source_move_name": move_name,
                    "source_user_name": self.get_name(user),
                }
                results.append({
                    "target": target,
                    "type": "protect_guard",
                    "duration": duration,
                    "on_fail": self.on_fail,
                    "source_move_name": move_name,
                    "source_user_name": self.get_name(user),
                })
            turn_word = "turn" if duration == 1 else "turns"
            msg = f"{self.get_name(user)} is protected from damage for {duration} {turn_word}!"
        elif self.protection == "damage_reduction":
            percent = self.percent
            duration = self.duration if self.duration is not None else 4
            try:
                percent_value = float(percent)
            except (TypeError, ValueError):
                percent_value = 0.0
            display_percent = percent_value * 100 if abs(percent_value) <= 1.0 else percent_value
            display_percent_text = _format_effect_number(display_percent)
            turn_label = "turn" if duration == 1 else "turns"
            for target in targets:
                target["protect_damage_reduction"] = {
                    "duration": duration,
                    "percent": percent,
                }
                results.append({
                    "target": target,
                    "type": "protect_damage_reduction",
                    "duration": duration,
                    "percent": percent
                })
            msg = f"{self.get_name(user)} takes {display_percent_text}% reduced damage for {duration} {turn_label}!"
        elif self.protection == "redirection":
            duration = self.duration if self.duration is not None else 1
            # Store redirection info on user
            user["protect_redirection"] = {
                "duration": duration,
                "targeting": self.targeting,
                "recipient": self.recipient
            }
            results.append({
                "target": user,
                "type": "protect_redirection",
                "duration": duration,
                "targeting": self.targeting,
                "recipient": self.recipient
            })
            msg = f"{self.get_name(user)} will redirect moves targeting {self.targeting} to {self.recipient} for {duration} turn(s)!"
        else:
            msg = f"{self.get_name(user)} tried to protect, but the protection type is invalid."
        return {
            "type": "protect",
            "triggered": True,
            "protection": self.protection,
            "targets": targets,
            "results": results,
            "message": msg
        }

class Priority(BaseEffect):
    """
    Priority effect: sets the move's priority for turn order resolution.
    Higher numbers go before lower numbers; if equal, initiative is used.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.priority = int(effect_data.get("priority", 0))

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        # Priority is handled in turn order, but we return info for logging/debugging
        user_name = self.get_name(user)
        return {
            "type": "priority",
            "triggered": True,
            "priority": self.priority,
            "message": f"{user_name}'s move has priority {self.priority}."
        }

class Recoil(BaseEffect):
    """
    Recoil effect: deals damage to the user based on percent_max_hp or percent_damage.
    percent_max_hp: set percent of user's max HP.
    percent_damage: set percent of the damage the attack deals to the target.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.percent_max_hp = effect_data.get("percent_max_hp")
        self.percent_damage = effect_data.get("percent_damage")
        self.targets = effect_data.get("targets", ["self"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        def _resolve_percent_multiplier(raw_percent: Any) -> tuple[float, str]:
            """Return decimal multiplier and display label for ratio/percent inputs.

            Supports both styles:
            - 0.1 => 10%
            - 10 => 10%
            """
            try:
                numeric = float(raw_percent)
            except (TypeError, ValueError):
                numeric = 0.0

            if abs(numeric) <= 1.0:
                percent_display = numeric * 100.0
                multiplier = numeric
            else:
                percent_display = numeric
                multiplier = numeric / 100.0

            return multiplier, _format_effect_number(percent_display)

        user_side = context.get("user_side") if context else "player"
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        message_parts: List[str] = []
        for target in targets:
            recoil_amount = 0
            reason = ""
            if self.percent_max_hp is not None:
                multiplier, percent_text = _resolve_percent_multiplier(self.percent_max_hp)
                max_hp = target.get("max_hp", target.get("hp", 1))
                recoil_amount = int(max_hp * multiplier)
                reason = f"{percent_text}% of max HP ({max_hp})"
            elif self.percent_damage is not None:
                multiplier, percent_text = _resolve_percent_multiplier(self.percent_damage)
                damage_dealt = 0
                if context and "damage_dealt" in context:
                    damage_dealt = context["damage_dealt"]
                recoil_amount = int(damage_dealt * multiplier)
                reason = f"{percent_text}% of damage dealt ({damage_dealt})"
            target["hp"] = max(0, target.get("hp", 1) - recoil_amount)
            target_name = self.get_name(target)
            result_message = f"{target_name} took {recoil_amount} recoil damage!"
            results.append({
                "target": target_name,
                "amount": recoil_amount,
                "reason": reason,
                "message": result_message,
            })
            if recoil_amount > 0:
                message_parts.append(result_message)
        return {
            "type": "recoil",
            "triggered": bool(message_parts),
            "results": results,
            "message": " ".join(message_parts),
        }

class RemoveHazards(BaseEffect):
    """
    RemoveHazards effect: removes hazards from side(s): 'self', 'enemies', or 'all'.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.field = effect_data.get("field", "self")

    @staticmethod
    def _format_field_phrase(side_keys: List[str]) -> str:
        """Format side keys as possessive field labels."""
        labels = [f"{side}'s field" for side in side_keys]
        if not labels:
            return "the field"
        if len(labels) == 1:
            return labels[0]
        if len(labels) == 2:
            return f"{labels[0]} and {labels[1]}"
        return f"{', '.join(labels[:-1])}, and {labels[-1]}"

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        user_side = context.get("user_side") if context else "player"
        removed_fields: List[str] = []

        if self.field == "self":
            side_key = "player" if user_side == "player" else "opponent"
            removed_fields = hazard_effects.clear_hazards_for_sides(battle_state.battlefield, [side_key])
        elif self.field == "enemies":
            side_key = "opponent" if user_side == "player" else "player"
            removed_fields = hazard_effects.clear_hazards_for_sides(battle_state.battlefield, [side_key])
        elif self.field == "all":
            removed_fields = hazard_effects.clear_hazards_for_sides(
                battle_state.battlefield,
                ["player", "opponent"],
            )
        else:
            return {
                "type": "remove_hazards",
                "triggered": False,
                "message": f"Invalid side selector: {self.field}"
            }

        user_name = self.get_name(user)
        field_phrase = self._format_field_phrase(removed_fields)

        return {
            "type": "remove_hazards",
            "triggered": bool(removed_fields),
            "field": self.field,
            "removed_fields": removed_fields,
            "message": (
                f"{user_name} removed all hazards from {field_phrase}!"
                if removed_fields
                else None
            )
        }

class ScalingDamage(BaseEffect):
    """
    ScalingDamage effect: increases the base power of the move by 'scale'.
    'scale' can be a number, variable (highest_stat, lowest_stat, {"per_tag": "tag"}, etc.), or math expression (stat1-stat2, stat1+stat2).
    Optional: 'increase' (amount to increase per turn), 'duration' (duration).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.scale = effect_data.get("scale", 0)
        self.increase = effect_data.get("increase")
        duration_meta = self.resolve_duration(default=1)
        self.duration = duration_meta["turns_remaining"]

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        # Resolve scale using the universal helper
        scale_value = BaseEffect.resolve_amount(self.scale, user, context)
        # If scale is a variable (e.g., per_tag), multiply by increase if provided
        if self.increase is not None:
            try:
                inc = float(self.increase)
            except Exception:
                inc = 1
            # If scale_value is a dict (e.g., {"per_tag": N}), use the value
            if isinstance(scale_value, dict):
                # Use the first value in the dict
                n = list(scale_value.values())[0]
                try:
                    n = float(n)
                except (TypeError, ValueError):
                    n = 0
                scale_value = n * inc
            elif isinstance(scale_value, (int, float)):
                scale_value = scale_value * inc
        try:
            scale_numeric = float(scale_value)
        except (TypeError, ValueError):
            scale_numeric = 0.0

        if abs(scale_numeric) < 1e-9:
            if context is not None:
                context["scaling_damage"] = 0
                context["scaling_damage_turns"] = 0
            return {
                "type": "scaling_damage",
                "triggered": False,
                "scale": 0,
                "duration": 0,
                "message": "",
            }

        duration = self.duration if self.duration is not None else 1
        # Store scaling info in context for use in damage calculation
        if context is not None:
            context["scaling_damage"] = scale_numeric
            context["scaling_damage_turns"] = duration
        move_name = None
        if context and isinstance(context.get("move"), dict):
            move_name = str(context["move"].get("name", "")).strip() or None

        scale_text = _format_effect_number(scale_numeric)
        duration_suffix = ""
        if isinstance(duration, int) and duration > 1:
            turn_label = "turn" if duration == 1 else "turns"
            duration_suffix = f" for {duration} {turn_label}"

        if move_name:
            message = f"{move_name}'s power was increased by {scale_text}{duration_suffix}!"
        else:
            user_name = self.get_name(user)
            message = f"{user_name}'s move power was increased by {scale_text}{duration_suffix}!"

        return {
            "type": "scaling_damage",
            "triggered": True,
            "scale": scale_numeric,
            "duration": duration,
            "message": message
        }

class StatBoost(BaseEffect):
    """
    StatBoost effect: boosts stats for targets.
    - 'stat', 'amount', 'targets', optional 'chance', optional 'duration'
    - 'stats' dict, 'targets', optional 'chance', optional 'duration'
    Stat and amount can be variables or math expressions.
    Defaults: chance=1.0, duration=-1 (never expires)
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.stat = effect_data.get("stat")
        self.amount = effect_data.get("amount")
        self.stats = effect_data.get("stats")
        self.targets = effect_data.get("targets", ["self"])
        self.chance = float(effect_data.get("chance", 1.0))
        duration_meta = self.resolve_duration(default=-1)
        self.duration = duration_meta["duration"]
        self.duration_turns = duration_meta["turns_remaining"]
        self.remove_on_switch = duration_meta["remove_on_switch"]

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_side = str(context.get("user_side")) if context and context.get("user_side") is not None else "player"
        if random.random() > self.chance:
            return {
                "type": "stat_boost",
                "triggered": False,
                "message": f"{self.get_name(user)}'s stat boost didn't activate."
            }

        move_name = None
        if context and isinstance(context.get("move"), dict):
            move_name = str(context["move"].get("name", "")).strip() or None

        per_shared_tag_value = None
        if isinstance(self.amount, dict):
            per_shared_tag_value = self.amount.get("per_shared_tag")

        shared_tag_count = None
        if per_shared_tag_value is not None:
            ally_targets = battle_state.get_targets(["allies"], user, user_side)
            user_name = self.get_name(user)
            move_label = move_name or "that move"
            if not ally_targets:
                return {
                    "type": "stat_boost",
                    "triggered": False,
                    "targets": [],
                    "results": [],
                    "duration": self.duration,
                    "message": f"{user_name} couldn't use {move_label} without an ally!",
                }

            ally = ally_targets[0]
            shared_tag_count = len(_extract_tag_set(user) & _extract_tag_set(ally))
            if shared_tag_count <= 0:
                return {
                    "type": "stat_boost",
                    "triggered": False,
                    "targets": ally_targets,
                    "results": [],
                    "duration": self.duration,
                    "message": f"{user_name} and {self.get_name(ally)} shared no tags, so {move_label} failed!",
                }

            try:
                resolved_shared_amount = float(per_shared_tag_value) * shared_tag_count
            except (TypeError, ValueError):
                resolved_shared_amount = 0.0
        # Determine boost stats
        boost_stats = {}
        if self.stats:
            # Multiple stats
            for stat, amt in self.stats.items():
                resolved_stat = _resolve_variable_stat_key(stat, user, context)
                resolved_amt = BaseEffect.resolve_amount(amt, user, context)
                if isinstance(resolved_amt, dict):
                    for nested_stat, nested_amount in resolved_amt.items():
                        key_name = str(nested_stat)
                        boost_stats[key_name] = boost_stats.get(key_name, 0) + nested_amount
                else:
                    key_name = str(resolved_stat)
                    boost_stats[key_name] = boost_stats.get(key_name, 0) + resolved_amt
        elif self.stat and self.amount is not None:
            if shared_tag_count is not None:
                resolved_amt = resolved_shared_amount
            else:
                resolved_amt = BaseEffect.resolve_amount(self.amount, user, context)
            resolved_stat = _resolve_variable_stat_key(self.stat, user, context)
            # If stat is a variable (e.g., lowest_stat, highest_stat, attack_stat, all)
            if resolved_stat == "all":
                for stat in STAT_NAME_MAP.keys():
                    if stat != "hp":
                        boost_stats[stat] = resolved_amt
            elif isinstance(resolved_amt, dict):
                boost_stats = resolved_amt
            else:
                boost_stats[str(resolved_stat)] = resolved_amt
        else:
            return {
                "type": "stat_boost",
                "triggered": False,
                "message": f"{self.get_name(user)} tried to boost stats, but the effect data is invalid."
            }
        # Apply boost to targets
        targets = battle_state.get_targets(self.targets, user, user_side)
        blocked_target_ids: set = set(context.get("blocked_target_ids", set())) if isinstance(context, dict) else set()
        user_name = self.get_name(user)

        if not targets:
            return {
                "type": "stat_boost",
                "triggered": False,
                "targets": [],
                "results": [],
                "duration": self.duration,
                "message": f"{user_name} had no valid target for this stat boost.",
            }

        results = []
        for target in targets:
            if isinstance(target, dict) and _character_combat_key(target) in blocked_target_ids:
                continue
            applied, reason = _apply_tracked_stat_buff(
                target=target,
                buff_type="stat_boost",
                stat_changes=boost_stats,
                turns_remaining=self.duration_turns,
                remove_on_switch=self.remove_on_switch,
                move_name=move_name,
            )
            results.append({
                "target": target,
                "boost_stats": boost_stats,
                "duration": self.duration,
                "type": "stat_boost",
                "success": applied,
                "reason": reason,
            })
        target_names = self.get_names(targets)
        duration_suffix = _format_effect_duration_suffix(self.duration_turns, self.remove_on_switch)
        target_name = user_name
        same_target = False
        if len(targets) == 1 and len(boost_stats) == 1:
            stat_name, stat_amount = next(iter(boost_stats.items()))
            stat_label = _format_stat_label(stat_name)
            amount_text = _format_stat_amount_text(stat_amount)
            target_name = self.get_name(targets[0])
            try:
                amount_numeric = float(stat_amount)
            except (TypeError, ValueError):
                amount_numeric = 0.0
            if amount_numeric >= 0:
                message = f"{target_name}'s {stat_label} stat was raised by {amount_text}{duration_suffix}!"
            else:
                same_target = _is_same_character_same_owner(user, targets[0], battle_state)
                if same_target:
                    message = f"{target_name}'s {stat_label} stat was lowered by {amount_text}{duration_suffix}!"
                else:
                    message = f"{user_name} lowered {target_name}'s {stat_label} stat by {amount_text}{duration_suffix}!"
        else:
            explicit_multi_message = None
            if len(targets) == 1:
                target_name = self.get_name(targets[0])
                same_target = _is_same_character_same_owner(user, targets[0], battle_state)
                explicit_multi_message = _format_multi_stat_change_message(
                    user_name=user_name,
                    target_name=target_name,
                    boost_stats=boost_stats,
                    duration_suffix=duration_suffix,
                    same_target=same_target,
                )
            if explicit_multi_message:
                message = explicit_multi_message
            else:
                mixed_multi_message = _format_mixed_stat_change_message(
                    user_name=user_name,
                    target_name=target_name,
                    boost_stats=boost_stats,
                    duration_suffix=duration_suffix,
                    same_target=same_target if len(targets) == 1 else False,
                )
                if mixed_multi_message:
                    message = mixed_multi_message
                else:
                    stat_phrase = _format_stat_change_phrase(boost_stats)
                    message = f"{target_names}'s {stat_phrase}{duration_suffix} thanks to {user_name}!"
        return {
            "type": "stat_boost",
            "triggered": any(r.get("success") for r in results),
            "targets": targets,
            "results": results,
            "duration": self.duration,
            "message": message
        }

class Status(BaseEffect):
    """
    Status effect: applies a status condition to targets.
    - 'status': {burn, charm, poison, toxic, freeze, confused, trapped, flinched}, 'targets', optional 'chance', optional 'duration'
    - 'status': 'random', 'targets', optional 'chance', optional 'duration' (random cannot be trap/flinch)
    Defaults: chance=1.0, duration=-1
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.status = effect_data.get("status")
        self.targets = effect_data.get("targets", ["target"])
        self.chance = float(effect_data.get("chance", 1.0))
        duration_meta = self.resolve_duration(default=-1)
        self.duration = duration_meta["duration"]
        self.duration_turns = duration_meta["turns_remaining"]
        self.remove_on_switch = duration_meta["remove_on_switch"]

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        # Always ensure user_side is a string
        user_side = "player"
        if context and isinstance(context, dict):
            user_side_val = context.get("user_side")
            if user_side_val is not None:
                user_side = str(user_side_val)
        if random.random() > self.chance:
            return {
                "type": "status",
                "triggered": False,
                "message": f"{self.get_name(user)}'s status move failed to take hold."
            }
        # Determine which status to apply
        status_to_apply = self.status
        if status_to_apply == "random":
            # Exclude trap/flinch from random
            possible = [s for s in status_effects.StatusFactory.STATUS_REGISTRY.keys() if s not in ("trap", "flinch")]
            status_to_apply = random.choice(possible)
        # Enforce status_type is str
        if not isinstance(status_to_apply, str):
            return {
                "type": "status",
                "triggered": False,
                "message": f"Invalid status type: {status_to_apply}"
            }
        # Validate status type early so we can return a clear error.
        try:
            status_effects.StatusFactory.create(str(status_to_apply), duration=self.duration)
        except Exception as e:
            return {
                "type": "status",
                "triggered": False,
                "message": f"Invalid status: {status_to_apply} ({e})"
            }
        # Apply to targets
        # In runtime execution, honor explicit selected target for single-target status moves.
        targets = battle_state.get_targets(self.targets, user, user_side)
        normalized_target_tokens: set[str] = set()
        if isinstance(self.targets, list):
            normalized_target_tokens = {
                str(token).strip().lower()
                for token in self.targets
                if isinstance(token, str)
            }

        is_single_target = normalized_target_tokens == {"target"} or (
            "target" in normalized_target_tokens
            and not (normalized_target_tokens & {"all", "allies", "enemies", "self"})
        )
        context_target = context.get("target") if isinstance(context, dict) else None
        if is_single_target and isinstance(context_target, dict):
            targets = [context_target]

        results = []
        requested_status = str(status_to_apply).strip().lower()
        blocked_target_ids: set = set(context.get("blocked_target_ids", set())) if isinstance(context, dict) else set()
        turn_marker: int | None = None
        try:
            resolved_turn = int(getattr(battle_state, "turn_count", 0) or 0)
            if resolved_turn > 0:
                turn_marker = resolved_turn
        except (TypeError, ValueError):
            turn_marker = None

        for target in targets:
            if not isinstance(target, dict):
                continue
            target_id = _character_combat_key(target)
            if target_id in blocked_target_ids:
                continue

            source_id = _character_combat_key(user)
            apply_result = status_effects.apply_status_to_character(
                character=target,
                status_type=str(status_to_apply),
                duration=self.duration,
                source_id=source_id,
                source_name=user.get("name", "Unknown"),
                inflicted_turn=turn_marker,
            )
            results.append({
                "target": target,
                "status": apply_result.get("status", requested_status),
                "duration": apply_result.get("duration", self.duration),
                "type": "status",
                "success": bool(apply_result.get("success")),
                "reason": apply_result.get("reason"),
            })

        applied_results = [entry for entry in results if entry.get("success")]
        target_names = self.get_names(targets)
        user_name = self.get_name(user)
        duration_suffix = _format_effect_duration_suffix(self.duration_turns, self.remove_on_switch)
        status_label = str(status_to_apply).strip().lower()
        status_display = status_effects.get_status_display_name(status_label)
        same_user_target = (
            len(applied_results) == 1
            and _is_same_character_same_owner(user, applied_results[0].get("target"), battle_state)
        )
        if not applied_results:
            return {
                "type": "status",
                "triggered": False,
                "status": status_to_apply,
                "targets": targets,
                "results": results,
                "duration": self.duration,
                "message": f"{user_name} couldn't inflict {status_display} on {target_names}!"
            }

        return {
            "type": "status",
            "triggered": True,
            "status": status_to_apply,
            "targets": targets,
            "results": results,
            "duration": self.duration,
            "message": status_effects.build_status_application_message(
                status_type=status_label,
                user_name=user_name,
                target_names=target_names,
                duration_suffix=duration_suffix,
                same_user_target=same_user_target,
            ),
        }

class StealItem(BaseEffect):
    """
    Steal Item effect: user attempts to steal item from targets.
    - If user has no item: user equips stolen item from target.
    - If user already has item: target loses item, but user does not gain it.
    - Supports optional 'chance' (default 1.0) and 'on_fail' (effect or None).
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.targets = effect_data.get("targets", ["target"])
        self.chance = float(effect_data.get("chance", 1.0))
        self.on_fail = effect_data.get("on_fail")

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        triggered = random.random() <= self.chance
        user_name = self.get_name(user)
        user_item = user.get("item")
        user_had_item = user_item is not None
        user_side = "player"
        if context and isinstance(context, dict):
            user_side_val = context.get("user_side")
            if user_side_val is not None:
                user_side = str(user_side_val)
        targets = battle_state.get_targets(self.targets, user, user_side)
        results = []
        messages = []
        if not triggered:
            # If on_fail is present, return it for the caller to handle (array of effect dicts)
            return {
                "type": "steal_item",
                "triggered": False,
                "on_fail": self.on_fail if self.on_fail else None,
                "message": f"{user_name} failed to steal an item."
            }
        for target in targets:
            target_name = self.get_name(target)
            target_item = target.get("item")
            if not target_item:
                messages.append(f"{target_name} has no item to steal.")
                results.append({
                    "target": target,
                    "success": False,
                    "reason": "no_item"
                })
                continue
            # Remove item from target
            target["item"] = None
            if not user_had_item:
                # User gains the item
                user["item"] = target_item
                messages.append(f"{user_name} stole {target_item} from {target_name}!")
                results.append({
                    "target": target,
                    "success": True,
                    "item_stolen": target_item,
                    "user_gained": True
                })
            else:
                # User does not gain the item, it disappears
                messages.append(f"{user_name} could not equip {target_item} from {target_name} (already holding an item). {target_name}'s item disappeared!")
                results.append({
                    "target": target,
                    "success": True,
                    "item_stolen": target_item,
                    "user_gained": False
                })
        return {
            "type": "steal_item",
            "triggered": True,
            "results": results,
            "message": " ".join(messages)
        }

class SwitchAlly(BaseEffect):
    """
    SwitchAlly effect: swaps the user's active slot with their ally's active slot.
    Fails if the second active slot is empty or does not exist.
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        user_side = str(context.get("user_side")) if context and context.get("user_side") is not None else "player"
        if user_side == "player":
            active = battle_state.player_active
        else:
            active = battle_state.opponent_active
        # Find user's index in active
        try:
            user_idx = active.index(user)
        except ValueError:
            return {
                "type": "switch_ally",
                "triggered": False,
                "message": f"{self.get_name(user)} is not in the active slots."
            }
        # Ally is the other active slot (assume 2v2, so index 0/1)
        ally_idx = 1 if user_idx == 0 else 0
        if ally_idx >= len(active) or active[ally_idx] is None:
            return {
                "type": "switch_ally",
                "triggered": False,
                "message": f"No ally to switch with for {self.get_name(user)}."
            }
        # Swap user and ally
        ally = active[ally_idx]
        active[user_idx], active[ally_idx] = active[ally_idx], active[user_idx]
        return {
            "type": "switch_ally",
            "triggered": True,
            "user": user,
            "ally": ally,
            "message": f"{self.get_name(user)} switched places with {self.get_name(ally)}!"
        }

class TypeChange(BaseEffect):
    """
    TypeChange effect: changes the user's (or move's) type to a specific type or a variable.
    Supports flags to make a move automatically super effective, resistant, or immune regardless of the target's type.
    
    Example effect_data:
        {
            "type": "type_change",
            "change": "move",  # or "user"
            "type": 3,  # type id or variable
            "auto_effectiveness": "super_effective"  # or "resistant", "immune", or None
        }
    """
    def __init__(self, effect_data: Dict[str, Any]):
        super().__init__(effect_data)
        self.change = effect_data.get("change", "move")  # "targets" or "move"
        self.new_type_value = effect_data.get("new_type")  # type id, name, or variable
        self.auto_effectiveness = effect_data.get("auto_effectiveness")  # "super_effective", "resistant", "immune", or None
        self.targets = effect_data.get("targets", ["user"])

    async def apply(
        self,
        user: Dict[str, Any],
        battle_state: "BattleState",
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        change_target = self.change
        new_type_value = self.new_type_value
        auto_eff = self.auto_effectiveness
        messages = []
        results = []

        def _extract_super_effective_tag(value: Any) -> Optional[str]:
            if isinstance(value, dict):
                tag_value = value.get("super_effective_on_tag")
                if isinstance(tag_value, str) and tag_value.strip():
                    return tag_value.strip()
                return None
            if isinstance(value, list):
                for entry in value:
                    if not isinstance(entry, dict):
                        continue
                    tag_value = entry.get("super_effective_on_tag")
                    if isinstance(tag_value, str) and tag_value.strip():
                        return tag_value.strip()
            return None

        # If new_type_value is a variable, set auto_effectiveness and skip type assignment
        resolved_type = new_type_value
        auto_eff_flag = auto_eff
        super_effective_tag = _extract_super_effective_tag(new_type_value)

        # Always parse targets for consistency (like ability_effects)
        user_side = str(context.get("user_side")) if context and context.get("user_side") is not None else "player"
        # Use self.targets for resolving, default is ["user"]
        targets = battle_state.get_targets(self.targets, user, user_side)

        if isinstance(new_type_value, str) and new_type_value == "super_effective":
            auto_eff_flag = "super_effective"
        elif super_effective_tag and context is not None:
            raw_overrides = context.get("tag_effectiveness_overrides", [])
            tag_overrides: List[Dict[str, str]] = raw_overrides if isinstance(raw_overrides, list) else []
            tag_overrides.append({"mode": "super_effective", "tag": super_effective_tag})
            context["tag_effectiveness_overrides"] = tag_overrides

        # Change the type of the targets or the move only if not a variable
        if not (isinstance(new_type_value, str) and new_type_value == "super_effective") and not super_effective_tag:
            if change_target == "targets":
                for target in targets:
                    target["types"] = [resolved_type] if not isinstance(resolved_type, list) else resolved_type
                    messages.append(f"{target.get('name', 'Target')} changed their type to {resolved_type}.")
                    results.append({"target": target, "type": resolved_type})
            elif change_target == "move":
                if context is not None and "move" in context:
                    context["move"]["type_id"] = resolved_type
                    messages.append(f"Move type changed to {resolved_type}.")
                else:
                    messages.append("Move type change requested but no move in context.")

        # Set auto effectiveness flag in context if requested or from variable
        if auto_eff_flag and context is not None:
            context["auto_effectiveness"] = auto_eff_flag

        return {
            "type": "type_change",
            "triggered": True,
            "change": change_target,
            "type_value": resolved_type,
            "auto_effectiveness": auto_eff_flag,
            "results": results,
            "message": " ".join(messages)
        }

class EffectTargetResolver:
    """
    Helper for resolving target strings to character dicts.
    
    This is now primarily used for validation, as BattleState.get_targets()
    handles the actual resolution.
    """

    @staticmethod
    def validate_targets(target_strings: List[str]) -> bool:
        """
        Validate that target strings are valid.
        
        Valid targets: "self", "target", "allies", "enemies", "all", "attacker"
        Can be combined as a list.
        """
        valid_targets = {"self", "target", "allies", "enemies", "all", "attacker"}
        return all(t.strip().lower() in valid_targets for t in target_strings)


class EffectFactory:
    """
    Factory for creating effect objects from JSON data.
    
    Effects are registered with their type strings.
    Example: EffectFactory.register_effect("stat_boost", StatBoostEffect)
    
    Then parsed with: effects = EffectFactory.parse(effects_json_string)
    """

    # Registry mapping effect types to their classes
    EFFECT_REGISTRY: Dict[str, type] = {}

    @classmethod
    def parse(cls, effects_json: str) -> List[BaseEffect]:
        """
        Parse JSON string containing effect data into Effect objects.
        
        Args:
            effects_json: JSON string like '[{"type": "heal", "percent": 0.5}]'
        
        Returns:
            List of Effect objects ready to be applied in battle
        
        Example:
            >>> json_str = '[{"type": "stat_boost", "targets": ["self"], "stats": {"physical": 0.3}}]'
            >>> effects = EffectFactory.parse(json_str)
            >>> # effects is now [StatBoostEffect(...)]
        """
        if not effects_json:
            return []

        try:
            effects_data = json.loads(effects_json)
        except json.JSONDecodeError as exc:
            print(f"Error parsing effects JSON: {exc}")
            return []

        # Ensure effects_data is a list
        if not isinstance(effects_data, list):
            effects_data = [effects_data]

        effects = []
        for effect_data in effects_data:
            effect_type = effect_data.get("type")
            effect_class = cls.EFFECT_REGISTRY.get(effect_type)
            
            if effect_class is None:
                print(f"Unknown effect type: {effect_type}")
                continue

            try:
                effects.append(effect_class(effect_data))
            except Exception as exc:
                print(f"Error creating effect {effect_type}: {exc}")

        return effects

    @classmethod
    def register_effect(cls, effect_type: str, effect_class: type) -> None:
        """
        Register a new effect type.
        
        Args:
            effect_type: String identifier (e.g., "stat_boost", "heal")
            effect_class: Effect class inheriting from BaseEffect
        
        Example:
            >>> EffectFactory.register_effect("stat_boost", StatBoostEffect)
        """
        cls.EFFECT_REGISTRY[effect_type] = effect_class


# ==============================================================================
# EFFECT REGISTRATION
# ==============================================================================

EffectFactory.register_effect("aoe", AOE)
EffectFactory.register_effect("bypass", Bypass)
EffectFactory.register_effect("conditional_boost", ConditionalBoost)
EffectFactory.register_effect("conditional_effect", ConditionalEffect)
EffectFactory.register_effect("conditional_fail", ConditionalFail)
EffectFactory.register_effect("conditional_ko", ConditionalKO)
EffectFactory.register_effect("conditional_power", ConditionalPower)
EffectFactory.register_effect("cure_status", CureStatus)
EffectFactory.register_effect("delayed", Delayed)
EffectFactory.register_effect("extra_turn", ExtraTurn)
EffectFactory.register_effect("hazard", Hazard)
EffectFactory.register_effect("heal", Heal)
EffectFactory.register_effect("ko", KO)
EffectFactory.register_effect("multihit", Multihit)
EffectFactory.register_effect("never_miss", NeverMiss)
EffectFactory.register_effect("omni_boost", OmniBoost)
EffectFactory.register_effect("pivot", Pivot)
EffectFactory.register_effect("protect", Protect)
EffectFactory.register_effect("priority", Priority)
EffectFactory.register_effect("recoil", Recoil)
EffectFactory.register_effect("remove_hazards", RemoveHazards)
EffectFactory.register_effect("scaling_damage", ScalingDamage)
EffectFactory.register_effect("stat_boost", StatBoost)
EffectFactory.register_effect("status", Status)
EffectFactory.register_effect("steal_item", StealItem)
EffectFactory.register_effect("switch_ally", SwitchAlly)
EffectFactory.register_effect("type_change", TypeChange)