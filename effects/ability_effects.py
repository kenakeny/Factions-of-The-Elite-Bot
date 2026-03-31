"""
Ability Effects System

This module defines the ability effect factory and target resolver.
Effects are parsed from JSON and applied during battle.

INTEGRATION WITH BATTLE SYSTEM (battle_utils.py):
=================================================

Triggers use existing data where possible. Most kwargs already exist in battle flow.

EXISTING DATA (no changes needed):
- character["hp"], character["max_hp"] - HP values
- battle_state.player_active, battle_state.opponent_active - Active characters
- move dict - Already passed in execute_battle_turn actions
- targets list - Already in execute_battle_turn actions (always a list, even for single target)

NEW DATA REQUIRED (to be added to battle_utils.py):
- just_switched_in=True flag - Set when a character switches in
  * Battle system needs to track switching events
  * Pass this kwargs when calling should_trigger() after a switch

TRIGGER USAGE EXAMPLES:
-----------------------
# on_field - Check during damage calculation
for ability in character_abilities:
    if ability.should_trigger("on_field", character, battle_state):
        result = ability.apply(character, battle_state)

# on_switch_in - Call after character switches in
for ability in character_abilities:
    if ability.should_trigger("on_switch_in", character, battle_state, just_switched_in=True):
        result = ability.apply(character, battle_state)

# on_attack - Call before character uses a move
for ability in attacker_abilities:
    if ability.should_trigger("on_attack", attacker, battle_state, move=move):
        result = ability.apply(attacker, battle_state, move=move)

# on_attacked - Call when character is targeted (targets as list)
for ability in defender_abilities:
    if ability.should_trigger("on_attacked", defender, battle_state, targets=[defender]):
        result = ability.apply(defender, battle_state, attacker=attacker, move=move)

# on_defeat - Call when character's HP reaches 0
for ability in character_abilities:
    if ability.should_trigger("on_defeat", character, battle_state):
        result = ability.apply(character, battle_state)

# hp_requirement - Call after any HP change
for ability in character_abilities:
    if ability.should_trigger("hp_requirement", character, battle_state):
        result = ability.apply(character, battle_state)
"""

from abc import ABC, abstractmethod
import re
import json
import random
import copy
from typing import List, Dict, Any, Optional, TYPE_CHECKING
from . import status_effects
from config import STAT_NAME_MAP
from data_utils.gacha_database import get_type_info, get_tag_name_to_id_map

if TYPE_CHECKING:
	from utils.battle_utils import BattleState
else:
	BattleState = Any

class BaseAbility(ABC):
	_tag_name_to_id_cache: Optional[Dict[str, int]] = None
	"""
	Abstract base class for all abilities.
	Subclasses implement specific ability logic.

	Ability Triggers:
	- on_field: Perpetually active as long as the user is on the field.
	- on_switch_in: Activates every time the user is sent on the field.
	- on_attack: Activates whenever the user clicks a move.
	- on_attacked: Activates whenever the user is attacked by anyone.
	- on_defeat: Activates whenever the user is KO'd by anything.
	- hp_requirement: Activates when the user reaches a certain HP threshold, and deactivates if the user goes above that threshold again.

	Trigger Format:
	- Triggers are stored as a list of dicts for flexibility, e.g.:
		"trigger": '{"type": "hp_requirement", "hp_threshold": 0.5}'
	"""
	
	def __init__(self, data: Dict[str, Any]):
		"""
		Initialize the ability with data from JSON.
		
		Args:
			data: Dictionary containing ability configuration
		"""
		self.data = data
		self.effect_type = data.get("effect_type")
		self.trigger = data.get("trigger", {})
		
		# Handle trigger as string or dict
		if isinstance(self.trigger, str):
			try:
				self.trigger = json.loads(self.trigger)
			except json.JSONDecodeError:
				self.trigger = {"type": self.trigger}
		
		# Ensure trigger is a dict with at least a type
		if not isinstance(self.trigger, dict):
			self.trigger = {"type": "on_field"}
	
	def get_trigger_type(self) -> str:
		"""Get the trigger type for this ability."""
		return self.trigger.get("type", "on_field")

	def _infer_user_side(self, user: Dict[str, Any], battle_state: BattleState, default: str = "player") -> str:
		"""Infer side using object identity to avoid dict-equality collisions."""
		if isinstance(getattr(battle_state, "player_active", None), list):
			if any(char is user for char in battle_state.player_active):
				return "player"
		if isinstance(getattr(battle_state, "opponent_active", None), list):
			if any(char is user for char in battle_state.opponent_active):
				return "opponent"
		return default

	@staticmethod
	def _is_team_up_unit_name(character_name: str) -> bool:
		"""Return True when a character label represents a Team-up pair."""
		return " + " in str(character_name)

	@staticmethod
	def _split_team_up_unit_name(character_name: str) -> Optional[tuple[str, str]]:
		"""Split a Team-up label into two names if possible."""
		parts = [part.strip() for part in str(character_name).split(" + ") if part.strip()]
		if len(parts) >= 2:
			return parts[0], parts[1]
		return None

	def _subject_verb(self, character_name: str, singular: str, plural: str) -> str:
		"""Pick singular/plural verb based on Team-up name shape."""
		return plural if self._is_team_up_unit_name(character_name) else singular

	def resolve_duration(
		self,
		default: int = -1,
		duration_value: Any = None,
	) -> Dict[str, Any]:
		"""Normalize duration declarations for ability effects.

		Supported values:
		- int: finite turn duration
		- numeric str: finite turn duration
		- "while_on_field" / "until_switch": expires when target switches in
		- anything else: treated as indefinite (-1)
		"""
		duration = self.data.get("duration", default) if duration_value is None else duration_value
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

	@staticmethod
	def duration_message_suffix(duration_meta: Dict[str, Any]) -> str:
		"""Build a short display suffix for common duration metadata."""
		if duration_meta.get("remove_on_switch"):
			return " until switch"
		turns_remaining = duration_meta.get("turns_remaining", -1)
		if isinstance(turns_remaining, int) and turns_remaining > 0:
			return f" for {turns_remaining} turn(s)"
		return ""

	@classmethod
	def _load_tag_name_to_id_cache(cls) -> Dict[str, int]:
		"""Load and cache lowercase tag_name -> tag_id mappings."""
		if isinstance(cls._tag_name_to_id_cache, dict):
			return cls._tag_name_to_id_cache

		mapping = get_tag_name_to_id_map()
		cls._tag_name_to_id_cache = mapping
		return mapping

	@classmethod
	def _resolve_tag_id(cls, tag_value: Any) -> Optional[int]:
		"""Resolve a tag ID from an explicit ID or a tag name."""
		if tag_value is None:
			return None

		try:
			return int(tag_value)
		except (TypeError, ValueError):
			pass

		tag_key = str(tag_value).strip().lower().replace("_", " ")
		if not tag_key:
			return None

		return cls._load_tag_name_to_id_cache().get(tag_key)

	@staticmethod
	def _extract_tag_ids(tags_value: Any) -> set[int]:
		"""Extract numeric tag IDs from character tag payloads."""
		candidates: List[Any] = []
		if isinstance(tags_value, str):
			candidates = [token.strip() for token in tags_value.split(",") if token.strip()]
		elif isinstance(tags_value, list):
			candidates = [token for token in tags_value if token is not None]

		resolved: set[int] = set()
		for token in candidates:
			try:
				resolved.add(int(token))
			except (TypeError, ValueError):
				continue
		return resolved

	@staticmethod
	def _normalize_tag_values(tags_value: Any) -> List[str]:
		"""Normalize character tag data to lowercase strings."""
		def _canonicalize(tag: Any) -> str:
			text = str(tag).strip().lower()
			if not text:
				return ""
			# Treat spaces/underscores as equivalent for ability condition tags.
			return text.replace("_", " ")

		if isinstance(tags_value, str):
			return [_canonicalize(t) for t in tags_value.split(",") if _canonicalize(t)]
		if isinstance(tags_value, list):
			normalized: List[str] = []
			for tag in tags_value:
				if tag is None:
					continue
				canonical = _canonicalize(tag)
				if canonical:
					normalized.append(canonical)
			return [t for t in normalized if t]
		return []

	def evaluate_condition(
		self,
		battle_state: BattleState,
	) -> tuple[bool, Optional[str], Dict[str, Any]]:
		"""Evaluate optional effect conditions.

		Supported format:
		- {"tag_count": <int>} with `tag` declared on the effect.
		"""
		condition = self.data.get("condition")
		if not condition:
			return True, None, {}

		if not isinstance(condition, dict):
			return False, "condition must be a dict", {"condition": condition}

		if "tag_count" in condition:
			required_raw = condition.get("tag_count", 0)
			try:
				required_count = int(required_raw)
			except (TypeError, ValueError):
				return False, "tag_count must be an integer", {"tag_count": required_raw}

			tag_value = self.data.get("tag", condition.get("tag"))
			tag_id_value = self.data.get("tag_id", condition.get("tag_id"))
			if not tag_value and tag_id_value is None:
				return False, "tag_count condition requires a 'tag'", {"tag_count": required_count}

			target_tag = str(tag_value).strip().lower().replace("_", " ") if tag_value else ""
			resolved_target_tag_id = self._resolve_tag_id(tag_id_value if tag_id_value is not None else tag_value)
			active_characters = list(battle_state.player_active) + list(battle_state.opponent_active)
			matching_count = 0
			for character in active_characters:
				if character is None:
					continue
				raw_character_tags = character.get("tags", [])
				character_tags = self._normalize_tag_values(raw_character_tags)
				character_tag_ids = self._extract_tag_ids(raw_character_tags)

				has_name_match = bool(target_tag) and target_tag in character_tags
				has_id_match = resolved_target_tag_id is not None and resolved_target_tag_id in character_tag_ids
				if has_name_match or has_id_match:
					matching_count += 1

			met = matching_count >= required_count
			details = {
				"condition": "tag_count",
				"tag": target_tag or str(tag_id_value),
				"tag_id": resolved_target_tag_id,
				"required": required_count,
				"current": matching_count,
			}
			if met:
				return True, None, details
			tag_display = target_tag if target_tag else str(tag_id_value)
			return False, f"requires {required_count} '{tag_display}' tag(s) on the field (found {matching_count})", details

		return False, "unsupported condition", {"condition": condition}
	
	def should_trigger(
		self,
		trigger_type: str,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> bool:
		"""
		Check if this ability should trigger based on conditions.
		
		Args:
			trigger_type: The trigger event that occurred ("on_field", "on_switch_in", etc.)
			user: The character who owns this ability
			battle_state: Current battle state
			**kwargs: Additional context from battle system:
				- move: Dict - The move being used (for on_attack)
				- targets: List[Dict] - Target character(s) as list (for on_attacked, even if single target)
				- just_switched_in: bool - Flag when character switches in (NEW - will be added to battle system)
		
		Returns:
			bool: True if ability should trigger
		"""
		ability_trigger = self.get_trigger_type()
		
		# Must match trigger type
		if ability_trigger != trigger_type:
			return False
		
		# on_field trigger: Check if character is currently on the field (not benched)
		# Uses existing: battle_state.player_active, battle_state.opponent_active
		if ability_trigger == "on_field":
			is_active = (
				user in battle_state.player_active or 
				user in battle_state.opponent_active
			)
			return is_active
		
		# on_switch_in trigger: Activates when character is sent onto the field
		# Requires NEW kwarg: just_switched_in=True
		# Battle system will need to set this when switching occurs
		if ability_trigger == "on_switch_in":
			return kwargs.get("just_switched_in", False)
		
		# on_attack trigger: Activates when character uses a move
		# Uses existing: move dict (already passed in execute_battle_turn, calculate_damage)
		if ability_trigger == "on_attack":
			return "move" in kwargs
		
		# on_attacked trigger: Activates when character is attacked by anyone
		# Uses existing: targets list (already in execute_battle_turn actions)
		# Check if this character is in the targets list
		if ability_trigger == "on_attacked":
			targets = kwargs.get("targets")
			if targets is not None:
				# Ensure targets is a list
				if not isinstance(targets, list):
					targets = [targets]
				return user in targets
			return False
		
		# on_defeat trigger: Activates when character is KO'd
		# Uses existing: hp (already in character dicts)
		# Simply check if HP has reached 0
		if ability_trigger == "on_defeat":
			return user.get("hp", 1) <= 0
		
		# hp_requirement trigger: Activates when HP drops below threshold
		# Uses existing: hp, max_hp (already in character dicts)
		if ability_trigger == "hp_requirement":
			threshold = self.trigger.get("hp_threshold", 0.5)
			current_hp = user.get("hp", 0)
			max_hp = user.get("max_hp", 1)
			if max_hp <= 0:
				max_hp = 1
			current_hp_percent = current_hp / max_hp
			ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
			if ability_name == "oni mode":
				# Oni Mode needs reevaluation on every HP check to both enable and disable.
				return True
			return current_hp_percent <= threshold
		
		return False

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		"""Return one-time entry flavor text for this ability.

		Default is blank so only explicitly configured abilities emit pre-battle text.
		"""
		return ""

	def should_repeat_entry_flavor_on_switch(self) -> bool:
		"""Return whether this ability's entry flavor should log every time user enters the field."""
		explicit = self.data.get("entry_flavor_each_switch")
		if isinstance(explicit, bool):
			return explicit

		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
		if ability_name in {"oni mode", "team-up", "overwhelming presence", "ice queen"}:
			return True

		return self.get_trigger_type().strip().lower() == "on_switch_in"
	
	@abstractmethod
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""
		Apply the ability effect.
		
		Args:
			user: The character who owns this ability
			battle_state: Current battle state
			**kwargs: Additional context (target, move, targets, etc.)
		
		Returns:
			Dict containing result information:
			{
				"success": bool,
				"message": str,
				"effects_applied": List[str],
				"modifiers": Dict[str, Any]  # For damage/stat modifiers
			}
		"""
		pass
	
class Immunity(BaseAbility):
	"""
	Immunity ability: Grants immunity to a type or attribute for specified targets.
	- immune_to: {"type": type} or {"attribute": attribute}
	- targets: list of targets (default: ["self"])
	- duration: number of turns (-1 means never expires)
	"""
	
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply immunity effect to targets."""
		immune_to = self.data.get("immune_to", {})
		target_strings = self.data.get("targets", ["self"])
		duration = self.data.get("duration", -1)
	
		# Get user_side from kwargs or infer from battle_state
		user_side = kwargs.get("user_side")
		if user_side is None:
			# Infer side from which active list the user is in
			if user in battle_state.player_active:
				user_side = "player"
			elif user in battle_state.opponent_active:
				user_side = "opponent"
			else:
				# User not on field, default to player
				user_side = "player"
		
		# Resolve targets
		targets = battle_state.get_targets(target_strings, user, user_side)
		
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for immunity",
				"effects_applied": [],
				"modifiers": {}
			}
		
		effects_applied = []
		for target in targets:
			# Initialize immunities list if not present
			if "active_immunities" not in target:
				target["active_immunities"] = []
		
			# Create immunity data
			immunity_data = {
				"immune_to": immune_to,
				"duration": duration,
				"source": user.get("name", "Unknown"),
				"turns_remaining": duration if duration > 0 else -1
			}
			
			target["active_immunities"].append(immunity_data)
			
			# Build message based on immunity type
			if "type" in immune_to:
				effects_applied.append(f"{target.get('name')} gained immunity to {immune_to['type']} type")
			elif "attribute" in immune_to:
				effects_applied.append(f"{target.get('name')} gained immunity to {immune_to['attribute']} attacks")
			else:
				effects_applied.append(f"{target.get('name')} gained immunity")

		if "type" in immune_to:
			immunity_desc = f"{immune_to['type']} type"
		elif "attribute" in immune_to:
			immunity_desc = f"{immune_to['attribute']} attacks"
		else:
			immunity_desc = "specified effects"

		target_names = [target.get("name", "Unknown") for target in targets]
		if len(target_names) == 1:
			summary_message = f"{target_names[0]} became immune to {immunity_desc}."
		else:
			summary_message = f"{', '.join(target_names)} became immune to {immunity_desc}."
		
		return {
			"success": True,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {"immunity": immune_to}
		}

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		trigger_type = self.get_trigger_type().strip().lower()
		if trigger_type not in {"on_field", "on_switch_in"}:
			return ""
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip() or "Unknown Ability"
		if ability_name.lower() == "ice queen":
			verb = self._subject_verb(character_name, "is", "are")
			if verb == "are":
				return f"**{character_name}** are **{ability_name}**!"
			return f"**{character_name}** is an **{ability_name}**!"
		return f"**{character_name}** began their **{ability_name}**!"

