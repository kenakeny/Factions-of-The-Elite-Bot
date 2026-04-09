"""
Battle Cog
Contains all battle-related commands and features
"""

import discord
import io
import asyncio
import copy
from dataclasses import dataclass
from discord import app_commands
from discord.ext import commands
from typing import Any, Awaitable, Callable, Literal, cast
import re
import json
from config import (
    CATEGORY_ERROR_MESSAGE,
    DIFFICULTY_NAME_MAP,
    MAX_ACTIVE_BUFFS,
    MAX_STARS,
    STAR_EMOJI,
    STAR_POWER_PER_STAR,
    STAT_NAME_MAP,
    STATUS_NAME_MAP,
)
from cogs.fote import in_faction_category, ensure_not_faction_chat_channel
from effects.ability_effects import AbilityFactory
from effects.hazard_effects import HazardFactory
from effects.move_effects import format_switch_log_line
from data_utils import gacha_database as gacha_db
from data_utils import fote_database as fote_db
from data_utils.fote_database import (
    get_async_connection,
    get_character_equipped_moves,
    update_pvp_battle_stats,
    update_gauntlet_battle_stats,
    add_gauntlet_points,
)
from cogs.gauntlet import (
    validate_gauntlet_challenge_party,
    calculate_gauntlet_point_delta,
)
from utils.battle_utils import (
    BattleState,
    apply_character_abilities_to_active_effects,
    calculate_damage,
    character_combat_key,
    call_field_triggers,
    call_hp_requirement_triggers,
    call_switch_in_triggers,
    can_character_act,
    execute_battle_turn,
    extract_primary_target_tokens,
    _apply_switch_in_hazards,
    move_has_attack_tag,
    move_has_tag,
    resolve_training_battle_outcome_payload,
)
from utils.gacha_utils import construct_stat_table, format_star_display, generate_party_card_image

PVP_BATTLE_VIEW_TIMEOUT_SECONDS = 1800
PVP_ACTION_PANEL_TIMEOUT_SECONDS = 180
PVP_ACTION_PANEL_TIMEOUT_SECONDS_DOUBLES = 240
CHALLENGE_REQUEST_TIMEOUT_SECONDS = 120
PVP_BATTLE_COMPLETE_VIEW_TIMEOUT_SECONDS = CHALLENGE_REQUEST_TIMEOUT_SECONDS


@dataclass(slots=True)
class TrainingPartyBattleCallbacks:
    """Party-owned entrypoints consumed by training battle UI/runtime."""

    source_party_character_and_member: Callable[
        [int, int | None, dict, dict], Awaitable[tuple[dict, dict]]
    ]
    validate_party_slot: Callable[[int, int | None], tuple[bool, str | None]]
    return_to_party_panel: Callable[[discord.Interaction, int, int], Awaitable[None]]


def build_training_party_battle_callbacks(
    *,
    source_party_character_and_member: Callable[[int, int | None, dict, dict], Awaitable[tuple[dict, dict]]],
    validate_party_slot: Callable[[int, int | None], tuple[bool, str | None]],
    return_to_party_panel: Callable[[discord.Interaction, int, int], Awaitable[None]],
) -> TrainingPartyBattleCallbacks:
    """Build callback hooks required by training battle flows."""
    return TrainingPartyBattleCallbacks(
        source_party_character_and_member=source_party_character_and_member,
        validate_party_slot=validate_party_slot,
        return_to_party_panel=return_to_party_panel,
    )


def build_challenge_creation_embed(
    *,
    title: str,
    challenger_display_name: str,
    party_type_label: str,
    target_user: discord.User | None,
    targeted_intro_template: str = "**{challenger}** challenged **{target}** to a battle!",
    open_intro_template: str = "**{challenger}** wants to battle!",
    extra_lines: list[str] | None = None,
    targeted_footer_template: str = "Awating a response from {target}...",
    open_footer_text: str = "Awaiting reponse from a player...",
) -> discord.Embed:
    lines: list[str] = []
    if target_user is not None:
        lines.append(
            targeted_intro_template.format(
                challenger=challenger_display_name,
                target=target_user.mention,
            )
        )
    else:
        lines.append(open_intro_template.format(challenger=challenger_display_name))

    if extra_lines:
        lines.extend([str(line) for line in extra_lines if str(line).strip()])

    lines.append(f"Party type: **{party_type_label}**")
    description = "\n".join(lines)

    footer_text = (
        targeted_footer_template.format(target=target_user.display_name)
        if target_user is not None
        else open_footer_text
    )

    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color.magenta(),
    )
    embed.set_footer(text=footer_text)
    return embed


def format_battle_character_line(character: dict, *, emphasize_name: Literal["none", "bold", "italic"] = "none") -> str:
    """Format one battle character line in player-facing style."""
    name = character.get("name", "Unknown")
    hp = int(character.get("hp", 0) or 0)
    status_info = character.get("status_info")
    status_from_info = status_info.get("status") if isinstance(status_info, dict) else None
    status = character.get("active_status") or character.get("status") or status_from_info
    ko = bool(character.get("ko", False))

    health_display = "❌" if ko or hp <= 0 else f"❤️ {hp}"
    status_prefix = ""
    if status and not ko:
        status_text = str(status).strip().lower()
        status_short = STATUS_NAME_MAP.get(status_text, status_text[:3].upper())
        status_prefix = f"`{status_short}` "

    if emphasize_name == "bold":
        name_display = f"**{name}**"
    elif emphasize_name == "italic":
        name_display = f"*{name}*"
    else:
        name_display = name

    return f"{status_prefix}{name_display} {health_display}"


def format_battle_character_list(character_list: list[dict]) -> str:
    """Format active battle characters for single-battle embed sections."""
    if not character_list:
        return ""

    character = character_list[0]
    return "\n".join(["**Active Slot:**", format_battle_character_line(character)])


def resolve_pvp_stats_mode_from_label(battle_label: str) -> str:
    """Map a battle label to canonical PvP stats mode buckets."""
    label = str(battle_label or "").strip().lower()
    if label == "1v1" or "1v1" in label:
        return "1v1"
    if "double" in label:
        return "doubles"
    if "single" in label:
        return "singles"
    return "1v1"


def count_knocked_out_characters(characters: list[dict]) -> int:
    """Count knocked-out characters within the provided side roster."""
    count = 0
    for character in characters:
        if not isinstance(character, dict):
            continue
        hp = int(character.get("hp", 0) or 0)
        if bool(character.get("ko", False)) or hp <= 0:
            count += 1
    return count


async def persist_pvp_outcome_stats(
    *,
    mode: str,
    winner_side: str,
    loser_side: str,
    user_id_by_side: dict[str, int],
    player_team: list[dict],
    opponent_team: list[dict],
) -> None:
    """
    Persist PvP outcome stats for any PvP battle view.
    Reusable by 1v1, singles, and doubles viewers.
    """
    normalized_winner = str(winner_side or "").strip().lower()
    normalized_loser = str(loser_side or "").strip().lower()
    if normalized_winner not in {"player", "opponent"} or normalized_loser not in {"player", "opponent"}:
        return

    winner_user_id = user_id_by_side.get(normalized_winner)
    loser_user_id = user_id_by_side.get(normalized_loser)
    if not isinstance(winner_user_id, int) or not isinstance(loser_user_id, int):
        return

    player_defeats = count_knocked_out_characters(player_team)
    opponent_defeats = count_knocked_out_characters(opponent_team)

    if normalized_winner == "player":
        winner_kos = opponent_defeats
        winner_defeats = player_defeats
        loser_kos = player_defeats
        loser_defeats = opponent_defeats
    else:
        winner_kos = player_defeats
        winner_defeats = opponent_defeats
        loser_kos = opponent_defeats
        loser_defeats = player_defeats

    try:
        await update_pvp_battle_stats(
            mode=mode,
            winner_user_id=winner_user_id,
            loser_user_id=loser_user_id,
            winner_kos=winner_kos,
            loser_kos=loser_kos,
            winner_defeats=winner_defeats,
            loser_defeats=loser_defeats,
        )
    except Exception as exc:
        print(f"⚠️ Failed to persist PvP stats: {exc}")


async def persist_pvp_outcome_stats_from_view(
    *,
    view: Any,
    outcome_payload: dict[str, Any],
    mode: str | None = None,
    user_id_by_side: dict[str, int] | None = None,
    player_team: list[dict] | None = None,
    opponent_team: list[dict] | None = None,
) -> None:
    """
    Convenience bridge for PvP views.

    Singles/Doubles views can call this directly once they expose the same basic
    attributes used below (battle_label, battle_state, challenger_user_id,
    challengee_user_id), or pass explicit overrides.
    """
    winner_side = str(outcome_payload.get("winner_side", "")).strip().lower()
    loser_side = str(outcome_payload.get("loser_side", "")).strip().lower()

    resolved_mode = mode or resolve_pvp_stats_mode_from_label(getattr(view, "battle_label", "1v1"))

    resolved_user_id_by_side = user_id_by_side
    if resolved_user_id_by_side is None:
        challenger_user_id = getattr(view, "challenger_user_id", None)
        challengee_user_id = getattr(view, "challengee_user_id", None)
        if not isinstance(challenger_user_id, int) or not isinstance(challengee_user_id, int):
            return
        resolved_user_id_by_side = {
            "player": challenger_user_id,
            "opponent": challengee_user_id,
        }

    resolved_player_team = player_team
    resolved_opponent_team = opponent_team
    if resolved_player_team is None or resolved_opponent_team is None:
        battle_state = getattr(view, "battle_state", None)
        if battle_state is None:
            return
        resolved_player_team = [*getattr(battle_state, "player_active", []), *getattr(battle_state, "player_bench", [])]
        resolved_opponent_team = [*getattr(battle_state, "opponent_active", []), *getattr(battle_state, "opponent_bench", [])]

    await persist_pvp_outcome_stats(
        mode=resolved_mode,
        winner_side=winner_side,
        loser_side=loser_side,
        user_id_by_side=resolved_user_id_by_side,
        player_team=resolved_player_team,
        opponent_team=resolved_opponent_team,
    )


def build_training_selection_progress_embed(
    user_display_name: str,
    opponent_display_name: str,
    player_action_selected: bool,
    cpu_action_selected: bool,
) -> discord.Embed:
    """Build the action-readiness embed shared by training battle UIs."""
    embed = discord.Embed(
        title="💭 Selection Progress",
        description="",
        color=discord.Color.magenta(),
    )

    player_status = "✅" if player_action_selected else "❌"
    opponent_status = "✅" if cpu_action_selected else "❌"
    embed.description = "\n".join(
        [
            "**Players Ready:**",
            f"{player_status} {user_display_name}",
            f"{opponent_status} {opponent_display_name}",
        ]
    )
    embed.set_footer(text="Select one of the actions below to proceed.")
    return embed


def build_forfeit_confirmation_prompt() -> str:
    """Shared confirmation copy used before forfeiting any battle mode."""
    return "🏳️ **Forfeit Battle?**\nThis will count as a loss for you."


def build_training_battle_embed(
    user: discord.User,
    player_character: dict,
    opponent_character: dict,
    selected_stat: str,
    selected_difficulty: str,
    turn: int,
) -> discord.Embed:
    """Build the core training battle state embed (without logs/actions)."""
    stat_display = STAT_NAME_MAP.get(selected_stat, str(selected_stat).capitalize())
    difficulty_display = DIFFICULTY_NAME_MAP.get(
        str(selected_difficulty).lower(),
        str(selected_difficulty).capitalize(),
    )

    battle_embed = discord.Embed(
        title=f"⚔️ {difficulty_display} {stat_display} Training",
        description="",
        color=discord.Color.magenta(),
    )

    battle_embed.add_field(
        name=user.display_name,
        value=format_battle_character_list([player_character]),
        inline=True,
    )
    battle_embed.add_field(
        name="CPU",
        value=format_battle_character_list([opponent_character]),
        inline=True,
    )

    icon_url = player_character.get("icon_url")
    if icon_url:
        battle_embed.set_thumbnail(url=icon_url)

    footer_text = f"{user.display_name}'s Battle • Turn: {turn}"
    if user.avatar:
        battle_embed.set_footer(text=footer_text, icon_url=user.avatar.url)
    else:
        battle_embed.set_footer(text=footer_text)

    return battle_embed


def build_training_battle_end_embed(
    winner_name: str,
    loser_name: str,
    selected_stat: str,
    battle_mode: str,
    rematch_ready: dict[str, bool] | None = None,
    training_result: dict | None = None,
    player_won: bool = False,
    character_name: str | None = None,
) -> discord.Embed:
    """Build post-battle summary embed with rematch and training outcome details."""
    embed = discord.Embed(
        title="Battle Complete",
        color=discord.Color.magenta(),
    )

    sections: list[str] = []

    results_text = "**Results:**\n"
    results_text += f"**Winner** - {winner_name}\n"
    results_text += f"**Loser** - {loser_name}"
    sections.append(results_text)

    if rematch_ready:
        rematch_text = "**Rematch?**\n"
        rematch_text += f"{winner_name} - {'✅' if rematch_ready.get(winner_name.lower(), False) else '❌'}\n"
        rematch_text += f"{loser_name} - {'✅' if rematch_ready.get(loser_name.lower(), False) else '❌'}"
        sections.append(rematch_text)

    is_training_battle = str(battle_mode).strip().lower() == "training"
    training_stat_display = STAT_NAME_MAP.get(selected_stat, str(selected_stat).title())
    resolved_character_name = character_name or "Character"

    if is_training_battle and not player_won:
        outcome_text = f"*{resolved_character_name}'s **{training_stat_display}** does not increase after a loss.*"
    elif is_training_battle and player_won and training_result and int(training_result.get("refund", 0) or 0) > 0:
        outcome_text = (
            f"*{resolved_character_name}'s **{training_stat_display}** was only increased by *"
            f"***{training_result['gain']}**. The remaining Scaling Points *"
            f"*({training_result['refund']}) were refunded.*"
        )
    elif is_training_battle and player_won and training_result:
        outcome_text = f"*{resolved_character_name}'s **{training_stat_display}** was increased by **{training_result['gain']}***!"
    else:
        outcome_text = ""

    if outcome_text:
        sections.append(outcome_text)

    embed.description = "\n\n".join(section for section in sections if section)

    embed.set_footer(text="Choose what to do next.")
    return embed


def resolve_training_action_verb(move: dict | None) -> str | None:
    """Resolve action verb from move tags with priority: Attack > Buff > Heal."""
    if not isinstance(move, dict):
        return None
    if move_has_tag(move, "attack"):
        return "Attacking"
    if move_has_tag(move, "buff"):
        return "Buffing"
    if move_has_tag(move, "heal"):
        return "Healing"
    return None


def build_training_action_blurb(
    *,
    char_id: str,
    character: dict,
    character_actions: dict[str, dict[str, Any]],
) -> str | None:
    """Build compact action blurb text for Action Selection rows."""
    action_data = character_actions.get(char_id)
    if not isinstance(action_data, dict):
        return None

    action_type = str(action_data.get("action_type", "")).strip().lower()
    if action_type == "switch":
        switch_target = action_data.get("switch_target") if isinstance(action_data.get("switch_target"), dict) else action_data.get("target")
        switch_target_name = str((switch_target or {}).get("name", "")).strip()
        if switch_target_name:
            return f"Switching to {switch_target_name}"
        return "Switching"

    move_data = action_data.get("move") if isinstance(action_data.get("move"), dict) else None
    action_verb = resolve_training_action_verb(move_data)
    if not action_verb:
        move_name = str((move_data or {}).get("name", "")).strip()
        return f"Using {move_name}" if move_name else None

    target_id_text = str(action_data.get("target_id", "")).strip().lower()
    if target_id_text.startswith("aoe:"):
        aoe_scope = target_id_text.split(":", 1)[1].strip()
        aoe_scope_text = {
            "enemies": "all enemies",
            "allies": "all allies",
            "everyone": "everyone",
            "self": "self",
        }.get(aoe_scope, "multiple targets")

        if aoe_scope == "self":
            return action_verb
        return f"{action_verb} {aoe_scope_text}"

    target = action_data.get("target")
    is_self_target = isinstance(target, dict) and character_combat_key(target) == character_combat_key(character)
    if is_self_target:
        return action_verb

    if isinstance(target, dict):
        target_name = str(target.get("name", "")).strip()
        if target_name:
            return f"{action_verb} {target_name}"

    return action_verb


def build_training_action_selection_embed(
    *,
    active_characters: list[dict],
    selected_action_character_ids: set[str],
    character_actions: dict[str, dict[str, Any]],
    actor_avatar_url: str | None = None,
) -> discord.Embed:
    """Build intermediary action selection embed for active player characters."""
    embed = discord.Embed(
        title="Action Selection",
        description="Select an action for each active character.",
        color=discord.Color.magenta(),
    )

    lines: list[str] = []
    for idx, character in enumerate(active_characters, start=1):
        char_name = str(character.get("name", f"Character {idx}"))
        char_id = character_combat_key(character)
        is_ready = char_id in selected_action_character_ids
        status = "✅" if is_ready else "❌"
        action_blurb = build_training_action_blurb(
            char_id=char_id,
            character=character,
            character_actions=character_actions,
        )
        if action_blurb:
            lines.append(f"{status} {char_name} ({action_blurb})")
        else:
            lines.append(f"{status} {char_name}")

    embed.add_field(name="Characters", value="\n".join(lines), inline=False)
    embed.set_footer(text="You may proceed once all active characters have an action selected.")
    if actor_avatar_url:
        embed.set_thumbnail(url=actor_avatar_url)
    return embed


def build_training_field_embed(
    *,
    battle_state: Any,
    side: str,
    owner_name: str,
    owner_user: Any,
) -> discord.Embed:
    """Build a field state embed showing hazards, protections, and delayed effects for one side."""
    embed = discord.Embed(title=f"{owner_name}'s Field", color=discord.Color.magenta())

    battlefield = getattr(battle_state, "battlefield", {}) or {}
    hazards_dict = battlefield.get("hazards", {})
    hazard_data_dict = battlefield.get("hazard_data", {})
    delayed_effects = getattr(battle_state, "delayed_effects", []) or []

    side_hazards = hazards_dict.get(side, [])
    side_hazard_data = hazard_data_dict.get(side, {})

    hazard_lines = []
    for hazard_name in side_hazards:
        hazard_info = side_hazard_data.get(hazard_name, {})
        current_layers = hazard_info.get("layers", 1)
        max_layers = HazardFactory.HAZARD_MAX_LAYERS.get(hazard_name, 1)
        formatted_name = str(hazard_name).replace("_", " ").title()
        hazard_lines.append(f"• {formatted_name}: {current_layers}/{max_layers} stacks")

    if hazard_lines:
        embed.add_field(name="Hazards", value="\n".join(hazard_lines), inline=False)
    else:
        embed.add_field(name="Hazards", value="No active hazards", inline=False)

    protection_lines = []
    char_list = getattr(battle_state, "player_active", []) if side == "player" else getattr(battle_state, "opponent_active", [])

    for character in char_list:
        if not isinstance(character, dict):
            continue
        char_name = character.get("name", "Unknown")

        if character.get("protect_guard"):
            guard_info = character.get("protect_guard", {})
            turns_left = int(guard_info.get("duration", 0))
            protection_lines.append(f"• {char_name}: Guard ({turns_left} turn{'s' if turns_left != 1 else ''})")

        if character.get("protect_damage_reduction"):
            reduction_info = character.get("protect_damage_reduction", {})
            try:
                percent_value = float(reduction_info.get("percent", 0))
                percent_display = int(percent_value * 100) if percent_value < 1 else int(percent_value)
            except (TypeError, ValueError):
                percent_display = 0
            turns_left = int(reduction_info.get("duration", 0))
            protection_lines.append(f"• {char_name}: {percent_display}% Damage Reduction ({turns_left} turn{'s' if turns_left != 1 else ''})")

        if character.get("protect_redirection"):
            redirection_info = character.get("protect_redirection", {})
            turns_left = int(redirection_info.get("duration", 0))
            protection_lines.append(f"• {char_name}: Attack Redirect ({turns_left} turn{'s' if turns_left != 1 else ''})")

    if protection_lines:
        embed.add_field(name="Protections", value="\n".join(protection_lines), inline=False)
    else:
        embed.add_field(name="Protections", value="No active protections", inline=False)

    effect_lines = []
    for delayed_effect in delayed_effects:
        if not isinstance(delayed_effect, dict):
            continue

        user = delayed_effect.get("user")
        effects = delayed_effect.get("effects")
        turns_remaining = delayed_effect.get("turns_remaining", 1)
        context = delayed_effect.get("context", {})

        user_side = context.get("side") if isinstance(context, dict) else None
        if user_side != side:
            continue

        user_name = user.get("name", "Unknown") if isinstance(user, dict) else "Unknown"
        effect_name = "Unknown Effect"
        if isinstance(effects, list) and effects:
            first_effect = effects[0]
            if isinstance(first_effect, dict):
                effect_name = first_effect.get("name") or first_effect.get("type", effect_name)
        elif isinstance(effects, dict):
            effect_name = effects.get("name") or effects.get("type", effect_name)

        effect_lines.append(f"• {user_name}: {effect_name} ({turns_remaining} turn{'s' if turns_remaining != 1 else ''})")

    if effect_lines:
        embed.add_field(name="Delayed Effects", value="\n".join(effect_lines), inline=False)
    else:
        embed.add_field(name="Delayed Effects", value="No active delayed effects", inline=False)

    if owner_user is not None:
        avatar = getattr(owner_user, "display_avatar", None)
        avatar_url = getattr(avatar, "url", None)
        if avatar_url:
            embed.set_thumbnail(url=avatar_url)

    return embed


def split_training_battle_log_into_turn_blocks(battle_log_entries: list[str]) -> list[list[str]]:
    """Split battle log entries into turn-scoped blocks."""
    blocks: list[list[str]] = []

    for entry in battle_log_entries:
        if entry is None:
            continue
        entry_text = str(entry).strip()
        if not entry_text or entry_text.lower() == "none":
            continue

        is_turn_header = entry_text.startswith("**Turn ")
        if is_turn_header or not blocks:
            blocks.append([entry_text])
            continue
        blocks[-1].append(entry_text)

    return blocks


def format_training_turn_log_page(page_blocks: list[list[str]]) -> str:
    """Format a page containing one or more turn blocks."""
    page_text = "\n\n".join("\n".join(block).strip() for block in page_blocks if block).strip()
    if len(page_text) > 3900:
        page_text = f"...\n{page_text[-3900:]}"
    return page_text


def build_training_turn_log_pages(
    battle_log_entries: list[str],
    max_turns_per_page: int = 3,
) -> list[str]:
    """Build paginated full-log pages grouped by turn headers."""
    if not battle_log_entries:
        return []

    turn_blocks = split_training_battle_log_into_turn_blocks(battle_log_entries)
    if not turn_blocks:
        return []

    pages: list[str] = []
    for start in range(0, len(turn_blocks), max_turns_per_page):
        page_blocks = turn_blocks[start:start + max_turns_per_page]
        pages.append(format_training_turn_log_page(page_blocks))

    return pages


def collect_training_initial_flavor_lines(battle_state: Any) -> list[str]:
    """Collect pre-turn flavor lines when no battle log entries exist yet."""
    lines: list[str] = []
    battle_key = getattr(battle_state, "entry_flavor_battle_key", id(battle_state))

    active_characters = list(getattr(battle_state, "player_active", [])) + list(getattr(battle_state, "opponent_active", []))
    for character in active_characters:
        if not isinstance(character, dict):
            continue

        active_effects = character.get("active_effects", [])
        if not isinstance(active_effects, list):
            continue

        # If character dicts are reused between battles, clear stale once-per-battle flavor markers.
        if character.get("_entry_flavor_battle_key") != battle_key:
            character["_entry_flavor_battle_key"] = battle_key
            character.pop("_entry_flavor_logged", None)

        raw_logged = character.get("_entry_flavor_logged", [])
        logged_keys = {str(item) for item in raw_logged} if isinstance(raw_logged, list) else set()

        seen_this_character: set[str] = set()
        char_name = character.get("name", "Unknown")

        for effect in active_effects:
            if not isinstance(effect, dict):
                continue

            ability_name = str(effect.get("source_ability_name", effect.get("name", ""))).strip()
            if not ability_name:
                continue

            ability_name_key = ability_name.lower()
            repeat_each_switch = False
            ability_id = effect.get("source_ability_id")
            ability_key = f"id:{ability_id}" if ability_id is not None else f"name:{ability_name_key}"

            # Turn-0 initialization for state-based on_field abilities.
            if ability_name_key == "fragile blooming flower":
                prebattle_checked_raw = character.get("_prebattle_state_checked", [])
                prebattle_checked = {str(item) for item in prebattle_checked_raw} if isinstance(prebattle_checked_raw, list) else set()

                if ability_key not in prebattle_checked:
                    effect_type_raw = effect.get("type") or effect.get("effect_type")
                    effect_type = str(effect_type_raw).strip() if effect_type_raw is not None else ""
                    ability_class = AbilityFactory.EFFECT_REGISTRY.get(effect_type) if effect_type else None
                    if ability_class is not None:
                        try:
                            ability_instance = ability_class(effect)
                            apply_result = ability_instance.apply(character, battle_state)
                            if isinstance(apply_result, dict) and not apply_result.get("suppress_log"):
                                prebattle_message = str(apply_result.get("message", "")).strip()
                                if prebattle_message:
                                    lines.append(prebattle_message)
                        except Exception:
                            pass

                    prebattle_checked.add(ability_key)
                    character["_prebattle_state_checked"] = sorted(prebattle_checked)
                continue

            if ability_key in seen_this_character or ((not repeat_each_switch) and ability_key in logged_keys):
                continue

            entry_message = ""
            effect_type_raw = effect.get("type") or effect.get("effect_type")
            effect_type = str(effect_type_raw).strip() if effect_type_raw is not None else ""
            ability_class = AbilityFactory.EFFECT_REGISTRY.get(effect_type) if effect_type else None
            if ability_class is not None:
                try:
                    ability_instance = ability_class(effect)
                    repeat_method = getattr(ability_instance, "should_repeat_entry_flavor_on_switch", None)
                    if callable(repeat_method):
                        try:
                            repeat_each_switch = bool(repeat_method())
                        except Exception:
                            repeat_each_switch = False
                    flavor_method = getattr(ability_instance, "get_entry_flavor_message", None)
                    if callable(flavor_method):
                        resolved_message = flavor_method(char_name, character=character)
                        if isinstance(resolved_message, str) and resolved_message.strip():
                            entry_message = resolved_message
                except Exception:
                    entry_message = ""

            if not entry_message:
                continue

            seen_this_character.add(ability_key)
            if not repeat_each_switch:
                logged_keys.add(ability_key)
            lines.append(entry_message)

        character["_entry_flavor_logged"] = sorted(logged_keys)

    return lines


def build_training_battle_log_embed(
    *,
    battle_log_entries: list[str],
    show_full_log: bool = False,
    page_index: int = 0,
    initial_flavor_lines: list[str] | None = None,
) -> discord.Embed | None:
    """Build a battle log embed for the main message or full-log view."""
    title = "📜 Battle Log" if not show_full_log else "📜 Battle Log (Full)"

    if not battle_log_entries:
        lines = initial_flavor_lines or []
        if not lines:
            return None

        embed = discord.Embed(
            title=title,
            description="\n".join(lines),
            color=discord.Color.magenta(),
        )
        if show_full_log:
            embed.set_footer(text="Page 1/1")
        return embed

    turn_blocks = split_training_battle_log_into_turn_blocks(battle_log_entries)
    if show_full_log:
        pages = build_training_turn_log_pages(battle_log_entries, max_turns_per_page=3)
        if not pages:
            return None
        safe_page_index = max(0, min(page_index, len(pages) - 1))
        description = pages[safe_page_index]
    else:
        recent_turn_blocks = turn_blocks[-1:]
        visible_blocks: list[list[str]] = []
        for block in recent_turn_blocks:
            if not block:
                continue
            if block[0].startswith("**Turn "):
                visible_blocks.append(block[1:])
            else:
                visible_blocks.append(block)
        description = format_training_turn_log_page(visible_blocks)
        if not description:
            description = "Waiting for actions..."

    if len(description) > 3900:
        description = f"...\n{description[-3900:]}"

    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color.magenta(),
    )

    if show_full_log:
        pages = build_training_turn_log_pages(battle_log_entries, max_turns_per_page=3)
        safe_page_index = max(0, min(page_index, len(pages) - 1))
        embed.set_footer(text=f"Page {safe_page_index + 1}/{len(pages)}")

    return embed


def strip_discord_markdown(text: str) -> str:
    """Remove Discord/Markdown styling so exported text remains plain text."""
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    cleaned = re.sub(r"__(.*?)__", r"\1", cleaned)
    cleaned = re.sub(r"~~(.*?)~~", r"\1", cleaned)
    cleaned = re.sub(r"`{1,3}(.*?)`{1,3}", r"\1", cleaned)
    return cleaned


def resolve_battle_type_label(battle_format: Any) -> str:
    """Resolve a readable battle type label from battle format metadata."""
    normalized = str(battle_format).strip().lower() if battle_format else ""
    if normalized == "single":
        return "SINGLE BATTLE"
    if normalized == "double":
        return "DOUBLE BATTLE"
    if normalized:
        return f"{normalized.upper()} BATTLE"
    return "BATTLE"


def resolve_training_opponent_owner_name(training_battle_view: Any) -> str:
    """Resolve opponent owner display name for PvP battles; fallback to CPU."""
    for attr_name in ("challenged_user", "opponent_user", "enemy_user", "target_user"):
        user_obj = getattr(training_battle_view, attr_name, None)
        if user_obj is None:
            continue

        display_name = getattr(user_obj, "display_name", None)
        if display_name:
            return str(display_name)

        if isinstance(user_obj, str) and user_obj.strip():
            return user_obj.strip()

    return "CPU"


def resolve_training_target_owner_name(
    *,
    target: dict,
    battle_state: Any,
    training_battle_view: Any,
) -> str:
    """Resolve target owner display name for targeting UIs."""
    player_active = getattr(battle_state, "player_active", []) or []
    opponent_active = getattr(battle_state, "opponent_active", []) or []

    if target in player_active:
        battle_user = getattr(training_battle_view, "battle_user", None)
        display_name = getattr(battle_user, "display_name", None) if battle_user is not None else None
        return str(display_name) if display_name else "You"

    if target in opponent_active:
        return resolve_training_opponent_owner_name(training_battle_view)

    return "Unknown"


def build_training_export_log_text(
    *,
    battle_format: Any,
    challenger_name: str,
    challenged_name: str,
    battle_log_entries: list[str],
) -> str:
    """Build full plain-text export content for a training battle."""
    battle_type = resolve_battle_type_label(battle_format)
    battle_header = f"{battle_type}: {challenger_name} vs. {challenged_name}"

    full_log_pages = build_training_turn_log_pages(battle_log_entries, max_turns_per_page=3)
    full_log_text = "\n\n".join(full_log_pages).strip() if full_log_pages else "No battle logs available."
    plain_log_text = strip_discord_markdown(full_log_text)
    return f"{battle_header}\n\n{plain_log_text}"


async def send_battle_logs_to_user(interaction: discord.Interaction, export_text: str) -> None:
    """Send provided battle logs as a txt file through DM."""
    file_buffer = io.BytesIO(export_text.encode("utf-8"))
    discord_file = discord.File(file_buffer, filename="battle_log.txt")

    try:
        await interaction.user.send(file=discord_file)
    except discord.Forbidden:
        await interaction.followup.send(
            "❌ Log file couldn't be sent. Please enable DMs and try again.",
            ephemeral=True,
        )
    finally:
        file_buffer.close()

