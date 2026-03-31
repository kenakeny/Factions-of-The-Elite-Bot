"""
Gauntlet Cog
Contains Gauntlet-specific UI/workflow.
"""

from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
import json
import re
import time
from typing import TYPE_CHECKING, Any, Callable, cast
import discord
from discord import app_commands
from discord.ext import commands
from config import (
    CATEGORY_ERROR_MESSAGE,
    GAUNTLET_FACTION_MULTIPLIERS,
    GAUNTLET_POINTS,
    GAUNTLET_REWARDS,
)
from cogs.fote import in_faction_category, ensure_not_faction_chat_channel
from data_utils import fote_database as fote_db
from data_utils.fote_database import (
    clear_gauntlet_runtime_state,
    get_async_connection,
    load_gauntlet_runtime_state,
    reset_all_gauntlet_points,
    save_gauntlet_runtime_state,
    get_gauntlet_points,
    add_stardust,
    get_stardust,
    add_faction_points,
)
from utils.gacha_utils import calculate_support_bonus

if TYPE_CHECKING:
    from cogs.party import PartyCog

GAUNTLET_SLOT = 11
GAUNTLET_PARTY_NAME = "Gauntlet Party"
GAUNTLET_FORMATS = ("1v1", "3v3-single", "4v4-double", "6v6-single", "6v6-double")
DEFAULT_GAUNTLET_FORMAT = "1v1"

@dataclass(slots=True)
class GauntletEventState:
    battle_format: str
    registration_end_ts: int
    registration_limit: int
    event_end_ts: int
    guild_id: int
    channel_id: int
    registered_user_ids: set[int] = field(default_factory=set)
    started: bool = False
    closed: bool = False

_gauntlet_menu_versions: dict[int, int] = {}
_active_gauntlet_event: GauntletEventState | None = None
_persisted_gauntlet_format: str | None = None

def _now_ts() -> int:
    return int(time.time())


def _build_gauntlet_setup_embed(
    *,
    battle_format: str,
    registration_end_ts: int,
    registration_limit: int,
    event_end_ts: int,
) -> discord.Embed:
    format_label = str(battle_format or DEFAULT_GAUNTLET_FORMAT).replace("-", " ").upper()
    embed = discord.Embed(
        title="🥊 Gauntlet setup complete.",
        color=discord.Color.magenta(),
    )
    embed.add_field(name="Format", value=format_label, inline=True)
    embed.add_field(name="Registration closes", value=f"<t:{registration_end_ts}:f>", inline=True)
    embed.add_field(name="Registration cap", value=f"{registration_limit} players", inline=True)
    embed.add_field(name="Gauntlet ends", value=f"<t:{event_end_ts}:f>", inline=True)
    embed.add_field(name="Registration", value="Use `/gauntlet-register` to join.", inline=False)
    return embed


def _build_gauntlet_started_embed(*, event_end_ts: int, started_via_cap: bool = False) -> discord.Embed:
    description = "Registered players can now use `/gauntlet-battle`."
    if started_via_cap:
        description = "Registration cap was reached early. Registered players can now use `/gauntlet-battle`."

    embed = discord.Embed(
        title="🥊 Gauntlet has started!",
        description=description,
        color=discord.Color.magenta(),
    )
    embed.add_field(name="Ends", value=f"<t:{event_end_ts}:f>", inline=False)
    return embed


def _build_gauntlet_cancelled_embed(*, registration_count: int) -> discord.Embed:
    embed = discord.Embed(
        title="❌ Gauntlet cancelled.",
        description="Registration closed with fewer than 2 participants.",
        color=discord.Color.red(),
    )
    embed.add_field(name="Registered", value=str(registration_count), inline=True)
    embed.add_field(name="Required", value="2", inline=True)
    return embed