class MoveChange(BaseAbility):
	"""
	MoveChange ability: Alters move behavior for the user.
	- category: "aoe" or "multihit"
	- For aoe: aoe_type ("enemies" or "all"), targets, duration
	- For multihit: hits (int), hit_modifier (float), application
	  targets, duration
	  where application is one of:
	  "attack", "status", "heal", "buff", "debuff", "all"
	"""
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply move targeting/hit-count overrides to resolved targets."""
		category = str(self.data.get("category", self.data.get("change_type", ""))).strip().lower()
		target_strings = self.data.get("targets", ["self"])
		user_name = user.get("name", "Unknown")
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
		ability_id = self.data.get("source_ability_id")
		is_team_up = ability_name == "team-up"
		is_one_against_six = ability_name == "one against six"

		if not category:
			return {
				"success": False,
				"message": f"{user_name}'s move change failed: no category provided.",
				"effects_applied": [],
				"modifiers": {}
			}

		if category == "aoe":
			raw_aoe_type = self.data.get("aoe_type", "enemies")
			if isinstance(raw_aoe_type, list) and raw_aoe_type:
				aoe_type = str(raw_aoe_type[0]).strip().lower()
			else:
				aoe_type = str(raw_aoe_type).strip().lower()
			if aoe_type not in {"enemies", "all"}:
				aoe_type = "enemies"

			# Infer user_side for target resolution
			user_side = kwargs.get("user_side")
			if user_side is None:
				user_side = self._infer_user_side(user, battle_state)

			targets = battle_state.get_targets(target_strings, user, user_side)
			if not targets:
				return {
					"success": False,
					"message": "No valid targets for move_change (aoe)",
					"effects_applied": [],
					"modifiers": {}
				}

			duration_meta = self.resolve_duration(default=-1)
			duration = duration_meta["duration"]
			turns_remaining = duration_meta["turns_remaining"]
			remove_on_switch = duration_meta["remove_on_switch"]

			effects_applied = []
			for target in targets:
				toggle_data = {
					"type": "aoe_toggle",
					"is_aoe": True,
					"aoe_type": aoe_type,
					"turns_remaining": turns_remaining,
					"remove_on_switch": remove_on_switch,
					"source": user_name,
					"source_ability_id": ability_id,
					"source_ability_name": self.data.get("source_ability_name", self.data.get("name", "")),
				}

				# Store AOE override in the shape battle_utils already expects.
				target["aoe_toggle"] = dict(toggle_data)

				active_effects = target.get("active_effects", [])
				if not isinstance(active_effects, list):
					active_effects = []

				def _is_same_aoe_toggle(effect: Dict[str, Any]) -> bool:
					if effect.get("type") != "aoe_toggle":
						return False
					effect_ability_id = effect.get("source_ability_id")
					if ability_id is not None or effect_ability_id is not None:
						return ability_id == effect_ability_id
					effect_ability_name = str(effect.get("source_ability_name", "")).strip().lower()
					return bool(ability_name) and effect_ability_name == ability_name

				active_effects = [
					effect for effect in active_effects
					if not (isinstance(effect, dict) and _is_same_aoe_toggle(effect))
				]
				active_effects.append(toggle_data)
				target["active_effects"] = active_effects
				effects_applied.append(f"{target.get('name', 'Unknown')}'s moves became AOE ({aoe_type})")

			target_names = [t.get("name", "Unknown") for t in targets]
			if len(target_names) == 1:
				message = f"{target_names[0]}'s moves became AOE ({aoe_type})."
			else:
				message = f"{', '.join(target_names)}'s moves became AOE ({aoe_type})."
			suffix = self.duration_message_suffix(duration_meta)
			if suffix:
				message = f"{message[:-1]}{suffix}."

			return {
				"success": True,
				"message": message,
				"effects_applied": effects_applied,
				"modifiers": {
					"move_change": {
						"category": "aoe",
						"aoe_type": aoe_type,
						"duration": duration,
						"targets": target_strings,
					}
				},
				"suppress_log": is_one_against_six,
			}

		if category == "multihit":
			# Infer user_side for target resolution
			user_side = kwargs.get("user_side")
			if user_side is None:
				if user in battle_state.player_active:
					user_side = "player"
				elif user in battle_state.opponent_active:
					user_side = "opponent"
				else:
					user_side = "player"

			targets = battle_state.get_targets(target_strings, user, user_side)
			if not targets:
				return {
					"success": False,
					"message": "No valid targets for move_change (multihit)",
					"effects_applied": [],
					"modifiers": {}
				}

			duration_meta = self.resolve_duration(default=-1)
			duration = duration_meta["duration"]
			turns_remaining = duration_meta["turns_remaining"]
			remove_on_switch = duration_meta["remove_on_switch"]

			hits = self.data.get("hits", 2)
			hit_modifier = self.data.get("hit_modifier", 1.0)
			application_raw = self.data.get("application", "all")
			application = str(application_raw).strip().lower()
			allowed_applications = {"attack", "status", "heal", "buff", "debuff", "all"}
			if application not in allowed_applications:
				return {
					"success": False,
					"message": (
						f"{user_name}'s move change failed: unsupported multihit application "
						f"'{application_raw}'."
					),
					"effects_applied": [],
					"modifiers": {}
				}

			try:
				hits = int(hits)
			except (TypeError, ValueError):
				hits = 2
			if hits < 1:
				hits = 1

			try:
				hit_modifier = float(hit_modifier)
			except (TypeError, ValueError):
				hit_modifier = 1.0

			effects_applied = []
			for target in targets:
				multi_hit_info = {
					"hits": hits,
					"hit_modifier": hit_modifier,
					"application": application,
					"duration": duration,
					"turns_remaining": turns_remaining,
					"remove_on_switch": remove_on_switch,
				}
				target["multi_hit_override"] = multi_hit_info
				effects_applied.append(
					f"{target.get('name', 'Unknown')}'s moves became multihit ({hits} hit(s), {hit_modifier}x per-hit modifier, applies to {application} moves)"
				)

			target_names = [t.get("name", "Unknown") for t in targets]
			if len(target_names) == 1:
				message = (
					f"{target_names[0]}'s moves became multihit ({hits} hit(s), "
					f"{hit_modifier}x per-hit modifier, applies to {application} moves)."
				)
			else:
				message = (
					f"{', '.join(target_names)}'s moves became multihit ({hits} hit(s), "
					f"{hit_modifier}x per-hit modifier, applies to {application} moves)."
				)
			suffix = self.duration_message_suffix(duration_meta)
			if suffix:
				message = f"{message[:-1]}{suffix}."

			return {
				"success": True,
				"message": message,
				"effects_applied": effects_applied,
				"modifiers": {
					"move_change": {
						"category": "multihit",
						"hits": hits,
						"hit_modifier": hit_modifier,
						"application": application,
						"duration": duration,
						"targets": target_strings,
					}
				},
				"suppress_log": is_team_up,
			}

		return {
			"success": False,
			"message": f"{user_name}'s move change failed: unsupported category '{category}'.",
			"effects_applied": [],
			"modifiers": {}
		}

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
		if ability_name == "team-up":
			split_names = self._split_team_up_unit_name(character_name)
			if split_names is not None:
				name_1, name_2 = split_names
				return f"**{name_1}** and **{name_2}** are **Teaming Up**!"
			verb = self._subject_verb(character_name, "is", "are")
			return f"**{character_name}** {verb} **Teaming Up**!"
		if ability_name == "one against six":
			verb = self._subject_verb(character_name, "has", "have")
			return f"**{character_name}** {verb} experience fighting **One Against Six**!"
		return ""

class NeverMiss(BaseAbility):
	"""
	NeverMiss ability: No-Guard-style accuracy override for resolved targets.
	If either attacker or defender has this effect active, moves in that matchup cannot miss.
	- targets: list of targets (default: ["self"])
	- duration: number of turns (-1 means never expires)
	"""
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply never-miss status to resolved targets."""
		target_strings = self.data.get("targets", ["self"])
		duration_meta = self.resolve_duration(default=-1)
		duration = duration_meta["duration"]
		turns_remaining = duration_meta["turns_remaining"]
		remove_on_switch = duration_meta["remove_on_switch"]
		user_name = user.get("name", "Unknown")
		ability_id = self.data.get("source_ability_id")
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		ability_name_key = ability_name.lower()

		# Get user_side from kwargs or infer from battle_state
		user_side = kwargs.get("user_side")
		if user_side is None:
			user_side = self._infer_user_side(user, battle_state)

		targets = battle_state.get_targets(target_strings, user, user_side)
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for never_miss",
				"effects_applied": [],
				"modifiers": {}
			}

		effects_applied = []
		for target in targets:
			if "active_effects" not in target:
				target["active_effects"] = []

			active_effects = target.get("active_effects", [])
			if not isinstance(active_effects, list):
				active_effects = []

			def _is_same_never_miss(effect: Dict[str, Any]) -> bool:
				if effect.get("type") != "never_miss":
					return False
				effect_ability_id = effect.get("source_ability_id")
				if ability_id is not None or effect_ability_id is not None:
					return ability_id == effect_ability_id
				effect_ability_name = str(effect.get("source_ability_name", "")).strip().lower()
				return bool(ability_name_key) and effect_ability_name == ability_name_key

			active_effects = [
				effect for effect in active_effects
				if not (isinstance(effect, dict) and _is_same_never_miss(effect))
			]

			effect_data = {
				"type": "never_miss",
				"scope": "matchup",  # Applies only when attacker/defender is affected.
				"duration": duration,
				"turns_remaining": turns_remaining,
				"remove_on_switch": remove_on_switch,
				"source": user_name,
				"source_ability_id": ability_id,
				"source_ability_name": ability_name,
			}
			active_effects.append(effect_data)
			target["active_effects"] = active_effects

			target_name = target.get("name", "Unknown")
			suffix = self.duration_message_suffix(duration_meta)
			effects_applied.append(f"{target_name}'s moves cannot miss{suffix}")

		target_names = [target.get("name", "Unknown") for target in targets]
		if len(target_names) == 1:
			summary_message = f"{target_names[0]}'s moves cannot miss."
		else:
			summary_message = f"{', '.join(target_names)} now have moves that cannot miss."

		suffix = self.duration_message_suffix(duration_meta)
		if suffix:
			summary_message = f"{summary_message[:-1]}{suffix}."

		return {
			"success": True,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {"never_miss": True, "duration": duration},
			"suppress_log": True,
		}

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		trigger_type = self.get_trigger_type().strip().lower()
		if trigger_type not in {"on_field", "on_switch_in"}:
			return ""
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip() or "Unknown Ability"
		if ability_name.lower() == "no guard":
			return f"**{character_name}** took a **No Guard** stance!"
		return f"**{character_name}** began their **{ability_name}**!"