class FullBattleLogPaginationView(discord.ui.View):
    """Pagination controls for full training battle log (5 turns per page)."""

    def __init__(self, training_battle_view: Any, user_id: int, total_pages: int, current_page: int = 0):
        super().__init__(timeout=300)
        self.training_battle_view = training_battle_view
        self.user_id = user_id
        self.total_pages = max(1, total_pages)
        self.current_page = max(0, min(current_page, self.total_pages - 1))
        self._sync_button_state()

    def _sync_button_state(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                if item.custom_id == "full_battle_log_prev":
                    item.disabled = self.current_page <= 0
                elif item.custom_id == "full_battle_log_next":
                    item.disabled = self.current_page >= (self.total_pages - 1)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, custom_id="full_battle_log_prev")
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self.current_page > 0:
            self.current_page -= 1

        self._sync_button_state()
        initial_flavor_lines = None
        if not self.training_battle_view.battle_log_entries:
            initial_flavor_lines = collect_training_initial_flavor_lines(self.training_battle_view.battle_state)

        embed = build_training_battle_log_embed(
            battle_log_entries=self.training_battle_view.battle_log_entries,
            show_full_log=True,
            page_index=self.current_page,
            initial_flavor_lines=initial_flavor_lines,
        )
        if embed is None:
            embed = discord.Embed(
                title="📜 Battle Log (Full)",
                description="",
                color=discord.Color.magenta(),
            )
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, custom_id="full_battle_log_next")
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self.current_page < (self.total_pages - 1):
            self.current_page += 1

        self._sync_button_state()
        initial_flavor_lines = None
        if not self.training_battle_view.battle_log_entries:
            initial_flavor_lines = collect_training_initial_flavor_lines(self.training_battle_view.battle_state)

        embed = build_training_battle_log_embed(
            battle_log_entries=self.training_battle_view.battle_log_entries,
            show_full_log=True,
            page_index=self.current_page,
            initial_flavor_lines=initial_flavor_lines,
        )
        if embed is None:
            embed = discord.Embed(
                title="📜 Battle Log (Full)",
                description="",
                color=discord.Color.magenta(),
            )
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Save", style=discord.ButtonStyle.success, custom_id="full_battle_log_save")
    async def save_logs(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        await interaction.response.defer()
        await self.training_battle_view.send_logs_to_user(interaction)

    @discord.ui.button(label="✕ Close", style=discord.ButtonStyle.danger, custom_id="full_battle_log_close")
    async def close_view(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.NotFound:
            pass

class StatsPageView(discord.ui.View):
    """Paginated view for displaying per-character stats during battle."""

    def __init__(self, embeds: list, user_id: int, start_page: int = 0):
        super().__init__(timeout=180)
        self.embeds = embeds
        self.user_id = user_id
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = max(0, min(int(start_page or 0), total_pages - 1))
        else:
            self.current_page = 0
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                if item.custom_id == "stats_prev" or item.custom_id == "stats_next":
                    item.disabled = len(self.embeds) <= 1

    @discord.ui.button(label="◀", style=discord.ButtonStyle.primary, custom_id="stats_prev", row=0)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = (self.current_page - 1) % total_pages
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.current_page], view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.primary, custom_id="stats_next", row=0)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = (self.current_page + 1) % total_pages
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.current_page], view=self)

    @discord.ui.button(label="✕ Close", style=discord.ButtonStyle.danger, custom_id="stats_close", row=0)
    async def close_view(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.NotFound:
            pass

class ForfeitConfirmationView(discord.ui.View):
    """Confirmation view for forfeit action."""

    def __init__(self, training_battle_view: Any, user: discord.User):
        super().__init__(timeout=60)
        self.training_battle_view = training_battle_view
        self.user = user

    @discord.ui.button(label="⚠️ Confirm Forfeit", style=discord.ButtonStyle.danger, custom_id="forfeit_confirm")
    async def confirm_forfeit(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Confirm the forfeit action and end the battle."""
        if interaction.user.id != self.user.id:
            await interaction.response.send_message(
                "⚠️ Switching is not implemented yet for this battle mode.",
                ephemeral=True,
            )
            return

        # Remove interactive controls immediately, then delete the ephemeral confirmation.
        self.stop()
        await interaction.response.edit_message(content="✅ Forfeit confirmed. Ending battle...", view=None)
        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        # Determine winner and loser based on who forfeited.
        is_player_forfeiting = self.user.id == self.training_battle_view.user_id
        loser_side = "player" if is_player_forfeiting else "opponent"
        winner_side = "opponent" if is_player_forfeiting else "player"

        forfeit_outcome = {
            "winner_id": "cpu" if winner_side == "opponent" else self.training_battle_view.user_id,
            "loser_id": self.training_battle_view.user_id if loser_side == "player" else "cpu",
            "winner_side": winner_side,
            "loser_side": loser_side,
            "is_forfeit": True,
        }

        turn_results = {"battle_outcome_pre_revive": forfeit_outcome}
        await self.training_battle_view._apply_battle_outcome_if_resolved(turn_results)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, custom_id="forfeit_cancel")
    async def cancel_forfeit(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Cancel the forfeit action."""
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("❌ This is not your action!", ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.NotFound:
            pass

class TrainingBattleEndView(discord.ui.View):
    """Post-battle controls shown after battle completion with rematch confirmation."""

    def __init__(
        self,
        *,
        training_battle_view: Any,
        user_id: int,
        winner_name: str,
        loser_name: str,
        build_fresh_battle_view_cb: Callable[[], Awaitable[Any]],
        build_seed_fallback_battle_view_cb: Callable[[], Any],
        return_to_party_cb: Callable[[discord.Interaction], Awaitable[None]],
        use_ephemeral_training_battle_cb: Callable[[Any], bool],
    ):
        super().__init__(timeout=300)
        self.training_battle_view = training_battle_view
        self.user_id = user_id
        self.winner_name = winner_name
        self.loser_name = loser_name
        self._build_fresh_battle_view_cb = build_fresh_battle_view_cb
        self._build_seed_fallback_battle_view_cb = build_seed_fallback_battle_view_cb
        self._return_to_party_cb = return_to_party_cb
        self._use_ephemeral_training_battle_cb = use_ephemeral_training_battle_cb

        self.rematch_ready: dict[str, bool] = {}
        for name in [winner_name, loser_name]:
            if name.lower() == "cpu":
                self.rematch_ready["cpu"] = True
            else:
                self.rematch_ready[name.lower()] = False

        battle_mode = str(getattr(self.training_battle_view, "battle_mode", "training")).strip().lower()
        self.battle_mode = battle_mode
        self.train_again.label = "Train Again" if battle_mode == "training" else "Battle Again"

        if battle_mode != "training":
            self.remove_item(self.return_to_party)

    @discord.ui.button(label="Train Again", style=discord.ButtonStyle.success, custom_id="training_end_train_again")
    async def train_again(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Toggle user's rematch readiness or restart if all are ready."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        await interaction.response.defer()

        player_name = self.winner_name if self.loser_name.lower() == "cpu" else self.loser_name
        self.rematch_ready[player_name.lower()] = not self.rematch_ready[player_name.lower()]

        if all(self.rematch_ready.values()):
            try:
                await interaction.message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

            seed = self.training_battle_view._training_seed
            try:
                new_battle_view = await self._build_fresh_battle_view_cb()
            except Exception:
                new_battle_view = self._build_seed_fallback_battle_view_cb()

            if new_battle_view is None:
                self.rematch_ready[player_name.lower()] = False
                end_embed = self.training_battle_view._build_battle_end_embed(
                    self.winner_name,
                    self.loser_name,
                    self.rematch_ready,
                    training_result=self.training_battle_view.last_training_result,
                    player_won=self.training_battle_view.last_player_won,
                    character_name=self.training_battle_view.character.get("name", "Character"),
                )
                if interaction.message is not None:
                    try:
                        await interaction.message.edit(embed=end_embed, view=self)
                    except (discord.NotFound, discord.HTTPException):
                        pass

                preflight_error = getattr(self.training_battle_view, "_train_again_preflight_error", None)
                await interaction.followup.send(
                    str(preflight_error) if str(preflight_error or "").strip() else "❌ Training requirements are no longer met.",
                    ephemeral=True,
                )
                return

            await new_battle_view._bootstrap_turn_zero_state()
            log_embed, battle_embed, actions_embed = new_battle_view.create_battle_embeds(interaction.user)

            use_ephemeral_battle = self._use_ephemeral_training_battle_cb(seed.get("party_slot"))
            if log_embed:
                battle_message = await interaction.followup.send(
                    embeds=[battle_embed, log_embed, actions_embed],
                    view=new_battle_view,
                    ephemeral=use_ephemeral_battle,
                )
            else:
                battle_message = await interaction.followup.send(
                    embeds=[battle_embed, actions_embed],
                    view=new_battle_view,
                    ephemeral=use_ephemeral_battle,
                )

            new_battle_view.battle_user = interaction.user
            new_battle_view.battle_message = battle_message
            return

        end_embed = self.training_battle_view._build_battle_end_embed(
            self.winner_name,
            self.loser_name,
            self.rematch_ready,
            training_result=self.training_battle_view.last_training_result,
            player_won=self.training_battle_view.last_player_won,
            character_name=self.training_battle_view.character.get("name", "Character"),
        )
        await interaction.message.edit(embed=end_embed, view=self)

    @discord.ui.button(label="Return to Party", style=discord.ButtonStyle.danger, custom_id="training_end_return_party")
    async def return_to_party(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Return to party display (only for training battles)."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        await self._return_to_party_cb(interaction)

    @discord.ui.button(label="Save Logs", style=discord.ButtonStyle.secondary, custom_id="training_end_save_logs")
    async def save_logs(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Save battle logs (anyone can use this)."""
        await interaction.response.defer(ephemeral=True)
        if hasattr(self.training_battle_view, "_remember_participant_interaction"):
            self.training_battle_view._remember_participant_interaction(interaction)
        await self.training_battle_view.send_logs_to_user(interaction)

class OneVOneBattleEndView(discord.ui.View):
    """Post-battle controls for 1v1 PvP with rematch readiness."""

    def __init__(
        self,
        *,
        battle_view: Any,
        winner_name: str,
        loser_name: str,
        build_seed_fallback_battle_view_cb: Callable[[], Any],
        is_tie: bool = False,
        tie_reason: str | None = None,
    ):
        super().__init__(timeout=PVP_BATTLE_COMPLETE_VIEW_TIMEOUT_SECONDS)
        self.battle_view = battle_view
        self.winner_name = winner_name
        self.loser_name = loser_name
        self._build_seed_fallback_battle_view_cb = build_seed_fallback_battle_view_cb
        self.is_tie = bool(is_tie)
        self.tie_reason = str(tie_reason).strip() if tie_reason else None

        self.rematch_ready: dict[int, bool] = {
            int(self.battle_view.challenger_user_id): False,
            int(self.battle_view.challengee_user_id): False,
        }

    def _resolve_interacting_player_id(self, interaction: discord.Interaction) -> int | None:
        if interaction.user.id == self.battle_view.challenger_user_id:
            return self.battle_view.challenger_user_id
        if interaction.user.id == self.battle_view.challengee_user_id:
            return self.battle_view.challengee_user_id
        return None

    @discord.ui.button(label="Battle Again", style=discord.ButtonStyle.success, custom_id="pvp_end_battle_again")
    async def battle_again(self, interaction: discord.Interaction, button: discord.ui.Button):
        player_id = self._resolve_interacting_player_id(interaction)
        if player_id is None:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        await interaction.response.defer()

        self.rematch_ready[player_id] = not self.rematch_ready.get(player_id, False)

        if all(self.rematch_ready.values()):
            new_battle_view = self._build_seed_fallback_battle_view_cb()
            await new_battle_view._ensure_initial_field_effects()
            log_embed, battle_embed, actions_embed = new_battle_view.create_battle_embeds(interaction.user)

            if self.battle_view.battle_message is not None:
                await self.battle_view.battle_message.edit(
                    embeds=[battle_embed, log_embed, actions_embed],
                    view=new_battle_view,
                )
                new_battle_view.battle_message = self.battle_view.battle_message
            new_battle_view.battle_user = interaction.user
            new_battle_view._start_or_reset_turn_selection_timeout()

            self.stop()
            return

        end_embed = self.battle_view._build_battle_end_embed(
            self.winner_name,
            self.loser_name,
            rematch_ready=self.rematch_ready,
            is_tie=self.is_tie,
            tie_reason=self.tie_reason,
        )
        if interaction.message is not None:
            await interaction.message.edit(embed=end_embed, view=self)

    @discord.ui.button(label="Save Logs", style=discord.ButtonStyle.secondary, custom_id="pvp_end_save_logs")
    async def save_logs(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await self.battle_view.send_logs_to_user(interaction)


class FieldPageView(discord.ui.View):
    """Paginated view for displaying field state during battle."""

    def __init__(self, embeds: list, user_id: int, user: discord.User, start_page: int = 0):
        super().__init__(timeout=180)
        self.embeds = embeds
        self.user_id = user_id
        self.user = user
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = max(0, min(int(start_page or 0), total_pages - 1))
        else:
            self.current_page = 0
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                if item.custom_id == "field_prev" or item.custom_id == "field_next":
                    item.disabled = len(self.embeds) <= 1

    @discord.ui.button(label="◀", style=discord.ButtonStyle.primary, custom_id="field_prev", row=0)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = (self.current_page - 1) % total_pages
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.current_page], view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.primary, custom_id="field_next", row=0)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        total_pages = len(self.embeds)
        if total_pages > 0:
            self.current_page = (self.current_page + 1) % total_pages
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.current_page], view=self)

    @discord.ui.button(label="✕ Close", style=discord.ButtonStyle.danger, custom_id="field_close", row=0)
    async def close_view(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.NotFound:
            pass


class ActionCharacterSelectionView(discord.ui.View):
    """Intermediary action-selection view for choosing an active character."""

    def __init__(
        self,
        user_id: int,
        battle_view: Any,
        active_characters: list[dict],
        interaction: discord.Interaction,
        actor_avatar_url: str | None = None,
        action_character: dict | None = None,
        action_opponent: dict | None = None,
        action_player_moves: list[dict] | None = None,
        action_cpu_moves: list[dict] | None = None,
        action_battle_state: Any | None = None,
    ):
        timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        resolve_timeout = getattr(battle_view, "_resolve_turn_selection_timeout_seconds", None)
        if callable(resolve_timeout):
            try:
                resolved_timeout = resolve_timeout()
                if isinstance(resolved_timeout, (int, float)):
                    timeout_seconds = max(1, int(resolved_timeout))
                elif isinstance(resolved_timeout, str):
                    timeout_seconds = max(1, int(float(resolved_timeout.strip())))
            except Exception:
                timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        super().__init__(timeout=timeout_seconds)
        self.user_id = user_id
        self.battle_view = battle_view
        self.active_characters = [char for char in active_characters if isinstance(char, dict)]
        self.interaction = interaction
        self.message: discord.Message | None = None
        self.actor_avatar_url = actor_avatar_url
        self.action_character = action_character if isinstance(action_character, dict) else None
        self.action_opponent = action_opponent if isinstance(action_opponent, dict) else None
        self.action_player_moves = [move for move in (action_player_moves or []) if isinstance(move, dict)]
        self.action_cpu_moves = [move for move in (action_cpu_moves or []) if isinstance(move, dict)]
        self.action_battle_state = action_battle_state
        self.turn_snapshot = int(getattr(self.battle_view, "turn", 0) or 0)
        self.selected_action_character_ids: set[str] = set()
        self.selected_action_character_order: list[str] = []
        self.character_actions: dict[str, dict[str, Any]] = {}

        self.add_item(ActionCharacterSelect(self.user_id, self.battle_view, self.active_characters, self))

        self.attack_button = discord.ui.Button(
            label="Attack",
            style=discord.ButtonStyle.primary,
            custom_id="action_attack",
            row=1,
            disabled=True,
        )
        self.attack_button.callback = self._attack_button_callback
        self.add_item(self.attack_button)

        self.switch_button = discord.ui.Button(
            label="Switch",
            style=discord.ButtonStyle.primary,
            custom_id="action_switch",
            row=1,
            disabled=True,
        )
        self.switch_button.callback = self._switch_button_callback
        self.add_item(self.switch_button)

        self.submit_button = discord.ui.Button(
            label="Submit",
            style=discord.ButtonStyle.success,
            custom_id="action_submit",
            row=2,
            disabled=True,
        )
        self.submit_button.callback = self._submit_button_callback
        self.add_item(self.submit_button)

        self.back_button = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.danger,
            custom_id="action_back",
            row=2,
            disabled=False,
        )
        self.back_button.callback = self._back_button_callback
        self.add_item(self.back_button)

        self._sync_action_target_buttons()

    def _is_stale_for_current_turn(self) -> bool:
        return int(getattr(self.battle_view, "turn", 0) or 0) != self.turn_snapshot

    async def _reject_stale_turn_interaction(self, interaction: discord.Interaction) -> None:
        message = "❌ This action panel is from a previous turn. Please click Act again."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            pass

        await self._delete_action_message()

    def _resolve_character_side(self, character: dict | None) -> str | None:
        if not isinstance(character, dict):
            return None

        battle_state = self.action_battle_state or getattr(self.battle_view, "battle_state", None)
        if battle_state is None:
            return None

        if character in getattr(battle_state, "player_active", []):
            return "player"
        if character in getattr(battle_state, "opponent_active", []):
            return "opponent"
        if character in getattr(battle_state, "player_bench", []):
            return "player"
        if character in getattr(battle_state, "opponent_bench", []):
            return "opponent"
        return None

    def _has_available_bench_for_character(self, character: dict | None) -> bool:
        battle_state = self.action_battle_state or getattr(self.battle_view, "battle_state", None)
        if battle_state is None:
            return False

        side = self._resolve_character_side(character)
        if side == "opponent":
            bench_pool = list(getattr(battle_state, "opponent_bench", []))
        else:
            bench_pool = list(getattr(battle_state, "player_bench", []))

        return any(
            isinstance(member, dict)
            and int(member.get("hp", 0) or 0) > 0
            and not bool(member.get("ko", False))
            for member in bench_pool
        )

    def _sync_action_target_buttons(self) -> None:
        selected_char_id: str | None = None
        for item in self.children:
            if isinstance(item, ActionCharacterSelect):
                selected_char_id = item.currently_editing_char_id
                break

        has_valid_selected_character = isinstance(selected_char_id, str) and any(
            character_combat_key(character) == selected_char_id
            for character in self.active_characters
            if isinstance(character, dict)
        )

        if not has_valid_selected_character:
            self.attack_button.disabled = True
            self.switch_button.disabled = True
            return

        self.attack_button.disabled = False
        selected_character = next(
            (
                character
                for character in self.active_characters
                if isinstance(character, dict)
                and character_combat_key(character) == selected_char_id
            ),
            None,
        )
        has_bench = self._has_available_bench_for_character(selected_character)
        self.switch_button.disabled = not has_bench

    def _sync_ready_buttons(self) -> None:
        total_active = len(self.active_characters)
        ready_count = len(self.selected_action_character_ids)
        all_ready = total_active > 0 and ready_count == total_active

        self.submit_button.disabled = not all_ready
        self.back_button.disabled = False
        self._sync_action_target_buttons()

    async def _refresh_action_message(self, embed: discord.Embed) -> None:
        try:
            if self.message is not None:
                await self.message.edit(embed=embed, view=self)
                return
            await self.interaction.edit_original_response(embed=embed, view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

    async def _delete_action_message(self) -> None:
        try:
            if self.message is not None:
                await self.message.delete()
                return
            await self.interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

    async def _attack_button_callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self._is_stale_for_current_turn():
            await self._reject_stale_turn_interaction(interaction)
            return

        for item in self.children:
            if isinstance(item, ActionCharacterSelect):
                await item.trigger_attack_selection(interaction)
                break

    async def _switch_button_callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self._is_stale_for_current_turn():
            await self._reject_stale_turn_interaction(interaction)
            return

        for item in self.children:
            if isinstance(item, ActionCharacterSelect):
                await item.trigger_switch_selection(interaction)
                break

    async def _ensure_local_opponent_action_selected(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        if not isinstance(self.action_opponent, dict):
            return None, None, "❌ Opponent is unavailable."
        if self.action_battle_state is None:
            return None, None, "❌ Battle state is unavailable."

        available_opponent_moves: list[dict[str, Any]] = []
        for move in self.action_cpu_moves:
            try:
                can_use, _ = self.action_battle_state.is_move_available(self.action_opponent, move)
            except Exception:
                can_use = True
            if can_use:
                available_opponent_moves.append(move)

        if not available_opponent_moves:
            return None, None, "❌ Opponent has no usable moves right now."

        if not isinstance(self.action_character, dict):
            return None, None, "❌ Active character is unavailable."

        return available_opponent_moves[0], self.action_character, None

    def _build_action_embed(self) -> discord.Embed:
        embed = build_training_action_selection_embed(
            active_characters=self.active_characters,
            selected_action_character_ids=self.selected_action_character_ids,
            character_actions=self.character_actions,
            actor_avatar_url=self.actor_avatar_url,
        )

        total_active = len(self.active_characters)
        ready_count = len(self.selected_action_character_ids)
        if total_active > 0 and ready_count == total_active:
            embed.set_footer(text="Your choices cannot be changed once clicking Submit.")

        return embed

    async def _submit_button_callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self._is_stale_for_current_turn():
            await self._reject_stale_turn_interaction(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        if not self.character_actions:
            await interaction.followup.send("❌ No character actions to submit.", ephemeral=True)
            return

        if not isinstance(self.action_character, dict) or not isinstance(self.action_opponent, dict):
            await interaction.followup.send("❌ Action context is unavailable. Please click Act again.", ephemeral=True)
            return

        expected_actions = max(1, len(self.active_characters))
        committed_actions: dict[str, dict[str, Any]] = {}
        for action_char_id, action_data in self.character_actions.items():
            if not isinstance(action_data, dict):
                continue
            character = action_data.get("character")
            move = action_data.get("move")
            target = action_data.get("target")
            if not (isinstance(character, dict) and isinstance(move, dict) and isinstance(target, dict)):
                continue

            committed_actions[str(action_char_id)] = {
                "character": character,
                "move": move,
                "target": target,
                "target_id": action_data.get("target_id"),
                "available_moves": list(action_data.get("available_moves") or self.action_player_moves),
                "action_type": action_data.get("action_type"),
                "switch_target": action_data.get("switch_target"),
                "switch_target_id": action_data.get("switch_target_id") or action_data.get("target_id"),
            }

        if len(committed_actions) < expected_actions:
            await interaction.followup.send("❌ Please set actions for all active characters before submitting.", ephemeral=True)
            return

        has_pvp_pending_flow = all(
            hasattr(self.battle_view, attr)
            for attr in (
                "_set_player_pending_actions",
                "_are_both_players_ready_for_turn",
                "_build_pending_turn_actions",
                "_reset_pending_actions",
                "pending_messages_by_user",
            )
        )

        # Use lock to prevent concurrent action submissions from interfering with each other
        async with self.battle_view.action_submission_lock:
            await self._delete_action_message()

            if has_pvp_pending_flow:
                self.battle_view._set_player_pending_actions(self.user_id, expected_actions, committed_actions)

                log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
                if log_embed:
                    await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
                else:
                    await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

                if not self.battle_view._are_both_players_ready_for_turn():
                    pending_msg = await interaction.followup.send("✅ Action submitted. Waiting for the other player.", ephemeral=True)
                    self.battle_view.pending_messages_by_user[self.user_id] = pending_msg
                    return

                turn_actions = self.battle_view._build_pending_turn_actions()
                if not turn_actions:
                    await interaction.followup.send("❌ Could not resolve submitted actions for this turn.", ephemeral=True)
                    self.battle_view._reset_pending_actions()
                    return

                self.battle_view._cancel_turn_selection_timeout()

                # Delete pending "waiting" messages now that both players are ready
                for msg in self.battle_view.pending_messages_by_user.values():
                    if msg is not None:
                        try:
                            await msg.delete()
                        except (discord.NotFound, discord.HTTPException):
                            pass
                for user_id in self.battle_view.pending_messages_by_user:
                    self.battle_view.pending_messages_by_user[user_id] = None

                turn_results = await execute_battle_turn(turn_actions, self.battle_view.battle_state)

                log_helper = AttackSelectionView(
                    user_id=self.user_id,
                    character=self.battle_view.challenger_character,
                    opponent=self.battle_view.challengee_character,
                    equipped_moves=[],
                    all_basic_moves=self.battle_view.all_basic_moves,
                    battle_view=self.battle_view,
                    battle_state=self.battle_view.battle_state,
                )
                log_helper._append_turn_summary_from_results(turn_results)

                log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
                if log_embed:
                    await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
                else:
                    await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

                outcome_resolved = await self.battle_view._apply_battle_outcome_if_resolved(turn_results)
                self.battle_view._reset_pending_actions()
                if outcome_resolved:
                    return

                async def continue_turn() -> None:
                    self.battle_view.turn += 1
                    if hasattr(self.battle_view, "_append_pending_next_turn_opening_logs"):
                        self.battle_view._append_pending_next_turn_opening_logs()
                    self.battle_view.player_action_selected = False
                    self.battle_view.cpu_action_selected = False
                    self.selected_action_character_ids.clear()
                    self.selected_action_character_order.clear()
                    self.character_actions.clear()

                    log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
                    if log_embed:
                        await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
                    else:
                        await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

                    self.battle_view._start_or_reset_turn_selection_timeout()

                ko_switches_pending = await self.battle_view._check_and_handle_ko_switches(continue_turn)
                if ko_switches_pending:
                    return

                await continue_turn()
                return

            # Training/local flow: resolve immediately against CPU.
            cpu_move, cpu_target, cpu_error = await self._ensure_local_opponent_action_selected()
            if cpu_move is None or cpu_target is None:
                await interaction.followup.send(cpu_error or "❌ CPU action could not be prepared.", ephemeral=True)
                return

            turn_actions: list[dict[str, Any]] = []
            for action_data in committed_actions.values():
                character = action_data.get("character")
                move = action_data.get("move")
                target = action_data.get("target")
                if not (isinstance(character, dict) and isinstance(move, dict) and isinstance(target, dict)):
                    continue

                turn_actions.append(
                    {
                        "character": character,
                        "move": move,
                        "target": target,
                        "actor_id": "player",
                        "target_id": action_data.get("target_id"),
                        "available_moves": list(action_data.get("available_moves") or []),
                    }
                )

            turn_actions.append(
                {
                    "character": self.action_opponent,
                    "move": cpu_move,
                    "target": cpu_target,
                    "actor_id": "cpu",
                    "target_id": character_combat_key(cpu_target) if isinstance(cpu_target, dict) else "cpu_target",
                    "available_moves": list(self.action_cpu_moves),
                }
            )

            turn_results = await execute_battle_turn(turn_actions, self.battle_view.battle_state)

            log_helper = AttackSelectionView(
                user_id=self.user_id,
                character=self.action_character,
                opponent=self.action_opponent,
                equipped_moves=[],
                all_basic_moves=self.battle_view.all_basic_moves,
                battle_view=self.battle_view,
                battle_state=self.battle_view.battle_state,
            )
            log_helper._append_turn_summary_from_results(turn_results)

            outcome_resolved = await self.battle_view._apply_battle_outcome_if_resolved(turn_results)
            if outcome_resolved:
                return

            self.battle_view.turn += 1
            self.battle_view.character_actions.clear()
            self.battle_view.selected_action_character_ids.clear()
            self.battle_view.selected_action_character_order.clear()
            self.battle_view.player_action_selected = False
            self.battle_view.cpu_action_selected = False
            self.battle_view.cpu_selected_move = None
            self.battle_view.cpu_selected_target = None

            await self.battle_view._ensure_cpu_action_selected()

            log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
            if log_embed:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
            else:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

    async def _back_button_callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if not self.selected_action_character_ids and not self.character_actions:
            await interaction.response.defer()
            await self._delete_action_message()
            return

        last_character_id = None
        if self.selected_action_character_order:
            last_character_id = self.selected_action_character_order.pop()
        elif self.character_actions:
            last_character_id = next(reversed(self.character_actions.keys()), None)

        if last_character_id:
            self.selected_action_character_ids.discard(last_character_id)
            self.character_actions.pop(last_character_id, None)

        self.attack_button.disabled = True
        self.switch_button.disabled = True
        self._sync_ready_buttons()

        for item in self.children:
            if isinstance(item, ActionCharacterSelect):
                self.remove_item(item)
                break

        fresh_select = ActionCharacterSelect(
            self.user_id,
            self.battle_view,
            self.active_characters,
            self,
        )
        self.add_item(fresh_select)

        embed = self._build_action_embed()
        await interaction.response.edit_message(embed=embed, view=self)

class ActionCharacterSelect(discord.ui.Select):
    """Dropdown to pick which active character will act."""

    def __init__(self, user_id: int, battle_view: Any, active_characters: list[dict], selection_view: ActionCharacterSelectionView, default_char_id: str | None = None):
        self.user_id = user_id
        self.battle_view = battle_view
        self.active_characters = active_characters
        self.selection_view = selection_view
        self.currently_editing_char_id: str | None = default_char_id

        options: list[discord.SelectOption] = []
        for idx, character in enumerate(active_characters, start=1):
            char_id = character_combat_key(character)
            char_name = str(character.get("name", f"Character {idx}"))
            is_default = char_id == default_char_id
            options.append(discord.SelectOption(label=char_name, value=char_id, default=is_default))

        super().__init__(
            placeholder="Select an active character...",
            options=options,
            min_values=1,
            max_values=1,
            custom_id="action_character_select",
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        if self.selection_view._is_stale_for_current_turn():
            await self.selection_view._reject_stale_turn_interaction(interaction)
            return

        selected_char_id = self.values[0]
        selected_character = next((char for char in self.active_characters if character_combat_key(char) == selected_char_id), None)
        if not isinstance(selected_character, dict):
            await interaction.response.send_message("❌ Invalid character selection.", ephemeral=True)
            return

        self.currently_editing_char_id = selected_char_id
        self.selection_view.attack_button.disabled = False
        self.selection_view.switch_button.disabled = not self.selection_view._has_available_bench_for_character(selected_character)

        embed = self.selection_view._build_action_embed()

        for item in self.selection_view.children:
            if isinstance(item, ActionCharacterSelect):
                self.selection_view.remove_item(item)
                break

        fresh_select = ActionCharacterSelect(
            self.user_id,
            self.battle_view,
            self.active_characters,
            self.selection_view,
            default_char_id=selected_char_id,
        )
        self.selection_view.add_item(fresh_select)

        await interaction.response.edit_message(embed=embed, view=self.selection_view)

    async def trigger_attack_selection(self, interaction: discord.Interaction):
        if self.selection_view._is_stale_for_current_turn():
            await self.selection_view._reject_stale_turn_interaction(interaction)
            return

        if not self.currently_editing_char_id:
            await interaction.response.send_message("❌ No character selected.", ephemeral=True)
            return

        selected_character = next((char for char in self.active_characters if character_combat_key(char) == self.currently_editing_char_id), None)
        if not selected_character:
            await interaction.response.send_message("❌ Character not found.", ephemeral=True)
            return

        resolved_battle_state = self.selection_view.action_battle_state or getattr(self.battle_view, "battle_state", None)
        if resolved_battle_state is None:
            await interaction.response.send_message("❌ Battle state is unavailable. Please click Act again.", ephemeral=True)
            return

        configured_player_moves = [
            move for move in (self.selection_view.action_player_moves or [])
            if isinstance(move, dict)
        ]
        resolved_character_moves: list[dict] = []
        resolved_moves_loaded = False
        resolve_moves = getattr(self.battle_view, "_resolve_character_moves", None)
        if callable(resolve_moves):
            try:
                resolved_character_moves = [
                    move
                    for move in (await resolve_moves(selected_character, fallback_id_prefix="act_move") or [])
                    if isinstance(move, dict)
                ]
                resolved_moves_loaded = True
            except Exception:
                resolved_character_moves = []
                resolved_moves_loaded = True
        fallback_player_moves = [
            move for move in (getattr(self.battle_view, "player_moves", []) or [])
            if isinstance(move, dict)
        ]
        selected_character_key = character_combat_key(selected_character)
        context_character = self.selection_view.action_character if isinstance(self.selection_view.action_character, dict) else None
        context_character_key = character_combat_key(context_character) if isinstance(context_character, dict) else None
        is_context_character = context_character_key == selected_character_key and context_character_key is not None

        if resolved_moves_loaded:
            # If we resolved this specific character and found no moves, keep it empty (AttackSelectionView will show Struggle).
            resolved_player_moves = list(resolved_character_moves)
        elif is_context_character:
            resolved_player_moves = configured_player_moves or fallback_player_moves
        else:
            resolved_player_moves = []

        attack_view = AttackSelectionView(
            user_id=self.user_id,
            character=selected_character,
            opponent=self.selection_view.action_opponent if isinstance(self.selection_view.action_opponent, dict) else self.battle_view.opponent,
            equipped_moves=list(resolved_player_moves),
            all_basic_moves=self.battle_view.all_basic_moves,
            battle_view=self.battle_view,
            battle_state=resolved_battle_state,
            action_selection_view=self.selection_view,
        )
        embed = attack_view.create_selection_embed()
        await interaction.response.send_message(embed=embed, view=attack_view, ephemeral=True)

    async def trigger_switch_selection(self, interaction: discord.Interaction):
        if self.selection_view._is_stale_for_current_turn():
            await self.selection_view._reject_stale_turn_interaction(interaction)
            return

        if not self.currently_editing_char_id:
            await interaction.response.send_message("❌ No character selected.", ephemeral=True)
            return

        selected_character = next((char for char in self.active_characters if character_combat_key(char) == self.currently_editing_char_id), None)
        if not isinstance(selected_character, dict):
            await interaction.response.send_message("❌ Character not found.", ephemeral=True)
            return

        resolved_battle_state = self.selection_view.action_battle_state or getattr(self.battle_view, "battle_state", None)
        if resolved_battle_state is None:
            await interaction.response.send_message("❌ Battle state is unavailable. Please click Act again.", ephemeral=True)
            return

        if selected_character in getattr(resolved_battle_state, "player_active", []):
            bench_pool = list(getattr(resolved_battle_state, "player_bench", []))
        elif selected_character in getattr(resolved_battle_state, "opponent_active", []):
            bench_pool = list(getattr(resolved_battle_state, "opponent_bench", []))
        else:
            bench_pool = list(getattr(resolved_battle_state, "player_bench", []))

        available_switch_targets = [
            char for char in bench_pool
            if isinstance(char, dict) and int(char.get("hp", 0) or 0) > 0 and not bool(char.get("ko", False))
        ]
        if not available_switch_targets:
            await interaction.response.send_message("❌ No available characters to switch in.", ephemeral=True)
            return

        switch_view = SwitchSelectionView(
            user_id=self.user_id,
            acting_character=selected_character,
            switch_targets=available_switch_targets,
            battle_view=self.battle_view,
            action_selection_view=self.selection_view,
        )
        await interaction.response.send_message(embed=switch_view.create_selection_embed(), view=switch_view, ephemeral=True)


class SwitchSelectionView(discord.ui.View):
    """View for selecting a character to switch in."""

    def __init__(
        self,
        *,
        user_id: int,
        acting_character: dict,
        switch_targets: list[dict],
        battle_view: Any,
        action_selection_view: ActionCharacterSelectionView,
    ):
        timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        resolve_timeout = getattr(battle_view, "_resolve_turn_selection_timeout_seconds", None)
        if callable(resolve_timeout):
            try:
                resolved_timeout = resolve_timeout()
                if isinstance(resolved_timeout, (int, float)):
                    timeout_seconds = max(1, int(resolved_timeout))
                elif isinstance(resolved_timeout, str):
                    timeout_seconds = max(1, int(float(resolved_timeout.strip())))
            except Exception:
                timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        super().__init__(timeout=timeout_seconds)
        self.user_id = user_id
        self.acting_character = acting_character
        self.switch_targets = [target for target in switch_targets if isinstance(target, dict)]
        self.battle_view = battle_view
        self.action_selection_view = action_selection_view

        options: list[discord.SelectOption] = []
        for index, target in enumerate(self.switch_targets, start=1):
            target_name = str(target.get("name") or f"Character {index}")
            target_id = character_combat_key(target)
            options.append(discord.SelectOption(label=target_name[:100], value=target_id))

        self.target_select = discord.ui.Select(
            placeholder="Chose a character...",
            options=options,
            min_values=1,
            max_values=1,
            custom_id="switch_target_select",
            row=0,
        )
        self.target_select.callback = self._target_selected
        self.add_item(self.target_select)

        back_button = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.danger,
            custom_id="switch_back",
            row=1,
        )
        back_button.callback = self._back_selected
        self.add_item(back_button)

    def create_selection_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="Switch Selection",
            description="Select a character to switch to.",
            color=discord.Color.magenta(),
        )

        available_lines = [
            f"• {str(target.get('name') or 'Unknown')}"
            for target in self.switch_targets
        ]
        embed.add_field(
            name="Available Characters",
            value="\n".join(available_lines) if available_lines else "No available characters.",
            inline=False,
        )
        return embed

    async def _target_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        if self.action_selection_view._is_stale_for_current_turn():
            await self.action_selection_view._reject_stale_turn_interaction(interaction)
            return

        selected_target_id = self.target_select.values[0]
        selected_target = next(
            (target for target in self.switch_targets if character_combat_key(target) == selected_target_id),
            None,
        )
        if not isinstance(selected_target, dict):
            await interaction.response.send_message("❌ Invalid switch target selection.", ephemeral=True)
            return

        # Acknowledge immediately to avoid the interaction timing out while we update other UI messages.
        await interaction.response.defer()

        acting_character_id = character_combat_key(self.acting_character)
        self.action_selection_view.selected_action_character_ids.add(acting_character_id)
        if acting_character_id in self.action_selection_view.selected_action_character_order:
            self.action_selection_view.selected_action_character_order.remove(acting_character_id)
        self.action_selection_view.selected_action_character_order.append(acting_character_id)

        self.action_selection_view.character_actions[acting_character_id] = {
            "action_type": "switch",
            "character": self.acting_character,
            "move": {
                "id": "switch",
                "name": "Switch",
                "type": "Utility",
                "type_id": 0,
                "power": 0,
                "accuracy": 100,
                "cooldown": 0,
                "effects": '[{"type": "priority", "priority": 7}, {"type": "pivot", "targets": ["self"]}]',
                "tags": ["switch"],
            },
            "target": selected_target,
            "target_id": selected_target_id,
            "switch_target": selected_target,
            "switch_target_id": selected_target_id,
        }

        embed = self.action_selection_view._build_action_embed()

        for item in self.action_selection_view.children:
            if isinstance(item, ActionCharacterSelect):
                self.action_selection_view.remove_item(item)
                break

        fresh_select = ActionCharacterSelect(
            self.action_selection_view.user_id,
            self.battle_view,
            self.action_selection_view.active_characters,
            self.action_selection_view,
        )
        self.action_selection_view.add_item(fresh_select)

        self.action_selection_view.attack_button.disabled = True
        self.action_selection_view.switch_button.disabled = True
        self.action_selection_view._sync_ready_buttons()
        await self.action_selection_view._refresh_action_message(embed)

        # Best-effort cleanup of the transient switch picker message.
        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            try:
                if interaction.message is not None:
                    await interaction.message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

    async def _back_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        await interaction.response.defer()
        embed = self.action_selection_view._build_action_embed()
        await self.action_selection_view._refresh_action_message(embed)

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            try:
                if interaction.message is not None:
                    await interaction.message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

class ForcedSwitchSelectionView(discord.ui.View):
    """Mandatory switch view after a character is KO'd."""

    def __init__(
        self,
        *,
        user_id: int,
        ko_character: dict,
        switch_targets: list[dict],
        battle_view: Any,
        continue_turn_callback: Callable[[], Awaitable[None]],
    ):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.ko_character = ko_character
        self.switch_targets = [target for target in switch_targets if isinstance(target, dict) and int(target.get("hp", 0) or 0) > 0 and not bool(target.get("ko", False))]
        self.battle_view = battle_view
        self.continue_turn_callback = continue_turn_callback

        options: list[discord.SelectOption] = []
        for index, target in enumerate(self.switch_targets, start=1):
            target_name = str(target.get("name") or f"Character {index}")
            target_id = character_combat_key(target)
            options.append(discord.SelectOption(label=target_name[:100], value=target_id))

        self.target_select = discord.ui.Select(
            placeholder="Select a replacement...",
            options=options,
            min_values=1,
            max_values=1,
            custom_id="forced_switch_select",
            row=0,
        )
        self.target_select.callback = self._target_selected
        self.add_item(self.target_select)

        forfeit_button = discord.ui.Button(
            label="Forfeit Battle",
            style=discord.ButtonStyle.danger,
            custom_id="forced_switch_forfeit",
            row=1,
        )
        forfeit_button.callback = self._forfeit_selected
        self.add_item(forfeit_button)

    def create_selection_embed(self) -> discord.Embed:
        ko_name = str(self.ko_character.get("name") or "Your character")
        embed = discord.Embed(
            title=f"⚠️ {ko_name} has been KO'd!",
            description="Select a replacement to continue.",
            color=discord.Color.magenta(),
        )

        available_lines = [
            f"• {str(target.get('name') or 'Unknown')}"
            for target in self.switch_targets
        ]
        embed.add_field(
            name="Available Characters",
            value="\n".join(available_lines) if available_lines else "No available characters.",
            inline=False,
        )
        return embed

    async def _target_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your switch!", ephemeral=True)
            return

        selected_target_id = self.target_select.values[0]
        selected_target = next(
            (target for target in self.switch_targets if character_combat_key(target) == selected_target_id),
            None,
        )
        if not isinstance(selected_target, dict):
            await interaction.response.send_message("❌ Invalid switch target.", ephemeral=True)
            return

        await interaction.response.defer()

        side_bench: list[dict] = []
        if self.ko_character in getattr(self.battle_view.battle_state, "player_active", []):
            side_bench = list(getattr(self.battle_view.battle_state, "player_bench", []))
        elif self.ko_character in getattr(self.battle_view.battle_state, "opponent_active", []):
            side_bench = list(getattr(self.battle_view.battle_state, "opponent_bench", []))

        if selected_target not in side_bench:
            await interaction.followup.send("❌ That replacement is no longer available. Please choose again.", ephemeral=True)
            try:
                await interaction.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass
            return

        switched_side: str | None = None

        # Perform the switch in the battle state
        if self.ko_character in getattr(self.battle_view.battle_state, "player_active", []):
            for i, char in enumerate(self.battle_view.battle_state.player_active):
                if char is self.ko_character:
                    self.battle_view.battle_state.player_active[i] = selected_target
                    if selected_target in self.battle_view.battle_state.player_bench:
                        self.battle_view.battle_state.player_bench.remove(selected_target)
                    self.battle_view.battle_state.set_just_switched_in(selected_target)
                    switched_side = "player"
                    break
        elif self.ko_character in getattr(self.battle_view.battle_state, "opponent_active", []):
            for i, char in enumerate(self.battle_view.battle_state.opponent_active):
                if char is self.ko_character:
                    self.battle_view.battle_state.opponent_active[i] = selected_target
                    if selected_target in self.battle_view.battle_state.opponent_bench:
                        self.battle_view.battle_state.opponent_bench.remove(selected_target)
                    self.battle_view.battle_state.set_just_switched_in(selected_target)
                    switched_side = "opponent"
                    break

        if switched_side is not None:
            owner_name = (
                getattr(self.battle_view, "challenger_name", "Player")
                if switched_side == "player"
                else getattr(self.battle_view, "challengee_name", "Opponent")
            )
            switched_in_name = str(selected_target.get("name") or "Unknown")
            switch_line = format_switch_log_line(
                owner_name=owner_name,
                switched_in_name=switched_in_name,
            )
            if hasattr(self.battle_view, "queue_next_turn_opening_log"):
                self.battle_view.queue_next_turn_opening_log(switch_line)
            elif hasattr(self.battle_view, "battle_log_entries"):
                self.battle_view.battle_log_entries.append(switch_line)

            # Resolve switch-in / entry-flavor effects now and queue their messages with the send-out wave.
            opening_effect_results: list[dict[str, Any]] = []
            try:
                opening_effect_results.extend(await call_switch_in_triggers(selected_target, self.battle_view.battle_state))
                opening_effect_results.extend(_apply_switch_in_hazards(selected_target, self.battle_view.battle_state))
                opening_effect_results.extend(_apply_switch_in_hazards(selected_target, self.battle_view.battle_state))
                opening_effect_results.extend(await call_field_triggers(self.battle_view.battle_state))
            except Exception:
                opening_effect_results = []

            for effect_entry in opening_effect_results:
                if not isinstance(effect_entry, dict):
                    continue

                if effect_entry.get("type") == "ability_trigger":
                    message = str(effect_entry.get("message", "")).strip()
                elif effect_entry.get("type") in {"delayed_countdown", "delayed_notice", "delayed_impact", "ability_flavor"}:
                    message = str(effect_entry.get("message", "")).strip()
                else:
                    message = AttackSelectionView._format_log_message(effect_entry.get("message")) or ""

                if not message:
                    continue

                if hasattr(self.battle_view, "queue_next_turn_opening_log"):
                    self.battle_view.queue_next_turn_opening_log(message)
                elif hasattr(self.battle_view, "battle_log_entries"):
                    self.battle_view.battle_log_entries.append(message)

            # Prevent re-emitting switch-entry flavor in the next action-log pass.
            just_switched_in = getattr(self.battle_view.battle_state, "just_switched_in", None)
            if isinstance(just_switched_in, set):
                just_switched_in.discard(id(selected_target))

        # Update embeds before continuing; do not block turn progression on message refresh failures.
        try:
            log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
            if log_embed:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
            else:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)
        except (discord.NotFound, discord.HTTPException):
            pass

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        # Continue turn
        await self.continue_turn_callback()

    async def _forfeit_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your forfeit!", ephemeral=True)
            return

        await interaction.response.defer()

        # Determine winner/loser based on who forfeited
        is_player_forfeiting = self.user_id == self.battle_view.challenger_user_id
        loser_side = "player" if is_player_forfeiting else "opponent"
        winner_side = "opponent" if is_player_forfeiting else "player"

        forfeit_outcome = {
            "winner_id": "cpu" if winner_side == "opponent" else self.battle_view.challenger_user_id,
            "loser_id": self.battle_view.challenger_user_id if loser_side == "player" else "cpu",
            "winner_side": winner_side,
            "loser_side": loser_side,
            "is_forfeit": True,
        }

        turn_results = {"battle_outcome_pre_revive": forfeit_outcome}
        await self.battle_view._apply_battle_outcome_if_resolved(turn_results)

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass


class AttackSelectionView(discord.ui.View):
    """View for selecting moves and targets during attack."""

    def __init__(self, user_id: int, character: dict, opponent: dict, equipped_moves: list, all_basic_moves: list, battle_view: Any, battle_state: Any, action_selection_view: ActionCharacterSelectionView | None = None):
        timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        resolve_timeout = getattr(battle_view, "_resolve_turn_selection_timeout_seconds", None)
        if callable(resolve_timeout):
            try:
                resolved_timeout = resolve_timeout()
                if isinstance(resolved_timeout, (int, float)):
                    timeout_seconds = max(1, int(resolved_timeout))
                elif isinstance(resolved_timeout, str):
                    timeout_seconds = max(1, int(float(resolved_timeout.strip())))
            except Exception:
                timeout_seconds = PVP_ACTION_PANEL_TIMEOUT_SECONDS
        super().__init__(timeout=timeout_seconds)
        self.user_id = user_id
        self.character = character
        self.opponent = opponent
        self.equipped_moves = equipped_moves
        self.all_basic_moves = all_basic_moves
        self.battle_view = battle_view
        self.battle_state = battle_state if battle_state is not None else getattr(battle_view, "battle_state", None)
        self.action_selection_view = action_selection_view

        self.selection_state = "move"
        self.selected_move = None
        self.selected_target = None
        self.target_option_map: dict[str, dict] = {}
        self._build_move_selection()

    def _is_authorized_selection_user(self, interaction: discord.Interaction) -> bool:
        """Allow the intended owner even if a stale view instance has a drifted user_id."""
        actor_ids: set[int] = set()
        if isinstance(self.user_id, int):
            actor_ids.add(self.user_id)

        if self.action_selection_view is not None and isinstance(self.action_selection_view.user_id, int):
            actor_ids.add(self.action_selection_view.user_id)

        challenger_id = getattr(self.battle_view, "challenger_user_id", None)
        challengee_id = getattr(self.battle_view, "challengee_user_id", None)
        if isinstance(challenger_id, int):
            actor_ids.add(challenger_id)
        if isinstance(challengee_id, int):
            actor_ids.add(challengee_id)

        if interaction.user.id not in actor_ids:
            return False

        # Rebind local owner to the interacting user to avoid intermittent mismatch rejects.
        self.user_id = interaction.user.id
        return True

    def _build_move_selection(self):
        self.clear_items()
        self.selection_state = "move"
        self.selected_move = None
        self.selected_target = None
        self.target_option_map = {}
        self.usable_moves = []
        self.all_equipped_moves_disabled = False

        move_options = []
        battle_state_available = self.battle_state is not None and hasattr(self.battle_state, "is_move_available")
        if self.equipped_moves and battle_state_available:
            moves_to_display = [
                move for move in self.equipped_moves
                if self.battle_state.is_move_available(self.character, move)[0]
            ]
        else:
            moves_to_display = list(self.equipped_moves) if self.equipped_moves else []

        if self.equipped_moves and not moves_to_display and battle_state_available:
            disabled_states = []
            for move in self.equipped_moves:
                move_state = self.battle_state.get_move_runtime_state(self.character, move)
                disabled_states.append(bool(move_state.get("disabled")))
            self.all_equipped_moves_disabled = bool(disabled_states) and all(disabled_states)

        if not self.equipped_moves:
            struggle_move = next((move for move in self.all_basic_moves if move["name"].lower() == "struggle"), None)
            if struggle_move:
                moves_to_display = [struggle_move]
        elif not moves_to_display and not self.all_equipped_moves_disabled:
            struggle_move = next((move for move in self.all_basic_moves if move["name"].lower() == "struggle"), None)
            if struggle_move:
                moves_to_display = [struggle_move]

        self.usable_moves = moves_to_display

        for move in moves_to_display:
            move_options.append(
                discord.SelectOption(
                    label=move["name"],
                    value=str(move["id"]),
                    description=f"{move.get('type', 'Unknown')} type",
                )
            )

        if move_options:
            move_select = discord.ui.Select(
                placeholder="Choose a move...",
                options=move_options,
                custom_id="move_select",
                min_values=1,
                max_values=1,
            )
            move_select.callback = self._move_selected
            self.add_item(move_select)

        back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.danger, custom_id="back_button")
        back_button.callback = self._back_callback
        self.add_item(back_button)

    @staticmethod
    def _format_effectiveness_text(multiplier: float | None) -> str:
        if multiplier is None:
            return "Neutral"
        if multiplier <= 0:
            return "Immune (0x)"
        if multiplier > 1:
            return f"Super Effective ({multiplier:g}x)"
        if multiplier < 1:
            return f"Resistant ({multiplier:g}x)"
        return "Neutral"

    def _move_has_attack_tag(self, move: dict) -> bool:
        return move_has_attack_tag(move)

    @staticmethod
    def _is_struggle_move(move: dict) -> bool:
        if not isinstance(move, dict):
            return False
        return str(move.get("name", "")).strip().lower() == "struggle"

    def _resolve_target_role(self, target: dict) -> str:
        if target is self.character:
            return "Self"
        
        if self.battle_state is None:
            return "Enemy"
        
        # Determine which side the acting character is on
        character_in_player = self.character in getattr(self.battle_state, "player_active", [])
        character_in_opponent = self.character in getattr(self.battle_state, "opponent_active", [])
        
        # Get the correct ally roster based on the character's side
        if character_in_player:
            ally_roster = getattr(self.battle_state, "player_active", [])
        elif character_in_opponent:
            ally_roster = getattr(self.battle_state, "opponent_active", [])
        else:
            # Fallback: assume player side if location unclear
            ally_roster = getattr(self.battle_state, "player_active", [])
        
        return "Ally" if target in ally_roster else "Enemy"

    def _extract_move_target_tokens(self, move: dict) -> list[str]:
        # Struggle should always target an enemy, regardless of malformed target metadata.
        if self._is_struggle_move(move):
            return ["target"]
        return extract_primary_target_tokens(move)

    @staticmethod
    def _parse_aoe_scope_token(raw_targets: Any) -> str | None:
        """Return a normalized AOE scope token from move/effect targets."""
        if isinstance(raw_targets, str):
            tokens = [raw_targets.strip().lower()]
        elif isinstance(raw_targets, list):
            tokens = [str(token).strip().lower() for token in raw_targets if str(token).strip()]
        else:
            tokens = []

        token_set = set(tokens)
        if token_set & {"everyone", "all", "all_characters"}:
            return "everyone"
        if token_set & {"all_enemies", "enemies", "opponents", "all_opponents"}:
            return "enemies"
        if token_set & {"all_allies", "allies"}:
            return "allies"
        if token_set & {"self", "user"}:
            return "self"
        return None

    def _resolve_move_aoe_scope(self, move: dict) -> str | None:
        """Resolve AOE scope from explicit move effects or active AOE overrides."""
        effects_raw = move.get("effects", "[]") if isinstance(move, dict) else "[]"
        effect_entries: list[dict[str, Any]] = []

        if isinstance(effects_raw, str):
            try:
                parsed = json.loads(effects_raw)
            except (TypeError, ValueError):
                parsed = []
            if isinstance(parsed, list):
                effect_entries = [entry for entry in parsed if isinstance(entry, dict)]
        elif isinstance(effects_raw, list):
            effect_entries = [entry for entry in effects_raw if isinstance(entry, dict)]

        for effect in effect_entries:
            if str(effect.get("type", "")).strip().lower() != "aoe":
                continue
            scope = self._parse_aoe_scope_token(effect.get("targets"))
            if scope:
                return scope

        if self.battle_state is not None and hasattr(self.battle_state, "get_aoe_override") and isinstance(self.character, dict):
            override = self.battle_state.get_aoe_override(self.character)
            if isinstance(override, dict) and bool(override.get("is_aoe", False)):
                override_scope = self._parse_aoe_scope_token(override.get("aoe_type", "enemies"))
                if override_scope:
                    return override_scope

        return None

    def _resolve_target_candidates(self, move: dict) -> list[tuple[str, dict, str, str]]:
        is_attack_tagged = self._move_has_attack_tag(move) or self._is_struggle_move(move)
        target_tokens = self._extract_move_target_tokens(move)
        user_side = "player"
        if self.battle_state is not None and self.character in getattr(self.battle_state, "opponent_active", []):
            user_side = "opponent"

        aoe_scope = self._resolve_move_aoe_scope(move)
        if aoe_scope and self.battle_state is not None and isinstance(self.character, dict):
            allies = self.battle_state.player_active if user_side == "player" else self.battle_state.opponent_active
            enemies = self.battle_state.opponent_active if user_side == "player" else self.battle_state.player_active
            everyone = [*allies, *enemies]

            def _live_roster(roster: list[Any]) -> list[dict]:
                return [
                    target
                    for target in roster
                    if isinstance(target, dict)
                    and int(target.get("hp", 0) or 0) > 0
                    and not bool(target.get("ko", False))
                ]

            if aoe_scope == "self":
                return [("aoe:self", self.character, "Self", "AOE")]

            if aoe_scope == "allies":
                ally_targets = _live_roster(allies)
                if ally_targets:
                    return [("aoe:allies", ally_targets[0], "All Allies", "AOE")]

            if aoe_scope == "everyone":
                all_targets = _live_roster(everyone)
                if all_targets:
                    return [("aoe:everyone", all_targets[0], "Everyone", "AOE")]

            enemy_targets = _live_roster(enemies)
            if enemy_targets:
                return [("aoe:enemies", enemy_targets[0], "All Enemies", "AOE")]

        if self.battle_state is not None and hasattr(self.battle_state, "get_targets"):
            resolved_targets = self.battle_state.get_targets(target_tokens, self.character, user_side)
        else:
            resolved_targets = [self.opponent]

        if (
            self.battle_state is not None
            and str(getattr(self.battle_state, "battle_format", "single")).strip().lower() == "double"
            and "target" in target_tokens
            and "enemies" not in target_tokens
        ):
            enemy_pool = self.battle_state.opponent_active if user_side == "player" else self.battle_state.player_active
            resolved_targets = [
                target
                for target in enemy_pool
                if isinstance(target, dict)
                and int(target.get("hp", 0) or 0) > 0
                and not bool(target.get("ko", False))
            ]

        # If move targets enemies (not "self"), don't allow self-targeting for any move type
        targets_enemies = "target" in target_tokens
        disallow_self = is_attack_tagged or targets_enemies

        candidates: list[tuple[str, dict, str, str]] = []
        for target in resolved_targets:
            if not isinstance(target, dict):
                continue

            role = self._resolve_target_role(target)
            if disallow_self and role == "Self":
                continue

            if target is self.character:
                candidates.append(("self", target, self.character.get("name", "Self"), role))
            elif target is self.opponent:
                candidates.append(("cpu", target, self.opponent.get("name", "CPU"), role))
            else:
                target_id = character_combat_key(target)
                candidates.append((target_id, target, target.get("name", f"Target {target_id}"), role))

        if not candidates:
            fallback_role = self._resolve_target_role(self.opponent)
            candidates.append(("cpu", self.opponent, self.opponent.get("name", "CPU"), fallback_role))

        deduped: list[tuple[str, dict, str, str]] = []
        seen: set[str] = set()
        for key, target, label, role in candidates:
            if key in seen:
                continue
            seen.add(key)
            deduped.append((key, target, label, role))

        return deduped

    async def _build_target_selection(self):
        self.clear_items()
        self.selection_state = "target"

        self.target_option_map = {}
        self.target_option_display_map = {}
        target_options: list[discord.SelectOption] = []
        candidates = self._resolve_target_candidates(self.selected_move or {})

        for value, target, label, role in candidates:
            self.target_option_map[value] = target
            self.target_option_display_map[value] = f"{label} ({role})"

            try:
                move_power = float((self.selected_move or {}).get("power") or 0)
            except (TypeError, ValueError):
                move_power = 0.0

            if move_power <= 0:
                effectiveness_text = "Status Move"
            else:
                try:
                    move_type_id = (self.selected_move or {}).get("type_id")
                    move_type_info = await gacha_db.get_type_info(int(move_type_id)) if move_type_id is not None else {}
                    damage_preview = await calculate_damage(
                        attacker=self.character,
                        defender=target,
                        move=self.selected_move or {},
                        move_type_info=move_type_info or {},
                    )
                    type_mult = float((damage_preview.get("breakdown") or {}).get("type_effectiveness_multiplier", 1.0))
                    effectiveness_text = self._format_effectiveness_text(type_mult)
                except Exception:
                    effectiveness_text = "Neutral"

            target_options.append(
                discord.SelectOption(
                    label=f"{label} ({role})",
                    value=value,
                    description="AOE Move" if role == "AOE" else effectiveness_text,
                )
            )

        target_select = discord.ui.Select(
            placeholder="Choose a target...",
            options=target_options,
            custom_id="target_select",
            min_values=1,
            max_values=1,
        )
        target_select.callback = self._target_selected
        self.add_item(target_select)

        attack_button = discord.ui.Button(
            label="Confirm",
            style=discord.ButtonStyle.success,
            custom_id="confirm_attack",
            disabled=True,
        )
        attack_button.callback = self._confirm_attack
        self.add_item(attack_button)

        back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.danger, custom_id="back_button")
        back_button.callback = self._back_callback
        self.add_item(back_button)

    async def _move_selected(self, interaction: discord.Interaction):
        if not self._is_authorized_selection_user(interaction):
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        data = interaction.data if isinstance(interaction.data, dict) else {}
        values = data.get("values", [])
        if values:
            move_id = values[0]
            moves_to_search = self.usable_moves if self.usable_moves else self.all_basic_moves
            selected = None
            for move in moves_to_search:
                if str(move["id"]) == move_id:
                    selected = move
                    break

            self.selected_move = selected
            if self._is_selected_move_corrupted():
                await self._reset_selection_for_fast_input(interaction)
                return

            await self._build_target_selection()
            embed = self.create_selection_embed()
            await self._safe_edit_selection_message(interaction, embed)

    async def _target_selected(self, interaction: discord.Interaction):
        if not self._is_authorized_selection_user(interaction):
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        data = interaction.data if isinstance(interaction.data, dict) else {}
        values = data.get("values", [])
        if values:
            if self._is_selected_move_corrupted():
                await self._reset_selection_for_fast_input(interaction)
                return

            self.selected_target = values[0]

            for item in self.children:
                if isinstance(item, discord.ui.Button) and item.custom_id == "confirm_attack":
                    item.disabled = False

            embed = self.create_selection_embed()
            await self._safe_edit_selection_message(interaction, embed)

    async def _back_callback(self, interaction: discord.Interaction):
        if not self._is_authorized_selection_user(interaction):
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        if self.selection_state == "target":
            self._build_move_selection()
            embed = self.create_selection_embed()
            await self._safe_edit_selection_message(interaction, embed)
        else:
            await interaction.response.defer()
            await interaction.delete_original_response()

    async def _safe_edit_selection_message(self, interaction: discord.Interaction, embed: discord.Embed) -> None:
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(embed=embed, view=self)
            else:
                await interaction.response.edit_message(embed=embed, view=self)
        except discord.NotFound:
            try:
                await interaction.followup.send("⚠️ Selection expired. Please click Attack again.", ephemeral=True)
            except Exception:
                pass

    def _is_selected_move_corrupted(self) -> bool:
        if not isinstance(self.selected_move, dict):
            return True

        move_id = self.selected_move.get("id")
        move_name = str(self.selected_move.get("name") or "").strip()
        move_type = str(self.selected_move.get("type") or "").strip()
        return move_id is None or not move_name or not move_type

    async def _reset_selection_for_fast_input(self, interaction: discord.Interaction) -> None:
        # Acknowledge promptly so Discord doesn't invalidate the token mid-reset.
        if not interaction.response.is_done():
            try:
                await interaction.response.defer(ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                return

        self._build_move_selection()

        # Hard reset: remove all tracked ephemeral action embeds so the player must restart.
        for msg in list(getattr(self.battle_view, "ephemeral_messages", [])):
            try:
                await msg.delete()
            except (discord.NotFound, discord.HTTPException):
                pass
        if hasattr(self.battle_view, "ephemeral_messages"):
            self.battle_view.ephemeral_messages.clear()

        # Also try deleting the current ephemeral interaction message if still present.
        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        try:
            await interaction.followup.send("❌ You were acting too fast! Try again.", ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            # Interaction token expired; nothing else to send.
            pass

    @staticmethod
    def _round_effect_numbers(text: str) -> str:
        if not text:
            return text

        number_pattern = re.compile(r"(?<!\w)[-+]?(?:\d+\.\d*|\.\d+)")

        def _replace(match: re.Match) -> str:
            raw = match.group(0)
            try:
                numeric = float(raw)
            except (TypeError, ValueError):
                return raw

            rounded = round(numeric, 2)
            if rounded.is_integer():
                return str(int(rounded))
            return f"{rounded:.2f}".rstrip("0").rstrip(".")

        return number_pattern.sub(_replace, text)

    @staticmethod
    def _format_log_message(message: Any) -> str | None:
        if message is None:
            return None
        text = AttackSelectionView._round_effect_numbers(str(message).strip())
        if not text:
            return None

        if re.search(r"\b(raised|lowered|increased|decreased|reduced)\s+by\s+0(?:\.0+)?%?\b", text, flags=re.IGNORECASE):
            return None

        if re.search(r"\bswitched out\b|\bsent out\b", text, flags=re.IGNORECASE):
            return text

        if text.startswith("->"):
            return f"  {text}"
        return f"  -> {text}"

    def _append_effect_messages(
        self,
        turn_log: list[str],
        effect_results: Any,
        include_types: set[str] | None = None,
        exclude_types: set[str] | None = None,
    ) -> None:
        if not isinstance(effect_results, list):
            return

        seen: set[str] = set()

        def _append_nested_messages(effect_entry: Any, _include=None, _exclude=None) -> int:
            if not isinstance(effect_entry, dict):
                return 0

            appended = 0
            nested_results = effect_entry.get("results")
            if not isinstance(nested_results, list):
                return 0

            for nested_entry in nested_results:
                if not isinstance(nested_entry, dict):
                    continue

                nested_type = str(nested_entry.get("type", ""))
                if nested_type in {"conditional_effect", "conditional_ko"}:
                    appended += _append_nested_messages(nested_entry, _include, _exclude)
                    continue

                if _include is not None and nested_type not in _include:
                    continue
                if _exclude is not None and nested_type in _exclude:
                    continue

                if not nested_entry.get("triggered") and not nested_entry.get("error"):
                    continue

                nested_message = self._format_log_message(nested_entry.get("message"))
                if nested_message and nested_message not in seen:
                    seen.add(nested_message)
                    turn_log.append(nested_message)
                    appended += 1

            return appended

        for effect_result in effect_results:
            if not isinstance(effect_result, dict):
                continue

            effect_type = str(effect_result.get("type", ""))
            allow_duplicate = bool(effect_result.get("_allow_duplicate_log"))
            if include_types is not None and effect_type not in include_types:
                if effect_type in {"conditional_effect", "conditional_ko"}:
                    _append_nested_messages(effect_result, include_types, None)
                continue
            if exclude_types is not None and effect_type in exclude_types:
                continue

            if not effect_result.get("triggered") and not effect_result.get("error"):
                continue

            if effect_type in {"conditional_effect", "conditional_ko"}:
                if _append_nested_messages(effect_result, include_types, exclude_types) > 0:
                    continue
                if not self._format_log_message(effect_result.get("message")):
                    continue

            if effect_type == "type_change":
                type_value = effect_result.get("type_value")
                auto_effectiveness = effect_result.get("auto_effectiveness")
                is_tag_override = isinstance(type_value, list) and any(
                    isinstance(entry, dict) and "super_effective_on_tag" in entry
                    for entry in type_value
                )
                if is_tag_override and auto_effectiveness is None:
                    continue

            if effect_type == "hazard":
                h_side = effect_result.get("side", "opponent")
                side_chars = self.battle_state.opponent_active if h_side == "opponent" else self.battle_state.player_active
                side_owner = (
                    resolve_training_target_owner_name(
                        target=side_chars[0],
                        battle_state=self.battle_state,
                        training_battle_view=self.battle_view,
                    )
                    if side_chars
                    else h_side.title()
                )
                h_user = effect_result.get("user_name") or ""
                h_display = str(effect_result.get("hazard", "")).replace("_", " ").title()
                h_count = int(effect_result.get("count", 1) or 1)
                h_count_str = f"{h_count} layer" + ("s" if h_count != 1 else "")
                h_msg = (
                    f"  -> {h_user} applied {h_count_str} of {h_display} to {side_owner}'s field!"
                    if h_user
                    else self._format_log_message(effect_result.get("message"))
                    or f"  -> {h_display} applied to {side_owner}'s field!"
                )
                if h_msg not in seen:
                    seen.add(h_msg)
                    turn_log.append(h_msg)
                continue

            if effect_type == "retaliation_highlight":
                highlight_text = str(effect_result.get("message", "")).strip()
                if highlight_text:
                    h_msg = f"  {highlight_text}"
                    if h_msg not in seen:
                        seen.add(h_msg)
                        turn_log.append(h_msg)
                continue

            if effect_type == "ability_flavor":
                flavor_text = str(effect_result.get("message", "")).strip()
                if flavor_text:
                    formatted = f"  {flavor_text}"
                    if formatted not in seen:
                        seen.add(formatted)
                        turn_log.append(formatted)
                continue

            if effect_type == "ability_trigger":
                ability_msg = self._format_log_message(effect_result.get("message"))
                if ability_msg and ability_msg not in seen:
                    seen.add(ability_msg)
                    turn_log.append(ability_msg)

                effect_result_data = effect_result.get("effect_result")
                if isinstance(effect_result_data, dict):
                    modifiers = effect_result_data.get("modifiers", {})
                    if not isinstance(modifiers, dict) or modifiers.get("type_change") != "attack_type":
                        effect_message = effect_result_data.get("message")
                        if effect_message:
                            effect_message = self._format_log_message(effect_message)
                            if effect_message and effect_message not in seen:
                                seen.add(effect_message)
                                turn_log.append(f"  -> {effect_message}")
                continue

            message = self._format_log_message(effect_result.get("message"))
            if not message:
                if effect_type == "type_change":
                    continue

                if effect_type == "recoil":
                    recoil_results = effect_result.get("results", [])
                    if isinstance(recoil_results, list):
                        for recoil_entry in recoil_results:
                            if not isinstance(recoil_entry, dict):
                                continue
                            recoil_message = self._format_log_message(recoil_entry.get("message"))
                            if recoil_message and (allow_duplicate or recoil_message not in seen):
                                if not allow_duplicate:
                                    seen.add(recoil_message)
                                turn_log.append(recoil_message)
                    continue

                effect_type = effect_result.get("type", "effect")
                if effect_result.get("error"):
                    message = f"  -> {effect_type}: {effect_result.get('error')}"
                else:
                    message = f"  -> {effect_type} triggered."

            if allow_duplicate or message not in seen:
                if not allow_duplicate:
                    seen.add(message)
                turn_log.append(message)

    def _append_target_summaries(
        self,
        turn_log: list[str],
        target_summaries: Any,
        target_name_map: dict[str, str],
        move_name: str,
        include_damage: bool = True,
        include_ko: bool = True,
        include_effectiveness: bool = True,
        per_pass_effect_messages: dict[int, dict[str, list[str]]] | None = None,
    ) -> list[str]:
        if not isinstance(target_summaries, list):
            return []

        ko_targets: list[str] = []
        emitted_pass_messages: set[int] = set()

        for summary in target_summaries:
            if not isinstance(summary, dict):
                continue

            target_id = str(summary.get("target_id"))
            target_name = target_name_map.get(target_id, f"Target {target_id}")
            blocked = bool(summary.get("blocked"))
            damage = int(summary.get("damage", 0) or 0)
            hit_count = int(summary.get("hit_count", 0) or 0)
            hit_damages_raw = summary.get("hit_damages", [])
            hit_damages: list[int] = []
            if isinstance(hit_damages_raw, list):
                for value in hit_damages_raw:
                    try:
                        hit_damages.append(int(value or 0))
                    except (TypeError, ValueError):
                        continue
            hit_conditional_multipliers_raw = summary.get("hit_conditional_multipliers", [])
            hit_conditional_multipliers: list[float] = []
            if isinstance(hit_conditional_multipliers_raw, list):
                for value in hit_conditional_multipliers_raw:
                    try:
                        hit_conditional_multipliers.append(float(value or 1.0))
                    except (TypeError, ValueError):
                        hit_conditional_multipliers.append(1.0)
            effectiveness_reason = str(summary.get("type_effectiveness_reason", "normal") or "normal").strip().lower()
            try:
                effectiveness_multiplier = float(summary.get("type_effectiveness_multiplier", 1.0) or 1.0)
            except (TypeError, ValueError):
                effectiveness_multiplier = 1.0

            if blocked:
                if not include_damage:
                    continue
                turn_log.append(f"  -> {target_name} was protected!")
                continue

            eps = 1e-9
            is_immune_reason = effectiveness_reason in {
                "immune",
                "auto_immune",
                "tag_immune",
                "ability_attribute_immunity",
                "ability_type_immunity",
            }
            is_immune = is_immune_reason or abs(effectiveness_multiplier) <= eps
            should_show_effectiveness = include_effectiveness and (include_damage or is_immune)

            if is_immune and include_effectiveness:
                turn_log.append(f"  -> {move_name} had no effect on {target_name}!")
            elif should_show_effectiveness:
                if effectiveness_multiplier > 1.0 + eps:
                    if effectiveness_reason == "tag_super_effective":
                        tag_value = summary.get("type_effectiveness_tag")
                        tag_text = str(tag_value).strip() if tag_value is not None else ""
                        if tag_text:
                            tag_display = tag_text[0].upper() + tag_text[1:]
                            turn_log.append(f"  -> {move_name} is super effective against {tag_display} characters!")
                        else:
                            turn_log.append(f"  -> {move_name} was super effective against {target_name}!")
                    else:
                        turn_log.append(f"  -> {move_name} was super effective against {target_name}!")
                elif effectiveness_multiplier < 1.0 - eps:
                    turn_log.append(f"  -> {move_name} was not very effective against {target_name}...")
                elif effectiveness_reason == "tag_super_effective":
                    tag_value = summary.get("type_effectiveness_tag")
                    tag_text = str(tag_value).strip() if tag_value is not None else ""
                    if tag_text:
                        tag_display = tag_text[0].upper() + tag_text[1:]
                        turn_log.append(f"  -> {move_name} is super effective against {tag_display} characters!")
                    else:
                        turn_log.append(f"  -> {move_name} was super effective against {target_name}!")

            if not include_damage:
                if summary.get("ko"):
                    if include_ko:
                        turn_log.append(f"  -> {target_name} was KO'd!")
                    else:
                        ko_targets.append(target_name)
                continue

            if damage > 0:
                if len(hit_damages) > 1:
                    for hit_index, hit_damage in enumerate(hit_damages, start=1):
                        if isinstance(per_pass_effect_messages, dict) and hit_index not in emitted_pass_messages:
                            pass_payload = per_pass_effect_messages.get(hit_index, {})
                            for effect_line in pass_payload.get("pre", []):
                                turn_log.append(effect_line)
                        if hit_index <= len(hit_conditional_multipliers):
                            conditional_multiplier = hit_conditional_multipliers[hit_index - 1]
                            if abs(conditional_multiplier - 1.0) > 1e-9:
                                turn_log.append(f"  -> {move_name} dealt {conditional_multiplier:g}x damage!")
                        turn_log.append(f"  -> {target_name} took {hit_damage} damage!")
                        if isinstance(per_pass_effect_messages, dict) and hit_index not in emitted_pass_messages:
                            pass_payload = per_pass_effect_messages.get(hit_index, {})
                            for effect_line in pass_payload.get("post", []):
                                turn_log.append(effect_line)
                            emitted_pass_messages.add(hit_index)
                elif hit_count > 1:
                    turn_log.append(f"  -> {target_name} took {damage} total damage ({hit_count} hits)!")
                else:
                    if hit_conditional_multipliers:
                        conditional_multiplier = hit_conditional_multipliers[0]
                        if abs(conditional_multiplier - 1.0) > 1e-9:
                            turn_log.append(f"  -> {move_name} dealt {conditional_multiplier:g}x damage!")
                    turn_log.append(f"  -> {target_name} took {damage} damage!")

            if summary.get("ko"):
                if include_ko:
                    turn_log.append(f"  -> {target_name} was KO'd!")
                else:
                    ko_targets.append(target_name)

        return ko_targets

    def _append_turn_level_messages(
        self,
        turn_log: list[str],
        turn_results: dict[str, Any],
        keys: tuple[str, ...] | None = None,
    ) -> None:
        seen_plain: set[str] = set()

        def _as_standalone_line(raw_message: Any) -> str:
            text = str(raw_message or "").strip()
            if text.startswith("->"):
                text = text[2:].strip()
            return text

        iter_keys = keys or (
            "switch_in_results",
            "field_results",
            "hp_turn_start_results",
            "hazard_results",
            "delayed_effect_results",
            "revive_results",
            "status_turn_results",
        )
        for key in iter_keys:
            payload = turn_results.get(key, [])
            if not isinstance(payload, list):
                continue
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                if entry.get("type") == "ability_trigger":
                    ability_message = _as_standalone_line(entry.get("message", ""))
                    if ability_message:
                        turn_log.append(ability_message)
                    continue
                if entry.get("type") == "status_turn":
                    raw_status_message = entry.get("message")
                    status_message = str(raw_status_message).strip() if raw_status_message is not None else ""
                    if status_message:
                        turn_log.append(self._round_effect_numbers(status_message))
                    if bool(entry.get("ko")):
                        target_name = str(entry.get("target_name") or "Target").strip() or "Target"
                        turn_log.append(f"  -> {target_name} was KO'd!")
                    continue
                if entry.get("type") in {"delayed_countdown", "delayed_notice", "delayed_impact", "ability_flavor"}:
                    plain_message = _as_standalone_line(entry.get("message", ""))
                    if plain_message and (entry.get("type") == "ability_flavor" or plain_message not in seen_plain):
                        if entry.get("type") != "ability_flavor":
                            seen_plain.add(plain_message)
                        turn_log.append(plain_message)
                    continue
                message = self._format_log_message(entry.get("message"))
                if message:
                    turn_log.append(message)

    def _append_turn_summary_from_results(self, turn_results: dict[str, Any]) -> None:
        player_name = self.character.get("name", "Player") if isinstance(self.character, dict) else "Player"
        cpu_name = self.opponent.get("name", "CPU") if isinstance(self.opponent, dict) else "CPU"

        target_name_map: dict[str, str] = {}
        if self.battle_state is not None and hasattr(self.battle_state, "get_all_characters"):
            for character in self.battle_state.get_all_characters():
                if not isinstance(character, dict):
                    continue
                target_name_map[character_combat_key(character)] = str(character.get("name") or "Unknown")
        if isinstance(self.character, dict):
            target_name_map[character_combat_key(self.character)] = player_name
        if isinstance(self.opponent, dict):
            target_name_map[character_combat_key(self.opponent)] = cpu_name

        turn_log: list[str] = []
        turn_header = f"**Turn {self.battle_view.turn}**"
        latest_turn_header_value: int | None = None
        turn_header_pattern = re.compile(r"^\*\*Turn\s+(\d+)\*\*$", re.IGNORECASE)
        for line in reversed(getattr(self.battle_view, "battle_log_entries", [])):
            match = turn_header_pattern.match(str(line).strip())
            if match:
                latest_turn_header_value = int(match.group(1))
                break
        if latest_turn_header_value != int(self.battle_view.turn):
            turn_log.append(turn_header)
        self._append_turn_level_messages(
            turn_log,
            turn_results,
            keys=("switch_in_results", "field_results", "hp_turn_start_results"),
        )

        def _resolve_payload_character_key(payload: dict[str, Any]) -> str | None:
            character_payload = payload.get("character")
            if not isinstance(character_payload, dict):
                return None

            if self.battle_state is not None and hasattr(self.battle_state, "get_character_key"):
                try:
                    return str(self.battle_state.get_character_key(character_payload))
                except Exception:
                    pass

            return character_combat_key(character_payload)

        results_by_actor: dict[str, list[dict]] = {}
        results_by_actor_character: dict[tuple[str, str], list[dict]] = {}
        skipped_results: list[dict] = []
        for result in turn_results.get("results", []):
            if not isinstance(result, dict):
                continue
            if result.get("skipped"):
                skipped_results.append(result)
                continue
            actor_key = str(result.get("actor_id", ""))
            if actor_key not in results_by_actor:
                results_by_actor[actor_key] = []
            results_by_actor[actor_key].append(result)

            character_key = _resolve_payload_character_key(result)
            if isinstance(character_key, str):
                actor_character_key = (actor_key, character_key)
                if actor_character_key not in results_by_actor_character:
                    results_by_actor_character[actor_character_key] = []
                results_by_actor_character[actor_character_key].append(result)

        for action in turn_results.get("turn_order", []):
            if not isinstance(action, dict):
                continue

            actor_id = str(action.get("actor_id", ""))
            actor_character = action.get("character")
            if isinstance(actor_character, dict):
                actor_name = str(actor_character.get("name") or (player_name if actor_id == "player" else cpu_name))
            else:
                actor_name = player_name if actor_id == "player" else cpu_name

            move_name = action.get("move", {}).get("name", "Unknown")
            move_target_tokens = self._extract_move_target_tokens(action.get("move", {}))

            action_character_key = _resolve_payload_character_key(action)
            actor_character_results = (
                results_by_actor_character.get((actor_id, action_character_key), [])
                if isinstance(action_character_key, str)
                else []
            )
            actor_results = results_by_actor.get(actor_id, [])
            if actor_character_results:
                result = actor_character_results.pop(0)
                if result in actor_results:
                    actor_results.remove(result)
            else:
                result = actor_results.pop(0) if actor_results else None

            pre_skip = next(
                (
                    skipped
                    for skipped in skipped_results
                    if (
                        str(skipped.get("actor_id", "")) == actor_id
                        and (
                            action_character_key is None
                            or _resolve_payload_character_key(skipped) == action_character_key
                        )
                        and ("move" not in skipped or skipped.get("move") == action.get("move"))
                    )
                ),
                None,
            )

            if pre_skip and not result:
                continue
            if not result:
                continue

            if str(move_name).strip().lower() != "switch":
                turn_log.append(f"**{actor_name}** used **{move_name}**!")
            detail_start_index = len(turn_log)

            for status_message in (result.get("status_messages") or []):
                message = self._format_log_message(status_message)
                if message:
                    turn_log.append(message)

            if result.get("failed"):
                status_messages = result.get("status_messages") or []
                should_show_failed_line = not status_messages

                fail_reason = str(result.get("fail_reason", "")).strip().lower()
                target_summaries = result.get("target_summaries")
                effect_results = result.get("effect_results", [])
                if fail_reason == "protected" and isinstance(target_summaries, list) and target_summaries:
                    self._append_target_summaries(
                        turn_log,
                        target_summaries,
                        target_name_map,
                        move_name,
                        include_damage=True,
                        include_ko=False,
                        include_effectiveness=True,
                    )
                    self._append_effect_messages(turn_log, effect_results)
                    should_show_failed_line = False

                if should_show_failed_line:
                    if "allies" in move_target_tokens:
                        actor_character = action.get("character")
                        if isinstance(actor_character, dict):
                            if actor_character in self.battle_state.player_active:
                                actor_side = "player"
                            elif actor_character in self.battle_state.opponent_active:
                                actor_side = "opponent"
                            else:
                                actor_side = "player" if actor_id == "player" else "opponent"

                            ally_targets = self.battle_state.get_targets(["allies"], actor_character, actor_side)
                            should_show_failed_line = not bool(ally_targets)

                if should_show_failed_line:
                    turn_log.append("  -> But it failed!")
                continue

            if result.get("missed"):
                turn_log.append("  -> The attack missed.")
                continue

            effect_results = result.get("effect_results", [])
            ability_trigger_results = [
                effect for effect in effect_results
                if isinstance(effect, dict) and str(effect.get("type", "")).strip().lower() == "ability_trigger"
            ]
            move_effect_results = [
                effect for effect in effect_results
                if not (isinstance(effect, dict) and str(effect.get("type", "")).strip().lower() == "ability_trigger")
            ]
            has_non_damaging_conditional_ko = any(
                isinstance(effect, dict)
                and str(effect.get("type", "")).strip().lower() == "conditional_ko"
                for effect in move_effect_results
            ) and not is_damaging_move

            repeated_pass_messages: dict[int, dict[str, list[str]]] = {}
            repeated_pass_entries: set[int] = set()
            for effect in move_effect_results:
                if not isinstance(effect, dict):
                    continue
                pass_index_raw = effect.get("_repeat_pass")
                if pass_index_raw is None:
                    continue
                try:
                    pass_index = int(pass_index_raw)
                except (TypeError, ValueError):
                    continue
                if pass_index < 1:
                    continue
                if not effect.get("triggered"):
                    continue
                repeated_pass_entries.add(id(effect))
                formatted_message = self._format_log_message(effect.get("message"))
                if not formatted_message:
                    continue
                pass_bucket = repeated_pass_messages.setdefault(pass_index, {"pre": [], "post": []})
                effect_type = str(effect.get("type", "")).strip().lower()
                if effect_type in {"aoe", "bypass_protection", "scaling_damage"}:
                    pass_bucket["pre"].append(formatted_message)
                else:
                    pass_bucket["post"].append(formatted_message)

            move_effect_results_for_general = [
                effect for effect in move_effect_results
                if not (isinstance(effect, dict) and id(effect) in repeated_pass_entries)
            ]

            is_switch_move = str(move_name).strip().lower() == "switch"
            has_pivot_switch = any(
                isinstance(effect, dict)
                and str(effect.get("type", "")).strip().lower() == "pivot"
                and bool(effect.get("triggered"))
                for effect in move_effect_results_for_general
            )
            switch_related_action = is_switch_move or has_pivot_switch
            switch_trigger_messages: list[str] = []

            def _collect_switch_trigger_message(raw_message: Any) -> None:
                text = str(raw_message or "").strip()
                if not text:
                    return
                if text.startswith("->"):
                    text = text[2:].strip()
                if text and text not in switch_trigger_messages:
                    switch_trigger_messages.append(text)

            if switch_related_action:
                retained_move_effects: list[dict[str, Any]] = []
                for effect in move_effect_results_for_general:
                    if not isinstance(effect, dict):
                        continue
                    effect_type = str(effect.get("type", "")).strip().lower()
                    if effect_type == "ability_flavor":
                        _collect_switch_trigger_message(effect.get("message"))
                        continue
                    retained_move_effects.append(effect)
                move_effect_results_for_general = retained_move_effects

                retained_ability_results: list[dict[str, Any]] = []
                for ability_result in ability_trigger_results:
                    if not isinstance(ability_result, dict):
                        continue
                    trigger_type = str(ability_result.get("trigger_type", "")).strip().lower()
                    if trigger_type == "on_switch_in":
                        _collect_switch_trigger_message(ability_result.get("message"))
                        continue
                    retained_ability_results.append(ability_result)
                ability_trigger_results = retained_ability_results

            self._append_effect_messages(turn_log, move_effect_results_for_general, include_types={"aoe", "bypass_protection", "scaling_damage"})

            multihit_result = next(
                (
                    effect for effect in effect_results
                    if isinstance(effect, dict) and effect.get("type") == "multihit" and effect.get("triggered")
                ),
                None,
            )
            if multihit_result:
                try:
                    hit_total = int(multihit_result.get("count", 1) or 1)
                except (TypeError, ValueError):
                    hit_total = 1
                hit_total = max(1, hit_total)
                hit_label = "time" if hit_total == 1 else "times"
                turn_log.append(f"  -> {move_name} hit {hit_total} {hit_label}!")

            ko_targets: list[str] = []
            target_summaries = result.get("target_summaries")
            breakdown = result.get("breakdown") or {}

            is_damaging_move = bool(breakdown.get("is_damaging_move"))
            if not is_damaging_move:
                raw_power = action.get("move", {}).get("power", 0)
                try:
                    is_damaging_move = float(raw_power or 0) > 0
                except (TypeError, ValueError):
                    is_damaging_move = False

            if isinstance(target_summaries, list) and target_summaries:
                enemy_side = self.battle_state.opponent_active if actor_id == "player" else self.battle_state.player_active
                enemy_target_ids = {
                    character_combat_key(character)
                    for character in enemy_side
                    if isinstance(character, dict)
                }
                has_enemy_target = any(
                    isinstance(summary, dict)
                    and str(summary.get("target_id")) in enemy_target_ids
                    for summary in target_summaries
                )

                ko_targets = self._append_target_summaries(
                    turn_log,
                    target_summaries,
                    target_name_map,
                    move_name,
                    include_damage=is_damaging_move,
                    include_ko=False,
                    include_effectiveness=(is_damaging_move or has_enemy_target) and not has_non_damaging_conditional_ko,
                    per_pass_effect_messages=repeated_pass_messages if repeated_pass_messages else None,
                )
            else:
                if is_damaging_move and not result.get("deferred_damage"):
                    hit_count = int(result.get("hit_count", 0) or 0)
                    attempted_hits = int(result.get("attempted_hit_count", hit_count) or hit_count)
                    damage = int(result.get("damage", 0) or 0)

                    if attempted_hits > 1:
                        turn_log.append(f"  -> Hit {hit_count}/{attempted_hits} times for {damage} total damage.")
                    else:
                        turn_log.append(f"  -> Dealt {damage} damage.")

            has_retaliation_highlight = any(
                isinstance(effect, dict)
                and effect.get("type") == "retaliation_highlight"
                and effect.get("triggered")
                for effect in move_effect_results
            )

            if has_retaliation_highlight:
                for ko_target in ko_targets:
                    turn_log.append(f"  -> {ko_target} was KO'd!")
                ko_targets = []

            self._append_effect_messages(
                turn_log,
                move_effect_results_for_general,
                exclude_types={"aoe", "bypass_protection", "scaling_damage", "delayed", "multihit", "recoil"},
            )

            for ko_target in ko_targets:
                turn_log.append(f"  -> {ko_target} was KO'd!")

            self._append_effect_messages(turn_log, move_effect_results_for_general, include_types={"recoil"})

            for ability_result in ability_trigger_results:
                if not isinstance(ability_result, dict) or not ability_result.get("triggered"):
                    continue

                effect_payload = ability_result.get("effect_result")
                if isinstance(effect_payload, dict) and effect_payload.get("success") is False:
                    continue

                ability_message = str(ability_result.get("message", "")).strip()
                if not ability_message:
                    continue

                formatted_ability_message = self._format_log_message(ability_message)
                if formatted_ability_message and formatted_ability_message not in turn_log:
                    turn_log.append(formatted_ability_message)

            for switch_message in switch_trigger_messages:
                if switch_message not in turn_log:
                    turn_log.append(switch_message)

            if len(turn_log) == detail_start_index:
                move_target_tokens = self._extract_move_target_tokens(action.get("move", {}))
                if "allies" in move_target_tokens:
                    actor_character = action.get("character")
                    if isinstance(actor_character, dict):
                        if actor_character in self.battle_state.player_active:
                            actor_side = "player"
                        elif actor_character in self.battle_state.opponent_active:
                            actor_side = "opponent"
                        else:
                            actor_side = "player" if actor_id == "player" else "opponent"

                        ally_targets = self.battle_state.get_targets(["allies"], actor_character, actor_side)
                        if not ally_targets:
                            turn_log.append("  -> But it failed!")
                elif any(
                    isinstance(er, dict) and er.get("type") == "switch_ally" and not er.get("triggered")
                    for er in effect_results
                ):
                    turn_log.append("  -> But it failed!")
                elif any(
                    isinstance(er, dict)
                    and er.get("type") == "status"
                    and not er.get("triggered")
                    and any(
                        isinstance(sr, dict)
                        and not sr.get("success")
                        and "already has status" in str(sr.get("reason", "")).lower()
                        for sr in (er.get("results") or [])
                    )
                    for er in effect_results
                ):
                    turn_log.append("  -> But it failed!")

        for skipped in skipped_results:
            skipped_id = str(skipped.get("actor_id", ""))
            skipped_character = skipped.get("character")
            if isinstance(skipped_character, dict):
                skipped_name = str(skipped_character.get("name") or (player_name if skipped_id == "player" else cpu_name))
            else:
                skipped_name = player_name if skipped_id == "player" else cpu_name
            skipped_name_bold = f"**{skipped_name}**"
            skipped_reason = str(skipped.get("reason", "unable to act")).strip().lower()
            if skipped_reason == "flinch":
                turn_log.append(f"{skipped_name_bold} was **Flinched** and couldn't move!")
            elif skipped_reason == "truant":
                turn_log.append(f"{skipped_name_bold} is being **Truant**!")
            elif skipped_reason == "freeze":
                turn_log.append(f"{skipped_name_bold} is **Frozen** solid!")
            elif skipped_reason.startswith("cooldown"):
                continue
            elif "ko" in skipped_reason:
                continue
            else:
                turn_log.append(f"{skipped_name_bold} could not act ({skipped.get('reason', 'unable to act')}).")

        self._append_turn_level_messages(
            turn_log,
            turn_results,
            keys=("hazard_results", "delayed_effect_results", "revive_results", "status_turn_results"),
        )

        for line in turn_log:
            self.battle_view._append_battle_log(line)

    async def _confirm_attack(self, interaction: discord.Interaction):
        if not self._is_authorized_selection_user(interaction):
            await interaction.response.send_message("❌ This is not your selection!", ephemeral=True)
            return

        if self.action_selection_view is not None and self.action_selection_view._is_stale_for_current_turn():
            await self.action_selection_view._reject_stale_turn_interaction(interaction)
            return

        if not self.selected_move or not self.selected_target:
            await interaction.response.send_message("❌ Please select both a move and a target!", ephemeral=True)
            return

        if self._is_selected_move_corrupted():
            await interaction.response.defer(ephemeral=True)
            await self._reset_selection_for_fast_input(interaction)
            return

        if self.battle_state is not None and hasattr(self.battle_state, "is_move_available"):
            can_use_selected, selected_reason = self.battle_state.is_move_available(self.character, self.selected_move)
            if not can_use_selected:
                await interaction.response.send_message(
                    f"❌ That move is no longer available ({selected_reason or 'Unavailable'}).",
                    ephemeral=True,
                )
                return

        await interaction.response.defer(ephemeral=True)

        if self.action_selection_view:
            acting_character_id = character_combat_key(self.character)
            self.action_selection_view.selected_action_character_ids.add(acting_character_id)
            if acting_character_id in self.action_selection_view.selected_action_character_order:
                self.action_selection_view.selected_action_character_order.remove(acting_character_id)
            self.action_selection_view.selected_action_character_order.append(acting_character_id)

            self.action_selection_view.character_actions[acting_character_id] = {
                "character": self.character,
                "move": self.selected_move,
                "target": self.target_option_map.get(self.selected_target),
                "target_id": self.selected_target,
                "available_moves": list(self.usable_moves),
            }

            try:
                await interaction.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass

            embed = self.action_selection_view._build_action_embed()

            for item in self.action_selection_view.children:
                if isinstance(item, ActionCharacterSelect):
                    self.action_selection_view.remove_item(item)
                    break

            fresh_select = ActionCharacterSelect(
                self.action_selection_view.user_id,
                self.battle_view,
                self.action_selection_view.active_characters,
                self.action_selection_view,
            )
            self.action_selection_view.add_item(fresh_select)

            self.action_selection_view.attack_button.disabled = True
            has_bench = bool(self.battle_view.battle_state.player_bench)
            self.action_selection_view.switch_button.disabled = not has_bench
            self.action_selection_view._sync_ready_buttons()
            await self.action_selection_view._refresh_action_message(embed)
            return

        player_move = self.selected_move
        player_target = self.target_option_map.get(self.selected_target)
        if not isinstance(player_target, dict):
            await interaction.followup.send("❌ Invalid target selection.", ephemeral=True)
            return

        selected_role = self._resolve_target_role(player_target)
        target_tokens = self._extract_move_target_tokens(player_move)
        targets_enemies = "target" in target_tokens
        disallow_self = self._move_has_attack_tag(player_move) or targets_enemies
        
        if disallow_self and selected_role == "Self":
            await interaction.followup.send("❌ This move cannot target self.", ephemeral=True)
            return

        cpu_move = self.battle_view.cpu_selected_move
        cpu_target = self.battle_view.cpu_selected_target
        if cpu_move is None or not isinstance(cpu_target, dict):
            cpu_ready, cpu_error = await self.battle_view._ensure_cpu_action_selected()
            if not cpu_ready:
                await interaction.followup.send(cpu_error or "❌ No usable CPU moves available.", ephemeral=True)
                return
            cpu_move = self.battle_view.cpu_selected_move
            cpu_target = self.battle_view.cpu_selected_target
            if cpu_move is None or not isinstance(cpu_target, dict):
                await interaction.followup.send("❌ CPU action could not be prepared.", ephemeral=True)
                return

        actions = [
            {
                "character": self.character,
                "move": player_move,
                "target": player_target,
                "actor_id": "player",
                "target_id": self.selected_target,
                "available_moves": list(self.battle_view.player_moves),
            },
            {
                "character": self.opponent,
                "move": cpu_move,
                "target": cpu_target,
                "actor_id": "cpu",
                "target_id": character_combat_key(cpu_target) if isinstance(cpu_target, dict) else "cpu_target",
                "available_moves": list(self.battle_view.cpu_moves),
            },
        ]

        turn_results = await execute_battle_turn(actions, self.battle_state)
        self._append_turn_summary_from_results(turn_results)

        log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
        if log_embed:
            await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
        else:
            await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

        for msg in self.battle_view.ephemeral_messages:
            try:
                await msg.delete()
            except (discord.NotFound, discord.HTTPException):
                pass
        self.battle_view.ephemeral_messages.clear()

        outcome_resolved = await self.battle_view._apply_battle_outcome_if_resolved(turn_results)
        if outcome_resolved:
            return

        # Define a callback for continuing to the next turn after potential forced switches
        async def continue_turn():
            self.battle_view.player_action_selected = True
            acting_character_id = character_combat_key(self.character)
            self.battle_view.selected_action_character_ids.add(acting_character_id)

            log_embed, battle_embed, actions_embed = self.battle_view.create_battle_embeds(self.battle_view.battle_user)
            if log_embed:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self.battle_view)
            else:
                await self.battle_view.battle_message.edit(embeds=[battle_embed, actions_embed], view=self.battle_view)

            await self.battle_view._continue_to_next_turn()

        # Check if either player needs a forced switch
        ko_switches_pending = await self.battle_view._check_and_handle_ko_switches(continue_turn)
        if ko_switches_pending:
            return

        # Otherwise, continue normally
        await continue_turn()

    def create_selection_embed(self) -> discord.Embed:
        embed = discord.Embed(title="Attack Selection", color=discord.Color.magenta())

        if self.selection_state == "move":
            if self.usable_moves:
                embed.description = "Select a move to use in battle."
                moves_list = "\n".join([f"• {move['name']}" for move in self.usable_moves])
                embed.add_field(name="Available Moves", value=moves_list, inline=False)
            elif self.equipped_moves:
                if self.all_equipped_moves_disabled:
                    embed.description = "All equipped moves are currently disabled. Your turn will be skipped."
                else:
                    embed.description = "All equipped moves are on cooldown. Struggle is available."
                equipped_list = "\n".join([f"• {move['name']}" for move in self.equipped_moves])
                embed.add_field(name="Equipped Moves", value=equipped_list, inline=False)
            else:
                embed.description = "Select a move to use in battle."
                struggle_move = next((move for move in self.all_basic_moves if move["name"].lower() == "struggle"), None)
                if struggle_move:
                    embed.add_field(name="Available Moves", value=f"• {struggle_move['name']}\n*(No moves equipped)*", inline=False)
                else:
                    embed.add_field(name="Available Moves", value="No moves available", inline=False)
        else:
            move_name = self.selected_move.get("name", "Unknown") if self.selected_move else "Unknown"
            embed.description = f"Selected Move: **{move_name}**\nNow select a target."

            if self.selected_target:
                selected_target_data = self.target_option_map.get(self.selected_target, {})
                selected_option_display = str(getattr(self, "target_option_display_map", {}).get(self.selected_target, "")).strip()
                if selected_option_display:
                    target_display = selected_option_display
                elif isinstance(selected_target_data, dict):
                    target_name = selected_target_data.get("name", str(self.selected_target).upper())
                    owner_name = resolve_training_target_owner_name(
                        target=selected_target_data,
                        battle_state=self.battle_state,
                        training_battle_view=self.battle_view,
                    )
                    target_display = f"{target_name} ({owner_name})"
                else:
                    target_display = str(self.selected_target).upper()
                embed.add_field(name="\nTarget", value=target_display, inline=False)
                embed.set_footer(text="✅ Ready! Click Confirm to continue.")

        return embed


def _wrap_list_values_by_chars(values: list[str], max_chars: int = 44) -> str:
    """Wrap comma-separated values at item boundaries without splitting words."""
    cleaned_values = [str(value).strip() for value in values if str(value).strip()]
    if not cleaned_values:
        return ""

    wrapped_lines: list[str] = []
    current_line = ""

    for value in cleaned_values:
        candidate = value if not current_line else f"{current_line}, {value}"
        if current_line and len(candidate) > max_chars:
            wrapped_lines.append(current_line)
            current_line = value
        else:
            current_line = candidate

    if current_line:
        wrapped_lines.append(current_line)

    if len(wrapped_lines) > 1:
        wrapped_lines = [
            line if idx == len(wrapped_lines) - 1 else f"{line},"
            for idx, line in enumerate(wrapped_lines)
        ]

    return "\n".join(wrapped_lines)


def _format_training_stat_change_amount(amount: Any) -> str | None:
    try:
        amount_value = float(amount)
    except (TypeError, ValueError):
        return None

    if amount_value == 0:
        return None

    if abs(amount_value) <= 5.0:
        return f"{amount_value * 100:+g}%"
    return f"{amount_value:+g}"


def _format_training_stat_change_duration(turns_remaining: Any) -> str:
    try:
        turns_left = int(turns_remaining)
    except (TypeError, ValueError):
        return ""

    if turns_left < 0:
        return ""
    turns_left = max(1, turns_left)
    turn_label = "turn" if turns_left == 1 else "turns"
    return f"• {turns_left} {turn_label} left"


def _format_training_stat_change_line(
    stat: Any,
    amount: Any,
    slot_label: str,
    duration_suffix: str = "",
) -> str | None:
    display_amount = _format_training_stat_change_amount(amount)
    if not display_amount:
        return None

    stat_display = STAT_NAME_MAP.get(stat, str(stat).capitalize())
    line = f"{slot_label} - {stat_display}: {display_amount}"
    return f"{line} {duration_suffix}" if duration_suffix else line


def _build_training_stat_change_lines(character: dict) -> list[str]:
    active_buffs = character.get("active_buffs", [])
    if isinstance(active_buffs, list) and active_buffs:
        boost_lines: list[str] = []
        buff_index = 0
        for buff in active_buffs:
            if not isinstance(buff, dict):
                continue

            stat_changes = buff.get("stat_changes", {})
            if not isinstance(stat_changes, dict):
                continue

            counts_toward_cap = bool(buff.get("count_toward_buff_cap", True))
            if counts_toward_cap:
                buff_index += 1
                slot_label = f"{buff_index}/{MAX_ACTIVE_BUFFS}"
            else:
                slot_label = "Passive"

            duration_suffix = _format_training_stat_change_duration(buff.get("turns_remaining"))
            buff_type = buff.get("type", "")

            if buff_type == "omni_boost":
                amounts = [v for v in stat_changes.values() if v != 0]
                if not amounts:
                    continue
                display_amount = _format_training_stat_change_amount(amounts[0])
                if not display_amount:
                    continue
                line = f"{slot_label} - Omni Boost: {display_amount}"
                if duration_suffix:
                    line = f"{line} {duration_suffix}"
                boost_lines.append(line)
                continue

            unique_amounts = {v for v in stat_changes.values() if v != 0}
            if len(stat_changes) > 1 and len(unique_amounts) == 1:
                amount = next(iter(unique_amounts))
                display_amount = _format_training_stat_change_amount(amount)
                if not display_amount:
                    continue
                stat_labels = ", ".join(
                    STAT_NAME_MAP.get(stat, str(stat).capitalize())
                    for stat in sorted(stat_changes.keys())
                )
                line = f"{slot_label} - {stat_labels}: {display_amount}"
                if duration_suffix:
                    line = f"{line} {duration_suffix}"
                boost_lines.append(line)
            elif len(stat_changes) > 1:
                parts: list[str] = []
                for stat, amount in sorted(stat_changes.items()):
                    display_amount = _format_training_stat_change_amount(amount)
                    if not display_amount:
                        continue
                    stat_display = STAT_NAME_MAP.get(stat, str(stat).capitalize())
                    parts.append(f"{stat_display}: {display_amount}")
                if parts:
                    line = f"{slot_label} - {' • '.join(parts)}"
                    if duration_suffix:
                        line = f"{line} {duration_suffix}"
                    boost_lines.append(line)
            else:
                for stat, amount in sorted(stat_changes.items()):
                    line = _format_training_stat_change_line(stat, amount, slot_label, duration_suffix)
                    if line:
                        boost_lines.append(line)

        if boost_lines:
            return boost_lines

    stat_boosts = character.get("stat_boosts", {})
    if not isinstance(stat_boosts, dict):
        return []

    boost_lines: list[str] = []
    line_index = 0
    for stat, amount in sorted(stat_boosts.items()):
        line_index += 1
        line = _format_training_stat_change_line(stat, amount, f"{line_index}/{MAX_ACTIVE_BUFFS}")
        if line:
            boost_lines.append(line)
    return boost_lines


def _format_training_stats_move_line(character: dict, move: dict, battle_state: Any) -> str:
    move_state = battle_state.get_move_runtime_state(character, move)
    revealed = bool(move_state.get("revealed"))
    move_label = move.get("name", "Unknown") if revealed else "???"

    can_act, reason = can_character_act(character, battle_state)
    if not can_act:
        restriction_reason = reason or "Disabled"
        return f"• {move_label} (🟥 {restriction_reason})"

    if not revealed:
        return "• ???"

    remaining_cooldown = int(move_state.get("cooldown_remaining", 0) or 0)
    cooldown_max = int(move_state.get("cooldown_max", 0) or 0)
    disabled = bool(move_state.get("disabled"))
    last_used_turn = move_state.get("last_used_turn")
    current_turn = int(getattr(battle_state, "turn_count", 1) or 1)
    just_used = last_used_turn == (current_turn - 1) and remaining_cooldown >= cooldown_max > 0

    if disabled:
        reason = move_state.get("disabled_reason") or "Disabled"
        return f"• {move_label} (🟥 {reason})"

    if remaining_cooldown <= 0:
        return f"• {move_label} (🟩)"
    cooldown_emoji = "🟥" if just_used else "🟨"
    return f"• {move_label} ({cooldown_emoji} CD: {remaining_cooldown})"


def build_training_stats_embed(
    *,
    character: dict,
    slot_num: int,
    owner_user: Any,
    move_list: list,
    type_names: list,
    tag_names: list,
    ability_names: list,
    collection_entry: dict | None,
    is_player: bool,
    battle_state: Any,
) -> discord.Embed:
    """Build a stats embed for one active field character."""
    def _coerce_int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    active_status = character.get("active_status")
    status_prefix = ""
    if active_status:
        status_abbrev = STATUS_NAME_MAP.get(str(active_status).strip().lower(), str(active_status).upper()[:3])
        status_prefix = f"`{status_abbrev}` "

    star_display = ""
    if is_player and collection_entry:
        try:
            star_power = int(collection_entry.get("star_power", 0))
        except (TypeError, ValueError):
            star_power = 0
        if star_power > 0:
            star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)

    name = character.get("name", "Unknown")
    display_name = f"{status_prefix}{name}" if status_prefix else name
    title = " ".join(part for part in [display_name, star_display] if part)
    embed = discord.Embed(title=title, color=discord.Color.magenta())

    if tag_names:
        embed.add_field(name="Tags", value=_wrap_list_values_by_chars(tag_names), inline=False)
    if type_names:
        embed.add_field(name="Types", value=_wrap_list_values_by_chars(type_names), inline=False)

    if is_player and collection_entry and bool(character.get("has_item_slot", False)):
        held_item = collection_entry.get("held_item")
        if held_item:
            item_display = held_item.get("name", "Unknown Item") if isinstance(held_item, dict) else str(held_item)
            embed.add_field(name="Item", value=item_display, inline=True)

    if ability_names:
        embed.add_field(name="Ability", value=_wrap_list_values_by_chars(ability_names), inline=False)

    support_bonus_percent = 0
    if is_player:
        support_bonus_percent = max(0, int(character.get("support_bonus_percent", 0) or 0))
    if support_bonus_percent > 0:
        embed.add_field(name="Support Bonus", value=f"+{support_bonus_percent}%", inline=True)

    if move_list:
        move_lines = [_format_training_stats_move_line(character, move, battle_state) for move in move_list]
        embed.add_field(name="Moveset", value="\n".join(move_lines), inline=False)
    else:
        embed.add_field(name="Moveset", value="No moves equipped", inline=False)

    boost_lines = _build_training_stat_change_lines(character)
    if boost_lines:
        embed.add_field(name="Stat Changes", value="\n".join(boost_lines), inline=False)
    else:
        embed.add_field(name="Stat Changes", value="No active boosts", inline=False)

    stats_character = character
    if support_bonus_percent > 0 and not bool(character.get("_support_bonus_applied", False)):
        # Some battle flows keep support as metadata only; apply for stats display.
        stats_character = dict(character)
        for stat_key in ("hp", "initiative", "physical", "mental", "social", "manipulation", "adaptability"):
            base_value = _coerce_int(stats_character.get(stat_key))
            if base_value is None:
                continue
            boosted_value = max(1, int(round(base_value * (1 + (support_bonus_percent / 100.0)))))
            stats_character.setdefault(f"{stat_key}_without_support", base_value)
            stats_character[stat_key] = boosted_value

    try:
        active_stat_boosts = character.get("stat_boosts") or {}
        stats_table = construct_stat_table(stats_character, show_gain=False, round_scaling=True, stat_boosts=active_stat_boosts)
        embed.add_field(name="Current Stats", value=f"```prolog\n{stats_table}```", inline=False)
    except Exception:
        embed.add_field(name="Current Stats", value="Stats unavailable", inline=False)

    slot_label = f"Slot {slot_num}"
    if owner_user:
        embed.set_footer(text=f"{owner_user.display_name} · {slot_label}", icon_url=owner_user.display_avatar.url)
    else:
        embed.set_footer(text=f"CPU · {slot_label}")

    return embed


async def handle_training_field_callback(
    *,
    interaction: discord.Interaction,
    battle_state: Any,
    battle_user: discord.abc.User | None,
    opponent_owner_name: str = "CPU",
    opponent_owner_user: discord.abc.User | None = None,
    start_page: int = 0,
) -> None:
    """Render the training field panel with pagination."""
    await interaction.response.defer(ephemeral=True)

    owner_name = battle_user.display_name if battle_user is not None else "Player"
    embeds = [
        build_training_field_embed(
            battle_state=battle_state,
            side="player",
            owner_name=owner_name,
            owner_user=battle_user,
        ),
        build_training_field_embed(
            battle_state=battle_state,
            side="opponent",
            owner_name=opponent_owner_name,
            owner_user=opponent_owner_user,
        ),
    ]

    if not embeds:
        await interaction.followup.send("❌ No field data available.", ephemeral=True)
        return

    view = FieldPageView(embeds=embeds, user_id=interaction.user.id, user=cast(discord.User, interaction.user), start_page=start_page)
    await interaction.followup.send(embed=embeds[view.current_page], view=view, ephemeral=True)


async def handle_training_stats_callback(
    *,
    interaction: discord.Interaction,
    user_id: int,
    character: dict,
    battle_state: Any,
    battle_user: discord.abc.User | None,
    player_moves: list,
    cpu_moves: list,
    opponent_owner_user: discord.abc.User | None = None,
) -> None:
    """Render the training stats panel with pagination for active units."""
    await interaction.response.defer(ephemeral=True)

    collection_entry = None
    char_id_str = str(character.get("id", ""))
    if char_id_str:
        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_collection FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row and row[0]:
                collection = json.loads(row[0])
                collection_entry = collection.get(char_id_str)
        except Exception:
            pass
        finally:
            await conn.close()

    player_type_names: list = []
    player_tag_names: list = []
    player_ability_names: list = []
    char_int_id = character.get("id")
    if char_int_id:
        try:
            player_type_names = await gacha_db.get_character_types(int(char_int_id))
        except Exception:
            pass
        try:
            player_tag_names = await gacha_db.get_character_tags(int(char_int_id))
        except Exception:
            pass
        try:
            abilities = await gacha_db.get_character_ability(int(char_int_id))
            if abilities:
                for ability in abilities:
                    if isinstance(ability, dict):
                        ability_name = ability.get("name")
                    elif isinstance(ability, str):
                        ability_name = ability
                    else:
                        ability_name = None
                    if ability_name:
                        player_ability_names.append(ability_name)
        except Exception:
            pass

    embeds = []
    page_num = 0

    for active_char in battle_state.player_active:
        page_num += 1
        embeds.append(
            build_training_stats_embed(
                character=active_char,
                slot_num=page_num,
                owner_user=battle_user,
                move_list=list(player_moves),
                type_names=player_type_names,
                tag_names=player_tag_names,
                ability_names=player_ability_names,
                collection_entry=collection_entry,
                is_player=True,
                battle_state=battle_state,
            )
        )

    for slot_idx, active_char in enumerate(battle_state.opponent_active):
        page_num += 1
        embeds.append(
            build_training_stats_embed(
                character=active_char,
                slot_num=slot_idx + 1,
                owner_user=opponent_owner_user,
                move_list=cpu_moves,
                type_names=player_type_names,
                tag_names=player_tag_names,
                ability_names=player_ability_names,
                collection_entry=None,
                is_player=False,
                battle_state=battle_state,
            )
        )

    if not embeds:
        await interaction.followup.send("❌ No active characters found.", ephemeral=True)
        return

    view = StatsPageView(embeds=embeds, user_id=interaction.user.id)
    await interaction.followup.send(embed=embeds[0], view=view, ephemeral=True)


async def handle_training_logs_callback(
    *,
    interaction: discord.Interaction,
    training_battle_view: Any,
    battle_log_entries: list[str],
    battle_state: Any,
) -> None:
    """Render full training battle logs with pagination."""
    full_log_pages = build_training_turn_log_pages(battle_log_entries, max_turns_per_page=3)
    initial_flavor_lines = None
    if not battle_log_entries:
        initial_flavor_lines = collect_training_initial_flavor_lines(battle_state)

    log_embed = build_training_battle_log_embed(
        battle_log_entries=battle_log_entries,
        show_full_log=True,
        page_index=0,
        initial_flavor_lines=initial_flavor_lines,
    )
    if log_embed is None:
        log_embed = discord.Embed(
            title="📜 Battle Log (Full)",
            description="",
            color=discord.Color.magenta(),
        )

    pagination_view = FullBattleLogPaginationView(
        training_battle_view=training_battle_view,
        user_id=interaction.user.id,
        total_pages=len(full_log_pages),
        current_page=0,
    )
    await interaction.response.send_message(embed=log_embed, view=pagination_view, ephemeral=True)


class OneVOneBattleView(discord.ui.View):
    """Initial 1v1 PvP battle view scaffold used by /challenge."""

    def __init__(
        self,
        *,
        challenger_user_id: int,
        challengee_user_id: int,
        challenger_name: str,
        challengee_name: str,
        challenger_character: dict,
        challengee_character: dict,
        challenger_user: discord.abc.User | None = None,
        challengee_user: discord.abc.User | None = None,
        battle_label: str = "1v1",
        request_source: str = "standard",
    ):
        super().__init__(timeout=PVP_BATTLE_VIEW_TIMEOUT_SECONDS)
        self.challenger_user_id = challenger_user_id
        self.challengee_user_id = challengee_user_id
        self.challenger_name = challenger_name
        self.challengee_name = challengee_name
        self.challenger_character = challenger_character
        self.challengee_character = challengee_character
        self.challenger_user = challenger_user
        self.challengee_user = challengee_user
        self.battle_label = battle_label
        self.request_source = request_source
        self._one_v_one_seed: dict[str, Any] = {
            "challenger_user_id": challenger_user_id,
            "challengee_user_id": challengee_user_id,
            "challenger_name": challenger_name,
            "challengee_name": challengee_name,
            "challenger_character": copy.deepcopy(challenger_character),
            "challengee_character": copy.deepcopy(challengee_character),
            "challenger_user": challenger_user,
            "challengee_user": challengee_user,
            "battle_label": battle_label,
            "request_source": request_source,
        }
        self.turn = 1
        self.user_id = challenger_user_id
        self.character = self.challenger_character
        self.opponent = self.challengee_character
        self.player_moves: list[dict] = []
        self.cpu_moves: list[dict] = []
        self.all_basic_moves: list[dict] = []
        self.battle_state = BattleState(
            battle_format="single",
            player_active=[self.challenger_character],
            opponent_active=[self.challengee_character],
            player_bench=[],
            opponent_bench=[],
        )
        self.player_action_selected = False
        self.cpu_action_selected = False
        self.cpu_selected_move: dict | None = None
        self.cpu_selected_target: dict | None = None
        self.selected_action_character_ids: set[str] = set()
        self.selected_action_character_order: list[str] = []
        self.character_actions: dict[str, dict[str, Any]] = {}
        self.ephemeral_messages: list[discord.Message] = []
        self.action_selector_avatar_url: str | None = None
        self.battle_message: discord.Message | None = None
        self.battle_user: discord.abc.User | None = None
        challenger_lead_name = str(self.challenger_character.get("name") or "Lead").strip() or "Lead"
        challengee_lead_name = str(self.challengee_character.get("name") or "Lead").strip() or "Lead"
        self.battle_log_entries: list[str] = [
            format_switch_log_line(
                owner_name=challenger_name,
                switched_in_name=challenger_lead_name,
            ),
            format_switch_log_line(
                owner_name=challengee_name,
                switched_in_name=challengee_lead_name,
            ),
        ]
        self.pending_actions_by_user: dict[int, dict[str, dict[str, Any]]] = {
            self.challenger_user_id: {},
            self.challengee_user_id: {},
        }
        self.expected_actions_by_user: dict[int, int] = {
            self.challenger_user_id: 1,
            self.challengee_user_id: 1,
        }
        self.pending_messages_by_user: dict[int, discord.Message | None] = {
            self.challenger_user_id: None,
            self.challengee_user_id: None,
        }
        self.pending_turn_opening_logs: list[str] = []
        self.participant_interactions_by_user: dict[int, discord.Interaction | None] = {
            self.challenger_user_id: None,
            self.challengee_user_id: None,
        }
        self._forced_switch_pending_user_ids: set[int] = set()
        self.action_submission_lock = asyncio.Lock()
        self.battle_concluded = False
        self._timeout_resolution_active = False
        self._turn_selection_timeout_task: asyncio.Task | None = None
        self._turn_selection_timeout_token = 0
        self._initial_field_effects_applied = False
        self._initial_field_effects_lock = asyncio.Lock()
        self._add_buttons()

    def _resolve_turn_selection_timeout_seconds(self) -> int:
        battle_format = str(getattr(getattr(self, "battle_state", None), "battle_format", "single")).strip().lower()
        if battle_format == "double":
            return PVP_ACTION_PANEL_TIMEOUT_SECONDS_DOUBLES
        return PVP_ACTION_PANEL_TIMEOUT_SECONDS

    def _cancel_turn_selection_timeout(self) -> None:
        task = self._turn_selection_timeout_task
        self._turn_selection_timeout_task = None
        if task is not None and not task.done():
            task.cancel()

    def _start_or_reset_turn_selection_timeout(self) -> None:
        if self.battle_concluded:
            return

        self._cancel_turn_selection_timeout()
        self._turn_selection_timeout_token += 1
        timeout_token = self._turn_selection_timeout_token
        scheduled_turn = int(self.turn or 0)
        timeout_seconds = self._resolve_turn_selection_timeout_seconds()
        self._turn_selection_timeout_task = asyncio.create_task(
            self._run_turn_selection_timeout(
                scheduled_turn=scheduled_turn,
                timeout_token=timeout_token,
                timeout_seconds=timeout_seconds,
            )
        )

    async def _run_turn_selection_timeout(self, *, scheduled_turn: int, timeout_token: int, timeout_seconds: int) -> None:
        try:
            await asyncio.sleep(timeout_seconds)
        except asyncio.CancelledError:
            return

        if self.battle_concluded:
            return
        if timeout_token != self._turn_selection_timeout_token:
            return
        if int(self.turn or 0) != scheduled_turn:
            return
        if self._are_both_players_ready_for_turn():
            return

        await self._resolve_and_apply_timeout_outcome()

    @staticmethod
    def _resolve_participant_name(user_obj: discord.abc.User | None, fallback_name: str) -> str:
        if user_obj is not None and getattr(user_obj, "display_name", None):
            return str(user_obj.display_name)
        clean_name = str(fallback_name).strip()
        return clean_name if clean_name else "CPU"

    class _StateAdapter:
        """Minimal battle-state adapter for reusing training panel builders."""

        def __init__(self, player_character: dict, opponent_character: dict, *, turn_count: int):
            self.player_active = [player_character]
            self.opponent_active = [opponent_character]
            self.player_bench: list[dict] = []
            self.opponent_bench: list[dict] = []
            self.turn_count = turn_count
            self.battlefield = {
                "hazards": {"player": [], "opponent": []},
                "hazard_data": {"player": {}, "opponent": {}},
            }
            self.delayed_effects: list[dict] = []

        def get_move_runtime_state(self, character: dict, move: dict) -> dict[str, Any]:
            _ = (character, move)
            return {
                "revealed": False,
                "cooldown_remaining": 0,
                "cooldown_max": 0,
                "disabled": False,
                "disabled_reason": "",
                "last_used_turn": None,
            }

    @staticmethod
    def _coerce_move_dicts(raw_moves: Any) -> list[dict]:
        if not isinstance(raw_moves, list):
            return []
        normalized: list[dict] = []
        for index, move in enumerate(raw_moves, start=1):
            if isinstance(move, dict):
                normalized.append(move)
                continue
            normalized.append(
                {
                    "id": f"mv_{index}",
                    "name": str(move),
                    "type": "Unknown",
                }
            )
        return normalized

    def _resolve_viewer_state(self, viewer_user_id: int) -> tuple[int, dict, "OneVOneBattleView._StateAdapter", list[dict], list[dict]]:
        if viewer_user_id == self.challengee_user_id:
            player_user_id = self.challengee_user_id
            player_character = self.challengee_character
            opponent_character = self.challenger_character
        else:
            player_user_id = self.challenger_user_id
            player_character = self.challenger_character
            opponent_character = self.challengee_character

        player_moves = self._coerce_move_dicts(player_character.get("moves", []))
        opponent_moves = self._coerce_move_dicts(opponent_character.get("moves", []))
        battle_state = OneVOneBattleView._StateAdapter(
            player_character,
            opponent_character,
            turn_count=self.turn,
        )
        return player_user_id, player_character, battle_state, player_moves, opponent_moves

    async def _ensure_basic_moves_loaded(self) -> list[dict]:
        if self.all_basic_moves:
            return self.all_basic_moves
        try:
            basic_moves = await gacha_db.get_basic_moves()
            self.all_basic_moves = [move for move in (basic_moves or []) if isinstance(move, dict)]
        except Exception:
            self.all_basic_moves = []
        return self.all_basic_moves

    def _resolve_move_dict(self, move_ref: Any, move_by_id: dict[int, dict], move_by_name: dict[str, dict], *, fallback_id_prefix: str, index: int) -> dict:
        if isinstance(move_ref, dict):
            return move_ref

        resolved_move = None
        if isinstance(move_ref, int):
            resolved_move = move_by_id.get(move_ref)
        elif isinstance(move_ref, str):
            resolved_move = move_by_name.get(move_ref.strip().lower())

        if isinstance(resolved_move, dict):
            return resolved_move

        return {
            "id": f"{fallback_id_prefix}_{index}",
            "name": str(move_ref),
            "type": "Unknown",
            "type_id": 0,
            "power": 0,
            "accuracy": 100,
            "effects": "[]",
        }

    async def _resolve_character_moves(self, character: dict, *, fallback_id_prefix: str) -> list[dict]:
        raw_moves = character.get("moves", []) if isinstance(character, dict) else []
        if not isinstance(raw_moves, list):
            return []

        basic_moves = await self._ensure_basic_moves_loaded()
        move_by_id = {
            int(move["id"]): move
            for move in basic_moves
            if isinstance(move, dict) and move.get("id") is not None
        }
        move_by_name = {
            str(move.get("name", "")).strip().lower(): move
            for move in basic_moves
            if isinstance(move, dict) and move.get("name")
        }

        resolved: list[dict] = []
        for index, move_ref in enumerate(raw_moves, start=1):
            resolved.append(
                self._resolve_move_dict(
                    move_ref,
                    move_by_id,
                    move_by_name,
                    fallback_id_prefix=fallback_id_prefix,
                    index=index,
                )
            )
        return resolved

    async def _build_action_runtime_for_viewer(self, viewer_user_id: int) -> dict[str, Any]:
        challenger_live, challengee_live = self._get_live_side_characters()
        viewer_is_challengee = viewer_user_id == self.challengee_user_id
        if viewer_is_challengee:
            user_id = self.challengee_user_id
            character = challengee_live
            opponent = challenger_live
        else:
            user_id = self.challenger_user_id
            character = challenger_live
            opponent = challengee_live

        # Reuse the live runtime state so cooldown/disable availability is accurate.
        battle_state = self.battle_state

        player_moves = await self._resolve_character_moves(character, fallback_id_prefix="p_move")
        cpu_moves = await self._resolve_character_moves(opponent, fallback_id_prefix="o_move")
        return {
            "user_id": user_id,
            "character": character,
            "opponent": opponent,
            "battle_state": battle_state,
            "player_moves": player_moves,
            "cpu_moves": cpu_moves,
        }

    async def _ensure_cpu_action_selected(self) -> tuple[bool, str | None]:
        if not isinstance(self.opponent, dict):
            return False, "❌ Opponent is unavailable."

        available_cpu_moves = []
        for move in self.cpu_moves:
            try:
                can_use, _ = self.battle_state.is_move_available(self.opponent, move)
            except Exception:
                can_use = True
            if can_use:
                available_cpu_moves.append(move)

        if not available_cpu_moves:
            return False, "❌ Opponent has no usable moves right now."

        self.cpu_selected_move = available_cpu_moves[0]
        self.cpu_selected_target = self.character if isinstance(self.character, dict) else None
        self.cpu_action_selected = isinstance(self.cpu_selected_target, dict)
        return self.cpu_action_selected, None

    async def _persist_pvp_outcome_stats(self, outcome_payload: dict[str, Any]) -> None:
        await persist_pvp_outcome_stats_from_view(view=self, outcome_payload=outcome_payload)

        # Apply gauntlet points if this is a gauntlet battle
        if self.request_source == "gauntlet":
            winner_side = str(outcome_payload.get("winner_side", "")).strip().lower()
            
            if winner_side == "player":
                # Challenger (player) won
                winner_user_id = self.challenger_user_id
                loser_user_id = self.challengee_user_id
                # KOs dealt by winner (challenger) to opponent (challengee)
                winner_kos_dealt = len([char for char in self.battle_state.opponent_active + self.battle_state.opponent_bench if int(char.get("current_hp", 0)) <= 0])
                # KOs dealt by loser (challengee) to winner (challenger)
                loser_kos_dealt = len([char for char in self.battle_state.player_active + self.battle_state.player_bench if int(char.get("current_hp", 0)) <= 0])
                # Loser's team for faction lookup
                loser_team = self.battle_state.opponent_active + self.battle_state.opponent_bench
            elif winner_side == "opponent":
                # Challengee (opponent) won
                winner_user_id = self.challengee_user_id
                loser_user_id = self.challenger_user_id
                # KOs dealt by winner (challengee) to opponent (challenger)
                winner_kos_dealt = len([char for char in self.battle_state.player_active + self.battle_state.player_bench if int(char.get("current_hp", 0)) <= 0])
                # KOs dealt by loser (challenger) to winner (challengee)
                loser_kos_dealt = len([char for char in self.battle_state.opponent_active + self.battle_state.opponent_bench if int(char.get("current_hp", 0)) <= 0])
                # Loser's team for faction lookup
                loser_team = self.battle_state.player_active + self.battle_state.player_bench
            else:
                return

            try:
                await update_gauntlet_battle_stats(
                    winner_user_id=winner_user_id,
                    loser_user_id=loser_user_id,
                    winner_kos=winner_kos_dealt,
                    loser_kos=loser_kos_dealt,
                    winner_defeats=loser_kos_dealt,
                    loser_defeats=winner_kos_dealt,
                )

                winner_delta, loser_delta = await calculate_gauntlet_point_delta(
                    winner_user_id=winner_user_id,
                    loser_user_id=loser_user_id,
                    winner_kos_dealt=winner_kos_dealt,
                    loser_kos_dealt=loser_kos_dealt,
                    loser_team=loser_team,
                    battle_format=self.battle_label,
                )

                # Apply the point deltas
                if winner_delta > 0:
                    await add_gauntlet_points(winner_user_id, winner_delta)
                if loser_delta != 0:
                    await add_gauntlet_points(loser_user_id, loser_delta)
            except Exception as e:
                # Log error but don't fail the battle outcome
                print(f"Error applying gauntlet points: {e}")

    async def _apply_battle_outcome_if_resolved(self, turn_results: dict[str, Any]) -> bool:
        outcome_payload = resolve_training_battle_outcome_payload(
            turn_results=turn_results,
            current_turn=self.turn,
            battle_log_entries=self.battle_log_entries,
            challenger_name=self.challenger_name,
            challenged_name=self.challengee_name,
        )
        if not isinstance(outcome_payload, dict):
            return False

        winner_name = str(outcome_payload.get("winner_name", self.challenger_name))
        loser_name = str(outcome_payload.get("loser_name", self.challengee_name))
        for line in outcome_payload.get("lines_to_append", []):
            self._append_battle_log(str(line))

        try:
            await self._persist_pvp_outcome_stats(outcome_payload)
        except Exception as exc:
            # Persist failures should not block end-of-battle UX.
            print(f"Error persisting PvP outcome stats: {exc}")

        battle_message = self._resolve_battle_message_for_updates()
        if battle_message is not None:
            self._set_all_battle_buttons_disabled(True)

            render_user = self.battle_user or self.challenger_user or self.challengee_user
            log_embed, battle_embed, actions_embed = self.create_battle_embeds(render_user)
            self._set_all_battle_buttons_disabled(True)
            await battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
            await asyncio.sleep(3 if self._timeout_resolution_active else 5)

            initial_rematch_ready = {
                self.challenger_user_id: False,
                self.challengee_user_id: False,
            }
            end_embed = self._build_battle_end_embed(
                winner_name,
                loser_name,
                rematch_ready=initial_rematch_ready,
            )
            end_view = OneVOneBattleEndView(
                battle_view=self,
                winner_name=winner_name,
                loser_name=loser_name,
                build_seed_fallback_battle_view_cb=self._build_seed_fallback_battle_view,
                is_tie=False,
            )
            end_view.rematch_ready = dict(initial_rematch_ready)
            await battle_message.edit(embed=end_embed, view=end_view)

        self._cancel_turn_selection_timeout()
        self.battle_concluded = True
        self.stop()
        return True

    def _build_battle_end_embed(
        self,
        winner_name: str,
        loser_name: str,
        rematch_ready: dict[int, bool] | None = None,
        *,
        is_tie: bool = False,
        tie_reason: str | None = None,
    ) -> discord.Embed:
        if is_tie:
            embed = discord.Embed(
                title="Battle Complete",
                color=discord.Color.magenta(),
            )
            sections: list[str] = ["**Results:**\n**Winner** - Tie\n**Loser** - Tie"]
            if tie_reason:
                sections.append(f"**Reason** - {tie_reason}")
            embed.description = "\n\n".join(sections)
            embed.set_footer(text="Choose what to do next.")
        else:
            embed = build_training_battle_end_embed(
                winner_name=winner_name,
                loser_name=loser_name,
                selected_stat="hp",
                battle_mode="pvp",
                rematch_ready=None,
                training_result=None,
                player_won=False,
                character_name=None,
            )

        if rematch_ready is not None:
            rematch_text = "**Rematch?**\n"
            rematch_text += f"{self.challenger_name} - {'✅' if bool(rematch_ready.get(self.challenger_user_id, False)) else '❌'}\n"
            rematch_text += f"{self.challengee_name} - {'✅' if bool(rematch_ready.get(self.challengee_user_id, False)) else '❌'}"

            existing_desc = str(embed.description or "").strip()
            embed.description = f"{existing_desc}\n\n{rematch_text}" if existing_desc else rematch_text

        return embed

    def _get_side_roster(self, side: str) -> list[dict[str, Any]]:
        normalized_side = str(side).strip().lower()
        if isinstance(getattr(self, "battle_state", None), BattleState):
            if normalized_side == "opponent":
                return [
                    character
                    for character in [*self.battle_state.opponent_active, *self.battle_state.opponent_bench]
                    if isinstance(character, dict)
                ]
            return [
                character
                for character in [*self.battle_state.player_active, *self.battle_state.player_bench]
                if isinstance(character, dict)
            ]

        if normalized_side == "opponent":
            return [self.challengee_character] if isinstance(self.challengee_character, dict) else []
        return [self.challenger_character] if isinstance(self.challenger_character, dict) else []

    @staticmethod
    def _count_living_characters(roster: list[dict[str, Any]]) -> int:
        living_count = 0
        for character in roster:
            if not isinstance(character, dict):
                continue
            hp = int(character.get("hp", 0) or 0)
            if hp > 0 and not bool(character.get("ko", False)):
                living_count += 1
        return living_count

    def _resolve_timeout_outcome(self) -> tuple[str, str | None, str | None, str]:
        challenger_ready = self._is_player_ready_for_turn(self.challenger_user_id)
        challengee_ready = self._is_player_ready_for_turn(self.challengee_user_id)

        if challenger_ready != challengee_ready:
            if challenger_ready:
                return (
                    "win",
                    "player",
                    "opponent",
                    f"{self.challenger_name} submitted actions while {self.challengee_name} did not.",
                )
            return (
                "win",
                "opponent",
                "player",
                f"{self.challengee_name} submitted actions while {self.challenger_name} did not.",
            )

        player_alive_count = self._count_living_characters(self._get_side_roster("player"))
        opponent_alive_count = self._count_living_characters(self._get_side_roster("opponent"))

        if player_alive_count > opponent_alive_count:
            return (
                "win",
                "player",
                "opponent",
                f"{self.challenger_name} had more remaining characters ({player_alive_count} vs {opponent_alive_count}).",
            )
        if opponent_alive_count > player_alive_count:
            return (
                "win",
                "opponent",
                "player",
                f"{self.challengee_name} had more remaining characters ({opponent_alive_count} vs {player_alive_count}).",
            )

        return (
            "tie",
            None,
            None,
            f"Both players had equal remaining characters ({player_alive_count} vs {opponent_alive_count}).",
        )

    def _build_timeout_over_log_line(self, *, challenger_ready: bool, challengee_ready: bool) -> str:
        if challenger_ready and not challengee_ready:
            timed_out_display = self.challengee_name
        elif challengee_ready and not challenger_ready:
            timed_out_display = self.challenger_name
        else:
            timed_out_display = "Everyone"

        return f"**⏲️ Battle Over!** {timed_out_display} ran out of time!"

    async def _apply_timeout_tie_outcome(self, reason: str) -> None:
        battle_message = self._resolve_battle_message_for_updates()
        if battle_message is not None:
            self._set_all_battle_buttons_disabled(True)

            render_user = self.battle_user or self.challenger_user or self.challengee_user
            log_embed, battle_embed, actions_embed = self.create_battle_embeds(render_user)
            self._set_all_battle_buttons_disabled(True)
            await battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
            await asyncio.sleep(3)

            initial_rematch_ready = {
                self.challenger_user_id: False,
                self.challengee_user_id: False,
            }
            end_embed = self._build_battle_end_embed(
                self.challenger_name,
                self.challengee_name,
                rematch_ready=initial_rematch_ready,
                is_tie=True,
                tie_reason=reason,
            )
            end_view = OneVOneBattleEndView(
                battle_view=self,
                winner_name=self.challenger_name,
                loser_name=self.challengee_name,
                build_seed_fallback_battle_view_cb=self._build_seed_fallback_battle_view,
                is_tie=True,
                tie_reason=reason,
            )
            end_view.rematch_ready = dict(initial_rematch_ready)
            await battle_message.edit(embed=end_embed, view=end_view)

        self._cancel_turn_selection_timeout()
        self.battle_concluded = True
        self.stop()

    async def _resolve_and_apply_timeout_outcome(self) -> None:
        async with self.action_submission_lock:
            if self.battle_concluded:
                return

            self._timeout_resolution_active = True
            try:
                challenger_ready = self._is_player_ready_for_turn(self.challenger_user_id)
                challengee_ready = self._is_player_ready_for_turn(self.challengee_user_id)
                decision, winner_side, loser_side, reason = self._resolve_timeout_outcome()

                self._append_battle_log(
                    self._build_timeout_over_log_line(
                        challenger_ready=challenger_ready,
                        challengee_ready=challengee_ready,
                    )
                )

                if decision == "tie" or winner_side is None or loser_side is None:
                    await self._apply_timeout_tie_outcome(reason)
                    return

                turn_results = {
                    "battle_outcome_pre_revive": {
                        "winner_id": self.challenger_user_id if winner_side == "player" else self.challengee_user_id,
                        "loser_id": self.challengee_user_id if winner_side == "player" else self.challenger_user_id,
                        "winner_side": winner_side,
                        "loser_side": loser_side,
                    }
                }
                await self._apply_battle_outcome_if_resolved(turn_results)
            finally:
                self._timeout_resolution_active = False

    async def on_timeout(self) -> None:
        """Resolve PvP battles on timeout across all formats (1v1/singles/doubles/gauntlet)."""
        await self._resolve_and_apply_timeout_outcome()

    def _build_seed_fallback_battle_view(self) -> "OneVOneBattleView":
        seed = self._one_v_one_seed
        return OneVOneBattleView(
            challenger_user_id=seed["challenger_user_id"],
            challengee_user_id=seed["challengee_user_id"],
            challenger_name=seed["challenger_name"],
            challengee_name=seed["challengee_name"],
            challenger_character=copy.deepcopy(seed["challenger_character"]),
            challengee_character=copy.deepcopy(seed["challengee_character"]),
            challenger_user=seed.get("challenger_user"),
            challengee_user=seed.get("challengee_user"),
            battle_label=seed.get("battle_label", "1v1"),
            request_source=seed.get("request_source", "standard"),
        )

    def _build_action_selection_embed(
        self,
        active_characters: list[dict],
        editing_char_id: str | None = None,
        actor_avatar_url: str | None = None,
    ) -> discord.Embed:
        _ = editing_char_id
        thumbnail_url = actor_avatar_url or self.action_selector_avatar_url
        return build_training_action_selection_embed(
            active_characters=active_characters,
            selected_action_character_ids=self.selected_action_character_ids,
            character_actions=self.character_actions,
            actor_avatar_url=thumbnail_url,
        )

    def _resolve_battle_header_label(self) -> str:
        if str(getattr(self, "request_source", "")).strip().lower() == "gauntlet":
            return "Gauntlet"
        return str(self.battle_label)

    def _resolve_viewer_users(self, viewer_user_id: int) -> tuple[discord.abc.User | None, str, discord.abc.User | None]:
        if viewer_user_id == self.challengee_user_id:
            return self.challengee_user, self._resolve_participant_name(self.challenger_user, self.challenger_name), self.challenger_user
        return self.challenger_user, self._resolve_participant_name(self.challengee_user, self.challengee_name), self.challengee_user

    def _build_one_v_one_adapter_state(self) -> "OneVOneBattleView._StateAdapter":
        """Build canonical 1v1 side ordering (challenger -> challengee)."""
        return OneVOneBattleView._StateAdapter(
            self.challenger_character,
            self.challengee_character,
            turn_count=self.turn,
        )

    def _get_live_side_characters(self) -> tuple[dict, dict]:
        """Return live active characters from the current 1v1 battle state in canonical side order."""
        player_live = None
        opponent_live = None

        if isinstance(getattr(self, "battle_state", None), BattleState):
            if getattr(self.battle_state, "player_active", None):
                first_player = self.battle_state.player_active[0]
                if isinstance(first_player, dict):
                    player_live = first_player
            if getattr(self.battle_state, "opponent_active", None):
                first_opponent = self.battle_state.opponent_active[0]
                if isinstance(first_opponent, dict):
                    opponent_live = first_opponent

        return (
            player_live if isinstance(player_live, dict) else self.challenger_character,
            opponent_live if isinstance(opponent_live, dict) else self.challengee_character,
        )

    async def _resolve_display_moves_for_character(self, character: dict, *, fallback_id_prefix: str) -> list[dict]:
        """Resolve a character's current move payload into move dicts for stat panel rendering."""
        raw_moves = character.get("moves", []) if isinstance(character, dict) else []
        if not isinstance(raw_moves, list):
            return []

        try:
            character_id = int(character.get("id", 0) or 0)
        except (TypeError, ValueError):
            character_id = 0

        basic_moves = await self._ensure_basic_moves_loaded()
        unique_moves: list[dict] = []
        if character_id > 0:
            try:
                unique_moves_raw = await gacha_db.get_character_specific_moves(character_id)
                unique_moves = [move for move in (unique_moves_raw or []) if isinstance(move, dict)]
            except Exception:
                unique_moves = []

        move_by_id: dict[int, dict] = {}
        for move in [*unique_moves, *basic_moves]:
            if not isinstance(move, dict):
                continue
            move_id = move.get("id")
            if isinstance(move_id, int):
                move_int_id = move_id
            elif isinstance(move_id, str) and move_id.strip().isdigit():
                move_int_id = int(move_id.strip())
            else:
                continue
            move_by_id[move_int_id] = move

        move_by_name = {
            str(move.get("name", "")).strip().lower(): move
            for move in [*unique_moves, *basic_moves]
            if isinstance(move, dict) and move.get("name")
        }

        resolved: list[dict] = []
        for index, move_ref in enumerate(raw_moves, start=1):
            resolved.append(
                self._resolve_move_dict(
                    move_ref,
                    move_by_id,
                    move_by_name,
                    fallback_id_prefix=fallback_id_prefix,
                    index=index,
                )
            )
        return resolved

    async def _fetch_collection_entry(self, user_id: int, character_id: int | None) -> dict[str, Any] | None:
        if character_id is None:
            return None

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_collection FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()

            if not row or not row[0]:
                return None

            collection = json.loads(row[0])
            if not isinstance(collection, dict):
                return None
            entry = collection.get(str(character_id))
            return entry if isinstance(entry, dict) else None
        except Exception:
            return None
        finally:
            await conn.close()

    async def _fetch_character_metadata(self, character_id: int | None) -> tuple[list[str], list[str], list[str]]:
        if character_id is None:
            return [], [], []

        type_names: list[str] = []
        tag_names: list[str] = []
        ability_names: list[str] = []

        try:
            type_names = [str(name) for name in (await gacha_db.get_character_types(character_id) or []) if name]
        except Exception:
            pass

        try:
            tag_names = [str(name) for name in (await gacha_db.get_character_tags(character_id) or []) if name]
        except Exception:
            pass

        try:
            abilities = await gacha_db.get_character_ability(character_id)
            for ability in abilities or []:
                if isinstance(ability, dict):
                    ability_name = ability.get("name")
                elif isinstance(ability, str):
                    ability_name = ability
                else:
                    ability_name = None
                if ability_name:
                    ability_names.append(str(ability_name))
        except Exception:
            pass

        return type_names, tag_names, ability_names

    async def _build_one_v_one_stats_embeds(self) -> list[discord.Embed]:
        challenger_live, challengee_live = self._get_live_side_characters()
        battle_state = self.battle_state if isinstance(self.battle_state, BattleState) else self._build_one_v_one_adapter_state()

        challenger_character_id: int | None
        challenger_id_raw = challenger_live.get("id")
        if isinstance(challenger_id_raw, int):
            challenger_character_id = challenger_id_raw
        elif isinstance(challenger_id_raw, str) and challenger_id_raw.strip().isdigit():
            challenger_character_id = int(challenger_id_raw.strip())
        else:
            challenger_character_id = None

        challengee_character_id: int | None
        challengee_id_raw = challengee_live.get("id")
        if isinstance(challengee_id_raw, int):
            challengee_character_id = challengee_id_raw
        elif isinstance(challengee_id_raw, str) and challengee_id_raw.strip().isdigit():
            challengee_character_id = int(challengee_id_raw.strip())
        else:
            challengee_character_id = None

        challenger_types, challenger_tags, challenger_abilities = await self._fetch_character_metadata(challenger_character_id)
        challengee_types, challengee_tags, challengee_abilities = await self._fetch_character_metadata(challengee_character_id)

        challenger_collection = await self._fetch_collection_entry(self.challenger_user_id, challenger_character_id)
        challengee_collection = await self._fetch_collection_entry(self.challengee_user_id, challengee_character_id)

        challenger_moves = await self._resolve_display_moves_for_character(challenger_live, fallback_id_prefix="stats_p")
        challengee_moves = await self._resolve_display_moves_for_character(challengee_live, fallback_id_prefix="stats_o")

        return [
            build_training_stats_embed(
            character=challenger_live,
                slot_num=1,
                owner_user=self.challenger_user,
                move_list=challenger_moves,
                type_names=challenger_types,
                tag_names=challenger_tags,
                ability_names=challenger_abilities,
                collection_entry=challenger_collection,
                is_player=True,
                battle_state=battle_state,
            ),
            build_training_stats_embed(
                character=challengee_live,
                slot_num=1,
                owner_user=self.challengee_user,
                move_list=challengee_moves,
                type_names=challengee_types,
                tag_names=challengee_tags,
                ability_names=challengee_abilities,
                collection_entry=challengee_collection,
                is_player=True,
                battle_state=battle_state,
            ),
        ]

    def _append_battle_log(self, line: str) -> None:
        """Append a non-empty line to the 1v1 battle log."""
        if line is None:
            return
        text = str(line).strip()
        if text.lower() == "none":
            return
        if text:
            self.battle_log_entries.append(text)

    def queue_next_turn_opening_log(self, line: str) -> None:
        """Queue a line to show under the next turn header before actions."""
        if line is None:
            return
        text = str(line).strip()
        if text.lower() == "none":
            return
        if text.startswith("->"):
            text = text[2:].strip()
        if text:
            self.pending_turn_opening_logs.append(text)

    def _append_pending_next_turn_opening_logs(self) -> None:
        """Flush queued opening lines for the current turn."""
        if not self.pending_turn_opening_logs:
            return
        self._append_battle_log(f"**Turn {self.turn}**")

        switch_lines: list[str] = []
        other_lines: list[str] = []
        for line in self.pending_turn_opening_logs:
            if re.search(r"\bswitched out\b|\bsent out\b", str(line), flags=re.IGNORECASE):
                switch_lines.append(line)
            else:
                other_lines.append(line)

        for line in [*switch_lines, *other_lines]:
            self._append_battle_log(line)
        self.pending_turn_opening_logs.clear()

    async def _ensure_initial_field_effects(self) -> None:
        """Apply switch-in and on-field effects once before turn 1 actions."""
        if self._initial_field_effects_applied:
            return

        async with self._initial_field_effects_lock:
            if self._initial_field_effects_applied:
                return
            if not isinstance(getattr(self, "battle_state", None), BattleState):
                return

            active_chars = [
                *getattr(self.battle_state, "player_active", []),
                *getattr(self.battle_state, "opponent_active", []),
            ]

            for character in active_chars:
                if isinstance(character, dict):
                    self.battle_state.set_just_switched_in(character)

            startup_results: list[dict[str, Any]] = []
            for character in active_chars:
                if isinstance(character, dict):
                    startup_results.extend(await call_switch_in_triggers(character, self.battle_state))

            startup_results.extend(await call_field_triggers(self.battle_state))

            for character in active_chars:
                if isinstance(character, dict):
                    startup_results.extend(await call_hp_requirement_triggers(character, self.battle_state))

            self.battle_state.clear_just_switched_in()

            for entry in startup_results:
                if not isinstance(entry, dict):
                    continue
                message = str(entry.get("message", "")).strip()
                if message:
                    self._append_battle_log(message)

            self._initial_field_effects_applied = True

    def _is_player_ready_for_turn(self, user_id: int) -> bool:
        expected = max(1, int(self.expected_actions_by_user.get(user_id, 1) or 1))
        pending = self.pending_actions_by_user.get(user_id, {})
        return isinstance(pending, dict) and len(pending) >= expected

    def _are_both_players_ready_for_turn(self) -> bool:
        return self._is_player_ready_for_turn(self.challenger_user_id) and self._is_player_ready_for_turn(self.challengee_user_id)

    def _set_player_pending_actions(self, user_id: int, expected_actions: int, actions: dict[str, dict[str, Any]]) -> None:
        self.expected_actions_by_user[user_id] = max(1, int(expected_actions or 1))
        self.pending_actions_by_user[user_id] = dict(actions)

    def _reset_pending_actions(self) -> None:
        self.pending_actions_by_user[self.challenger_user_id] = {}
        self.pending_actions_by_user[self.challengee_user_id] = {}
        self.expected_actions_by_user[self.challenger_user_id] = 1
        self.expected_actions_by_user[self.challengee_user_id] = 1

    def _build_pending_turn_actions(self) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []

        for user_id in (self.challenger_user_id, self.challengee_user_id):
            user_actions = self.pending_actions_by_user.get(user_id, {})
            if not isinstance(user_actions, dict):
                continue

            actor_id = "player" if user_id == self.challenger_user_id else "cpu"
            for action_data in user_actions.values():
                if not isinstance(action_data, dict):
                    continue
                character = action_data.get("character")
                move = action_data.get("move")
                target = action_data.get("target")
                if not (isinstance(character, dict) and isinstance(move, dict) and isinstance(target, dict)):
                    continue

                actions.append(
                    {
                        "character": character,
                        "move": move,
                        "target": target,
                        "actor_id": actor_id,
                        "target_id": action_data.get("target_id") or character_combat_key(target),
                        "available_moves": list(action_data.get("available_moves", [])),
                        "action_type": action_data.get("action_type"),
                        "switch_target": action_data.get("switch_target"),
                        "switch_target_id": action_data.get("switch_target_id") or action_data.get("target_id"),
                        "owner_name": self.challenger_name if actor_id == "player" else self.challengee_name,
                    }
                )

        return actions

    async def send_logs_to_user(self, interaction: discord.Interaction) -> None:
        """Send current battle logs as a txt file through DM."""
        log_text = build_training_export_log_text(
            battle_format=self.battle_label,
            challenger_name=self.challenger_name,
            challenged_name=self.challengee_name,
            battle_log_entries=self.battle_log_entries,
        )
        await send_battle_logs_to_user(interaction, log_text)

    def _add_buttons(self) -> None:
        act_button = discord.ui.Button(label="Act", style=discord.ButtonStyle.success, row=0)
        act_button.callback = self._act_callback
        self.add_item(act_button)

        forfeit_button = discord.ui.Button(label="Forfeit", style=discord.ButtonStyle.danger, row=0)
        forfeit_button.callback = self._forfeit_callback
        self.add_item(forfeit_button)

        stats_button = discord.ui.Button(label="View Stats", style=discord.ButtonStyle.secondary, row=1)
        stats_button.callback = self._stats_callback
        self.add_item(stats_button)

        field_button = discord.ui.Button(label="View Field", style=discord.ButtonStyle.secondary, row=1)
        field_button.callback = self._field_callback
        self.add_item(field_button)

        logs_button = discord.ui.Button(label="View Logs", style=discord.ButtonStyle.secondary, row=1)
        logs_button.callback = self._logs_callback
        self.add_item(logs_button)



    def create_battle_embeds(self, user: discord.abc.User | None = None) -> tuple[discord.Embed, discord.Embed, discord.Embed]:
        _ = user
        adapter_state = OneVOneBattleView._StateAdapter(
            self.challenger_character,
            self.challengee_character,
            turn_count=self.turn,
        )
        log_embed = build_training_battle_log_embed(
            battle_log_entries=self.battle_log_entries,
            show_full_log=False,
            initial_flavor_lines=collect_training_initial_flavor_lines(adapter_state) if not self.battle_log_entries else None,
        )
        if log_embed is None:
            log_embed = discord.Embed(
                title="📜 Battle Log",
                description="Waiting for actions...",
                color=discord.Color.magenta(),
            )

        battle_embed = discord.Embed(
            title=f"⚔️ {self.challenger_name} vs {self.challengee_name} • {self._resolve_battle_header_label()}",
            color=discord.Color.magenta(),
        )
        challenger_side_name = self._resolve_participant_name(self.challenger_user, self.challenger_name)
        challengee_side_name = self._resolve_participant_name(self.challengee_user, self.challengee_name)
        battle_embed.add_field(
            name=f"**{challenger_side_name}**",
            value=format_battle_character_list([self.challenger_character]),
            inline=True,
        )
        battle_embed.add_field(
            name=f"**{challengee_side_name}**",
            value=format_battle_character_list([self.challengee_character]),
            inline=True,
        )
        battle_embed.set_footer(text=f"Turn {self.turn}")

        challenger_side_name = self._resolve_participant_name(self.challenger_user, self.challenger_name)
        challengee_side_name = self._resolve_participant_name(self.challengee_user, self.challengee_name)
        challenger_ready = self._is_player_ready_for_turn(self.challenger_user_id)
        challengee_ready = self._is_player_ready_for_turn(self.challengee_user_id)
        actions_embed = build_training_selection_progress_embed(
            challenger_side_name,
            challengee_side_name,
            challenger_ready,
            challengee_ready,
        )
        self._set_act_button_disabled(challenger_ready and challengee_ready)
        if challenger_ready and challengee_ready:
            actions_embed.description = "✅ All players are ready."
        actions_embed.set_footer(text="Select one of the actions below to proceed.")

        return log_embed, battle_embed, actions_embed

    def _set_act_button_disabled(self, disabled: bool) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button) and str(item.label) == "Act":
                item.disabled = bool(disabled)
                break

    def _set_all_battle_buttons_disabled(self, disabled: bool = True) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = bool(disabled)

    def _resolve_battle_message_for_updates(self) -> discord.Message | None:
        if isinstance(self.battle_message, discord.Message):
            return self.battle_message

        for interaction in self.participant_interactions_by_user.values():
            if not isinstance(interaction, discord.Interaction):
                continue
            message = getattr(interaction, "message", None)
            if isinstance(message, discord.Message):
                self.battle_message = message
                return message

        return None

    async def _guard_participant(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in {self.challenger_user_id, self.challengee_user_id}:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return False
        self._remember_participant_interaction(interaction)
        return True

    def _remember_participant_interaction(self, interaction: discord.Interaction) -> None:
        user_id = int(getattr(interaction.user, "id", 0) or 0)
        if user_id in self.participant_interactions_by_user:
            self.participant_interactions_by_user[user_id] = interaction

    async def _send_forced_switch_prompt(
        self,
        *,
        user_id: int,
        user: discord.abc.User,
        embed: discord.Embed,
        view: discord.ui.View,
    ) -> bool:
        interaction = self.participant_interactions_by_user.get(user_id)
        if interaction is not None:
            try:
                await interaction.followup.send(embed=embed, view=view, ephemeral=True)
                return True
            except (discord.NotFound, discord.HTTPException):
                pass

        try:
            await user.send(embed=embed, view=view)
            return True
        except (discord.Forbidden, discord.HTTPException):
            pass

        channel = getattr(self.battle_message, "channel", None)
        if channel is not None:
            try:
                await channel.send(
                    content=f"{user.mention} choose a replacement to continue.",
                    embed=embed,
                    view=view,
                )
                return True
            except (discord.Forbidden, discord.HTTPException):
                pass

        return False

    async def _check_and_handle_ko_switches(self, continue_callback: Callable[[], Awaitable[None]]) -> bool:
        """
        Prompt forced switches for KO'd active slots that can be replaced from bench.
        In doubles, this runs iteratively so each side can resolve multiple KO slots.
        """
        if self._forced_switch_pending_user_ids:
            return True

        def _is_alive(character: Any) -> bool:
            return isinstance(character, dict) and int(character.get("hp", 0) or 0) > 0 and not bool(character.get("ko", False))

        def _side_has_any_alive(active_chars: list[Any], bench_chars: list[Any]) -> bool:
            return any(_is_alive(character) for character in [*active_chars, *bench_chars])

        if not _side_has_any_alive(self.battle_state.player_active, self.battle_state.player_bench):
            forfeit_outcome = {
                "winner_id": self.challengee_user_id,
                "loser_id": self.challenger_user_id,
                "winner_side": "opponent",
                "loser_side": "player",
                "is_forfeit": False,
                "no_remaining_characters": True,
            }
            turn_results = {"battle_outcome_pre_revive": forfeit_outcome}
            await self._apply_battle_outcome_if_resolved(turn_results)
            return True

        if not _side_has_any_alive(self.battle_state.opponent_active, self.battle_state.opponent_bench):
            forfeit_outcome = {
                "winner_id": self.challenger_user_id,
                "loser_id": self.challengee_user_id,
                "winner_side": "player",
                "loser_side": "opponent",
                "is_forfeit": False,
                "no_remaining_characters": True,
            }
            turn_results = {"battle_outcome_pre_revive": forfeit_outcome}
            await self._apply_battle_outcome_if_resolved(turn_results)
            return True

        ko_switches_needed: dict[int, tuple[dict, list[dict]]] = {}

        player_ko_actives = [
            character
            for character in self.battle_state.player_active
            if isinstance(character, dict) and (int(character.get("hp", 0) or 0) <= 0 or bool(character.get("ko", False)))
        ]
        if player_ko_actives:
            player_bench_options = [character for character in self.battle_state.player_bench if _is_alive(character)]
            if player_bench_options:
                ko_switches_needed[self.challenger_user_id] = (player_ko_actives[0], player_bench_options)

        opponent_ko_actives = [
            character
            for character in self.battle_state.opponent_active
            if isinstance(character, dict) and (int(character.get("hp", 0) or 0) <= 0 or bool(character.get("ko", False)))
        ]
        if opponent_ko_actives:
            opponent_bench_options = [character for character in self.battle_state.opponent_bench if _is_alive(character)]
            if opponent_bench_options:
                ko_switches_needed[self.challengee_user_id] = (opponent_ko_actives[0], opponent_bench_options)

        if not ko_switches_needed:
            return False

        # Ensure battle message reflects the completed turn log before prompting switches.
        try:
            log_embed, battle_embed, actions_embed = self.create_battle_embeds(self.battle_user)
            if log_embed:
                await self.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
            else:
                await self.battle_message.edit(embeds=[battle_embed, actions_embed], view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

        # Send forced switch UI to each player with a KO'd lead
        self._forced_switch_pending_user_ids = set(ko_switches_needed.keys())
        for user_id, (ko_character, available_options) in ko_switches_needed.items():
            user = self.challenger_user if user_id == self.challenger_user_id else self.challengee_user
            if user is None:
                continue

            async def _on_forced_switch_resolved(resolved_user_id: int = user_id):
                self._forced_switch_pending_user_ids.discard(resolved_user_id)
                if not self._forced_switch_pending_user_ids:
                    still_pending = await self._check_and_handle_ko_switches(continue_callback)
                    if not still_pending:
                        await continue_callback()

            forced_switch_view = ForcedSwitchSelectionView(
                user_id=user_id,
                ko_character=ko_character,
                switch_targets=available_options,
                battle_view=self,
                continue_turn_callback=_on_forced_switch_resolved,
            )
            embed = forced_switch_view.create_selection_embed()
            sent = await self._send_forced_switch_prompt(
                user_id=user_id,
                user=user,
                embed=embed,
                view=forced_switch_view,
            )
            if not sent:
                # Fail safe: avoid softlocking the battle when no prompt channel is available.
                is_challenger = user_id == self.challenger_user_id
                forfeit_outcome = {
                    "winner_id": self.challengee_user_id if is_challenger else self.challenger_user_id,
                    "loser_id": self.challenger_user_id if is_challenger else self.challengee_user_id,
                    "winner_side": "opponent" if is_challenger else "player",
                    "loser_side": "player" if is_challenger else "opponent",
                    "is_forfeit": True,
                }
                turn_results = {"battle_outcome_pre_revive": forfeit_outcome}
                await self._apply_battle_outcome_if_resolved(turn_results)
                return True

        return True

    async def _continue_to_next_turn(self) -> None:
        """Continue to the next turn by clearing state and setting up for action selection."""
        self.turn += 1
        self._append_pending_next_turn_opening_logs()
        self.character_actions.clear()
        self.player_action_selected = False
        self.cpu_action_selected = False
        self.cpu_selected_move = None
        self.cpu_selected_target = None
        self.selected_action_character_ids.clear()
        self.selected_action_character_order.clear()

        await self._ensure_cpu_action_selected()

        log_embed, battle_embed, actions_embed = self.create_battle_embeds(self.battle_user)
        if log_embed:
            await self.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
        else:
            await self.battle_message.edit(embeds=[battle_embed, actions_embed], view=self)

        self._start_or_reset_turn_selection_timeout()

    async def _act_callback(self, interaction: discord.Interaction) -> None:
        if not await self._guard_participant(interaction):
            return

        if self._is_player_ready_for_turn(interaction.user.id):
            await interaction.response.send_message(
                "❌ You already submitted your actions for the turn.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        action_runtime = await self._build_action_runtime_for_viewer(interaction.user.id)

        runtime_active_characters = action_runtime.get("active_characters")
        if isinstance(runtime_active_characters, list):
            active_characters = [
                char
                for char in runtime_active_characters
                if isinstance(char, dict)
                and int(char.get("hp", 0) or 0) > 0
                and not bool(char.get("ko", False))
            ]
        else:
            viewer_character = action_runtime.get("character")
            active_characters = [viewer_character] if isinstance(viewer_character, dict) and int(viewer_character.get("hp", 0) or 0) > 0 and not bool(viewer_character.get("ko", False)) else []
        if not active_characters:
            await interaction.followup.send("❌ No active characters available.", ephemeral=True)
            return

        action_view = ActionCharacterSelectionView(
            user_id=interaction.user.id,
            battle_view=self,
            active_characters=active_characters,
            interaction=interaction,
            actor_avatar_url=str(interaction.user.display_avatar.url),
            action_character=action_runtime.get("character"),
            action_opponent=action_runtime.get("opponent"),
            action_player_moves=list(action_runtime.get("player_moves", [])),
            action_cpu_moves=list(action_runtime.get("cpu_moves", [])),
            action_battle_state=action_runtime.get("battle_state"),
        )
        action_view._sync_ready_buttons()
        embed = action_view._build_action_embed()
        ephemeral_msg = await interaction.followup.send(embed=embed, view=action_view, ephemeral=True)
        if isinstance(ephemeral_msg, discord.Message):
            action_view.message = ephemeral_msg
            self.ephemeral_messages.append(ephemeral_msg)

    async def _logs_callback(self, interaction: discord.Interaction) -> None:
        await self._ensure_initial_field_effects()
        battle_state = self._build_one_v_one_adapter_state()
        await handle_training_logs_callback(
            interaction=interaction,
            training_battle_view=self,
            battle_log_entries=self.battle_log_entries,
            battle_state=battle_state,
        )

    async def _stats_callback(self, interaction: discord.Interaction) -> None:
        await self._ensure_initial_field_effects()
        await interaction.response.defer(ephemeral=True)
        embeds = await self._build_one_v_one_stats_embeds()
        if not embeds:
            await interaction.followup.send("❌ No active characters found.", ephemeral=True)
            return

        start_page = 1 if interaction.user.id == self.challengee_user_id else 0

        view = StatsPageView(embeds=embeds, user_id=interaction.user.id, start_page=start_page)
        await interaction.followup.send(embed=embeds[view.current_page], view=view, ephemeral=True)

    async def _field_callback(self, interaction: discord.Interaction) -> None:
        await self._ensure_initial_field_effects()
        battle_state = self.battle_state if isinstance(self.battle_state, BattleState) else self._build_one_v_one_adapter_state()
        opponent_name = self._resolve_participant_name(self.challengee_user, self.challengee_name)
        start_page = 1 if interaction.user.id == self.challengee_user_id else 0
        await handle_training_field_callback(
            interaction=interaction,
            battle_state=battle_state,
            battle_user=self.challenger_user,
            opponent_owner_name=opponent_name,
            opponent_owner_user=self.challengee_user,
            start_page=start_page,
        )

    async def _forfeit_callback(self, interaction: discord.Interaction) -> None:
        if not await self._guard_participant(interaction):
            return
        confirm_view = ForfeitConfirmationView(training_battle_view=self, user=interaction.user)
        await interaction.response.send_message(
            build_forfeit_confirmation_prompt(),
            view=confirm_view,
            ephemeral=True,
        )


class SinglesBattleView(OneVOneBattleView):
    """PvP singles battle view used by 3v3/6v6 single formats (3v3 active implementation)."""

    def __init__(
        self,
        *,
        challenger_user_id: int,
        challengee_user_id: int,
        challenger_name: str,
        challengee_name: str,
        challenger_team: list[dict],
        challengee_team: list[dict],
        challenger_user: discord.abc.User | None = None,
        challengee_user: discord.abc.User | None = None,
        battle_label: str = "Singles",
        singles_team_size: int = 3,
        request_source: str = "standard",
    ):
        if not challenger_team or not challengee_team:
            raise ValueError("SinglesBattleView requires non-empty teams for both sides")

        super().__init__(
            challenger_user_id=challenger_user_id,
            challengee_user_id=challengee_user_id,
            challenger_name=challenger_name,
            challengee_name=challengee_name,
            challenger_character=challenger_team[0],
            challengee_character=challengee_team[0],
            challenger_user=challenger_user,
            challengee_user=challengee_user,
            battle_label=battle_label,
            request_source=request_source,
        )

        self.singles_team_size = max(1, int(singles_team_size or 1))
        self._singles_seed: dict[str, Any] = {
            "challenger_user_id": challenger_user_id,
            "challengee_user_id": challengee_user_id,
            "challenger_name": challenger_name,
            "challengee_name": challengee_name,
            "challenger_team": copy.deepcopy(challenger_team),
            "challengee_team": copy.deepcopy(challengee_team),
            "challenger_user": challenger_user,
            "challengee_user": challengee_user,
            "battle_label": battle_label,
            "singles_team_size": self.singles_team_size,
            "request_source": request_source,
        }

        self.battle_state = BattleState(
            battle_format="single",
            player_active=[challenger_team[0]],
            opponent_active=[challengee_team[0]],
            player_bench=list(challenger_team[1:]),
            opponent_bench=list(challengee_team[1:]),
        )
        self.player_full_roster = list(challenger_team)
        self.opponent_full_roster = list(challengee_team)

        challenger_lead_name = str(challenger_team[0].get("name") or "Lead").strip() or "Lead"
        challengee_lead_name = str(challengee_team[0].get("name") or "Lead").strip() or "Lead"
        self.battle_log_entries = [
            format_switch_log_line(
                owner_name=challenger_name,
                switched_in_name=challenger_lead_name,
            ),
            format_switch_log_line(
                owner_name=challengee_name,
                switched_in_name=challengee_lead_name,
            ),
        ]

    @staticmethod
    def _coerce_character_id(character: dict) -> int | None:
        raw_id = character.get("id") if isinstance(character, dict) else None
        if isinstance(raw_id, int):
            return raw_id
        if isinstance(raw_id, str) and raw_id.strip().isdigit():
            return int(raw_id.strip())
        return None

    def _resolve_side_roster(self, side: str) -> tuple[list[dict], list[dict]]:
        normalized = str(side).strip().lower()
        if normalized == "opponent":
            return list(self.battle_state.opponent_active), list(self.battle_state.opponent_bench)
        return list(self.battle_state.player_active), list(self.battle_state.player_bench)

    def _resolve_full_roster(self, side: str) -> list[dict]:
        normalized = str(side).strip().lower()
        if normalized == "opponent":
            return [character for character in self.opponent_full_roster if isinstance(character, dict)]
        return [character for character in self.player_full_roster if isinstance(character, dict)]

    def _build_team_embed_text(self, *, side: str) -> str:
        active, _bench = self._resolve_side_roster(side)
        full_roster = self._resolve_full_roster(side)
        lines: list[str] = []

        if active:
            lines.append("**Active Slots:**" if len(active) > 1 else "**Active Slot:**")
            for index, active_character in enumerate(active, start=1):
                if not isinstance(active_character, dict):
                    continue
                slot_prefix = f"{index}. " if len(active) > 1 else ""
                lines.append(f"{slot_prefix}{format_battle_character_line(active_character, emphasize_name='bold')}")

        rendered_ids: set[str] = set()
        for active_character in active:
            if isinstance(active_character, dict):
                rendered_ids.add(character_combat_key(active_character))

        reserve_lines: list[str] = []
        for character in full_roster:
            if not isinstance(character, dict):
                continue
            character_key = character_combat_key(character)
            if character_key in rendered_ids:
                continue
            rendered_ids.add(character_key)
            reserve_lines.append(f">> {format_battle_character_line(character, emphasize_name='italic')}")

        if active and reserve_lines:
            lines.append("")

        lines.extend(reserve_lines)

        if not lines:
            return "No characters available."
        return "\n".join(lines)

    def _resolve_viewer_side(self, viewer_user_id: int) -> str:
        return "opponent" if viewer_user_id == self.challengee_user_id else "player"

    async def _build_action_runtime_for_viewer(self, viewer_user_id: int) -> dict[str, Any]:
        viewer_side = self._resolve_viewer_side(viewer_user_id)
        if viewer_side == "opponent":
            user_id = self.challengee_user_id
            active_character = self.battle_state.opponent_active[0] if self.battle_state.opponent_active else None
            active_opponent = self.battle_state.player_active[0] if self.battle_state.player_active else None
        else:
            user_id = self.challenger_user_id
            active_character = self.battle_state.player_active[0] if self.battle_state.player_active else None
            active_opponent = self.battle_state.opponent_active[0] if self.battle_state.opponent_active else None

        player_moves = await self._resolve_character_moves(active_character or {}, fallback_id_prefix="p_move")
        cpu_moves = await self._resolve_character_moves(active_opponent or {}, fallback_id_prefix="o_move")

        return {
            "user_id": user_id,
            "character": active_character,
            "opponent": active_opponent,
            "active_characters": [active_character] if isinstance(active_character, dict) else [],
            "active_opponents": [active_opponent] if isinstance(active_opponent, dict) else [],
            "battle_state": self.battle_state,
            "player_moves": player_moves,
            "cpu_moves": cpu_moves,
        }

    def _build_seed_fallback_battle_view(self) -> "SinglesBattleView":
        seed = self._singles_seed
        return SinglesBattleView(
            challenger_user_id=seed["challenger_user_id"],
            challengee_user_id=seed["challengee_user_id"],
            challenger_name=seed["challenger_name"],
            challengee_name=seed["challengee_name"],
            challenger_team=copy.deepcopy(seed["challenger_team"]),
            challengee_team=copy.deepcopy(seed["challengee_team"]),
            challenger_user=seed.get("challenger_user"),
            challengee_user=seed.get("challengee_user"),
            battle_label=seed.get("battle_label", "Singles"),
            singles_team_size=int(seed.get("singles_team_size", 3) or 3),
            request_source=seed.get("request_source", "standard"),
        )

    async def _build_singles_stats_embeds(self) -> list[discord.Embed]:
        embeds: list[discord.Embed] = []
        side_payload = [
            (self.challenger_user_id, self.challenger_user, [*self.battle_state.player_active, *self.battle_state.player_bench], "stats_p"),
            (self.challengee_user_id, self.challengee_user, [*self.battle_state.opponent_active, *self.battle_state.opponent_bench], "stats_o"),
        ]

        for owner_user_id, owner_user, roster, fallback_prefix in side_payload:
            for slot_index, character in enumerate(roster, start=1):
                if not isinstance(character, dict):
                    continue

                character_id = self._coerce_character_id(character)
                type_names, tag_names, ability_names = await self._fetch_character_metadata(character_id)
                collection_entry = await self._fetch_collection_entry(owner_user_id, character_id)
                move_list = await self._resolve_display_moves_for_character(
                    character,
                    fallback_id_prefix=f"{fallback_prefix}_{slot_index}",
                )

                embeds.append(
                    build_training_stats_embed(
                        character=character,
                        slot_num=slot_index,
                        owner_user=owner_user,
                        move_list=move_list,
                        type_names=type_names,
                        tag_names=tag_names,
                        ability_names=ability_names,
                        collection_entry=collection_entry,
                        is_player=True,
                        battle_state=self.battle_state,
                    )
                )

        return embeds

    def create_battle_embeds(self, user: discord.abc.User | None = None) -> tuple[discord.Embed, discord.Embed, discord.Embed]:
        _ = user
        log_embed = build_training_battle_log_embed(
            battle_log_entries=self.battle_log_entries,
            show_full_log=False,
            initial_flavor_lines=collect_training_initial_flavor_lines(self.battle_state) if not self.battle_log_entries else None,
        )
        if log_embed is None:
            log_embed = discord.Embed(
                title="📜 Battle Log",
                description="Waiting for actions...",
                color=discord.Color.magenta(),
            )

        battle_embed = discord.Embed(
            title=f"⚔️ {self.challenger_name} vs {self.challengee_name} • {self._resolve_battle_header_label()}",
            color=discord.Color.magenta(),
        )
        challenger_side_name = self._resolve_participant_name(self.challenger_user, self.challenger_name)
        challengee_side_name = self._resolve_participant_name(self.challengee_user, self.challengee_name)
        battle_embed.add_field(
            name=f"**{challenger_side_name}**",
            value=self._build_team_embed_text(side="player"),
            inline=True,
        )
        battle_embed.add_field(
            name=f"**{challengee_side_name}**",
            value=self._build_team_embed_text(side="opponent"),
            inline=True,
        )
        battle_embed.set_footer(text=f"Turn {self.turn}")

        challenger_ready = self._is_player_ready_for_turn(self.challenger_user_id)
        challengee_ready = self._is_player_ready_for_turn(self.challengee_user_id)
        actions_embed = build_training_selection_progress_embed(
            challenger_side_name,
            challengee_side_name,
            challenger_ready,
            challengee_ready,
        )
        self._set_act_button_disabled(challenger_ready and challengee_ready)
        if challenger_ready and challengee_ready:
            actions_embed.description = "✅ All players are ready."
        actions_embed.set_footer(text="Select one of the actions below to proceed.")

        return log_embed, battle_embed, actions_embed

    async def _stats_callback(self, interaction: discord.Interaction) -> None:
        await self._ensure_initial_field_effects()
        await interaction.response.defer(ephemeral=True)
        embeds = await self._build_singles_stats_embeds()
        if not embeds:
            await interaction.followup.send("❌ No active characters found.", ephemeral=True)
            return

        if interaction.user.id == self.challengee_user_id:
            challenger_roster_size = len(self.battle_state.player_active) + len(self.battle_state.player_bench)
            start_page = challenger_roster_size
        else:
            start_page = 0

        view = StatsPageView(embeds=embeds, user_id=interaction.user.id, start_page=start_page)
        await interaction.followup.send(embed=embeds[view.current_page], view=view, ephemeral=True)


class DoublesBattleView(SinglesBattleView):
    """PvP doubles battle view used by 4v4/6v6 double formats."""

    def __init__(
        self,
        *,
        challenger_user_id: int,
        challengee_user_id: int,
        challenger_name: str,
        challengee_name: str,
        challenger_team: list[dict],
        challengee_team: list[dict],
        challenger_user: discord.abc.User | None = None,
        challengee_user: discord.abc.User | None = None,
        battle_label: str = "Doubles",
        doubles_team_size: int = 4,
        request_source: str = "standard",
    ):
        if len(challenger_team) < 2 or len(challengee_team) < 2:
            raise ValueError("DoublesBattleView requires at least 2 selected characters per side")

        super().__init__(
            challenger_user_id=challenger_user_id,
            challengee_user_id=challengee_user_id,
            challenger_name=challenger_name,
            challengee_name=challengee_name,
            challenger_team=challenger_team,
            challengee_team=challengee_team,
            challenger_user=challenger_user,
            challengee_user=challengee_user,
            battle_label=battle_label,
            singles_team_size=doubles_team_size,
        )

        self.doubles_team_size = max(2, int(doubles_team_size or 2))
        self.battle_state = BattleState(
            battle_format="double",
            player_active=list(challenger_team[:2]),
            opponent_active=list(challengee_team[:2]),
            player_bench=list(challenger_team[2:]),
            opponent_bench=list(challengee_team[2:]),
        )

        challenger_active_names = [
            str(character.get("name") or f"Lead {idx}").strip() or f"Lead {idx}"
            for idx, character in enumerate(challenger_team[:2], start=1)
            if isinstance(character, dict)
        ]
        challengee_active_names = [
            str(character.get("name") or f"Lead {idx}").strip() or f"Lead {idx}"
            for idx, character in enumerate(challengee_team[:2], start=1)
            if isinstance(character, dict)
        ]

        self.battle_log_entries = []
        for lead_name in challenger_active_names:
            self.battle_log_entries.append(
                format_switch_log_line(
                    owner_name=challenger_name,
                    switched_in_name=lead_name,
                )
            )
        for lead_name in challengee_active_names:
            self.battle_log_entries.append(
                format_switch_log_line(
                    owner_name=challengee_name,
                    switched_in_name=lead_name,
                )
            )

    async def _build_action_runtime_for_viewer(self, viewer_user_id: int) -> dict[str, Any]:
        viewer_side = self._resolve_viewer_side(viewer_user_id)

        def _is_live_active(character: Any) -> bool:
            return isinstance(character, dict) and int(character.get("hp", 0) or 0) > 0 and not bool(character.get("ko", False))

        if viewer_side == "opponent":
            user_id = self.challengee_user_id
            active_characters = [character for character in self.battle_state.opponent_active if _is_live_active(character)]
            active_opponents = [character for character in self.battle_state.player_active if _is_live_active(character)]
        else:
            user_id = self.challenger_user_id
            active_characters = [character for character in self.battle_state.player_active if _is_live_active(character)]
            active_opponents = [character for character in self.battle_state.opponent_active if _is_live_active(character)]

        primary_character = active_characters[0] if active_characters else None
        primary_opponent = active_opponents[0] if active_opponents else None

        player_moves = await self._resolve_character_moves(primary_character or {}, fallback_id_prefix="p_move")
        cpu_moves = await self._resolve_character_moves(primary_opponent or {}, fallback_id_prefix="o_move")

        return {
            "user_id": user_id,
            "character": primary_character,
            "opponent": primary_opponent,
            "active_characters": active_characters,
            "active_opponents": active_opponents,
            "battle_state": self.battle_state,
            "player_moves": player_moves,
            "cpu_moves": cpu_moves,
        }

    def _build_seed_fallback_battle_view(self) -> "DoublesBattleView":
        seed = self._singles_seed
        return DoublesBattleView(
            challenger_user_id=seed["challenger_user_id"],
            challengee_user_id=seed["challengee_user_id"],
            challenger_name=seed["challenger_name"],
            challengee_name=seed["challengee_name"],
            challenger_team=copy.deepcopy(seed["challenger_team"]),
            challengee_team=copy.deepcopy(seed["challengee_team"]),
            challenger_user=seed.get("challenger_user"),
            challengee_user=seed.get("challengee_user"),
            battle_label=seed.get("battle_label", "Doubles"),
            doubles_team_size=int(seed.get("singles_team_size", self.doubles_team_size) or self.doubles_team_size),
            request_source=seed.get("request_source", "standard"),
        )


class BattleOrderSlotSelect(discord.ui.Select):
    """Single modular dropdown for battle-order selection phases."""

    def __init__(
        self,
        *,
        panel_view: Any,
        options: list[discord.SelectOption],
        placeholder: str,
        disabled: bool = False,
    ):
        self.panel_view = panel_view
        super().__init__(
            placeholder=placeholder,
            options=options,
            min_values=1,
            max_values=1,
            row=1,
            custom_id="battle_order_single_select",
            disabled=disabled,
        )

    async def callback(self, interaction: discord.Interaction):
        await self.panel_view.handle_selection(interaction, self.values[0])


class BattleOrderPlayerPanelView(discord.ui.View):
    """Ephemeral panel showing party-card pages with local arrow controls."""

    def __init__(self, *, battle_order_view: "BattleOrderSelectionView", user_id: int):
        super().__init__(timeout=240)
        self.battle_order_view = battle_order_view
        self.user_id = user_id
        try:
            self.current_page = self.battle_order_view.participant_ids.index(user_id)
        except ValueError:
            self.current_page = 0

        self.prev_button = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary, row=0)
        self.prev_button.callback = self._prev_page
        self.add_item(self.prev_button)

        self.next_button = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary, row=0)
        self.next_button.callback = self._next_page
        self.add_item(self.next_button)

        self.confirm_button = discord.ui.Button(label="Confirm", style=discord.ButtonStyle.success, row=0, disabled=True)
        self.confirm_button.callback = self._confirm_order
        self.add_item(self.confirm_button)

        self.back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.danger, row=0, disabled=True)
        self.back_button.callback = self._back_selection
        self.add_item(self.back_button)

        self._rebuild_selection_dropdown()
        self._sync_confirm_button()
        self._sync_back_button()

        self._sync_nav_buttons()

    async def _guard_owner(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle order panel!", ephemeral=True)
            return False
        self.battle_order_view._register_panel_interaction(interaction)
        return True

    def _sync_nav_buttons(self) -> None:
        self.prev_button.disabled = len(self.battle_order_view.participant_ids) <= 1
        self.next_button.disabled = len(self.battle_order_view.participant_ids) <= 1

    def _rebuild_selection_dropdown(self) -> None:
        for item in list(self.children):
            if isinstance(item, BattleOrderSlotSelect):
                self.remove_item(item)

        phase = self.battle_order_view._get_next_selection_phase(self.user_id)
        options = self.battle_order_view._build_next_selection_options_for_user(self.user_id)

        select_disabled = bool(self.battle_order_view.confirmed_by_user.get(self.user_id)) or phase == "done"
        if not options:
            options = [discord.SelectOption(label="No available characters", value="__none__")]
            select_disabled = True

        self.add_item(
            BattleOrderSlotSelect(
                panel_view=self,
                options=options,
                placeholder=self.battle_order_view._build_dropdown_placeholder(self.user_id),
                disabled=select_disabled,
            )
        )

    def _sync_confirm_button(self) -> None:
        already_confirmed = bool(self.battle_order_view.confirmed_by_user.get(self.user_id))
        self.confirm_button.disabled = already_confirmed or not self.battle_order_view._is_player_order_complete(self.user_id)

    def _sync_back_button(self) -> None:
        already_confirmed = bool(self.battle_order_view.confirmed_by_user.get(self.user_id))
        history = self.battle_order_view.selection_history_by_user.get(self.user_id, [])
        self.back_button.disabled = already_confirmed or not bool(history)

    async def _refresh_ephemeral_panel(self, interaction: discord.Interaction) -> None:
        self.battle_order_view._register_panel_interaction(interaction)

        # Acknowledge quickly before building images/network calls to avoid 10062 (Unknown interaction).
        if not interaction.response.is_done():
            try:
                await interaction.response.defer()
            except (discord.NotFound, discord.HTTPException):
                pass

        self._rebuild_selection_dropdown()
        self._sync_confirm_button()
        self._sync_back_button()
        embeds, party_files = await self.battle_order_view._build_party_image_embed(page_index=self.current_page)

        async def _edit_with(target_interaction: discord.Interaction) -> bool:
            try:
                await target_interaction.edit_original_response(
                    embeds=embeds,
                    attachments=party_files,
                    view=self,
                )
                return True
            except (discord.NotFound, discord.HTTPException):
                return False

        if await _edit_with(interaction):
            return

        fallback_interaction = self.battle_order_view.panel_interactions_by_user.get(self.user_id)
        if isinstance(fallback_interaction, discord.Interaction) and fallback_interaction is not interaction:
            if await _edit_with(fallback_interaction):
                return

        # Last resort: open a fresh ephemeral panel so the user can continue selection.
        try:
            if party_files:
                await interaction.followup.send(embeds=embeds, files=party_files, view=self, ephemeral=True)
            else:
                await interaction.followup.send(embeds=embeds, view=self, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            pass

    async def _prev_page(self, interaction: discord.Interaction):
        if not await self._guard_owner(interaction):
            return
        self.current_page = (self.current_page - 1) % len(self.battle_order_view.participant_ids)
        await self._refresh_ephemeral_panel(interaction)

    async def _next_page(self, interaction: discord.Interaction):
        if not await self._guard_owner(interaction):
            return
        self.current_page = (self.current_page + 1) % len(self.battle_order_view.participant_ids)
        await self._refresh_ephemeral_panel(interaction)

    async def handle_selection(self, interaction: discord.Interaction, selected_raw: str) -> None:
        if not await self._guard_owner(interaction):
            return

        if selected_raw == "__none__":
            await interaction.response.send_message("❌ No selectable positions available.", ephemeral=True)
            return

        error_message = self.battle_order_view._assign_next_selection(
            user_id=self.user_id,
            selected_raw=selected_raw,
        )
        if error_message:
            await interaction.response.send_message(error_message, ephemeral=True)
            return

        await self.battle_order_view._refresh_progress_message()
        await self._refresh_ephemeral_panel(interaction)

    async def _confirm_order(self, interaction: discord.Interaction) -> None:
        if not await self._guard_owner(interaction):
            return

        if not self.battle_order_view._is_player_order_complete(self.user_id):
            await interaction.response.send_message(
                "❌ Fill all required active slots first.",
                ephemeral=True,
            )
            return

        self.battle_order_view.confirmed_by_user[self.user_id] = True
        await self.battle_order_view._refresh_progress_message()

        if all(self.battle_order_view.confirmed_by_user.values()):
            await interaction.response.defer()
            await self.battle_order_view._start_battle_from_order(interaction)
            return

        await self._refresh_ephemeral_panel(interaction)

    async def _back_selection(self, interaction: discord.Interaction) -> None:
        if not await self._guard_owner(interaction):
            return

        undone = self.battle_order_view._undo_last_selection(self.user_id)
        if not undone:
            await interaction.response.send_message("❌ Nothing to undo.", ephemeral=True)
            return

        await self.battle_order_view._refresh_progress_message()
        await self._refresh_ephemeral_panel(interaction)

    async def send_initial(self, interaction: discord.Interaction) -> None:
        self.battle_order_view._register_panel_interaction(interaction)
        embeds, party_files = await self.battle_order_view._build_party_image_embed(page_index=self.current_page)
        if party_files:
            await interaction.response.send_message(embeds=embeds, files=party_files, view=self, ephemeral=True)
        else:
            await interaction.response.send_message(embeds=embeds, view=self, ephemeral=True)


class BattleOrderSelectionView(discord.ui.View):
    """Pre-battle ordering flow where each player confirms their opening active slots."""

    def __init__(
        self,
        *,
        battles_cog: "BattlesCog",
        challenger: discord.abc.User,
        challengee: discord.abc.User,
        challenger_payload: dict[str, Any],
        challengee_payload: dict[str, Any],
        challenger_preview_team: list[dict[str, Any]],
        challengee_preview_team: list[dict[str, Any]],
        resolved_battle_type: str,
        battle_label: str,
        request_source: str = "standard",
    ):
        super().__init__(timeout=240)
        self.battles_cog = battles_cog
        self.challenger = challenger
        self.challengee = challengee
        self.challenger_payload = challenger_payload
        self.challengee_payload = challengee_payload
        self.challenger_preview_team = list(challenger_preview_team)
        self.challengee_preview_team = list(challengee_preview_team)
        self.resolved_battle_type = str(resolved_battle_type)
        self.battle_label = battle_label
        self.request_source = request_source
        self.participant_ids = [challenger.id, challengee.id]
        self.progress_message: discord.Message | None = None
        self.collection_by_user: dict[int, dict[str, Any]] = {}
        self.panel_interactions_by_user: dict[int, discord.Interaction] = {}
        self.selected_positions_by_user: dict[int, dict[int, int]] = {
            challenger.id: {},
            challengee.id: {},
        }
        self.selected_bench_positions_by_user: dict[int, list[int]] = {
            challenger.id: [],
            challengee.id: [],
        }
        self.selection_history_by_user: dict[int, list[tuple[str, int]]] = {
            challenger.id: [],
            challengee.id: [],
        }
        self.confirmed_by_user: dict[int, bool] = {
            challenger.id: False,
            challengee.id: False,
        }

        party_type_raw = str(challenger_payload.get("type") or "").strip()
        if party_type_raw.isdigit() and int(party_type_raw) > 0:
            self.max_party_slots = int(party_type_raw)
        else:
            self.max_party_slots = max(1, len(self.challenger_preview_team), len(self.challengee_preview_team))

        self.active_slot_count = 2 if "double" in self.resolved_battle_type.lower() else 1
        self.required_team_size = self._resolve_required_team_size(self.resolved_battle_type)
        self.bench_required_count = max(0, self.required_team_size - self.active_slot_count)

        self.team_positions_by_user: dict[int, set[int]] = {
            challenger.id: {
                int(member.get("position", -1))
                for member in self.challenger_preview_team
                if isinstance(member.get("position"), int)
            },
            challengee.id: {
                int(member.get("position", -1))
                for member in self.challengee_preview_team
                if isinstance(member.get("position"), int)
            },
        }

        self.open_panel_button = discord.ui.Button(label="View Battle Order", style=discord.ButtonStyle.secondary, row=0)
        self.open_panel_button.callback = self._open_battle_order_panel
        self.add_item(self.open_panel_button)

    async def _guard_participant(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in {self.challenger.id, self.challengee.id}:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return False
        return True

    def _preview_team_for_user(self, user_id: int) -> list[dict[str, Any]]:
        return self.challenger_preview_team if user_id == self.challenger.id else self.challengee_preview_team

    @staticmethod
    def _resolve_required_team_size(resolved_battle_type: str) -> int:
        normalized = str(resolved_battle_type).strip().lower()
        if normalized == "1v1":
            return 1

        prefix = normalized.split("-", 1)[0]
        left_side = prefix.split("v", 1)[0]
        if left_side.isdigit():
            return max(1, int(left_side))
        return 1

    def _get_member_name_by_position(self, user_id: int, position: int | None) -> str:
        if not isinstance(position, int):
            return ""
        for member in self._preview_team_for_user(user_id):
            if int(member.get("position", -1) or -1) != position:
                continue
            name = str(member.get("name") or "").strip()
            return name if name else ""
        return ""

    def _get_selected_active_positions(self, user_id: int) -> dict[int, int]:
        return dict(self.selected_positions_by_user.get(user_id, {}))

    def _get_selected_bench_positions(self, user_id: int) -> list[int]:
        raw = self.selected_bench_positions_by_user.get(user_id, [])
        return [int(position) for position in raw if isinstance(position, int)]

    def _get_used_positions(self, user_id: int) -> set[int]:
        active_positions = list(self._get_selected_active_positions(user_id).values())
        bench_positions = self._get_selected_bench_positions(user_id)
        return {position for position in [*active_positions, *bench_positions] if isinstance(position, int)}

    def _get_next_selection_phase(self, user_id: int) -> str:
        selected_active = self._get_selected_active_positions(user_id)
        for slot_index in range(1, self.active_slot_count + 1):
            if not isinstance(selected_active.get(slot_index), int):
                return f"active_{slot_index}"

        selected_bench = self._get_selected_bench_positions(user_id)
        if len(selected_bench) < self.bench_required_count:
            return "bench_optional"
        return "done"

    def _build_dropdown_placeholder(self, user_id: int) -> str:
        phase = self._get_next_selection_phase(user_id)
        if phase == "active_1":
            return "Choose active slot 1..." if self.active_slot_count > 1 else "Choose active slot..."
        if phase == "active_2":
            return "Choose active slot 2..."
        if phase == "bench_optional":
            return "Bench is optional. Add extras or click Confirm..."
        if bool(self.confirmed_by_user.get(user_id)):
            return "Done! Waiting for opponent..."
        if self._is_player_order_complete(user_id):
            return "Done! Click Confirm to continue..."
        return "Done! Waiting for opponent..."

    def _build_next_selection_options_for_user(self, user_id: int) -> list[discord.SelectOption]:
        used_positions = self._get_used_positions(user_id)
        options: list[discord.SelectOption] = []

        for member in self._preview_team_for_user(user_id):
            position = member.get("position")
            if not isinstance(position, int):
                continue
            if position in used_positions:
                continue

            member_name = str(member.get("name") or f"Slot {position}")
            options.append(
                discord.SelectOption(
                    label=member_name[:100],
                    value=str(position),
                )
            )

        return options

    def _is_player_order_complete(self, user_id: int) -> bool:
        selected_active = self._get_selected_active_positions(user_id)
        if len(selected_active) != self.active_slot_count:
            return False

        selected_bench = self._get_selected_bench_positions(user_id)
        if len(selected_bench) > self.bench_required_count:
            return False

        values = [*list(selected_active.values()), *selected_bench]
        if len(set(values)) != len(values):
            return False

        valid_positions = self.team_positions_by_user.get(user_id, set())
        return all(position in valid_positions for position in values)

    def _assign_next_selection(self, *, user_id: int, selected_raw: str) -> str | None:
        try:
            selected_position = int(str(selected_raw).strip())
        except (TypeError, ValueError):
            return "❌ Invalid slot selection."

        valid_positions = self.team_positions_by_user.get(user_id, set())
        if selected_position not in valid_positions:
            return "❌ That character slot is invalid."

        used_positions = self._get_used_positions(user_id)
        if selected_position in used_positions:
            return "❌ That character has already been selected."

        phase = self._get_next_selection_phase(user_id)
        selected_active = self.selected_positions_by_user.setdefault(user_id, {})
        selected_bench = self.selected_bench_positions_by_user.setdefault(user_id, [])
        history = self.selection_history_by_user.setdefault(user_id, [])

        if phase.startswith("active_"):
            slot_index = int(phase.split("_", 1)[1])
            selected_active[slot_index] = selected_position
            history.append(("active", slot_index))
        elif phase == "bench_optional":
            selected_bench.append(selected_position)
            history.append(("bench", selected_position))
        else:
            return "⚠️ Selection is complete."

        self.confirmed_by_user[user_id] = False
        return None

    def _undo_last_selection(self, user_id: int) -> bool:
        history = self.selection_history_by_user.get(user_id, [])
        if not history:
            return False

        item_type, item_value = history.pop()
        if item_type == "active":
            selected_active = self.selected_positions_by_user.setdefault(user_id, {})
            selected_active.pop(int(item_value), None)
        elif item_type == "bench":
            selected_bench = self.selected_bench_positions_by_user.setdefault(user_id, [])
            if selected_bench:
                selected_bench.pop()
        else:
            return False

        self.confirmed_by_user[user_id] = False
        return True

    def _build_order_state_lines(self, user_id: int) -> list[str]:
        selected_active = self._get_selected_active_positions(user_id)
        selected_bench = self._get_selected_bench_positions(user_id)

        lines: list[str] = []
        for slot_index in range(1, self.active_slot_count + 1):
            chosen_position = selected_active.get(slot_index)
            chosen_name = self._get_member_name_by_position(user_id, chosen_position)
            slot_status = "✅" if isinstance(chosen_position, int) else "❌"
            slot_label = "Active Slot" if self.active_slot_count == 1 else f"Active Slot {slot_index}"
            chosen_text = f"{chosen_name} (Slot {chosen_position})" if isinstance(chosen_position, int) and chosen_name else ""
            lines.append(f"{slot_status} {slot_label}: {chosen_text}")

        lines.append("")
        bench_names = []
        for position in selected_bench:
            name = self._get_member_name_by_position(user_id, position)
            if name:
                bench_names.append(f"{name} (Slot {position})")
        bench_text = ", ".join(bench_names) if bench_names else "None selected"
        lines.append(f"▫ Bench (optional): {bench_text}")
        return lines

    async def _get_collection_for_user(self, user_id: int) -> dict[str, Any]:
        if user_id in self.collection_by_user:
            return self.collection_by_user[user_id]

        collection = await self.battles_cog._get_player_collection(user_id)
        normalized = collection if isinstance(collection, dict) else {}
        self.collection_by_user[user_id] = normalized
        return normalized

    async def _build_party_image_embed(self, *, page_index: int) -> tuple[list[discord.Embed], list[discord.File]]:
        current_user_id = self.participant_ids[page_index % len(self.participant_ids)]
        is_challenger_page = current_user_id == self.challenger.id
        current_user = self.challenger if is_challenger_page else self.challengee
        preview_team = self.challenger_preview_team if is_challenger_page else self.challengee_preview_team
        render_team: list[dict[str, Any]] = []
        for member in preview_team:
            position = member.get("position")
            if not isinstance(position, int):
                continue
            char_id = member.get("character_id")
            if isinstance(char_id, int):
                render_team.append({"position": position, "character_id": char_id})

        embed = discord.Embed(
            title=f"Battle Order • {current_user.display_name}",
            color=discord.Color.magenta(),
        )
        state_lines = self._build_order_state_lines(current_user_id)
        embed.add_field(name="Battle Positions", value="\n".join(state_lines), inline=False)
        embed.set_footer(text="Your choices cannot be changed once clicking Confirm.")

        collection = await self._get_collection_for_user(current_user_id)
        use_two_cards = self.max_party_slots > 6 or any(int(member.get("position", 0) or 0) > 6 for member in render_team)
        if not use_two_cards:
            party_file = await generate_party_card_image(render_team, collection)
            if isinstance(party_file, discord.File):
                party_file.filename = "battle_order_party_1.png"
                embed.set_image(url="attachment://battle_order_party_1.png")
                return [embed], [party_file]
            return [embed], []

        render_team_first_half = [member for member in render_team if int(member.get("position", 0) or 0) <= 6]
        render_team_second_half = [
            {**member, "position": int(member.get("position", 0) or 0) - 6}
            for member in render_team
            if int(member.get("position", 0) or 0) > 6
        ]

        embed_second = discord.Embed(
            title=f"Battle Order • {current_user.display_name} (2/2)",
            color=discord.Color.magenta(),
        )

        files: list[discord.File] = []
        first_file = await generate_party_card_image(render_team_first_half, collection)
        second_file = await generate_party_card_image(render_team_second_half, collection)

        if isinstance(first_file, discord.File):
            first_file.filename = "battle_order_party_1.png"
            embed.set_image(url="attachment://battle_order_party_1.png")
            files.append(first_file)

        if isinstance(second_file, discord.File):
            second_file.filename = "battle_order_party_2.png"
            embed_second.set_image(url="attachment://battle_order_party_2.png")
            files.append(second_file)

        return [embed, embed_second], files

    def _build_progress_embed(self) -> discord.Embed:
        challenger_ready = "✅" if self.confirmed_by_user.get(self.challenger.id) else "❌"
        challengee_ready = "✅" if self.confirmed_by_user.get(self.challengee.id) else "❌"

        embed = discord.Embed(
            title="💭 Battle Order Progress",
            description="\n".join(
                [
                    "**Players Ready:**",
                    f"{challenger_ready} {self.challenger.display_name}",
                    f"{challengee_ready} {self.challengee.display_name}"
                ]
            ),
            color=discord.Color.magenta(),
        )
        embed.set_footer(text="Choose who to lead with via View Battle Order.")
        return embed

    async def _refresh_progress_message(self) -> None:
        if self.progress_message is None:
            return
        try:
            await self.progress_message.edit(embed=self._build_progress_embed(), view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

    def _register_panel_interaction(self, interaction: discord.Interaction) -> None:
        user_id = getattr(getattr(interaction, "user", None), "id", None)
        if isinstance(user_id, int):
            self.panel_interactions_by_user[user_id] = interaction

    async def _delete_private_order_panels(self) -> None:
        for panel_interaction in self.panel_interactions_by_user.values():
            if not isinstance(panel_interaction, discord.Interaction):
                continue
            try:
                await panel_interaction.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass
        self.panel_interactions_by_user.clear()

    async def _open_battle_order_panel(self, interaction: discord.Interaction) -> None:
        if not await self._guard_participant(interaction):
            return

        panel_view = BattleOrderPlayerPanelView(battle_order_view=self, user_id=interaction.user.id)
        await panel_view.send_initial(interaction)

    async def _start_battle_from_order(self, interaction: discord.Interaction):
        battle_view: OneVOneBattleView | SinglesBattleView | DoublesBattleView

        if self.resolved_battle_type == "1v1":
            challenger_selected = self._get_selected_active_positions(self.challenger.id).get(1)
            challengee_selected = self._get_selected_active_positions(self.challengee.id).get(1)
            if not isinstance(challenger_selected, int) or not isinstance(challengee_selected, int):
                await interaction.followup.send("❌ Could not resolve selected lead characters.", ephemeral=True)
                return

            challenger_character = await self.battles_cog._build_party_lead_character(
                self.challenger.id,
                self.challenger_payload.get("team"),
                selected_position=challenger_selected,
            )
            challengee_character = await self.battles_cog._build_party_lead_character(
                self.challengee.id,
                self.challengee_payload.get("team"),
                selected_position=challengee_selected,
            )
            if not isinstance(challenger_character, dict) or not isinstance(challengee_character, dict):
                await interaction.followup.send("❌ Could not build one or both selected lead characters.", ephemeral=True)
                return

            battle_view = OneVOneBattleView(
                challenger_user_id=self.challenger.id,
                challengee_user_id=self.challengee.id,
                challenger_name=self.challenger.display_name,
                challengee_name=self.challengee.display_name,
                challenger_character=challenger_character,
                challengee_character=challengee_character,
                challenger_user=self.challenger,
                challengee_user=self.challengee,
                battle_label=self.battle_label,
                request_source=self.request_source,
            )
        elif "single" in self.resolved_battle_type:
            challenger_active_positions = list(self._get_selected_active_positions(self.challenger.id).values())
            challengee_active_positions = list(self._get_selected_active_positions(self.challengee.id).values())
            challenger_bench_positions = self._get_selected_bench_positions(self.challenger.id)
            challengee_bench_positions = self._get_selected_bench_positions(self.challengee.id)

            if len(challenger_active_positions) < self.active_slot_count or len(challengee_active_positions) < self.active_slot_count:
                await interaction.followup.send("❌ Could not resolve one or both singles team selections.", ephemeral=True)
                return

            challenger_positions = [*challenger_active_positions, *challenger_bench_positions]
            challengee_positions = [*challengee_active_positions, *challengee_bench_positions]

            challenger_team: list[dict] = []
            for position in challenger_positions:
                character = await self.battles_cog._build_party_lead_character(
                    self.challenger.id,
                    self.challenger_payload.get("team"),
                    selected_position=position,
                )
                if not isinstance(character, dict):
                    await interaction.followup.send("❌ Could not build one or more selected challenger characters.", ephemeral=True)
                    return
                challenger_team.append(character)

            challengee_team: list[dict] = []
            for position in challengee_positions:
                character = await self.battles_cog._build_party_lead_character(
                    self.challengee.id,
                    self.challengee_payload.get("team"),
                    selected_position=position,
                )
                if not isinstance(character, dict):
                    await interaction.followup.send("❌ Could not build one or more selected opponent characters.", ephemeral=True)
                    return
                challengee_team.append(character)

            if not isinstance(challenger_team, list) or not isinstance(challengee_team, list):
                await interaction.followup.send("❌ Could not build one or both singles teams.", ephemeral=True)
                return

            self.battles_cog._apply_support_bonus_to_team(
                challenger_team,
                self.battles_cog._coerce_support_bonus_percent(self.challenger_payload.get("support_bonus", 0)),
            )
            self.battles_cog._apply_support_bonus_to_team(
                challengee_team,
                self.battles_cog._coerce_support_bonus_percent(self.challengee_payload.get("support_bonus", 0)),
            )

            battle_view = SinglesBattleView(
                challenger_user_id=self.challenger.id,
                challengee_user_id=self.challengee.id,
                challenger_name=self.challenger.display_name,
                challengee_name=self.challengee.display_name,
                challenger_team=challenger_team,
                challengee_team=challengee_team,
                challenger_user=self.challenger,
                challengee_user=self.challengee,
                battle_label=self.battle_label,
                singles_team_size=len(challenger_team),
                request_source=self.request_source,
            )
        elif "double" in self.resolved_battle_type:
            challenger_active_positions = list(self._get_selected_active_positions(self.challenger.id).values())
            challengee_active_positions = list(self._get_selected_active_positions(self.challengee.id).values())
            challenger_bench_positions = self._get_selected_bench_positions(self.challenger.id)
            challengee_bench_positions = self._get_selected_bench_positions(self.challengee.id)

            if len(challenger_active_positions) < self.active_slot_count or len(challengee_active_positions) < self.active_slot_count:
                await interaction.followup.send("❌ Could not resolve one or both doubles team selections.", ephemeral=True)
                return

            challenger_positions = [*challenger_active_positions, *challenger_bench_positions]
            challengee_positions = [*challengee_active_positions, *challengee_bench_positions]

            challenger_team: list[dict] = []
            for position in challenger_positions:
                character = await self.battles_cog._build_party_lead_character(
                    self.challenger.id,
                    self.challenger_payload.get("team"),
                    selected_position=position,
                )
                if not isinstance(character, dict):
                    await interaction.followup.send("❌ Could not build one or more selected challenger characters.", ephemeral=True)
                    return
                challenger_team.append(character)

            challengee_team: list[dict] = []
            for position in challengee_positions:
                character = await self.battles_cog._build_party_lead_character(
                    self.challengee.id,
                    self.challengee_payload.get("team"),
                    selected_position=position,
                )
                if not isinstance(character, dict):
                    await interaction.followup.send("❌ Could not build one or more selected opponent characters.", ephemeral=True)
                    return
                challengee_team.append(character)

            self.battles_cog._apply_support_bonus_to_team(
                challenger_team,
                self.battles_cog._coerce_support_bonus_percent(self.challenger_payload.get("support_bonus", 0)),
            )
            self.battles_cog._apply_support_bonus_to_team(
                challengee_team,
                self.battles_cog._coerce_support_bonus_percent(self.challengee_payload.get("support_bonus", 0)),
            )

            battle_view = DoublesBattleView(
                challenger_user_id=self.challenger.id,
                challengee_user_id=self.challengee.id,
                challenger_name=self.challenger.display_name,
                challengee_name=self.challengee.display_name,
                challenger_team=challenger_team,
                challengee_team=challengee_team,
                challenger_user=self.challenger,
                challengee_user=self.challengee,
                battle_label=self.battle_label,
                doubles_team_size=len(challenger_team),
                request_source=self.request_source,
            )
        else:
            await interaction.followup.send(
                f"⚠️ {self.resolved_battle_type} lead-order confirmation is ready, but this battle type is not implemented yet.",
                ephemeral=True,
            )
            return

        await battle_view._ensure_initial_field_effects()
        log_embed, battle_embed, actions_embed = battle_view.create_battle_embeds()
        await self._delete_private_order_panels()
        if self.progress_message is not None:
            await self.progress_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=battle_view)
            battle_view.battle_message = self.progress_message
        battle_view.battle_user = interaction.user
        battle_view._start_or_reset_turn_selection_timeout()
        self.stop()


class ChallengeRequestView(discord.ui.View):
    """Accept-only view for /challenge requests."""

    def __init__(
        self,
        *,
        battles_cog: "BattlesCog",
        challenger: discord.abc.User,
        requested_format: str,
        target_user: discord.User | None,
        request_source: Literal["standard", "gauntlet"] = "standard",
        forced_battle_type: str | None = None,
        forced_party_type: str | None = None,
        display_format_label: str | None = None,
        show_force_start_button: bool = True,
    ):
        super().__init__(timeout=CHALLENGE_REQUEST_TIMEOUT_SECONDS)
        self.battles_cog = battles_cog
        self.challenger = challenger
        self.requested_format = requested_format
        self.target_user = target_user
        self.request_source = request_source
        self.forced_battle_type = forced_battle_type
        self.forced_party_type = forced_party_type
        self.display_format_label = display_format_label or requested_format
        self.is_resolved = False

        if self.target_user is None and show_force_start_button:
            force_start_button = discord.ui.Button(label="Force Start", style=discord.ButtonStyle.secondary, row=0)
            force_start_button.callback = self._force_start_callback
            self.add_item(force_start_button)

    async def _force_start_callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "⚠️ Force Start is not implemented yet.",
            ephemeral=True,
        )

    async def _can_accept(self, interaction: discord.Interaction) -> tuple[bool, str | None]:
        if interaction.user.id == self.challenger.id:
            return False, "❌ You can't accept your own challenge."
        if self.target_user is not None and interaction.user.id != self.target_user.id:
            return False, "❌ This challenge is not for you."
        return True, None

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.is_resolved:
            await interaction.response.send_message("⚠️ This challenge is already resolved.", ephemeral=True)
            return

        allowed, reason = await self._can_accept(interaction)
        if not allowed:
            await interaction.response.send_message(reason or "❌ You cannot accept this challenge.", ephemeral=True)
            return

        await self.battles_cog._handle_challenge_accept(
            interaction=interaction,
            challenge_view=self,
            challengee=interaction.user,
        )

# ===== BATTLE COG =====
class BattlesCog(commands.Cog):
    """Battle system commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @staticmethod
    def _normalize_party_type(raw_party_type: Any) -> str | None:
        if raw_party_type is None:
            return None
        party_type = str(raw_party_type).strip()
        return party_type if party_type in {"6", "12"} else None

    @staticmethod
    def _resolve_requested_battle_type(requested_format: str, party_type: str) -> str | None:
        request = str(requested_format).strip().lower()
        if request == "1v1":
            return "1v1" if party_type == "6" else None
        if request == "singles":
            if party_type == "6":
                return "3v3-single"
            if party_type == "12":
                return "6v6-single"
            return None
        if request == "doubles":
            if party_type == "6":
                return "4v4-double"
            if party_type == "12":
                return "6v6-double"
            return None
        return None

    @staticmethod
    def _coerce_support_bonus_percent(raw_bonus: Any) -> int:
        try:
            return max(0, int(float(raw_bonus or 0)))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _apply_support_bonus_to_character(character: dict[str, Any], support_bonus_percent: int) -> dict[str, Any]:
        if not isinstance(character, dict):
            return character

        bonus = max(0, int(support_bonus_percent or 0))
        if bonus <= 0:
            return character
        if bool(character.get("_support_bonus_applied", False)):
            return character

        stat_keys = [
            "hp",
            "initiative",
            "physical",
            "mental",
            "social",
            "manipulation",
            "adaptability",
        ]

        for stat_key in stat_keys:
            try:
                base_value = int(character.get(stat_key, 0) or 0)
            except (TypeError, ValueError):
                continue

            boosted_value = max(1, int(round(base_value * (1 + (bonus / 100.0)))))
            character[f"{stat_key}_without_support"] = base_value
            character[stat_key] = boosted_value

        hp_value = int(character.get("hp", 1) or 1)
        character["max_hp"] = hp_value
        character["_support_bonus_applied"] = True
        character["support_bonus_percent"] = bonus
        return character

    def _apply_support_bonus_to_team(self, team: list[dict[str, Any]], support_bonus_percent: int) -> list[dict[str, Any]]:
        bonus = self._coerce_support_bonus_percent(support_bonus_percent)
        if bonus <= 0:
            return team
        for member in team:
            if isinstance(member, dict):
                self._apply_support_bonus_to_character(member, bonus)
        return team

    async def _get_active_party_payload(self, user_id: int) -> dict[str, Any] | None:
        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
        finally:
            await conn.close()

        if not row or not row[0]:
            return None

        try:
            party_data = json.loads(row[0])
        except json.JSONDecodeError:
            return None

        parties = party_data.get("parties", [])
        if not isinstance(parties, list):
            return None

        for index, party in enumerate(parties, start=1):
            if not isinstance(party, dict):
                continue
            if not party.get("is_active", False):
                continue
            return {
                "slot": index,
                "type": self._normalize_party_type(party.get("type")),
                "team": party.get("team", []),
                "support_bonus": self._coerce_support_bonus_percent(party.get("support_bonus", 0)),
            }

        return None

    async def _get_player_collection(self, user_id: int) -> dict[str, Any]:
        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_collection FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
        finally:
            await conn.close()

        if not row or not row[0]:
            return {}

        try:
            payload = json.loads(row[0])
        except json.JSONDecodeError:
            return {}

        return payload if isinstance(payload, dict) else {}

    async def _build_party_lead_character(
        self,
        user_id: int,
        team: Any,
        *,
        selected_position: int | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(team, list) or not team:
            return None

        valid_members = [member for member in team if isinstance(member, dict)]
        if not valid_members:
            return None

        valid_members.sort(key=lambda member: int(member.get("position", 999) or 999))

        lead_member = valid_members[0]
        if isinstance(selected_position, int):
            selected_member = next(
                (
                    member
                    for member in valid_members
                    if int(member.get("position", -1) or -1) == selected_position
                ),
                None,
            )
            if isinstance(selected_member, dict):
                lead_member = selected_member
        char_id_raw = lead_member.get("character_id")
        if char_id_raw is None:
            return None
        try:
            character_id = int(str(char_id_raw).strip())
        except (TypeError, ValueError):
            return None

        base_character = await gacha_db.get_character_by_id(character_id)
        if not isinstance(base_character, dict):
            return None

        merged_character = dict(base_character)

        # Hydrate equipped moves from collection first (source of truth), then fall back to party member payload.
        equipped_move_refs: list[Any] = []
        try:
            equipped_move_refs = await get_character_equipped_moves(user_id, character_id)
        except Exception:
            equipped_move_refs = []
        if not equipped_move_refs:
            raw_member_moves = lead_member.get("moves", [])
            if isinstance(raw_member_moves, list):
                equipped_move_refs = list(raw_member_moves)

        unique_moves = await gacha_db.get_character_specific_moves(character_id)
        basic_moves = await gacha_db.get_basic_moves()
        move_pool = [move for move in [*unique_moves, *basic_moves] if isinstance(move, dict)]
        move_by_id: dict[int, dict[str, Any]] = {}
        for move in move_pool:
            move_id_raw = move.get("id")
            move_id: int
            if isinstance(move_id_raw, int):
                move_id = move_id_raw
            elif isinstance(move_id_raw, str) and move_id_raw.strip().isdigit():
                move_id = int(move_id_raw.strip())
            else:
                continue
            move_by_id[move_id] = move
        move_by_name = {
            str(move.get("name", "")).strip().lower(): move
            for move in move_pool
            if move.get("name")
        }

        resolved_moves: list[dict] = []
        for move_ref in equipped_move_refs:
            if isinstance(move_ref, dict):
                resolved_moves.append(move_ref)
                continue

            resolved_move: dict[str, Any] | None = None
            if isinstance(move_ref, int):
                resolved_move = move_by_id.get(move_ref)
            elif isinstance(move_ref, str):
                key = move_ref.strip().lower()
                if key.isdigit():
                    resolved_move = move_by_id.get(int(key))
                if resolved_move is None:
                    resolved_move = move_by_name.get(key)

            if isinstance(resolved_move, dict):
                resolved_moves.append(resolved_move)

        merged_character["moves"] = resolved_moves

        raw_abilities = await gacha_db.get_character_ability(character_id)
        character_abilities: list[dict[str, Any]] = []
        if isinstance(raw_abilities, list):
            for ability in raw_abilities:
                if isinstance(ability, dict):
                    character_abilities.append(ability)
        merged_character["abilities"] = character_abilities
        if character_abilities:
            apply_character_abilities_to_active_effects(merged_character, character_abilities)

        for stat_key in [
            "hp",
            "initiative",
            "mental",
            "physical",
            "social",
            "manipulation",
            "adaptability",
            "scaling_points",
        ]:
            if stat_key in lead_member:
                try:
                    merged_character[stat_key] = int(lead_member.get(stat_key, merged_character.get(stat_key, 0)) or 0)
                except (TypeError, ValueError):
                    pass

        merged_character["max_hp"] = int(merged_character.get("hp", base_character.get("hp", 1)) or 1)
        merged_character["status"] = None
        merged_character["active_status"] = None
        merged_character["ko"] = False
        merged_character["owner_user_id"] = user_id
        return merged_character

    async def _build_party_battle_team(
        self,
        user_id: int,
        team: Any,
        *,
        team_size: int,
    ) -> list[dict[str, Any]] | None:
        """Build an ordered battle team by party position using hydrated character payloads."""
        if not isinstance(team, list) or not team:
            return None

        try:
            resolved_team_size = max(1, int(team_size or 1))
        except (TypeError, ValueError):
            resolved_team_size = 1

        members = [member for member in team if isinstance(member, dict)]
        if not members:
            return None

        members.sort(key=lambda member: int(member.get("position", 999) or 999))
        selected_members = members[:resolved_team_size]
        if len(selected_members) < resolved_team_size:
            return None

        built_team: list[dict[str, Any]] = []
        for member in selected_members:
            position_raw = member.get("position")
            if isinstance(position_raw, int):
                selected_position = position_raw
            elif isinstance(position_raw, str) and position_raw.strip().isdigit():
                selected_position = int(position_raw.strip())
            else:
                return None

            character = await self._build_party_lead_character(
                user_id,
                team,
                selected_position=selected_position,
            )
            if not isinstance(character, dict):
                return None
            built_team.append(character)

        return built_team

    async def _validate_challenge_party(
        self,
        *,
        user_id: int,
        requested_format: str,
    ) -> tuple[bool, str | None, dict[str, Any] | None, str | None]:
        payload = await self._get_active_party_payload(user_id)
        if payload is None:
            return False, "❌ You need an active party to battle.", None, None

        party_type = payload.get("type")
        if party_type not in {"6", "12"}:
            return False, "❌ Your active party has an invalid type. Set it to 6 or 12 first.", None, None

        resolved_battle_type = self._resolve_requested_battle_type(requested_format, party_type)
        if resolved_battle_type is None:
            return False, f"❌ {requested_format} is incompatible with your active party type ({party_type}).", None, None

        team = payload.get("team", [])
        if not isinstance(team, list) or not team:
            return False, "❌ Your active party has no characters.", None, None

        return True, None, payload, resolved_battle_type

    async def _build_party_preview_team(self, team: Any) -> list[dict[str, Any]]:
        """Build sorted party preview entries with resolved character names for pre-battle ordering."""
        if not isinstance(team, list):
            return []

        members = [member for member in team if isinstance(member, dict)]
        members.sort(key=lambda member: int(member.get("position", 999) or 999))
        if not members:
            return []

        all_characters = await gacha_db.get_all_characters()
        char_name_by_id: dict[int, str] = {}
        if isinstance(all_characters, list):
            for character in all_characters:
                if not isinstance(character, dict):
                    continue
                raw_id = character.get("id")
                if isinstance(raw_id, int):
                    char_name_by_id[raw_id] = str(character.get("name") or "Unknown")
                elif isinstance(raw_id, str) and raw_id.strip().isdigit():
                    char_name_by_id[int(raw_id.strip())] = str(character.get("name") or "Unknown")

        preview_entries: list[dict[str, Any]] = []
        for member in members:
            position_raw = member.get("position")
            if isinstance(position_raw, int):
                position = position_raw
            elif isinstance(position_raw, str) and position_raw.strip().isdigit():
                position = int(position_raw.strip())
            else:
                continue

            char_id: int | None = None
            char_id_raw = member.get("character_id")
            if isinstance(char_id_raw, int):
                char_id = char_id_raw
            elif isinstance(char_id_raw, str) and char_id_raw.strip().isdigit():
                char_id = int(char_id_raw.strip())

            resolved_name = str(member.get("name") or "").strip()
            if not resolved_name and isinstance(char_id, int):
                resolved_name = char_name_by_id.get(char_id, "Unknown")
            if not resolved_name:
                resolved_name = "Unknown"

            star_power_raw = member.get("star_power", 0)
            try:
                star_power = int(star_power_raw or 0)
            except (TypeError, ValueError):
                star_power = 0

            preview_entries.append(
                {
                    "position": position,
                    "character_id": char_id,
                    "name": resolved_name,
                    "star_power": max(0, star_power),
                }
            )

        return preview_entries

    @app_commands.command(name="battle", description="Challenge a player to a PvP battle")
    @app_commands.describe(
        format="Battle format request",
        user="Optional specific user to challenge",
    )
    async def challenge(
        self,
        interaction: discord.Interaction,
        format: Literal["1v1", "singles", "doubles"],
        user: discord.User | None = None,
    ):
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        challenger = interaction.user
        if user is not None and user.id == challenger.id:
            await interaction.response.send_message("❌ You can't challenge yourself.", ephemeral=True)
            return
        if user is not None and user.bot:
            await interaction.response.send_message("❌ You can't challenge a bot.", ephemeral=True)
            return

        ok, reason, challenger_payload, _ = await self._validate_challenge_party(
            user_id=challenger.id,
            requested_format=format,
        )
        if not ok:
            await interaction.response.send_message(reason or "❌ Challenge validation failed.", ephemeral=True)
            return

        if user is not None:
            target_ok, target_reason, target_payload, _ = await self._validate_challenge_party(
                user_id=user.id,
                requested_format=format,
            )
            if not target_ok:
                await interaction.response.send_message(
                    f"❌ Challenge failed: {user.display_name} is not eligible right now. {target_reason}",
                    ephemeral=True,
                )
                return
            if isinstance(target_payload, dict) and isinstance(challenger_payload, dict) and target_payload.get("type") != challenger_payload.get("type"):
                await interaction.response.send_message(
                    "❌ Challenge failed: both active parties must use the same party type (6 or 12).",
                    ephemeral=True,
                )
                return

        format_label_map = {
            "1v1": "1v1",
            "singles": "Singles",
            "doubles": "Doubles",
        }
        party_type_label_map = {
            "6": "Small Party",
            "12": "Large Party",
        }
        requested_label = format_label_map.get(str(format).lower(), str(format))
        party_type_raw = str(challenger_payload.get("type")) if isinstance(challenger_payload, dict) else ""
        party_type_label = party_type_label_map.get(party_type_raw, "Unknown Party")

        challenge_embed = build_challenge_creation_embed(
            title=f"⚔️ {requested_label} Challenge",
            challenger_display_name=challenger.display_name,
            party_type_label=party_type_label,
            target_user=user,
        )
        challenge_view = ChallengeRequestView(
            battles_cog=self,
            challenger=challenger,
            requested_format=format,
            target_user=user,
            request_source="standard",
        )
        await interaction.response.send_message(embed=challenge_embed, view=challenge_view)

    async def _handle_challenge_accept(
        self,
        *,
        interaction: discord.Interaction,
        challenge_view: ChallengeRequestView,
        challengee: discord.abc.User,
    ) -> None:
        challenger = challenge_view.challenger
        requested_format = challenge_view.requested_format

        is_gauntlet_request = challenge_view.request_source == "gauntlet"
        if is_gauntlet_request:
            challenger_ok, challenger_reason, challenger_payload, challenger_resolved_type = await validate_gauntlet_challenge_party(
                user_id=challenger.id,
                gauntlet_battle_type=str(challenge_view.forced_battle_type or ""),
                required_party_type=str(challenge_view.forced_party_type or "6"),
                normalize_party_type=self._normalize_party_type,
            )
        else:
            challenger_ok, challenger_reason, challenger_payload, challenger_resolved_type = await self._validate_challenge_party(
                user_id=challenger.id,
                requested_format=requested_format,
            )
        if not challenger_ok:
            if challenge_view.target_user is not None:
                challenge_view.is_resolved = True
                for item in challenge_view.children:
                    cast(Any, item).disabled = True
                await interaction.response.edit_message(
                    content=f"❌ Challenge expired: challenger is no longer eligible. {challenger_reason}",
                    view=challenge_view,
                )
                return
            await interaction.response.send_message(
                f"❌ Challenge failed: challenger is no longer eligible. {challenger_reason}",
                ephemeral=True,
            )
            return

        if not isinstance(challenger_payload, dict):
            await interaction.response.send_message(
                "❌ Challenge failed: challenger party data is unavailable.",
                ephemeral=True,
            )
            return

        if is_gauntlet_request:
            challengee_ok, challengee_reason, challengee_payload, challengee_resolved_type = await validate_gauntlet_challenge_party(
                user_id=challengee.id,
                gauntlet_battle_type=str(challenge_view.forced_battle_type or ""),
                required_party_type=str(challenge_view.forced_party_type or "6"),
                normalize_party_type=self._normalize_party_type,
            )
        else:
            challengee_ok, challengee_reason, challengee_payload, challengee_resolved_type = await self._validate_challenge_party(
                user_id=challengee.id,
                requested_format=requested_format,
            )
        if not challengee_ok:
            await interaction.response.send_message(
                f"❌ You can't accept this challenge: {challengee_reason}",
                ephemeral=True,
            )
            return

        if not isinstance(challengee_payload, dict):
            await interaction.response.send_message(
                "❌ Challenge failed: challengee party data is unavailable.",
                ephemeral=True,
            )
            return

        if challenger_payload.get("type") != challengee_payload.get("type"):
            await interaction.response.send_message(
                "❌ You can't accept this challenge: active party types must match between both players.",
                ephemeral=True,
            )
            return

        if challenger_resolved_type != challengee_resolved_type:
            await interaction.response.send_message(
                "❌ Challenge resolution mismatch. Please try challenging again.",
                ephemeral=True,
            )
            return

        resolved_type = challenger_resolved_type

        challenger_preview_team = await self._build_party_preview_team(challenger_payload.get("team", []))
        challengee_preview_team = await self._build_party_preview_team(challengee_payload.get("team", []))
        if not challenger_preview_team or not challengee_preview_team:
            await interaction.response.send_message(
                "❌ Could not resolve one or both active parties for battle order selection.",
                ephemeral=True,
            )
            return

        challenge_view.is_resolved = True
        for item in challenge_view.children:
            cast(Any, item).disabled = True

        battle_label = str(challenge_view.display_format_label or requested_format)
        order_view = BattleOrderSelectionView(
            battles_cog=self,
            challenger=challenger,
            challengee=challengee,
            challenger_payload=challenger_payload,
            challengee_payload=challengee_payload,
            challenger_preview_team=challenger_preview_team,
            challengee_preview_team=challengee_preview_team,
            resolved_battle_type=resolved_type,
            battle_label=battle_label,
            request_source=challenge_view.request_source,
        )
        await interaction.response.edit_message(embed=order_view._build_progress_embed(), view=order_view)
        if interaction.message is not None:
            order_view.progress_message = interaction.message

# =============== COG SETUP ===============
async def setup(bot: commands.Bot):
    await bot.add_cog(BattlesCog(bot))