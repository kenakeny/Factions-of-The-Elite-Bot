"""
Status Effects System

This module defines all status conditions and their effects in battle.
Status effects are applied by move effects and persist across turns.
"""

import random
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
from config import STATUS_MULTIPLIERS

class BaseStatus(ABC):
    """
    Abstract base class for all status conditions.
    
    Status conditions persist on characters and affect:
    - Damage output (via STATUS_MULTIPLIERS in config.py)
    - Turn order (some statuses prevent acting)
    - Removal conditions
    - Duration
    """
    
    def __init__(self):
        self.name: str = ""
        self.description: str = ""
        self.duration: int = -1  # -1 = permanent until cured, >0 = turns remaining
        self.damage_stat: Optional[str] = None  # Which stat is affected (from STATUS_MULTIPLIERS)
        self.damage_multiplier: float = 1.0
    
    @abstractmethod
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """
        Apply this status to a character.
        
        Args:
            character: Character dict to apply status to
        
        Returns:
            Dict with status info to store on character
        """
        raise NotImplementedError
    
    @abstractmethod
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """
        Called at the start of a character's turn.
        Used for damage/effects that trigger each turn.
        
        Args:
            character: Character with this status
        
        Returns:
            Dict with "damage" or other results
        """
        raise NotImplementedError
    
    def decrement_duration(self) -> None:
        """Reduce duration by 1 turn."""
        if self.duration > 0:
            self.duration -= 1
    
    def is_expired(self) -> bool:
        """Check if status duration has ended."""
        return self.duration == 0

class BurnStatus(BaseStatus):
    """
    Burn Status: Reduces physical damage by 50%, deals damage each turn.
    
    Physical damage reduced by 50%, 1/8 max HP damage per turn
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "burn"
        self.description = "Physical damage reduced by 50%. Takes 1/8 max HP damage per turn."
        self.duration = duration
        config = STATUS_MULTIPLIERS.get(self.name, {})
        self.damage_stat = config.get("stat", None)
        self.damage_multiplier = config.get("multiplier", 1.0)
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply burn status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "damage_per_turn_percent": 0.125
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Deal burn damage at turn start."""
        max_hp = character.get("max_hp", 100)
        damage = int(max_hp * 0.125)  # 1/8
        character_name = character.get("name", "Target")
        self.decrement_duration()
        return {
            "status": self.name,
            "damage": damage,
            "message": f"**{character_name}** lost **{damage}** HP from their **Burn**!"
        }


class PoisonStatus(BaseStatus):
    """
    Poison Status: Reduces adaptability damage by 50%, deals damage each turn.
    
    Regular poison: 1/8 max HP damage per turn
    Adaptability damage is reduced by 50%.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "poison"
        self.description = "Adaptability damage reduced by 50%. Takes 1/8 max HP damage per turn."
        self.duration = duration
        config = STATUS_MULTIPLIERS.get(self.name, {})
        self.damage_stat = config.get("stat", None)
        self.damage_multiplier = config.get("multiplier", 1.0)
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply poison status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "damage_per_turn_percent": 0.125  # 1/8
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Deal poison damage at turn start."""
        max_hp = character.get("max_hp", 100)
        damage = int(max_hp * 0.125)  # 1/8
        character_name = character.get("name", "Target")
        
        self.decrement_duration()
        return {
            "status": self.name,
            "damage": damage,
            "message": f"**{character_name}** lost **{damage}** HP from their **Poison**!"
        }


class ToxicStatus(BaseStatus):
    """
    Toxic Status (Badly Poisoned): Damage escalates each turn, no cap.
    
    Damage starts at 1/16 max HP, doubles every turn (1/16 → 1/8 → 1/4 → 1/2 → 100%).
    Automatically ends when the character switches out or the battle ends.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "toxic"
        self.description = "Poison damage starts at 1/16 and doubles each turn (no cap)."
        self.duration = duration
        self.poison_counter = 1  # 1/16 on first turn
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply toxic status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "poison_counter": self.poison_counter
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Deal escalating poison damage at turn start."""
        max_hp = character.get("max_hp", 100)
        character_name = character.get("name", "Target")
        # damage_percent = counter / 16, but counter doubles each turn
        # Turn 1: counter=1 -> 1/16
        # Turn 2: counter=2 -> 2/16 = 1/8
        # Turn 3: counter=4 -> 4/16 = 1/4
        # Turn 4: counter=8 -> 8/16 = 1/2
        # Turn 5: counter=16 -> 16/16 = 1.0 (100%)
        damage_percent = min(self.poison_counter / 16.0, 1.0)  # Cap at 100% for calculation
        damage = int(max_hp * damage_percent)
        self.poison_counter *= 2  # Double for next turn
        
        self.decrement_duration()
        return {
            "status": self.name,
            "damage": damage,
            "message": f"**{character_name}** lost **{damage}** HP from their **Toxic Poison**!"
        }