class GauntletLeaderboardView(discord.ui.View):
    """Simple paginated leaderboard view for gauntlet standings."""

    def __init__(self, embeds: list[discord.Embed]):
        super().__init__(timeout=600)
        self.embeds = embeds
        self.page = 0
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= len(self.embeds) - 1

    async def _apply_page(self, interaction: discord.Interaction) -> None:
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.page], view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.page <= 0:
            await interaction.response.defer()
            return
        self.page -= 1
        await self._apply_page(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.page >= len(self.embeds) - 1:
            await interaction.response.defer()
            return
        self.page += 1
        await self._apply_page(interaction)

    async def on_timeout(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True


def set_current_gauntlet_format(battle_format: str) -> None:
    global _persisted_gauntlet_format
    normalized = str(battle_format or "").strip().lower()
    if normalized in GAUNTLET_FORMATS:
        _persisted_gauntlet_format = normalized


def _parse_timestamp_input(value: str) -> int | None:
    raw = str(value or "").strip()
    if raw.isdigit():
        try:
            ts = int(raw)
        except ValueError:
            return None
        return ts if ts > 0 else None

    match = re.fullmatch(r"<t:(\d+):[a-zA-Z]>", raw)
    if not match:
        return None

    try:
        ts = int(match.group(1))
    except ValueError:
        return None
    return ts if ts > 0 else None


def get_active_gauntlet_event() -> GauntletEventState | None:
    state = _active_gauntlet_event
    if state is None:
        return None
    if state.closed:
        return None
    if _now_ts() >= state.event_end_ts:
        return None
    return state


def is_user_registered_for_active_gauntlet(user_id: int) -> bool:
    state = get_active_gauntlet_event()
    if state is None:
        return False
    return int(user_id) in state.registered_user_ids


def validate_user_for_gauntlet_battle(user_id: int) -> tuple[bool, str | None]:
    state = get_active_gauntlet_event()
    if state is None:
        return False, "❌ There is no active Gauntlet right now."
    has_started = bool(
        state.started
        or _now_ts() >= state.registration_end_ts
        or len(state.registered_user_ids) >= state.registration_limit
    )
    if not has_started:
        return False, "❌ This Gauntlet is still in registration. Battles open once registration ends or the cap is reached."
    if int(user_id) not in state.registered_user_ids:
        return False, "❌ You are not registered for the current Gauntlet."
    return True, None


async def calculate_gauntlet_point_delta(
    *,
    winner_user_id: int,
    loser_user_id: int,
    winner_kos_dealt: int,
    loser_kos_dealt: int,
    loser_team: list[dict],
    battle_format: str = "1v1",
) -> tuple[int, int]:
    """
    Calculate gauntlet point deltas for winner and loser.
    Returns (winner_delta, loser_delta).
    
    - opponent_kos_taken is inferred from loser_team KO count.
    - same faction applies multipliers to both deltas.
    - 1v1 battles do not receive win_no_ko_taken or loss_no_ko_dealt bonuses.
    """
    winner_faction = await fote_db.get_player_faction(winner_user_id)
    loser_faction = await fote_db.get_player_faction(loser_user_id)
    is_same_faction = (
        winner_faction is not None
        and loser_faction is not None
        and str(winner_faction).strip().lower() == str(loser_faction).strip().lower()
    )

    loser_kos_taken = sum(1 for member in loser_team if isinstance(member, dict) and member.get("ko", False))

    normalized_format = str(battle_format).strip().lower()
    is_one_v_one = "1v1" in normalized_format or normalized_format == "1v1"

    winner_delta = GAUNTLET_POINTS["win"]
    winner_delta += winner_kos_dealt * GAUNTLET_POINTS["ko_dealt"]
    if loser_kos_taken == 0 and not is_one_v_one:
        winner_delta += GAUNTLET_POINTS["win_no_ko_taken"]

    loser_delta = GAUNTLET_POINTS["loss"]
    loser_delta -= loser_kos_taken * abs(GAUNTLET_POINTS["ko_taken"])
    if loser_kos_dealt == 0 and not is_one_v_one:
        loser_delta += GAUNTLET_POINTS["loss_no_ko_dealt"]

    if is_same_faction:
        winner_delta = int(winner_delta * GAUNTLET_FACTION_MULTIPLIERS["same_faction_gains"])
        loser_delta = int(loser_delta * GAUNTLET_FACTION_MULTIPLIERS["same_faction_losses"])

    return winner_delta, loser_delta


def get_current_gauntlet_format() -> str:
    """Return the currently active Gauntlet battle format."""
    state = get_active_gauntlet_event()
    if state is not None and str(state.battle_format or "").strip().lower() in GAUNTLET_FORMATS:
        return str(state.battle_format).strip().lower()

    if _persisted_gauntlet_format in GAUNTLET_FORMATS:
        return cast(str, _persisted_gauntlet_format)

    return DEFAULT_GAUNTLET_FORMAT


def resolve_gauntlet_party_type_for_format(battle_format: str) -> str:
    """Map a Gauntlet format to required party type."""
    normalized = str(battle_format or "").strip().lower()
    if normalized in {"1v1", "3v3-single", "4v4-double"}:
        return "6"
    if normalized in {"6v6-single", "6v6-double"}:
        return "12"
    return "6"


def resolve_request_format_from_gauntlet_battle_type(battle_type: str) -> str:
    normalized = str(battle_type or "").strip().lower()
    if normalized == "1v1":
        return "1v1"
    if normalized in {"3v3-single", "6v6-single"}:
        return "singles"
    if normalized in {"4v4-double", "6v6-double"}:
        return "doubles"
    return "1v1"


async def _get_party_payload_by_slot(
    user_id: int,
    slot: int,
    *,
    normalize_party_type: Callable[[Any], str | None],
) -> dict[str, Any] | None:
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
    if slot < 1 or slot > len(parties):
        return None

    party = parties[slot - 1]
    if not isinstance(party, dict):
        return None

    return {
        "slot": slot,
        "type": normalize_party_type(party.get("type")),
        "team": party.get("team", []),
        "is_unlocked": bool(party.get("is_unlocked", False)),
        "support_bonus": int(party.get("support_bonus", 0) or 0),
    }


async def validate_gauntlet_challenge_party(
    *,
    user_id: int,
    gauntlet_battle_type: str,
    required_party_type: str,
    normalize_party_type: Callable[[Any], str | None],
) -> tuple[bool, str | None, dict[str, Any] | None, str | None]:
    can_battle, battle_reason = validate_user_for_gauntlet_battle(user_id)
    if not can_battle:
        return False, battle_reason, None, None

    await ensure_gauntlet_party_exists(user_id)

    payload = await _get_party_payload_by_slot(
        user_id,
        GAUNTLET_SLOT,
        normalize_party_type=normalize_party_type,
    )
    if payload is None:
        return False, "❌ Your Gauntlet party could not be found.", None, None
    if not payload.get("is_unlocked", False):
        return False, "❌ Your Gauntlet party is locked.", None, None

    party_type = payload.get("type")
    if party_type != required_party_type:
        return (
            False,
            f"❌ Your Gauntlet party type must be {required_party_type} for this Gauntlet format.",
            None,
            None,
        )

    team = payload.get("team", [])
    if not isinstance(team, list) or not team:
        return False, "❌ Your Gauntlet party has no characters.", None, None

    valid_members = [member for member in team if isinstance(member, dict)]
    team_size_required = {
        "1v1": 1,
        "3v3-single": 3,
        "4v4-double": 4,
        "6v6-single": 6,
        "6v6-double": 6,
    }.get(str(gauntlet_battle_type).strip().lower(), 1)
    if len(valid_members) < team_size_required:
        return (
            False,
            f"❌ Your Gauntlet party needs at least {team_size_required} characters for this format.",
            None,
            None,
        )

    return True, None, payload, gauntlet_battle_type


def is_gauntlet_slot(slot: int | None) -> bool:
    try:
        return int(slot or 0) == GAUNTLET_SLOT
    except (TypeError, ValueError):
        return False


def resolve_party_context(slot: int, context: str) -> str:
    """Force Gauntlet slot to use Gauntlet context."""
    return "gauntlet" if is_gauntlet_slot(slot) else context


def resolve_party_name(slot: int, stored_name: str | None, is_active: bool = False) -> str:
    """Resolve display party name for a given slot."""
    if is_gauntlet_slot(slot):
        return GAUNTLET_PARTY_NAME

    party_name = stored_name or "Unnamed Party"
    if is_active:
        party_name = f"{party_name} • ACTIVE ✅"
    return party_name


def format_party_footer(slot: int, party_type: str) -> str:
    if is_gauntlet_slot(slot):
        return f"Gauntlet Party • Type: {party_type}"
    return f"Slot {slot}/10 • Type: {party_type}"


def should_use_ephemeral_party_panel(context: str) -> bool:
    return str(context).strip().lower() == "gauntlet"


def should_use_ephemeral_training_battle(slot: int | None) -> bool:
    return is_gauntlet_slot(slot)


def should_attach_gauntlet_fallback(slot: int, has_party_type: bool, has_files: bool, has_embeds: bool) -> bool:
    return is_gauntlet_slot(slot) and has_party_type and (not has_files) and has_embeds


def resolve_menu_version_for_display(slot: int, user_id: int, provided_version: int | None) -> int | None:
    if not is_gauntlet_slot(slot):
        return None
    if provided_version is not None:
        return provided_version
    return peek_gauntlet_menu_version(user_id)


async def refresh_if_gauntlet_slot(
    party_cog: "PartyCog",
    interaction: discord.Interaction,
    user_id: int,
    slot: int,
) -> bool:
    """Refresh Gauntlet panel if this slot is the Gauntlet slot."""
    if not is_gauntlet_slot(slot):
        return False
    await send_new_gauntlet_panel(party_cog, interaction, user_id)
    return True


def peek_gauntlet_menu_version(user_id: int) -> int:
    return _gauntlet_menu_versions.get(user_id, 0)


def bump_gauntlet_menu_version(user_id: int) -> int:
    new_version = peek_gauntlet_menu_version(user_id) + 1
    _gauntlet_menu_versions[user_id] = new_version
    return new_version


async def ensure_gauntlet_party_exists(user_id: int) -> None:
    """Ensure the hidden Gauntlet slot exists and enforces a fixed Gauntlet name."""
    conn = await get_async_connection()

    try:
        async with conn.execute(
            "SELECT gacha_parties FROM players WHERE player_id = ?",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()

        if not row:
            return

        parties_data = json.loads(row[0] or "{}")
        parties_list = parties_data.get("parties", [])
        if not isinstance(parties_list, list):
            parties_list = []

        changed = False

        while len(parties_list) < GAUNTLET_SLOT:
            slot_num = len(parties_list) + 1
            parties_list.append(
                {
                    "slot": slot_num,
                    "name": None,
                    "type": None,
                    "support_bonus": 0,
                    "team": [],
                    "is_unlocked": False,
                    "is_active": False,
                    "created_at": None,
                    "updated_at": None,
                }
            )
            changed = True

        gauntlet_party = parties_list[GAUNTLET_SLOT - 1]
        required_type = resolve_gauntlet_party_type_for_format(get_current_gauntlet_format())
        max_positions = int(required_type)

        raw_team = gauntlet_party.get("team", [])
        team = [member for member in raw_team if isinstance(member, dict)] if isinstance(raw_team, list) else []
        filtered_team = [
            member
            for member in team
            if 1 <= int(member.get("position", 0) or 0) <= max_positions
        ]

        gauntlet_party["slot"] = GAUNTLET_SLOT
        gauntlet_party["name"] = GAUNTLET_PARTY_NAME
        gauntlet_party["type"] = required_type
        gauntlet_party["team"] = filtered_team
        gauntlet_party["support_bonus"] = calculate_support_bonus(filtered_team)
        gauntlet_party["is_unlocked"] = True
        gauntlet_party["is_active"] = False
        changed = True

        if changed:
            parties_data["parties"] = parties_list
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), user_id),
            )
            await conn.commit()

    except Exception:
        pass
    finally:
        await conn.close()


