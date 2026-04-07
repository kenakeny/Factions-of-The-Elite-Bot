"""
Hazard Effects System

This module defines all battlefield hazards and their effects.
Hazards are applied by moves and persist until removed or the battle ends.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, Optional

from config import STAT_NAME_MAP

class BaseHazard(ABC):
    """
    Abstract base class for all hazards.
    Hazards persist on the battlefield and affect switching, entry, or turn events.
    """
    def __init__(self):
        self.name: str = ""
        self.description: str = ""
        self.duration: int = -1  # -1 = permanent, >0 = turns remaining
        self.owner_id: Optional[str] = None  # Who set the hazard

    @abstractmethod
    def apply(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        """
        Apply this hazard to the battlefield for a given side.
        Mutates battlefield['hazards'] and returns info dict.
        """
        if "hazards" not in battlefield:
            battlefield["hazards"] = {"player": [], "opponent": []}
        if self.name not in battlefield["hazards"][side]:
            battlefield["hazards"][side].append(self.name)
        return {
            "hazard": self.name,
            "side": side,
            "applied": True
        }

    @abstractmethod
    def on_entry(self, character: Dict[str, Any], battlefield: Dict[str, Any]) -> Dict[str, Any]:
        """
        Called when a character enters the battlefield (switches in).
        Returns dict with effects (damage, status, etc).
        """
        raise NotImplementedError

    def decrement_duration(self) -> None:
        if self.duration > 0:
            self.duration -= 1

    def is_expired(self) -> bool:
        return self.duration == 0
    
    def remove(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        """Remove this hazard from the battlefield for a given side."""
        if "hazards" in battlefield and self.name in battlefield["hazards"].get(side, []):
            battlefield["hazards"][side].remove(self.name)
        if "hazard_data" in battlefield and self.name in battlefield["hazard_data"].get(side, {}):
            del battlefield["hazard_data"][side][self.name]
        return {"hazard": self.name, "side": side, "removed": True}

class CaltropsHazard(BaseHazard):
    """
    Caltrops: Deals damage to characters when they switch in.
    """
    def __init__(self, layers: int = 1, owner_id: Optional[str] = None):
        super().__init__()
        self.name = "caltrops"
        self.description = "Deals damage to characters when they switch in. Up to 3 layers."
        self.layers = max(1, min(layers, 3))
        self.owner_id = owner_id

    def apply(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        if "hazards" not in battlefield:
            battlefield["hazards"] = {"player": [], "opponent": []}
        if self.name not in battlefield["hazards"][side]:
            battlefield["hazards"][side].append(self.name)
        side_data = battlefield.setdefault("hazard_data", {}).setdefault(side, {})
        existing = side_data.get(self.name, {}) if isinstance(side_data.get(self.name), dict) else {}
        existing_layers = existing.get("layers", 0)
        try:
            existing_layers_int = int(existing_layers)
        except (TypeError, ValueError):
            existing_layers_int = 0

        # Caltrops stacks by one per application up to 3 layers.
        applied_layers = max(1, min(existing_layers_int + max(1, self.layers), 3)) if existing_layers_int > 0 else max(1, min(self.layers, 3))
        side_data[self.name] = {
            "layers": applied_layers,
            "owner_id": self.owner_id if self.owner_id is not None else existing.get("owner_id"),
        }
        self.layers = applied_layers
        return {
            "hazard": self.name,
            "side": side,
            "applied": True,
            "layers": self.layers,
            "owner_id": self.owner_id
        }

    def on_entry(self, character: Dict[str, Any], battlefield: Dict[str, Any]) -> Dict[str, Any]:
        max_hp = character.get("max_hp", 100)
        if self.layers == 1:
            damage = int(max_hp * (1/16))
        elif self.layers == 2:
            damage = int(max_hp * (1/8))
        else:
            damage = int(max_hp * (1/4))
        return {
            "hazard": self.name,
            "damage": damage,
            "layers": self.layers,
            "message": f"Caltrops ({self.layers} layer(s)) dealt {damage} HP damage!"
        }
    
    def remove(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        return super().remove(battlefield, side)

class ToxicCaltropsHazard(BaseHazard):
    """
    Toxic Caltrops: Applies poison status to characters when they switch in.
    """
    def __init__(self, layers: int = 1, owner_id: Optional[str] = None):
        super().__init__()
        self.name = "toxic_caltrops"
        self.description = "Applies poison or toxic status to characters when they switch in. Up to 2 layers."
        self.layers = max(1, min(layers, 2))
        self.owner_id = owner_id

    def apply(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        if "hazards" not in battlefield:
            battlefield["hazards"] = {"player": [], "opponent": []}
        if self.name not in battlefield["hazards"][side]:
            battlefield["hazards"][side].append(self.name)
        side_data = battlefield.setdefault("hazard_data", {}).setdefault(side, {})
        existing = side_data.get(self.name, {}) if isinstance(side_data.get(self.name), dict) else {}
        existing_layers = existing.get("layers", 0)
        try:
            existing_layers_int = int(existing_layers)
        except (TypeError, ValueError):
            existing_layers_int = 0

        # Toxic Caltrops stacks by one per application up to 2 layers.
        applied_layers = max(1, min(existing_layers_int + max(1, self.layers), 2)) if existing_layers_int > 0 else max(1, min(self.layers, 2))
        side_data[self.name] = {
            "layers": applied_layers,
            "owner_id": self.owner_id if self.owner_id is not None else existing.get("owner_id"),
        }
        self.layers = applied_layers
        return {
            "hazard": self.name,
            "side": side,
            "applied": True,
            "layers": self.layers,
            "owner_id": self.owner_id
        }

    def on_entry(self, character: Dict[str, Any], battlefield: Dict[str, Any]) -> Dict[str, Any]:
        if self.layers == 1:
            status = "poison"
        else:
            status = "toxic"
        return {
            "hazard": self.name,
            "status": status,
            "layers": self.layers,
            "message": f"Toxic Caltrops ({self.layers} layer(s)) applied {status}!"
        }
    
    def remove(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        return super().remove(battlefield, side)

class DangerPreparationHazard(BaseHazard):
    """
    Danger Preparation: Sets up a hazard that triggers a special effect when an enemy switches in.
    """
    def __init__(self, layers: int = 1, owner_id: Optional[str] = None):
        super().__init__()
        self.name = "danger_preparation"
        self.description = "On switch-in, lower initiative and highest non-HP, non-initiative stat by 30%. Max 1 layer."
        self.layers = 1
        self.owner_id = owner_id

    def apply(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        if "hazards" not in battlefield:
            battlefield["hazards"] = {"player": [], "opponent": []}
        if self.name not in battlefield["hazards"][side]:
            battlefield["hazards"][side].append(self.name)
        battlefield.setdefault("hazard_data", {}).setdefault(side, {})[self.name] = {"layers": self.layers, "owner_id": self.owner_id}
        return {
            "hazard": self.name,
            "side": side,
            "applied": True,
            "layers": self.layers,
            "owner_id": self.owner_id
        }

    def on_entry(self, character: Dict[str, Any], battlefield: Dict[str, Any]) -> Dict[str, Any]:
        # Lower initiative by 30%
        old_initiative = character.get("initiative", 0)
        new_initiative = int(old_initiative * 0.7)
        character["initiative"] = new_initiative

        # Lower highest attacking combat stat by 30%.
        # Avoid non-combat numeric fields (e.g. owner_user_id) leaking into stat selection.
        attacking_stat_keys = ["physical", "mental", "social", "manipulation", "adaptability"]
        stat_names = [
            stat_key
            for stat_key in attacking_stat_keys
            if isinstance(character.get(stat_key), (int, float))
        ]

        if stat_names:
            highest_stat = max(stat_names, key=lambda s: character[s])
            old_val = character[highest_stat]
            new_val = int(old_val * 0.7)
            character[highest_stat] = new_val
            highest_stat_label = str(STAT_NAME_MAP.get(highest_stat, highest_stat)).lower()
        else:
            highest_stat = None
            old_val = None
            new_val = None

        return {
            "hazard": self.name,
            "layers": self.layers,
            "initiative": {"old": old_initiative, "new": new_initiative},
            "stat_lowered": highest_stat,
            "stat_old": old_val,
            "stat_new": new_val,
            "message": (
                f"Danger Preparation lowered initiative and {highest_stat_label} by 30%!"
                if stat_names
                else "Danger Preparation lowered initiative by 30%!"
            )
        }
    
    def remove(self, battlefield: Dict[str, Any], side: str) -> Dict[str, Any]:
        return super().remove(battlefield, side)

class HazardFactory:
    """
    Factory for creating hazard objects from type strings.
    """
    HAZARD_REGISTRY = {
        "caltrops": CaltropsHazard,
        "toxic_caltrops": ToxicCaltropsHazard,
        "danger_preparation": DangerPreparationHazard,
    }

    HAZARD_MAX_LAYERS = {
        "caltrops": 3,
        "toxic_caltrops": 2,
        "danger_preparation": 1,
    }

    @classmethod
    def create(cls, hazard_type: str, duration: int = -1, owner_id: Optional[str] = None) -> BaseHazard:
        creator = cls.HAZARD_REGISTRY.get(hazard_type)
        if creator is None:
            raise ValueError(f"Unknown hazard type: {hazard_type}")
        return creator(duration, owner_id)

    @classmethod
    def register_hazard(cls, hazard_type: str, hazard_class: type) -> None:
        cls.HAZARD_REGISTRY[hazard_type] = hazard_class


def side_has_hazards(battlefield: Dict[str, Any], side_key: str) -> bool:
    """Return True when a side has any hazard state to clear."""
    hazards = battlefield.setdefault("hazards", {"player": [], "opponent": []})
    hazard_data = battlefield.setdefault("hazard_data", {"player": {}, "opponent": {}})
    side_hazards = hazards.get(side_key, [])
    side_hazard_data = hazard_data.get(side_key, {})
    return bool(side_hazards) or bool(side_hazard_data)


def clear_hazards_for_sides(battlefield: Dict[str, Any], side_keys: list[str]) -> list[str]:
    """Clear hazards for provided side keys and return the sides that changed."""
    hazards = battlefield.setdefault("hazards", {"player": [], "opponent": []})
    hazard_data = battlefield.setdefault("hazard_data", {"player": {}, "opponent": {}})
    removed_fields: list[str] = []

    for side_key in side_keys:
        if not side_has_hazards(battlefield, side_key):
            continue
        hazards[side_key] = []
        hazard_data[side_key] = {}
        removed_fields.append(side_key)

    return removed_fields