class CharmStatus(BaseStatus):
    """
    Charm Status: Your attacks against the charmer have 40% chance of failing, social damage reduced by 20%.
    
    At the start of each turn, there is a 10% chance to shake off the charm.
    Need to track who applied the charm.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "charm"
        self.description = "Your attacks against the one who charmed you have 40% chance of failing. Your social damage is reduced by 20%. 10% chance to shake off each turn."
        self.duration = duration
        self.charmer_id: Optional[str] = None  # Track who applied the charm
        self.charmer_name: Optional[str] = None  # Track charmer's name for messages
        config = STATUS_MULTIPLIERS.get(self.name, {})
        self.damage_stat = config.get("stat", None)
        self.damage_multiplier = config.get("multiplier", 1.0)
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply charm status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "charmer_fail_chance": 0.4
        }
    
    def on_turn_start(self, character: Dict[str, Any], status_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Check for 10% chance to shake off charm at start of turn."""
        if status_info is None:
            status_info = {}
        
        # 10% chance to shake off the charm
        if random.random() < 0.1:
            charmed_name = character.get("name", "Target")
            charmer_name = status_info.get("charmer_name", "the charmer")
            # Set duration to 0 to trigger status expiration
            self.duration = 0
            return {
                "status": self.name,
                "damage": 0,
                "message": f"{charmed_name} shook off {charmer_name}'s Charm!"
            }
        
        self.decrement_duration()
        return {
            "status": self.name,
            "damage": 0
        }

class FreezeStatus(BaseStatus):
    """
    Freeze Status: Manipulation damage reduced by 20%, 75% chance to fail any attack.
    
    Frozen characters have attacks fail 75% of the time.
    If the character successfully acts, the freeze ends.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "freeze"
        self.description = "Attacks have 75% chance of failing. If you successfully act, you thaw out. Manipulation damage reduced by 20%."
        self.duration = duration
        config = STATUS_MULTIPLIERS.get(self.name, {})
        self.damage_stat = config.get("stat", None)
        self.damage_multiplier = config.get("multiplier", 1.0)
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply freeze status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "attack_fail_chance": 0.75
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Freeze doesn't deal damage per turn."""
        self.decrement_duration()
        return {
            "status": self.name,
            "damage": 0
        }