async def reset_all_gauntlet_parties_for_format(battle_format: str) -> None:
    """Set all Gauntlet parties to the required type and clear teams."""
    required_type = resolve_gauntlet_party_type_for_format(battle_format)
    conn = await get_async_connection()

    try:
        async with conn.execute(
            "SELECT player_id, gacha_parties FROM players"
        ) as cursor:
            rows = await cursor.fetchall()

        for row in rows:
            if not row or len(row) < 2:
                continue

            player_id = row[0]
            raw_parties = row[1]
            try:
                parties_data = json.loads(raw_parties or "{}")
            except json.JSONDecodeError:
                continue

            parties_list = parties_data.get("parties", [])
            if not isinstance(parties_list, list):
                parties_list = []

            while len(parties_list) < GAUNTLET_SLOT:
                slot_num = len(parties_list) + 1
                parties_list.append(
                    {
                        "slot": slot_num,
                        "name": None,
                        "type": None,
                        "support_bonus": 0,
                        "team": [],
                        "is_unlocked": False,
                        "is_active": False,
                        "created_at": None,
                        "updated_at": None,
                    }
                )

            gauntlet_party = parties_list[GAUNTLET_SLOT - 1]
            if not isinstance(gauntlet_party, dict):
                gauntlet_party = {}
                parties_list[GAUNTLET_SLOT - 1] = gauntlet_party

            gauntlet_party["slot"] = GAUNTLET_SLOT
            gauntlet_party["name"] = GAUNTLET_PARTY_NAME
            gauntlet_party["type"] = required_type
            gauntlet_party["team"] = []
            gauntlet_party["support_bonus"] = 0
            gauntlet_party["is_unlocked"] = True
            gauntlet_party["is_active"] = False

            parties_data["parties"] = parties_list
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), player_id),
            )

        await conn.commit()
    except Exception:
        pass
    finally:
        await conn.close()