class OmniBoost(BaseAbility):
	"""
	OmniBoost ability: Boosts all stats of the target(s) by amount.
	- amount: can be variable or math expression
	- targets: list of targets (default: ["self"])
	- duration: number of turns, variable, or special (e.g., "while_on_field")
	- condition (optional): currently supports {"tag_count": N} with `tag`
	"""
	def resolve_amount(
		self,
		amount_raw: Any,
		user: Dict[str, Any],
		target: Dict[str, Any],
		kwargs: Dict[str, Any]
	) -> float:
		"""Resolve variable/expression/simple amount to a numeric value."""
		amt = amount_raw

		if isinstance(amt, dict):
			key, value = next(iter(amt.items()), (None, 0))
			if key == "per_shared_tag":
				tags = target.get("tags", [])
				if isinstance(tags, str):
					tags = [t.strip() for t in tags.split(",") if t.strip()]
				return float(value) * len(tags)
			elif key == "lowest_stat":
				stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
				if stat_names:
					min_val = min(target.get(s, 0) for s in stat_names)
					return float(value) * min_val
				return 0.0
			elif key == "highest_stat":
				stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
				if stat_names:
					max_val = max(target.get(s, 0) for s in stat_names)
					return float(value) * max_val
				return 0.0
			elif key == "damage_dealt":
				move_history = kwargs.get("move_history", [])
				if move_history:
					last_damage = move_history[-1].get("damage_result", {}).get("damage", 0)
					return float(value) * last_damage
				return 0.0
			return float(value)

		elif isinstance(amt, str):
			# Math expression: stat1+stat2, stat1-stat2, stat1*stat2, stat1/stat2
			math_pattern = r"([a-zA-Z_]+)\s*([\+\-\*/])\s*([a-zA-Z_]+)"
			match = re.match(math_pattern, amt)
			if match:
				stat1, op, stat2 = match.groups()
				val1 = float(target.get(stat1.strip(), 0) or 0)
				val2 = float(target.get(stat2.strip(), 0) or 0)
				if op == "+":
					return val1 + val2
				elif op == "-":
					return val1 - val2
				elif op == "*":
					return val1 * val2
				elif op == "/":
					return val1 / val2 if val2 != 0 else 0.0
			return 0.0

		# Simple number
		try:
			return float(amt)
		except (TypeError, ValueError):
			return 0.0

	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply omni-boost to all non-HP stats for resolved targets."""
		amount_raw = self.data.get("amount", 0)
		ability_name_raw = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		ability_name_key = ability_name_raw.lower()
		is_oni_mode = ability_name_key == "oni mode"
		try:
			oni_hp_threshold = float(self.trigger.get("hp_threshold", 0.5))
		except (TypeError, ValueError):
			oni_hp_threshold = 0.5
		target_strings = self.data.get("targets", ["self"])
		duration_meta = self.resolve_duration(default=1)
		duration = duration_meta["duration"]
		turns_remaining = duration_meta["turns_remaining"]
		remove_on_switch = duration_meta["remove_on_switch"]
		user_name = user.get("name", "Unknown")

		condition_met, condition_message, condition_details = self.evaluate_condition(battle_state)
		if not condition_met:
			failure_message = f"{user_name}'s omni boost failed: {condition_message}."
			return {
				"success": False,
				"message": failure_message,
				"effects_applied": [],
				"modifiers": {"condition": condition_details}
			}

		# Infer user_side
		user_side = kwargs.get("user_side")
		if user_side is None:
			user_side = self._infer_user_side(user, battle_state)

		# Resolve targets
		targets = battle_state.get_targets(target_strings, user, user_side)
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for omni_boost",
				"effects_applied": [],
				"modifiers": {}
			}

		def _ensure_active_buffs(target: Dict[str, Any]) -> List[Dict[str, Any]]:
			buffs = target.get("active_buffs")
			if not isinstance(buffs, list):
				target["active_buffs"] = []
			return target["active_buffs"]

		def _normalize_stat_changes(raw_changes: Dict[str, Any]) -> Dict[str, float]:
			normalized: Dict[str, float] = {}
			for stat, amount in raw_changes.items():
				try:
					val = float(amount)
				except (TypeError, ValueError):
					continue
				if val != 0.0:
					normalized[stat] = val
			return normalized

		def _rebuild_stat_boosts_from_active_buffs(target: Dict[str, Any]) -> None:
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

		effects_applied = []
		all_amounts = []
		ability_id = self.data.get("source_ability_id")
		is_on_field_trigger = self.get_trigger_type().strip().lower() == "on_field"
		counts_toward_cap = (self.get_trigger_type() != "on_field") and (not is_oni_mode)
		stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
		oni_mode_dropped_messages: List[str] = []

		for target in targets:
			# Resolve amount for this target (may vary by per_shared_tag, etc.)
			amount = self.resolve_amount(amount_raw, user, target, kwargs)
			all_amounts.append(amount)

			normalized_changes = _normalize_stat_changes({stat: amount for stat in stat_names})
			if not normalized_changes:
				continue

			active_buffs = _ensure_active_buffs(target)

			def _is_same_source_buff(buff: Dict[str, Any]) -> bool:
				if buff.get("type") != "omni_boost":
					return False
				if buff.get("source") != user_name:
					return False
				buff_ability_id = buff.get("source_ability_id")
				if ability_id is not None or buff_ability_id is not None:
					return ability_id == buff_ability_id
				buff_ability_name = str(buff.get("source_ability_name", "")).strip().lower()
				return bool(ability_name_key) and buff_ability_name == ability_name_key

			existing_index = next(
				(idx for idx, buff in enumerate(active_buffs) if isinstance(buff, dict) and _is_same_source_buff(buff)),
				None,
			)

			if is_oni_mode:
				current_hp = target.get("hp", 0)
				max_hp = target.get("max_hp", 1)
				if not isinstance(max_hp, (int, float)) or max_hp <= 0:
					max_hp = 1
				is_oni_active_now = (float(current_hp) / float(max_hp)) > oni_hp_threshold
				was_oni_active = bool(target.get("_oni_mode_active", existing_index is not None))

				if not is_oni_active_now:
					if existing_index is not None:
						active_buffs.pop(existing_index)
						_rebuild_stat_boosts_from_active_buffs(target)
					target["_oni_mode_active"] = False
					if was_oni_active and float(current_hp) > 0:
						target_name = target.get("name", "Unknown")
						oni_mode_dropped_messages.append(
							f"**{target_name}** cannot sustain their **Oni Mode**!"
						)
					continue

			buff_entry = {
				"type": "omni_boost",
				"stat_changes": normalized_changes,
				"turns_remaining": turns_remaining,
				"remove_on_switch": remove_on_switch,
				"remove_when_source_leaves": is_on_field_trigger,
				"source_runtime_id": id(user),
				"source_character_id": user.get("id"),
				"count_toward_buff_cap": counts_toward_cap,
				"source": user_name,
				"source_ability_id": ability_id,
				"source_ability_name": self.data.get("source_ability_name", self.data.get("name", "")),
			}

			if existing_index is not None:
				active_buffs[existing_index] = buff_entry
			else:
				active_buffs.append(buff_entry)

			if is_oni_mode:
				target["_oni_mode_active"] = True

			_rebuild_stat_boosts_from_active_buffs(target)

			# Build per-target message
			target_name = target.get("name", "Unknown")
			if amount != 0:
				effects_applied.append(
					f"{target_name}'s all stats boosted by {amount}"
				)
			else:
				effects_applied.append(f"{target_name}'s stats unchanged")

		if is_oni_mode and oni_mode_dropped_messages and not effects_applied:
			return {
				"success": True,
				"message": oni_mode_dropped_messages[0],
				"effects_applied": oni_mode_dropped_messages,
				"modifiers": {
					"omni_boost": 0,
					"duration": duration,
					"condition": condition_details,
					"oni_mode_active": False,
				},
			}

		if not effects_applied:
			if is_oni_mode:
				return {
					"success": False,
					"message": f"{user_name}'s omni boost had no effect.",
					"effects_applied": [],
					"modifiers": {},
					"suppress_log": True,
				}
			return {
				"success": False,
				"message": f"{user_name}'s omni boost had no effect.",
				"effects_applied": [],
				"modifiers": {},
			}

		# Build summary message
		target_names = [target.get("name", "Unknown") for target in targets]
		display_amount = all_amounts[0] if all_amounts else 0

		if len(target_names) == 1:
			summary_message = f"{target_names[0]}'s all stats boosted by {display_amount}."
		else:
			summary_message = (
				f"{', '.join(target_names)}'s all stats boosted by {display_amount}."
			)

		suffix = self.duration_message_suffix(duration_meta)
		if suffix:
			summary_message = f"{summary_message[:-1]}{suffix}."

		suppress_ability_summary_log = is_oni_mode or ability_name_key == "overwhelming presence"

		return {
			"success": True,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {
				"omni_boost": display_amount,
				"duration": duration,
				"condition": condition_details,
			},
			"suppress_log": suppress_ability_summary_log,
		}

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		trigger_type = self.get_trigger_type().strip().lower()
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip() or "Unknown Ability"
		ability_key = ability_name.lower()
		if ability_key == "overwhelming presence":
			verb = self._subject_verb(character_name, "has", "have")
			return f"**{character_name}** {verb} an **{ability_name}**!"
		if ability_name.lower() == "oni mode":
			try:
				hp_threshold = float(self.trigger.get("hp_threshold", 0.5))
			except (TypeError, ValueError):
				hp_threshold = 0.5
			current_hp = character.get("hp", 0) if isinstance(character, dict) else 1
			max_hp = character.get("max_hp", 1) if isinstance(character, dict) else 1
			if not isinstance(max_hp, (int, float)) or max_hp <= 0:
				max_hp = 1
			if (float(current_hp) / float(max_hp)) > hp_threshold:
				verb = self._subject_verb(character_name, "has", "have")
				return f"**{character_name}** {verb} entered **Oni Mode**!"
			verb = self._subject_verb(character_name, "cannot", "cannot")
			return f"**{character_name}** {verb} sustain their **Oni Mode**!"
		if trigger_type not in {"on_field", "on_switch_in"}:
			return ""
		return f"**{character_name}** began their **{ability_name}**!"

class Revive(BaseAbility):
	"""
	Revive ability: Allows user to be revived after being knocked out.
	- revive_type: "revert"
		- turns: how many turns ago to revert to
	- revive_type: "percent" 
		- percent: what percent HP to revive with
	- revive_type: "max"
	- limit: how many times this can be used
	"""
	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
		if ability_name == "simulation":
			return f"**{character_name}** has entered a **Simulation**!"
		return ""

	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply revive effect to restore character from KO."""
		revive_type = str(self.data.get("revive_type", "max")).strip().lower()
		limit = self.data.get("limit", 1)
		user_name = user.get("name", "Unknown")

		# Track usage count on the user
		usage_key = "_revive_usage_count"
		current_usage = user.get(usage_key, 0)

		if current_usage >= limit:
			return {
				"success": False,
				"message": f"{user_name}'s revive ability has been exhausted.",
				"effects_applied": [],
				"modifiers": {}
			}

		# Increment usage count immediately
		user[usage_key] = current_usage + 1

		if revive_type == "revert":
			# Revert to a previous state from N turns ago
			turns_back = self.data.get("turns", 1)
			try:
				turns_back = int(turns_back)
			except (TypeError, ValueError):
				turns_back = 1

			# Get the saved state from N turns ago (or earliest if not enough turns)
			saved_state = battle_state.get_character_state_from_turns_ago(user, turns_back)
			
			if saved_state is None:
				return {
					"success": False,
					"message": f"{user_name} has no state history to revert to.",
					"effects_applied": [],
					"modifiers": {}
				}

			ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
			if ability_name == "simulation":
				queue = getattr(battle_state, "pending_revives", None)
				if not isinstance(queue, list):
					queue = []
					battle_state.pending_revives = queue

				character_id = user.get("id", id(user))
				for pending in queue:
					if not isinstance(pending, dict):
						continue
					if pending.get("character_id") == character_id and pending.get("type") == "simulation":
						return {
							"success": False,
							"message": f"{user_name} is already awaiting Simulation recovery.",
							"effects_applied": [],
							"modifiers": {},
							"suppress_log": True,
						}

				queue.append({
					"type": "simulation",
					"character_id": character_id,
					"saved_state": copy.deepcopy(saved_state),
					"usage_key": usage_key,
					"usage_value": current_usage + 1,
				})
				return {
					"success": True,
					"message": "",
					"effects_applied": [],
					"modifiers": {"revive": "revert", "turns": turns_back, "usage": current_usage + 1},
					"suppress_log": True,
				}

			# Restore everything from the saved state
			for key, value in saved_state.items():
				user[key] = value

			return {
				"success": True,
				"message": f"{user_name} reverted to {turns_back} turn(s) ago and returned to battle with all stats and effects restored!",
				"effects_applied": [f"{user_name} reverted {turns_back} turn(s) ago (1/{limit})"],
				"modifiers": {"revive": "revert", "turns": turns_back, "usage": current_usage + 1}
			}

		elif revive_type == "percent":
			percent = self.data.get("percent", 0.5)
			try:
				percent = float(percent)
			except (TypeError, ValueError):
				percent = 0.5

			max_hp = user.get("max_hp", 100)
			revive_hp = int(max_hp * percent)
			user["hp"] = revive_hp

			return {
				"success": True,
				"message": f"{user_name} was revived with {revive_hp} HP ({int(percent*100)}% of max)!",
				"effects_applied": [f"{user_name} revived to {revive_hp} HP (1/{limit})"],
				"modifiers": {
					"revive": "percent",
					"hp_restored": revive_hp,
					"percent": percent,
					"usage": current_usage + 1
				}
			}

		elif revive_type == "max":
			max_hp = user.get("max_hp", 100)
			user["hp"] = max_hp

			return {
				"success": True,
				"message": f"{user_name} was revived to full HP and returned to battle!",
				"effects_applied": [f"{user_name} revived to full HP (1/{limit})"],
				"modifiers": {
					"revive": "max",
					"hp_restored": max_hp,
					"usage": current_usage + 1
				}
			}

		return {
			"success": False,
			"message": f"{user_name}'s revive failed: unsupported type '{revive_type}'.",
			"effects_applied": [],
			"modifiers": {}
		}