class ConfusionStatus(BaseStatus):
    """
    Confusion Status: Action-time behavior is resolved in battle flow.

    The battle system handles one of four equally likely outcomes when the
    confused character attempts to act:
    1) self-hit, 2) random move + random opponent, 3) nothing, 4) shake off confusion.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "confusion"
        self.description = "25% chance to use random attack on opponent. 25% chance to self-damage (1/8 mental stat). Mental damage reduced by 25%."
        self.duration = duration
        config = STATUS_MULTIPLIERS.get(self.name, {})
        self.damage_stat = config.get("stat", None)
        self.damage_multiplier = config.get("multiplier", 1.0)
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply confusion status to character."""
        return {
            "status": self.name,
            "duration": self.duration,
            "confusion_outcome_chance": 0.25
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Confusion has no start-of-turn damage; action-time logic handles outcomes."""
        return {
            "status": self.name,
            "damage": 0
        }

class FlinchStatus(BaseStatus):
    """
    Flinch Status: Character is unable to act this turn.
    
    Flinch is a temporary status that lasts only 1 turn.
    """
    
    def __init__(self, duration: int = -1):
        super().__init__()
        self.name = "flinch"
        self.description = "Unable to act this turn."
        self.duration = 1  # Flinch always lasts exactly 1 turn, ignores parameter
    
    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply flinch status to character."""
        return {
            "status": self.name,
            "duration": 1,
            "prevents_action": True
        }
    
    def on_turn_start(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Flinch just expires."""
        self.duration = 0
        return {
            "status": self.name,
            "damage": 0
        }


# ===== TRAP STATUS =====
class TrapStatus(BaseStatus):
    """
    Trap Status: Prevents switching out for a set duration or until setter leaves field.
    
    - If duration > 0, trap expires after duration.
    - If duration == -1 and setter_id is set, trap expires when setter leaves field (switch/KO).
    """
    def __init__(self, duration: int = -1, setter_id: Optional[str] = None):
        super().__init__()
        self.name = "trap"
        self.description = "Cannot switch out while trapped."
        self.duration = duration
        self.damage_stat = None
        self.damage_multiplier = 1.0
        self.setter_id = setter_id  # Who set the trap (for persistent traps)

    def apply(self, character: Dict[str, Any]) -> Dict[str, Any]:
        """Apply trap status to character."""
        status_info = {
            "status": self.name,
            "duration": self.duration,
            "prevents_switch": True
        }
        if self.setter_id:
            status_info["setter_id"] = self.setter_id
            status_info["expires_with_setter"] = True
        return status_info

    def on_turn_start(self, character: Dict[str, Any], setter_active: Optional[bool] = None) -> Dict[str, Any]:
        """
        Trap does not deal damage per turn.
        If duration > 0, decrements duration.
        If expires_with_setter and setter_active is False, expires.
        """
        if self.duration > 0:
            self.decrement_duration()
        elif self.setter_id and setter_active is not None and not setter_active:
            self.duration = 0  # Expire trap if setter leaves field
        return {
            "status": self.name,
            "damage": 0
        }


# ===== STATUS FACTORY =====

class StatusFactory:
    """
    Factory for creating status objects from type strings.
    """
    
    STATUS_REGISTRY: Dict[str, type] = {
        "burn": BurnStatus,
        "poison": PoisonStatus,
        "toxic": ToxicStatus,
        "charm": CharmStatus,
        "freeze": FreezeStatus,
        "confusion": ConfusionStatus,
        "flinch": FlinchStatus,
        "trap": TrapStatus,
    }
    
    @classmethod
    def create(cls, status_type: str, duration: int = -1) -> BaseStatus:
        """
        Create a status object by type string.
        
        Args:
            status_type: Status name (e.g., "burn", "poison", "charm")
            duration: Duration in turns (-1 for permanent)
        
        Returns:
            BaseStatus instance
        
        Example:
            >>> status = StatusFactory.create("burn", duration=3)
            >>> status.name
            'burn'
        """
        creator = cls.STATUS_REGISTRY.get(status_type)
        
        if creator is None:
            raise ValueError(f"Unknown status type: {status_type}")
        
        return creator(duration)
    
    @classmethod
    def register_status(cls, status_type: str, status_class: type) -> None:
        """
        Register a new status type.
        
        Args:
            status_type: Status identifier string
            status_class: Class inheriting from BaseStatus
        """
        cls.STATUS_REGISTRY[status_type] = status_class


def _normalize_status_text(value: Any) -> Optional[str]:
    """Return trimmed status text or None when unavailable."""
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return None


def _extract_status_from_entries(entries: Any) -> Optional[str]:
    """Extract first status value from a status entry list."""
    if not isinstance(entries, list):
        return None

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        status_text = _normalize_status_text(entry.get("status"))
        if status_text:
            return status_text
    return None


def get_active_status_name(character: Dict[str, Any]) -> Optional[str]:
    """Return the first active status name found on a character."""
    if not isinstance(character, dict):
        return None

    direct_status = _normalize_status_text(character.get("active_status") or character.get("status"))
    if direct_status:
        return direct_status

    status_info = character.get("status_info")
    if isinstance(status_info, dict):
        info_status = _normalize_status_text(status_info.get("status"))
        if info_status:
            return info_status

    return _extract_status_from_entries(character.get("statuses", []))


def clear_status_from_character(character: Dict[str, Any]) -> Dict[str, Any]:
    """Clear status-related fields from a character and return summary data."""
    status_before = get_active_status_name(character)
    if not isinstance(status_before, str) or not status_before.strip():
        return {
            "cured": False,
            "status_before": status_before,
        }

    character["active_status"] = None
    character["status_info"] = {}
    character["statuses"] = []
    if "status" in character:
        character["status"] = None

    return {
        "cured": True,
        "status_before": status_before,
    }


def apply_status_to_character(
    character: Dict[str, Any],
    status_type: str,
    duration: int = -1,
    source_id: Optional[str] = None,
    source_name: Optional[str] = None,
    inflicted_turn: Optional[int] = None,
) -> Dict[str, Any]:
    """Apply status if character has no active status; return outcome details."""
    requested_status = str(status_type).strip().lower()
    existing_status = get_active_status_name(character)
    if existing_status:
        existing_status_text = str(existing_status).strip().lower()
        if existing_status_text == requested_status:
            reason = f"already has status '{requested_status}'"
        else:
            reason = f"already has status '{existing_status_text}'"
        return {
            "success": False,
            "status": requested_status,
            "reason": reason,
        }

    status_obj = StatusFactory.create(requested_status, duration=duration)
    status_info = status_obj.apply(character)
    if not isinstance(status_info, dict):
        status_info = {
            "status": requested_status,
            "duration": duration,
        }

    if source_id is not None:
        status_info.setdefault("source_id", source_id)

    if requested_status == "charm":
        if source_id is not None:
            status_info.setdefault("charmer_id", source_id)
        if source_name:
            status_info.setdefault("charmer_name", source_name)

    if isinstance(inflicted_turn, int) and inflicted_turn > 0:
        status_info["inflicted_turn"] = inflicted_turn

    character["active_status"] = requested_status
    character["status_info"] = dict(status_info)
    character["status_info"].setdefault("status", requested_status)
    character["statuses"] = [dict(status_info)]

    return {
        "success": True,
        "status": requested_status,
        "duration": duration,
        "status_info": dict(status_info),
    }


def get_status_display_name(status_type: str) -> str:
    """Return display-friendly status name."""
    status_label = str(status_type).strip().lower()
    status_display_names = {
        "burn": "Burn",
        "poison": "Poison",
        "toxic": "Toxic",
        "freeze": "Freeze",
        "confusion": "Confusion",
        "trap": "Trap",
        "flinch": "Flinch",
        "charm": "Charm",
    }
    return status_display_names.get(status_label, status_label.title())


def get_cured_status_display_name(status_value: Any) -> str:
    """Return display-friendly status label for cure text."""
    if isinstance(status_value, str) and status_value.strip():
        return get_status_display_name(status_value)
    return "Unknown Status"


def build_status_application_message(
    status_type: str,
    user_name: str,
    target_names: str,
    duration_suffix: str,
    same_user_target: bool = False,
) -> str:
    """Build flavor text for successful status application."""
    status_label = str(status_type).strip().lower()
    status_phrases = {
        "burn": f"was Burned by {user_name}",
        "poison": f"was Poisoned by {user_name}",
        "toxic": f"was badly Poisoned by {user_name}",
        "freeze": f"was Frozen solid by {user_name}",
        "confusion": f"became Confused by {user_name}",
        "trap": f"was Trapped by {user_name}",
        "flinch": f"was Flinched by {user_name}",
        "charm": f"was Charmed by {user_name}",
    }

    status_display = get_status_display_name(status_label)
    status_phrase = status_phrases.get(status_label, f"was afflicted with {status_display}")

    if same_user_target:
        source_suffix = f" by {user_name}"
        if status_phrase.endswith(source_suffix):
            status_phrase = status_phrase[: -len(source_suffix)]

    return f"{target_names} {status_phrase}{duration_suffix}!"


def build_status_cure_message(
    user_name: str,
    target_name: str,
    status_value: Any,
    same_user_target: bool = False,
) -> str:
    """Build flavor text for status cure events (always gender-neutral)."""
    status_name = get_cured_status_display_name(status_value)
    if same_user_target:
        return f"{user_name} was cured of their {status_name}!"
    return f"{user_name} cured {target_name} of their {status_name}!"