async def send_new_gauntlet_panel(party_cog: "PartyCog", interaction: discord.Interaction, user_id: int) -> None:
    """Send a fresh Gauntlet panel and invalidate older Gauntlet menus."""
    gauntlet_version = bump_gauntlet_menu_version(user_id)
    embeds, files, view = await party_cog._generate_party_display(
        user_id,
        GAUNTLET_SLOT,
        user_id,
        context="gauntlet",
        gauntlet_version=gauntlet_version,
    )

    if not embeds:
        await interaction.followup.send("❌ Error loading party data.", ephemeral=True)
        return

    if view is None:
        if files:
            await interaction.followup.send(embeds=embeds, files=files, ephemeral=True)
        else:
            await interaction.followup.send(embeds=embeds, ephemeral=True)
        return

    if files:
        await interaction.followup.send(embeds=embeds, files=files, view=view, ephemeral=True)
    else:
        await interaction.followup.send(embeds=embeds, view=view, ephemeral=True)


class GauntletPartyView(discord.ui.View):
    """View for /gauntlet-party command with fixed non-paginated controls."""

    def __init__(
        self,
        user_id: int,
        slot: int,
        current_name: str,
        current_type: str | None = None,
        party_cog: Any = None,
        menu_version: int | None = None,
    ):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.slot = slot
        self.current_name = current_name
        self.current_type = current_type
        self.party_cog = party_cog
        self.menu_version = menu_version

        if current_type is None:
            self.edit_character.disabled = True
            self.add_character.disabled = True
            self.remove_character.disabled = True

    async def _is_stale(self, interaction: discord.Interaction) -> bool:
        current_version = peek_gauntlet_menu_version(self.user_id)
        if self.menu_version is not None and self.menu_version != current_version:
            await interaction.response.send_message(
                "⚠️ This Gauntlet menu is outdated. Use /gauntlet-party for the latest panel.",
                ephemeral=True,
            )
            return True
        return False

    @discord.ui.button(label="Copy Party", style=discord.ButtonStyle.secondary, row=0)
    async def copy_party(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        if await self._is_stale(interaction):
            return

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,),
            ) as cursor:
                row = await cursor.fetchone()

            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return

            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            standard_parties = parties_list[:10]

            unlocked_slots = [
                slot_index
                for slot_index, party in enumerate(standard_parties, start=1)
                if isinstance(party, dict) and party.get("is_unlocked", False)
            ]

            required_type = resolve_gauntlet_party_type_for_format(get_current_gauntlet_format())
            compatible_slots = [
                slot_index
                for slot_index in unlocked_slots
                if str((standard_parties[slot_index - 1] or {}).get("type") or "").strip() == required_type
            ]

            if not unlocked_slots:
                await interaction.response.send_message(
                    "❌ You need at least one unlocked standard party to copy from.",
                    ephemeral=True,
                )
                return

            if not compatible_slots:
                await interaction.response.send_message(
                    "❌ You have no compatible standard parties for the current Gauntlet format.",
                    ephemeral=True,
                )
                return

            slot_party_map = {
                slot_index: party
                for slot_index, party in enumerate(standard_parties, start=1)
                if isinstance(party, dict) and slot_index in compatible_slots
            }

            if len(parties_list) >= GAUNTLET_SLOT and isinstance(parties_list[GAUNTLET_SLOT - 1], dict):
                slot_party_map[GAUNTLET_SLOT] = parties_list[GAUNTLET_SLOT - 1]

            from cogs.party import CopyPartySelectionView, _build_copy_party_slot_option

            slot_options = [
                _build_copy_party_slot_option(slot_index, slot_party_map[slot_index])
                for slot_index in compatible_slots
                if slot_index in slot_party_map
            ]

            view = CopyPartySelectionView(
                user_id=self.user_id,
                slot_options=slot_options,
                slot_party_map=slot_party_map,
                copy_from_slot=None,
                copy_to_slot=GAUNTLET_SLOT,
                hardened_from=False,
                hardened_to=True,
            )

            await interaction.response.send_message(
                embed=view.build_embed(),
                view=view,
                ephemeral=True,
            )
        except (json.JSONDecodeError, TypeError):
            await interaction.response.send_message("❌ Failed to read party data.", ephemeral=True)
        finally:
            await conn.close()

    @discord.ui.button(label="Edit Character", style=discord.ButtonStyle.primary, row=0)
    async def edit_character(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        if await self._is_stale(interaction):
            return

        if interaction.message is None:
            await interaction.response.send_message("❌ Unable to open edit menu from this message.", ephemeral=True)
            return

        from cogs.party import EditPartyActionView

        party_name = GAUNTLET_PARTY_NAME
        embed = discord.Embed(
            title=f"Edit Party — {party_name}",
            description="Choose an action below. These changes only affect this party.",
            color=discord.Color.magenta(),
        )
        embed.add_field(
            name="**Change Moves**",
            value=(
                "Edit a character's equipped moves.\n\n"
                "**Swap**\n"
                "Swap two characters' positions."
            ),
            inline=True,
        )
        embed.add_field(
            name="**Train Stats**",
            value=(
                "Train a character's stats.\n\n"
                "**Reset Stats**\n"
                "Reset all training done on a character."
            ),
            inline=True,
        )
        embed.set_footer(text="Tip: You can cancel any edit step.")

        view = EditPartyActionView(self.user_id, self.slot, interaction.message, interaction)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="Add Character", style=discord.ButtonStyle.success, row=1)
    async def add_character(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        if await self._is_stale(interaction):
            return

        if interaction.message is None:
            await interaction.response.send_message("❌ Unable to open add-character modal from this message.", ephemeral=True)
            return

        from cogs.party import PartySearchModal

        modal = PartySearchModal(self.user_id, self.slot, interaction.message)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Remove Character", style=discord.ButtonStyle.danger, row=1)
    async def remove_character(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        if await self._is_stale(interaction):
            return

        if interaction.message is None:
            await interaction.response.send_message("❌ Unable to open remove-character modal from this message.", ephemeral=True)
            return

        from cogs.party import RemoveCharacterModal

        modal = RemoveCharacterModal(self.user_id, self.slot, interaction.message)
        await interaction.response.send_modal(modal)


class GauntletCog(commands.Cog):
    """Gauntlet commands and gauntlet-party management."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._gauntlet_start_task: asyncio.Task[None] | None = None
        self._gauntlet_end_task: asyncio.Task[None] | None = None

    def _cancel_gauntlet_tasks(self) -> None:
        if self._gauntlet_start_task is not None:
            self._gauntlet_start_task.cancel()
            self._gauntlet_start_task = None
        if self._gauntlet_end_task is not None:
            self._gauntlet_end_task.cancel()
            self._gauntlet_end_task = None

    @staticmethod
    def _state_to_payload(state: GauntletEventState) -> dict[str, Any]:
        return {
            "battle_format": state.battle_format,
            "registration_end_ts": state.registration_end_ts,
            "registration_limit": state.registration_limit,
            "event_end_ts": state.event_end_ts,
            "guild_id": state.guild_id,
            "channel_id": state.channel_id,
            "registered_user_ids": sorted(state.registered_user_ids),
            "started": state.started,
            "closed": state.closed,
        }

    @staticmethod
    def _payload_to_state(payload: dict[str, Any]) -> GauntletEventState | None:
        try:
            battle_format = str(payload.get("battle_format") or "").strip().lower()
            if battle_format not in GAUNTLET_FORMATS:
                battle_format = DEFAULT_GAUNTLET_FORMAT

            return GauntletEventState(
                battle_format=battle_format,
                registration_end_ts=int(payload.get("registration_end_ts") or 0),
                registration_limit=int(payload.get("registration_limit") or 0),
                event_end_ts=int(payload.get("event_end_ts") or 0),
                guild_id=int(payload.get("guild_id") or 0),
                channel_id=int(payload.get("channel_id") or 0),
                registered_user_ids={
                    int(user_id)
                    for user_id in cast(list[Any], payload.get("registered_user_ids", []))
                    if isinstance(user_id, int) or str(user_id).isdigit()
                },
                started=bool(payload.get("started", False)),
                closed=bool(payload.get("closed", False)),
            )
        except (TypeError, ValueError):
            return None

    async def _persist_active_state(self) -> None:
        state = get_active_gauntlet_event()
        if state is None:
            await clear_gauntlet_runtime_state()
            return
        await save_gauntlet_runtime_state(self._state_to_payload(state))

    async def _load_persisted_state(self) -> None:
        global _active_gauntlet_event

        payload = await load_gauntlet_runtime_state()
        if not isinstance(payload, dict):
            _active_gauntlet_event = None
            return

        restored_state = self._payload_to_state(payload)
        if restored_state is None:
            _active_gauntlet_event = None
            await clear_gauntlet_runtime_state()
            return

        set_current_gauntlet_format(restored_state.battle_format)

        now = _now_ts()
        if restored_state.closed or now >= restored_state.event_end_ts:
            _active_gauntlet_event = None
            await clear_gauntlet_runtime_state()
            return

        _active_gauntlet_event = restored_state
        await self._persist_active_state()
        self._schedule_gauntlet_lifecycle_tasks()

    async def _build_gauntlet_leaderboard_embeds(self, state: GauntletEventState) -> list[discord.Embed]:
        participant_ids = sorted({int(user_id) for user_id in state.registered_user_ids})
        if not participant_ids:
            empty_embed = discord.Embed(
                title="🏆 Gauntlet Final Standings",
                description="No registered participants.",
                color=discord.Color.magenta(),
            )
            empty_embed.set_footer(text="Page 1/1")
            return [empty_embed]

        rows: list[tuple[int, int]] = []
        for user_id in participant_ids:
            points = int(await fote_db.get_gauntlet_points(user_id) or 0)
            rows.append((user_id, points))

        rows.sort(key=lambda item: (-item[1], item[0]))

        embeds: list[discord.Embed] = []
        page_size = 20
        total_pages = max(1, (len(rows) + page_size - 1) // page_size)
        for page_index in range(total_pages):
            start = page_index * page_size
            end = min(start + page_size, len(rows))
            lines: list[str] = []
            for rank, (user_id, points) in enumerate(rows[start:end], start=start + 1):
                lines.append(f"**{rank}.** <@{user_id}> — **{points}** pts")

            embed = discord.Embed(
                title="🏆 Gauntlet Final Standings",
                description="\n".join(lines) if lines else "No standings available.",
                color=discord.Color.magenta(),
            )
            embed.set_footer(text=f"Page {page_index + 1}/{total_pages}")
            embeds.append(embed)

        return embeds

    async def _announce_to_channel(
        self,
        channel_id: int,
        message: str | None = None,
        *,
        embed: discord.Embed | None = None,
        ping_everyone: bool = False,
    ) -> None:
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                channel = None

        if channel is None or not hasattr(channel, "send"):
            return

        try:
            send_kwargs: dict[str, Any] = {}
            if message is not None:
                send_kwargs["content"] = message
            if embed is not None:
                send_kwargs["embed"] = embed
            if ping_everyone:
                send_kwargs["content"] = "@everyone"
                send_kwargs["allowed_mentions"] = discord.AllowedMentions(everyone=True)
            if send_kwargs:
                await cast(Any, channel).send(**send_kwargs)
        except Exception:
            pass

    async def _reset_all_players_gauntlet_points(self) -> None:
        """Reset all players' gauntlet points to 1 at the start of the event."""
        try:
            await reset_all_gauntlet_points(1)
        except Exception as e:
            print(f"Error resetting gauntlet points for all players: {e}")

    async def _apply_gauntlet_rewards(self, state: GauntletEventState) -> None:
        """Apply gauntlet rewards/penalties based on final gauntlet points."""
        try:
            stardust_per_point = GAUNTLET_REWARDS["stardust_per_point"]
            faction_loss_per_10 = GAUNTLET_REWARDS["faction_loss_per_10_negative"]

            for user_id in state.registered_user_ids:
                try:
                    final_points = int(await get_gauntlet_points(user_id) or 0)
                    
                    # Get player's faction
                    player_faction = await fote_db.get_player_faction(user_id)
                    if not player_faction:
                        continue
                    
                    # Apply stardust rewards: 1 point = 100 stardust
                    # Get current stardust to prevent going below 0
                    stardust_delta = final_points * stardust_per_point
                    if stardust_delta < 0:
                        # If negative, check current balance
                        current_stardust = await get_stardust(user_id)
                        stardust_delta = max(stardust_delta, -current_stardust)  # Clamp to not go below 0
                    
                    if stardust_delta != 0:
                        await add_stardust(user_id, stardust_delta)
                    
                    # Apply faction point penalties: every -10 points = -10 faction points (batch of 10 only)
                    if final_points < 0:
                        negative_batches = abs(final_points) // 10
                        faction_penalty = negative_batches * faction_loss_per_10
                        if faction_penalty > 0:
                            await add_faction_points(player_faction, -faction_penalty)
                except Exception as e:
                    print(f"Error applying gauntlet rewards to user {user_id}: {e}")
        except Exception as e:
            print(f"Error applying gauntlet rewards: {e}")

    def _schedule_gauntlet_lifecycle_tasks(self) -> None:
        self._cancel_gauntlet_tasks()
        self._gauntlet_start_task = asyncio.create_task(self._wait_and_start_gauntlet())
        self._gauntlet_end_task = asyncio.create_task(self._wait_and_end_gauntlet())

    async def _wait_and_start_gauntlet(self) -> None:
        global _active_gauntlet_event
        try:
            state = get_active_gauntlet_event()
            if state is None:
                return

            wait_seconds = max(0, state.registration_end_ts - _now_ts())
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)

            state = get_active_gauntlet_event()
            if state is None or state.closed or state.started:
                return

            if len(state.registered_user_ids) < 2:
                await self._announce_to_channel(
                    state.channel_id,
                    embed=_build_gauntlet_cancelled_embed(registration_count=len(state.registered_user_ids)),
                )
                _active_gauntlet_event = None
                await clear_gauntlet_runtime_state()
                return

            state.started = True
            await self._reset_all_players_gauntlet_points()
            await self._persist_active_state()
            await self._announce_to_channel(
                state.channel_id,
                embed=_build_gauntlet_started_embed(event_end_ts=state.event_end_ts),
                ping_everyone=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _wait_and_end_gauntlet(self) -> None:
        global _active_gauntlet_event
        try:
            state = get_active_gauntlet_event()
            if state is None:
                return

            wait_seconds = max(0, state.event_end_ts - _now_ts())
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)

            state = _active_gauntlet_event
            if state is None or state.closed:
                return

            channel_id = state.channel_id
            leaderboard_embeds = await self._build_gauntlet_leaderboard_embeds(state)
            state.closed = True
            state.started = False
            if leaderboard_embeds:
                channel = self.bot.get_channel(channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(channel_id)
                    except Exception:
                        channel = None
                if channel is not None and hasattr(channel, "send"):
                    try:
                        if len(leaderboard_embeds) == 1:
                            await cast(Any, channel).send(
                                content="@everyone",
                                embed=leaderboard_embeds[0],
                                allowed_mentions=discord.AllowedMentions(everyone=True),
                            )
                        else:
                            leaderboard_view = GauntletLeaderboardView(leaderboard_embeds)
                            await cast(Any, channel).send(
                                content="@everyone",
                                embed=leaderboard_embeds[0],
                                view=leaderboard_view,
                                allowed_mentions=discord.AllowedMentions(everyone=True),
                            )
                    except Exception:
                        pass
            
            # Apply rewards to all participants
            await self._apply_gauntlet_rewards(state)
            
            _active_gauntlet_event = None
            await clear_gauntlet_runtime_state()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _try_start_on_registration_cap(self) -> None:
        state = get_active_gauntlet_event()
        if state is None or state.started or state.closed:
            return
        if len(state.registered_user_ids) < state.registration_limit:
            return

        state.started = True
        await self._reset_all_players_gauntlet_points()
        if self._gauntlet_start_task is not None:
            self._gauntlet_start_task.cancel()
            self._gauntlet_start_task = None
        await self._persist_active_state()
        await self._announce_to_channel(
            state.channel_id,
            embed=_build_gauntlet_started_embed(event_end_ts=state.event_end_ts, started_via_cap=True),
            ping_everyone=True,
        )

    @app_commands.command(name="setup-gauntlet", description="[ADMIN] Configure and open a new Gauntlet")
    @app_commands.describe(
        format="Gauntlet battle format",
        registration_time="Registration end timestamp (e.g. <t:1774806120:f> or unix seconds)",
        registration_limit="Maximum number of registrants",
        time_limit="Gauntlet end timestamp (e.g. <t:1774809720:f> or unix seconds)",
    )
    @app_commands.choices(
        format=[
            app_commands.Choice(name="1v1", value="1v1"),
            app_commands.Choice(name="3v3 Single", value="3v3-single"),
            app_commands.Choice(name="4v4 Double", value="4v4-double"),
            app_commands.Choice(name="6v6 Single", value="6v6-single"),
            app_commands.Choice(name="6v6 Double", value="6v6-double"),
        ]
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_gauntlet_command(
        self,
        interaction: discord.Interaction,
        format: app_commands.Choice[str],
        registration_time: str,
        registration_limit: int,
        time_limit: str,
    ) -> None:
        global _active_gauntlet_event

        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        if registration_limit <= 1:
            await interaction.response.send_message("❌ Registration limit must be at least 2.", ephemeral=True)
            return

        registration_end_ts = _parse_timestamp_input(registration_time)
        event_end_ts = _parse_timestamp_input(time_limit)
        if registration_end_ts is None or event_end_ts is None:
            await interaction.response.send_message(
                "❌ Invalid timestamp format. Use `<t:1774806120:f>` or unix seconds.",
                ephemeral=True,
            )
            return

        now = _now_ts()
        if registration_end_ts <= now:
            await interaction.response.send_message("❌ Registration end must be in the future.", ephemeral=True)
            return
        if event_end_ts <= registration_end_ts:
            await interaction.response.send_message(
                "❌ Gauntlet end time must be after registration end.",
                ephemeral=True,
            )
            return

        channel_id = getattr(interaction.channel, "id", None)
        guild_id = getattr(interaction.guild, "id", None)
        if not isinstance(channel_id, int) or not isinstance(guild_id, int):
            await interaction.response.send_message("❌ This command must be used in a server channel.", ephemeral=True)
            return

        normalized_format = str(format.value).strip().lower()
        set_current_gauntlet_format(normalized_format)
        await reset_all_gauntlet_parties_for_format(normalized_format)

        _active_gauntlet_event = GauntletEventState(
            battle_format=normalized_format,
            registration_end_ts=registration_end_ts,
            registration_limit=registration_limit,
            event_end_ts=event_end_ts,
            guild_id=guild_id,
            channel_id=channel_id,
            registered_user_ids=set(),
            started=False,
            closed=False,
        )
        await self._persist_active_state()
        self._schedule_gauntlet_lifecycle_tasks()

        await interaction.response.send_message(
            content="@everyone",
            embed=_build_gauntlet_setup_embed(
                battle_format=normalized_format,
                registration_end_ts=registration_end_ts,
                registration_limit=registration_limit,
                event_end_ts=event_end_ts,
            ),
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )

    @app_commands.command(name="gauntlet-register", description="Register for the current active Gauntlet")
    async def gauntlet_register_command(self, interaction: discord.Interaction) -> None:
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        state = get_active_gauntlet_event()
        if state is None:
            await interaction.response.send_message("❌ There is no active Gauntlet to register for.", ephemeral=True)
            return
        if state.closed or _now_ts() >= state.registration_end_ts:
            await interaction.response.send_message("❌ Registration has ended. This Gauntlet is already live.", ephemeral=True)
            return
        has_started = bool(
            state.started
            or _now_ts() >= state.registration_end_ts
            or len(state.registered_user_ids) >= state.registration_limit
        )
        if has_started:
            await interaction.response.send_message("❌ Registration has ended. This Gauntlet is already live.", ephemeral=True)
            return

        user_id = interaction.user.id
        if user_id in state.registered_user_ids:
            await interaction.response.send_message("✅ You are already registered for this Gauntlet.", ephemeral=True)
            return

        if len(state.registered_user_ids) >= state.registration_limit:
            await interaction.response.send_message("❌ Registration is full.", ephemeral=True)
            return

        # Check if user has > 0 gauntlet points
        user_points = await fote_db.get_gauntlet_points(user_id)
        if user_points <= 0:
            await interaction.response.send_message("❌ You must have at least 1 Gauntlet Point to register. Complete battles to earn points.", ephemeral=True)
            return

        state.registered_user_ids.add(user_id)
        await self._persist_active_state()
        await interaction.response.send_message(
            (
                "✅ You are registered for Gauntlet.\n"
                f"Registration closes at <t:{state.registration_end_ts}:f>."
            ),
            ephemeral=True,
        )
        await self._try_start_on_registration_cap()

    @app_commands.command(name="gauntlet-party", description="Manage your Gauntlet Party")
    async def gauntlet_party_command(self, interaction: discord.Interaction) -> None:
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        bot = cast(commands.Bot, interaction.client)
        party_cog = bot.get_cog("PartyCog")
        if party_cog is None:
            await interaction.response.send_message("❌ Party system not loaded.", ephemeral=True)
            return

        await ensure_gauntlet_party_exists(interaction.user.id)
        await cast("PartyCog", party_cog)._show_party_view(
            interaction,
            interaction.user.id,
            GAUNTLET_SLOT,
            context="gauntlet",
        )

    @app_commands.command(name="gauntlet-battle", description="Request an open Gauntlet battle")
    async def gauntlet_battle_command(self, interaction: discord.Interaction) -> None:
        if not getattr(interaction, "guild_id", None):
            await interaction.response.send_message("❌ This command can only be used in a server.", ephemeral=True)
            return

        battles_cog = self.bot.get_cog("BattlesCog")
        if battles_cog is None:
            await interaction.response.send_message("❌ Battle system not loaded.", ephemeral=True)
            return

        normalize_party_type = getattr(battles_cog, "_normalize_party_type", None)
        if not callable(normalize_party_type):
            await interaction.response.send_message("❌ Battle system is missing Gauntlet hooks.", ephemeral=True)
            return
        normalize_party_type_cb = cast(Callable[[Any], str | None], normalize_party_type)

        gauntlet_battle_type = get_current_gauntlet_format()
        required_party_type = resolve_gauntlet_party_type_for_format(gauntlet_battle_type)
        requested_format = resolve_request_format_from_gauntlet_battle_type(gauntlet_battle_type)

        ok, reason, _challenger_payload, _ = await validate_gauntlet_challenge_party(
            user_id=interaction.user.id,
            gauntlet_battle_type=gauntlet_battle_type,
            required_party_type=required_party_type,
            normalize_party_type=normalize_party_type_cb,
        )
        if not ok:
            await interaction.response.send_message(reason or "❌ Gauntlet battle validation failed.", ephemeral=True)
            return

        from cogs.battles import ChallengeRequestView, build_challenge_creation_embed

        party_type_label = "Small Party" if required_party_type == "6" else "Large Party"
        format_label = gauntlet_battle_type.replace("-", " ").upper()
        challenge_embed = build_challenge_creation_embed(
            title="🥊 Gauntlet Challenge",
            challenger_display_name=interaction.user.display_name,
            party_type_label=party_type_label,
            target_user=None,
            open_intro_template="**{challenger}** is looking for a Gauntlet battle!",
            extra_lines=[f"Format: **{format_label}**"],
            open_footer_text="Any participating player can accept. Awaiting response...",
        )

        challenge_view = ChallengeRequestView(
            battles_cog=cast(Any, battles_cog),
            challenger=interaction.user,
            requested_format=requested_format,
            target_user=None,
            request_source="gauntlet",
            forced_battle_type=gauntlet_battle_type,
            forced_party_type=required_party_type,
            display_format_label=format_label,
            show_force_start_button=False,
        )
        await interaction.response.send_message(embed=challenge_embed, view=challenge_view)


# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        """
        await self._load_persisted_state()
        print("🥊 Gauntlet cog loaded successfully!")

async def setup(bot: commands.Bot):
    await bot.add_cog(GauntletCog(bot))