class StatBoost(BaseAbility):
	"""
	StatBoost ability: Boosts stats for targets.
	- stat, amount, targets, optional duration
	- stats (dict of stat: amount), targets, optional duration
	- stat/amount can be variable or math expression
	- duration can be variable or special (e.g., "while_on_field")
	- condition (optional): currently supports {"tag_count": N} with `tag`
	"""	
	def resolve_amount(
		self,
		amount_raw: Any,
		user: Dict[str, Any],
		target: Dict[str, Any],
		kwargs: Dict[str, Any]
	) -> float:
		"""Resolve variable/expression/simple amount to a numeric value (reused from OmniBoost)."""
		amt = amount_raw

		if isinstance(amt, dict):
			key, value = next(iter(amt.items()), (None, 0))
			if key == "per_shared_tag":
				tags = target.get("tags", [])
				if isinstance(tags, str):
					tags = [t.strip() for t in tags.split(",") if t.strip()]
				return float(value) * len(tags)
			elif key == "lowest_stat":
				stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
				if stat_names:
					min_val = min(target.get(s, 0) for s in stat_names)
					return float(value) * min_val
				return 0.0
			elif key == "highest_stat":
				stat_names = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
				if stat_names:
					max_val = max(target.get(s, 0) for s in stat_names)
					return float(value) * max_val
				return 0.0
			elif key == "damage_dealt":
				move_history = kwargs.get("move_history", [])
				if move_history:
					last_damage = move_history[-1].get("damage_result", {}).get("damage", 0)
					return float(value) * last_damage
				return 0.0
			return float(value)

		elif isinstance(amt, str):
			# Math expression: stat1+stat2, stat1-stat2, stat1*stat2, stat1/stat2
			math_pattern = r"([a-zA-Z_]+)\s*([\+\-\*/])\s*([a-zA-Z_]+)"
			match = re.match(math_pattern, amt)
			if match:
				stat1, op, stat2 = match.groups()
				val1 = float(target.get(stat1.strip(), 0) or 0)
				val2 = float(target.get(stat2.strip(), 0) or 0)
				if op == "+":
					return val1 + val2
				elif op == "-":
					return val1 - val2
				elif op == "*":
					return val1 * val2
				elif op == "/":
					return val1 / val2 if val2 != 0 else 0.0
			return 0.0

		# Simple number
		try:
			return float(amt)
		except (TypeError, ValueError):
			return 0.0
	
	def resolve_stat_names(self, stat_variable: str, target: Dict[str, Any]) -> List[str]:
		"""Resolve stat variable to list of stat names."""
		stat_var = str(stat_variable).strip().lower()
		all_stats = [s for s in STAT_NAME_MAP.keys() if s.lower() != "hp"]
		
		if stat_var == "all":
			return all_stats
		elif stat_var == "lowest_stat":
			if all_stats:
				min_stat = min(all_stats, key=lambda s: target.get(s, 0))
				return [min_stat]
			return []
		elif stat_var == "highest_stat":
			if all_stats:
				max_stat = max(all_stats, key=lambda s: target.get(s, 0))
				return [max_stat]
			return []
		elif stat_var == "attack_stat":
			# Primary offensive stat: highest among mental, physical, social, manipulation, adaptability
			offensive_stats = ["mental", "physical", "social", "manipulation", "adaptability"]
			valid_offensive = [s for s in offensive_stats if s in all_stats]
			if valid_offensive:
				attack_stat = max(valid_offensive, key=lambda s: target.get(s, 0))
				return [attack_stat]
			return []
		else:
			# Assume it's a specific stat name
			if stat_var in [s.lower() for s in all_stats]:
				# Find the actual case-sensitive name
				for s in all_stats:
					if s.lower() == stat_var:
						return [s]
			return []
	
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply stat boost to specified stats for resolved targets."""
		target_strings = self.data.get("targets", ["self"])
		user_name = user.get("name", "Unknown")
		ability_name_key = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip().lower()
		is_fragile_blooming_flower = ability_name_key == "fragile blooming flower"
		is_intimidate = ability_name_key == "intimidate"
		is_class_a_aura = ability_name_key in {"class-a intellect", "class-a physique"}

		# Intimidate is an on-field aura: apply as passive while source is active.
		duration_override = "while_on_field" if is_intimidate else None
		duration_meta = self.resolve_duration(default=1, duration_value=duration_override)
		duration = duration_meta["duration"]
		turns_remaining = duration_meta["turns_remaining"]
		remove_on_switch = duration_meta["remove_on_switch"]

		condition_met, condition_message, condition_details = self.evaluate_condition(battle_state)
		if not condition_met and not is_fragile_blooming_flower:
			failure_message = f"{user_name}'s stat boost failed: {condition_message}."
			return {
				"success": False,
				"message": failure_message,
				"effects_applied": [],
				"modifiers": {"condition": condition_details}
			}
		
		# Infer user_side
		user_side = kwargs.get("user_side")
		if user_side is None:
			user_side = self._infer_user_side(user, battle_state)
		
		# Resolve targets
		targets = battle_state.get_targets(target_strings, user, user_side)
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for stat_boost",
				"effects_applied": [],
				"modifiers": {}
			}
		
		# Parse stat(s) and amount(s)
		stat_amounts = {}  # Dict of stat_name: amount
		
		if "stats" in self.data:
			# Multiple stats specified as dict
			stats_dict = self.data["stats"]
			if isinstance(stats_dict, dict):
				stat_amounts = stats_dict
			else:
				return {
					"success": False,
					"message": f"{user_name}'s stat boost failed: 'stats' must be a dict.",
					"effects_applied": [],
					"modifiers": {}
				}
		elif "stat" in self.data and "amount" in self.data:
			# Single stat specified
			stat_amounts = {self.data["stat"]: self.data["amount"]}
		else:
			return {
				"success": False,
				"message": f"{user_name}'s stat boost failed: missing 'stat'/'amount' or 'stats'.",
				"effects_applied": [],
				"modifiers": {}
			}
		
		def _ensure_active_buffs(target: Dict[str, Any]) -> List[Dict[str, Any]]:
			buffs = target.get("active_buffs")
			if not isinstance(buffs, list):
				target["active_buffs"] = []
			return target["active_buffs"]

		def _normalize_stat_changes(raw_changes: Dict[str, Any]) -> Dict[str, float]:
			normalized: Dict[str, float] = {}
			for stat, amount in raw_changes.items():
				try:
					val = float(amount)
				except (TypeError, ValueError):
					continue
				if val != 0.0:
					normalized[stat] = val
			return normalized

		def _rebuild_stat_boosts_from_active_buffs(target: Dict[str, Any]) -> None:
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

		effects_applied = []
		ability_id = self.data.get("source_ability_id")
		counts_toward_cap = (self.get_trigger_type() != "on_field") and (not is_intimidate)
		suppress_log = is_class_a_aura
		
		for target in targets:
			target_boosts = {}  # Track what was actually boosted for this target

			if is_fragile_blooming_flower:
				# This ability toggles between -50% and +50% based on White Room field condition.
				state_amount = 0.5 if condition_met else -0.5
				target_boosts = {
					"social": state_amount,
					"adaptability": state_amount,
				}
			else:
				# Process each stat: amount pair
				for stat_var, amount_raw in stat_amounts.items():
					# Resolve stat variable to actual stat name(s)
					stat_names = self.resolve_stat_names(stat_var, target)
					
					if not stat_names:
						continue
					
					# Resolve amount for this target
					amount = self.resolve_amount(amount_raw, user, target, kwargs)
					
					# Apply boost to each resolved stat
					for stat_name in stat_names:
						target_boosts[stat_name] = target_boosts.get(stat_name, 0) + amount
			
			if target_boosts:
				normalized_changes = _normalize_stat_changes(target_boosts)
				if not normalized_changes:
					continue

				active_buffs = _ensure_active_buffs(target)

				def _is_same_source_buff(buff: Dict[str, Any]) -> bool:
					if buff.get("type") != "stat_boost":
						return False
					if buff.get("source") != user_name:
						return False
					buff_ability_id = buff.get("source_ability_id")
					if ability_id is not None or buff_ability_id is not None:
						return ability_id == buff_ability_id
					buff_ability_name = str(buff.get("source_ability_name", "")).strip().lower()
					return bool(ability_name_key) and buff_ability_name == ability_name_key

				existing_index = next(
					(idx for idx, buff in enumerate(active_buffs) if isinstance(buff, dict) and _is_same_source_buff(buff)),
					None,
				)

				buff_entry = {
					"type": "stat_boost",
					"stat_changes": normalized_changes,
					"turns_remaining": turns_remaining,
					"remove_on_switch": remove_on_switch,
					"remove_when_source_leaves": is_intimidate,
					"source_runtime_id": id(user),
					"source_character_id": user.get("id"),
					"count_toward_buff_cap": counts_toward_cap,
					"source": user_name,
					"source_ability_id": ability_id,
					"source_ability_name": self.data.get("source_ability_name", self.data.get("name", "")),
				}

				if existing_index is not None:
					if is_fragile_blooming_flower:
						existing_changes = active_buffs[existing_index].get("stat_changes", {}) if isinstance(active_buffs[existing_index], dict) else {}
						if existing_changes == normalized_changes:
							suppress_log = True
					active_buffs[existing_index] = buff_entry
				else:
					active_buffs.append(buff_entry)

				_rebuild_stat_boosts_from_active_buffs(target)
				
				# Build per-target message
				target_name = target.get("name", "Unknown")
				if is_fragile_blooming_flower:
					is_blooming_now = condition_met
					previous_state = target.get("_fragile_blooming_flower_state")
					target["_fragile_blooming_flower_state"] = "blooming" if is_blooming_now else "fragile"
					if previous_state is None or previous_state != target["_fragile_blooming_flower_state"]:
						is_team_up_target = self._is_team_up_unit_name(target_name)
						verb = "are" if is_team_up_target else "is"
						effects_applied.append(
							f"**{target_name}** {verb} a **Blooming Flower**!" if is_blooming_now else f"**{target_name}** {verb} a **Fragile Flower**!"
						)
					else:
						suppress_log = True
				else:
					boost_descriptions = [f"{stat} by {amt}" for stat, amt in normalized_changes.items()]
					effects_applied.append(
						f"{target_name}'s {', '.join(boost_descriptions)}"
					)
		
		# Build summary message
		if not effects_applied:
			return {
				"success": True,
				"message": f"{user_name}'s stat boost had no effect.",
				"effects_applied": [],
				"modifiers": {},
				"suppress_log": True,
			}
		
		target_names = [target.get("name", "Unknown") for target in targets]
		if ability_name_key == "intimidate":
			if len(target_names) == 1:
				verb = "were" if self._is_team_up_unit_name(target_names[0]) else "was"
				summary_message = f"**{target_names[0]}** {verb} **Intimidated** by **{user_name}**!"
			else:
				summary_message = f"**{', '.join(target_names)}** were **Intimidated** by **{user_name}**!"
		elif len(target_names) == 1:
			summary_message = effects_applied[0] + " boosted"
		else:
			summary_message = f"{', '.join(target_names)} received stat boosts"
		
		if ability_name_key != "intimidate":
			suffix = self.duration_message_suffix(duration_meta)
			if suffix:
				summary_message += f"{suffix}."
			else:
				summary_message += "."

		if is_fragile_blooming_flower:
			summary_message = effects_applied[0]
		elif ability_name_key == "intimidate":
			# Keep the custom intimidation line exactly as-is.
			pass
		
		return {
			"success": True,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {
				"stat_boost": stat_amounts,
				"duration": duration,
				"condition": condition_details,
			},
			"suppress_log": suppress_log,
		}

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		"""Custom entry flavor for class-wide aura abilities."""
		trigger_type = self.get_trigger_type().strip().lower()
		if trigger_type not in {"on_field", "on_switch_in"}:
			return ""

		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		ability_key = ability_name.lower()

		if ability_key == "adaptation":
			return f"**{character_name}** began their **{ability_name}**!"
		if ability_key == "intimidate":
			return ""
		if ability_key == "fragile blooming flower":
			return ""
		if ability_key == "class-a intellect":
			return f"**{character_name}** and their allies have **{ability_name}**!"
		if ability_key == "class-a physique":
			return f"**{character_name}** and their allies have **{ability_name}**!"

		if ability_name:
			return f"**{character_name}** began their **{ability_name}**!"
			
		return ""

class Status(BaseAbility):
	"""
	Status ability: Applies a status effect to targets using the status_effects system.
	- status: status name (e.g., burn, charm, poison, toxic, freeze, confusion, trap, flinch)
	- targets: list of targets (default: ["target"])
	- chance: optional, probability to apply (default: 1.0)
	- turns: optional, duration in turns (-1 = permanent)
	"""
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply status effect to targets with chance roll."""
		status_name = str(self.data.get("status", "")).strip().lower()
		target_strings = self.data.get("targets", ["target"])
		chance = self.data.get("chance", 1.0)
		turns = self.data.get("turns", -1)
		user_name = user.get("name", "Unknown")
		
		if not status_name:
			return {
				"success": False,
				"message": f"{user_name}'s status effect failed: no status specified.",
				"effects_applied": [],
				"modifiers": {}
			}
		
		# Validate status exists in registry
		if status_name not in status_effects.StatusFactory.STATUS_REGISTRY:
			return {
				"success": False,
				"message": f"{user_name}'s status effect failed: unknown status '{status_name}'.",
				"effects_applied": [],
				"modifiers": {}
			}
		status_display = status_effects.get_status_display_name(status_name)
		
		# Parse chance
		try:
			chance = float(chance)
		except (TypeError, ValueError):
			chance = 1.0
		chance = max(0.0, min(1.0, chance))  # Clamp to [0, 1]
		
		# Parse turns
		try:
			turns = int(turns)
		except (TypeError, ValueError):
			turns = -1
		
		# Infer user_side
		user_side = kwargs.get("user_side")
		if user_side is None:
			if user in battle_state.player_active:
				user_side = "player"
			elif user in battle_state.opponent_active:
				user_side = "opponent"
			else:
				user_side = "player"
		
		# Resolve targets
		resolved_targets: List[Dict[str, Any]] = []
		normalized_target_strings: List[str] = []
		for token in target_strings:
			token_key = str(token).strip().lower()
			if token_key == "attacker":
				attacker = kwargs.get("attacker")
				if isinstance(attacker, dict):
					resolved_targets.append(attacker)
				continue
			normalized_target_strings.append(token)

		targets = battle_state.get_targets(normalized_target_strings, user, user_side)
		if resolved_targets:
			all_targets: Dict[int, Dict[str, Any]] = {id(target): target for target in targets if isinstance(target, dict)}
			for target in resolved_targets:
				all_targets[id(target)] = target
			targets = list(all_targets.values())
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for status effect",
				"effects_applied": [],
				"modifiers": {}
			}
		
		effects_applied = []
		successful_targets: List[Dict[str, Any]] = []
		
		for target in targets:
			target_name = target.get("name", "Unknown")
			turn_marker: int | None = None
			try:
				resolved_turn = int(getattr(battle_state, "turn_count", 0) or 0)
				if resolved_turn > 0:
					turn_marker = resolved_turn
			except (TypeError, ValueError):
				turn_marker = None
			
			# Roll chance
			if random.random() > chance:
				effects_applied.append(f"{target_name} avoided {status_name}")
				continue
			
			try:
				apply_result = status_effects.apply_status_to_character(
					character=target,
					status_type=status_name,
					duration=turns,
					source_id=user.get("id", id(user)),
					source_name=user.get("name", "Unknown"),
					inflicted_turn=turn_marker,
				)
				if apply_result.get("success"):
					successful_targets.append(target)
					effects_applied.append(f"{target_name} was afflicted with {status_display}")
				else:
					reason = apply_result.get("reason") or "status application blocked"
					effects_applied.append(f"{target_name} {reason}")
			except Exception as e:
				effects_applied.append(f"{target_name} status application failed: {str(e)}")
		
		# Build summary message
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		ability_key = ability_name.lower()

		if not successful_targets:
			if ability_key == "cute charm" and status_name == "charm":
				summary_message = ""
			else:
				summary_message = f"{user_name}'s {status_display} status had no effect."
		elif ability_key == "cute charm" and status_name == "charm" and len(successful_targets) == 1:
			target_name = successful_targets[0].get("name", "Unknown")
			summary_message = f"**{target_name}** fell for **{user_name}'s Cute Charm**!"
		elif len(successful_targets) == 1:
			target_name = successful_targets[0].get("name", "Unknown")
			summary_message = status_effects.build_status_application_message(
				status_type=status_name,
				user_name=user_name,
				target_names=target_name,
				duration_suffix="",
				same_user_target=False,
			)
		else:
			target_names = ", ".join(target.get("name", "Unknown") for target in successful_targets)
			summary_message = f"{target_names} were afflicted with {status_display}!"
		
		return {
			"success": len(successful_targets) > 0,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {"status": status_name, "chance": chance, "turns": turns}
		}

class Truant(BaseAbility):
	"""
	Truant ability: Increases damage dealt but restricts how often the user can act.
	- multiplier: float, increases damage dealt when able to act
	- restriction: int, number of turns between allowed actions (e.g., 2 = every other turn)
	- targets: list of targets (default: ["self"])
	"""
	def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply truant effect to targets."""
		multiplier = self.data.get("multiplier", 1.5)
		restriction = self.data.get("restriction", 2)
		target_strings = self.data.get("targets", ["self"])
		user_name = user.get("name", "Unknown")
		source_ability_id = self.data.get("source_ability_id")
		source_ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		
		# Parse multiplier
		try:
			multiplier = float(multiplier)
		except (TypeError, ValueError):
			multiplier = 1.5
		
		# Parse restriction
		try:
			restriction = int(restriction)
		except (TypeError, ValueError):
			restriction = 2
		
		if restriction < 1:
			restriction = 2
		
		# Infer user_side
		user_side = kwargs.get("user_side")
		if user_side is None:
			if user in battle_state.player_active:
				user_side = "player"
			elif user in battle_state.opponent_active:
				user_side = "opponent"
			else:
				user_side = "player"
		
		# Resolve targets
		targets = battle_state.get_targets(target_strings, user, user_side)
		if not targets:
			return {
				"success": False,
				"message": "No valid targets for truant",
				"effects_applied": [],
				"modifiers": {}
			}
		
		effects_applied = []
		
		for target in targets:
			# Initialize effects list if not present
			if "active_effects" not in target:
				target["active_effects"] = []

			active_effects = target.get("active_effects", [])
			existing_truant = None
			for effect in active_effects:
				if not isinstance(effect, dict) or effect.get("type") != "truant":
					continue
				effect_ability_id = effect.get("source_ability_id")
				effect_ability_name = str(effect.get("source_ability_name", effect.get("name", ""))).strip()
				id_match = source_ability_id is not None and effect_ability_id == source_ability_id
				name_match = bool(source_ability_name) and effect_ability_name.lower() == source_ability_name.lower()
				if id_match or name_match:
					existing_truant = effect
					break

			if existing_truant is None:
				# Store truant effect once; turn tracking starts as if prior turn acted so turn 1 skips.
				effect_data = {
					"type": "truant",
					"multiplier": multiplier,
					"restriction": restriction,
					"turns_remaining": -1,
					"last_acted_turn": battle_state.turn_count - 1,
					"source": user_name,
				}
				if source_ability_id is not None:
					effect_data["source_ability_id"] = source_ability_id
				if source_ability_name:
					effect_data["source_ability_name"] = source_ability_name
					effect_data.setdefault("name", source_ability_name)
				active_effects.append(effect_data)
			else:
				existing_truant["multiplier"] = multiplier
				existing_truant["restriction"] = restriction
				existing_truant["turns_remaining"] = -1
				existing_truant["source"] = user_name
				if source_ability_id is not None:
					existing_truant["source_ability_id"] = source_ability_id
				if source_ability_name:
					existing_truant["source_ability_name"] = source_ability_name
					existing_truant.setdefault("name", source_ability_name)
				if existing_truant.get("last_acted_turn") is None:
					existing_truant["last_acted_turn"] = battle_state.turn_count - 1
			
			# Build per-target message
			target_name = target.get("name", "Unknown")
			if restriction == 2:
				restriction_desc = "every other turn"
			elif restriction == 3:
				restriction_desc = "every 3 turns"
			else:
				restriction_desc = f"every {restriction} turns"
			
			effects_applied.append(
				f"{target_name} became truant (can act {restriction_desc}, {multiplier}x damage)"
			)
		
		# Build summary message
		target_names = [target.get("name", "Unknown") for target in targets]
		if restriction == 2:
			restriction_desc = "every other turn"
		elif restriction == 3:
			restriction_desc = "every 3 turns"
		else:
			restriction_desc = f"every {restriction} turns"
		
		if len(target_names) == 1:
			summary_message = f"{target_names[0]} became truant and can only act {restriction_desc} but deals {multiplier}x damage!"
		else:
			summary_message = f"{', '.join(target_names)} became truant and can only act {restriction_desc} but deal {multiplier}x damage!"
		
		return {
			"success": True,
			"message": summary_message,
			"effects_applied": effects_applied,
			"modifiers": {
				"truant": True,
				"multiplier": multiplier,
				"restriction": restriction
			}
		}

class TypeChange(BaseAbility):
	"""
	TypeChange ability: changes the target's or move's type to a specific type or a variable.
	Supports variables ("super_effective", {"super_effective_on_tag": "tag"}, "attack_type").
	If type is "attack_type", the target can force a matchup interaction for that incoming type
	("resistant", "super_effective", or "immune") until expiry.
	
	Data format:
	- change: "targets" or "move"
	- type: int (type_id 0-15), "super_effective", {"super_effective_on_tag": tag}, or "attack_type"
	- auto_effectiveness (optional, with attack_type): "resistant" (default), "super_effective", or "immune"
	- targets: list of targets (default: ["self"] for targets change)
	- duration: number of turns (-1 = permanent, default -1), or "until_switch"
	"""
	
	def validate_type_spec(self, type_spec: Any) -> tuple[bool, str]:
		"""
		Validate type specification.
		
		Args:
			type_spec: Type specification to validate
		
		Returns:
			Tuple of (is_valid: bool, message: str)
		"""
		# Direct type ID
		if isinstance(type_spec, int):
			if 0 <= type_spec <= 15:
				return True, f"Type ID {type_spec}"
			return False, f"Invalid type ID {type_spec} (must be 0-15)"
		
		# String variable
		if isinstance(type_spec, str):
			if type_spec in ("super_effective", "attack_type"):
				return True, type_spec
			return False, f"Unknown type variable '{type_spec}'"
		
		# Dict variable
		if isinstance(type_spec, dict):
			if "super_effective_on_tag" in type_spec:
				tag = type_spec["super_effective_on_tag"]
				return True, f"super effective on tag '{tag}'"
			return False, "Dict must have 'super_effective_on_tag' key"
		
		return False, f"Invalid type specification: {type_spec}"

	def get_entry_flavor_message(self, character_name: str, character: Optional[Dict[str, Any]] = None) -> str:
		"""Return one-time pre-battle flavor text for eligible type-change abilities."""
		ability_name = str(self.data.get("source_ability_name", self.data.get("name", ""))).strip()
		ability_key = ability_name.lower()

		# Adaptation is expected to announce at battle start even though its trigger is on_attacked.
		if ability_key == "adaptation":
			return f"**{character_name}** began their **{ability_name or 'Adaptation'}**!"

		trigger_type = self.get_trigger_type().strip().lower()
		if trigger_type not in {"on_field", "on_switch_in"}:
			return ""

		if ability_name:
			return f"**{character_name}** began their **{ability_name}**!"

		return ""

	@staticmethod
	def _parse_type_ids(types_value: Any) -> List[int]:
		"""Normalize stored character types into integer IDs."""
		if isinstance(types_value, int):
			return [types_value]
		if isinstance(types_value, list):
			return [int(t) for t in types_value if isinstance(t, int)]
		if isinstance(types_value, str):
			return [int(t.strip()) for t in types_value.split(",") if t.strip().isdigit()]
		return []

	async def _current_effectiveness_multiplier(self, target: Dict[str, Any], incoming_type_id: int) -> float:
		"""Compute the current incoming damage multiplier for an attack type against target types."""
		multiplier = 1.0
		target_type_ids = self._parse_type_ids(target.get("types"))
		if not target_type_ids:
			return 1.0

		for type_id in target_type_ids:
			type_info = await get_type_info(type_id)
			if not isinstance(type_info, dict):
				continue

			def _contains(csv: Any) -> bool:
				if not isinstance(csv, str):
					return False
				return any(part.strip().isdigit() and int(part.strip()) == incoming_type_id for part in csv.split(","))

			if _contains(type_info.get("immunities")):
				return 0.0
			if _contains(type_info.get("weaknesses")):
				multiplier *= 2.0
			if _contains(type_info.get("resistances")):
				multiplier *= 0.5

		return multiplier

	@staticmethod
	def _override_multiplier_from_effect(effect: Dict[str, Any]) -> Optional[float]:
		"""Map attack_type auto_effectiveness to multiplier for comparison."""
		if not isinstance(effect, dict):
			return None
		auto_eff = str(effect.get("auto_effectiveness", "")).strip().lower()
		if auto_eff == "immune":
			return 0.0
		if auto_eff == "resistant":
			return 0.5
		if auto_eff == "super_effective":
			return 2.0
		return None
	
	async def apply(
		self,
		user: Dict[str, Any],
		battle_state: BattleState,
		**kwargs
	) -> Dict[str, Any]:
		"""Apply type change to targets or move."""
		change = self.data.get("change", "targets")
		type_spec = self.data.get("type_spec")  # Read from type_spec instead of type
		duration_meta = self.resolve_duration(default=-1)
		duration = duration_meta["duration"]
		turns_remaining = duration_meta["turns_remaining"]
		remove_on_switch = duration_meta["remove_on_switch"]
		user_name = user.get("name", "Unknown")
		
		# Validate type specification
		if type_spec is None:
			return {
				"success": False,
				"message": f"{user_name}'s type change failed: no type specified.",
				"effects_applied": [],
				"modifiers": {}
			}
		
		is_valid, type_desc = self.validate_type_spec(type_spec)
		if not is_valid:
			return {
				"success": False,
				"message": f"{user_name}'s type change failed: {type_desc}.",
				"effects_applied": [],
				"modifiers": {}
			}
		
		# Handle targets type change
		if change == "targets":
			target_strings = self.data.get("targets", ["self"])
			auto_effectiveness = str(self.data.get("auto_effectiveness", "resistant")).strip().lower()
			if auto_effectiveness not in {"resistant", "super_effective", "immune"}:
				auto_effectiveness = "resistant"
			
			# Get user_side from kwargs or infer from battle_state
			user_side = kwargs.get("user_side")
			if user_side is None:
				if user in battle_state.player_active:
					user_side = "player"
				elif user in battle_state.opponent_active:
					user_side = "opponent"
				else:
					user_side = "player"
			
			# Resolve targets
			targets = battle_state.get_targets(target_strings, user, user_side)
			if not targets:
				return {
					"success": False,
					"message": f"{user_name}'s type change failed: no valid targets.",
					"effects_applied": [],
					"modifiers": {}
				}
			
			effects_applied = []
			incoming_move = kwargs.get("move") if isinstance(kwargs.get("move"), dict) else None
			incoming_type_id = incoming_move.get("type_id") if incoming_move else None

			# Resolve attack_type variable from the move that just hit/targeted the user.
			resolved_type_spec = type_spec
			if type_spec == "attack_type":
				if not isinstance(incoming_type_id, int):
					return {
						"success": False,
						"message": f"{user_name}'s type change failed: attack_type requires move.type_id.",
						"effects_applied": [],
						"modifiers": {}
					}
				resolved_type_spec = incoming_type_id

			for target in targets:
				# Store original types before changing
				original_types = target.get("types", "")

				# For attack_type adaptation, only apply when it improves current matchup.
				if type_spec == "attack_type" and isinstance(resolved_type_spec, int):
					desired_multiplier = {
						"immune": 0.0,
						"resistant": 0.5,
						"super_effective": 2.0,
					}.get(auto_effectiveness, 0.5)
					current_multiplier = await self._current_effectiveness_multiplier(target, resolved_type_spec)

					# Existing attack_type overrides for this incoming type also count as current adaptation.
					for existing in target.get("active_effects", []):
						if not isinstance(existing, dict):
							continue
						if existing.get("type") != "type_change" or existing.get("change") != "targets":
							continue
						if existing.get("type_spec") != "attack_type":
							continue
						if existing.get("forced_type_id") != resolved_type_spec:
							continue

						override_multiplier = self._override_multiplier_from_effect(existing)
						if override_multiplier is not None:
							current_multiplier = min(current_multiplier, override_multiplier)

					if current_multiplier <= desired_multiplier:
						type_info = await get_type_info(resolved_type_spec)
						type_name = type_info.get("type_name", "Unknown") if isinstance(type_info, dict) else "Unknown"
						return {
							"success": True,
							"message": f"{target.get('name', 'Unknown')} has already adapted to the {type_name} type!",
							"effects_applied": [],
							"modifiers": {
								"type_change": type_spec,
								"resolved_type": resolved_type_spec,
								"auto_effectiveness": auto_effectiveness,
								"duration": duration,
								"remove_on_switch": remove_on_switch,
							}
						}

				effect_data = {
					"type": "type_change",
					"change": "targets",
					"type_spec": type_spec,
					"resolved_type_spec": resolved_type_spec,
					"original_types": original_types,
					"duration": duration,
					"turns_remaining": turns_remaining,
					"remove_on_switch": remove_on_switch,
					"source": user_name
				}

				if type_spec == "attack_type" and isinstance(resolved_type_spec, int):
					# Force configured interaction to the move type that just targeted this character.
					effect_data["forced_type_id"] = resolved_type_spec
					effect_data["auto_effectiveness"] = auto_effectiveness
				
				# Initialize active_effects if needed
				if "active_effects" not in target:
					target["active_effects"] = []

				# Keep one forced entry per type/effectiveness pair to avoid duplicates.
				if type_spec == "attack_type" and isinstance(resolved_type_spec, int):
					target["active_effects"] = [
						e for e in target["active_effects"]
						if not (
							e.get("type") == "type_change"
							and e.get("change") == "targets"
							and e.get("type_spec") == "attack_type"
							and e.get("forced_type_id") == resolved_type_spec
							and e.get("auto_effectiveness", "resistant") == auto_effectiveness
						)
					]

				target["active_effects"].append(effect_data)

				if type_spec != "attack_type":
					# Real target type conversion (affects later damage calc through target["types"]).
					if isinstance(resolved_type_spec, int):
						target["types"] = [resolved_type_spec]
					elif isinstance(resolved_type_spec, list):
						target["types"] = [
							t for t in resolved_type_spec if isinstance(t, int)
						]
				
				effects_applied.append({
					"target": target.get("name", "Unknown"),
					"effect": "type_change",
					"type_spec": type_spec,
					"resolved_type_spec": resolved_type_spec,
					"original_types": original_types
				})
			
			# Build message
			target_names = [t.get("name", "Unknown") for t in targets]
			if type_spec == "attack_type":
				# Get type name instead of displaying ID
				type_name = "Unknown"
				if isinstance(resolved_type_spec, int):
					type_info = await get_type_info(resolved_type_spec)
					if type_info:
						type_name = type_info.get("type_name", "Unknown")
				summary = f"{target_names[0]} adapted to the {type_name} type!"
			elif len(target_names) == 1:
				summary = f"{target_names[0]}'s type changed to {type_desc}!"
			else:
				summary = f"{', '.join(target_names)}'s types changed to {type_desc}!"

			if type_spec != "attack_type":
				if remove_on_switch:
					summary += " (until switch)"
				elif isinstance(turns_remaining, int) and turns_remaining > 0:
					summary += f" (lasts {turns_remaining} turns)"
				elif turns_remaining == -1:
					summary += " (permanent)"
			
			return {
				"success": True,
				"message": summary,
				"effects_applied": effects_applied,
				"modifiers": {
					"type_change": type_spec,
					"resolved_type": resolved_type_spec,
					"auto_effectiveness": auto_effectiveness if type_spec == "attack_type" else None,
					"duration": duration,
					"remove_on_switch": remove_on_switch,
				}
			}
		
		# Handle move type change
		elif change == "move":
			# Store effect on user that modifies outgoing move types
			effect_data = {
				"type": "type_change",
				"change": "move",
				"type_spec": type_spec,
				"duration": duration,
				"turns_remaining": turns_remaining,
				"remove_on_switch": remove_on_switch,
				"source": user_name
			}
			
			# Initialize active_effects if needed
			if "active_effects" not in user:
				user["active_effects"] = []
			user["active_effects"].append(effect_data)
			
			# Build message
			summary = f"{user_name}'s moves will use {type_desc}!"
			if remove_on_switch:
				summary += " (until switch)"
			elif isinstance(turns_remaining, int) and turns_remaining > 0:
				summary += f" (lasts {turns_remaining} turns)"
			elif turns_remaining == -1:
				summary += " (permanent)"
			
			return {
				"success": True,
				"message": summary,
				"effects_applied": [{
					"user": user_name,
					"effect": "move_type_change",
					"type_spec": type_spec
				}],
				"modifiers": {"move_type_change": type_spec, "duration": duration}
			}
		
		# Invalid change type
		else:
			return {
				"success": False,
				"message": f"{user_name}'s type change failed: invalid change type '{change}' (must be 'targets' or 'move').",
				"effects_applied": [],
				"modifiers": {}
			}

class AbilityTriggerValidator:
	"""
	Helper for validating ability trigger strings.
	Provides static methods to check trigger validity and list allowed triggers.
	"""
	ALLOWED_TRIGGERS = {
		"on_field": "Perpetually active as long as the user is on the field",
		"on_switch_in": "Activates every time the user is sent on the field",
		"on_attack": "Activates whenever the user uses a move",
		"on_attacked": "Activates whenever the user is attacked by anyone",
		"on_defeat": "Activates whenever the user is KO'd (HP reaches 0)",
		"hp_requirement": "Activates when the user reaches a certain HP threshold"
	}
	
	@staticmethod
	def is_valid_trigger(trigger_type: str) -> bool:
		"""Check if a trigger type is valid."""
		return trigger_type in AbilityTriggerValidator.ALLOWED_TRIGGERS
	
	@staticmethod
	def get_trigger_description(trigger_type: str) -> Optional[str]:
		"""Get the description for a trigger type."""
		return AbilityTriggerValidator.ALLOWED_TRIGGERS.get(trigger_type)
	
	@staticmethod
	def list_all_triggers() -> Dict[str, str]:
		"""Return all allowed triggers with their descriptions."""
		return AbilityTriggerValidator.ALLOWED_TRIGGERS.copy()

class AbilityTargetResolver:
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

class AbilityFactory:
	"""Factory for creating ability effect objects from JSON data"""
	EFFECT_REGISTRY: Dict[str, type] = {}

	@classmethod
	def register_ability(cls, effect_type: str, effect_class: type):
		cls.EFFECT_REGISTRY[effect_type] = effect_class

	@classmethod
	def create(cls, effect_data: Dict[str, Any]) -> Any:
		effect_type = effect_data.get("effect_type")
		effect_class = cls.EFFECT_REGISTRY.get(effect_type)
		if not effect_class:
			raise ValueError(f"Unknown ability effect type: {effect_type}")
		return effect_class(effect_data)
    
	@classmethod
	def parse(cls, effects_json: List[Dict[str, Any]]) -> List[Any]:
		return [cls.create(e) for e in effects_json]
	
# ==============================================================================
# EFFECT REGISTRATION
# ==============================================================================

AbilityFactory.register_ability("immunity", Immunity)
AbilityFactory.register_ability("move_change", MoveChange)
AbilityFactory.register_ability("never_miss", NeverMiss)
AbilityFactory.register_ability("omni_boost", OmniBoost)
AbilityFactory.register_ability("revive", Revive)
AbilityFactory.register_ability("stat_boost", StatBoost)
AbilityFactory.register_ability("status", Status)
AbilityFactory.register_ability("truant", Truant)
AbilityFactory.register_ability("type_change", TypeChange)
