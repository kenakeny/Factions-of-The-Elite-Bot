"""
Party Cog
Contains all party-related commands and features
Features: Party editing, viewing, and deletion
"""

import discord
import asyncio
import copy
from typing import Any, cast
from discord import app_commands
from discord.ext import commands
import io
from PIL import Image
import json
from data_utils import gacha_database as gacha_db
from difflib import get_close_matches
from cogs.fote import can_open_menu, close_menu, in_faction_category, ensure_not_faction_chat_channel
from cogs.battles import (
    ActionCharacterSelectionView,
    AttackSelectionView,
    ForfeitConfirmationView,
    TrainingBattleEndView,
    TrainingPartyBattleCallbacks,
    handle_training_field_callback,
    handle_training_logs_callback,
    handle_training_stats_callback,
    build_training_party_battle_callbacks,
    build_training_battle_log_embed,
    build_training_action_selection_embed,
    build_training_battle_embed,
    build_training_battle_end_embed,
    build_training_export_log_text,
    collect_training_initial_flavor_lines,
    build_training_selection_progress_embed,
    build_forfeit_confirmation_prompt,
    resolve_training_opponent_owner_name,
    send_battle_logs_to_user,
)
from cogs.gauntlet import (
    GAUNTLET_SLOT,
    GauntletPartyView,
    bump_gauntlet_menu_version,
    format_party_footer,
    get_current_gauntlet_format,
    refresh_if_gauntlet_slot,
    resolve_gauntlet_party_type_for_format,
    resolve_menu_version_for_display,
    resolve_party_context,
    resolve_party_name,
    should_attach_gauntlet_fallback,
    should_use_ephemeral_party_panel,
    should_use_ephemeral_training_battle,
)
from data_utils.fote_database import get_async_connection
from utils.gacha_utils import generate_party_card_image, calculate_support_bonus, format_star_display, construct_stat_table
from utils.battle_utils import (
    apply_training_gain_and_persist,
    bootstrap_training_turn_zero_effects,
    build_training_battle_setup_payload,
    build_training_battle_runtime_state,
    calculate_training_gain,
    can_character_act,
    refresh_training_seed_character_and_member,
    resolve_training_battle_outcome_payload,
    select_training_cpu_action,
)
from config import (
    CATEGORY_ERROR_MESSAGE,
    RARITY_EMOJI,
    RARITY_COLORS,
    STAR_EMOJI,
    STAR_POWER_PER_STAR,
    MAX_STARS,
)

def _build_local_party_fallback_file(filename: str = "party_card.png") -> discord.File:
    """Build a local in-memory fallback card image without external downloads."""
    # 1166x886 matches the existing party card canvas size used by gacha utilities.

    img = Image.new("RGBA", (1166, 886), (52, 18, 64, 255))
    img_bytes = io.BytesIO()
    img.save(img_bytes, format="PNG")
    img_bytes.seek(0)
    return discord.File(img_bytes, filename=filename)

def _format_wrapped_metadata_line(label: str, values: list[str], max_chars: int = 44) -> str:
    """Format comma-separated metadata with line wrapping at item boundaries."""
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

    output_lines = [f"**{label}:** {wrapped_lines[0]}"]
    output_lines.extend(f"{line}" for line in wrapped_lines[1:])
    return "\n".join(output_lines)


def _build_party_member_snapshot(
    *,
    character_id: str,
    position: int,
    collection_entry: dict[str, Any],
    moves: list[Any] | None = None,
) -> dict[str, Any]:
    """Build a party member record from the player's collection snapshot."""
    member: dict[str, Any] = {
        "position": position,
        "character_id": character_id,
        "moves": list(moves or []),
    }

    snapshot_keys = (
        "hp",
        "initiative",
        "mental",
        "physical",
        "social",
        "manipulation",
        "adaptability",
        "scaling_points",
        "moveslots",
        "stars",
        "star_power",
        "has_item_slot",
        "type_count",
    )

    for key in snapshot_keys:
        if key in collection_entry:
            value = collection_entry.get(key)
            member[key] = value
            member[f"base_{key}"] = value

    return member


async def build_training_battle_view(
    *,
    user_id: int,
    character: dict,
    member: dict,
    selected_stat: str,
    selected_difficulty: str,
    party_slot: int | None = None,
    battle_mode: str = "training",
    party_battle_callbacks: "TrainingPartyBattleCallbacks | None" = None,
) -> "TrainingBattleView":
    """Build a fresh TrainingBattleView from live character/member data."""
    setup_payload = await build_training_battle_setup_payload(
        user_id=user_id,
        character=character,
        member=member,
    )

    battle_view = TrainingBattleView(
        user_id=user_id,
        character=character,
        member=member,
        selected_stat=selected_stat,
        selected_difficulty=selected_difficulty,
        type_ids=setup_payload["type_ids"],
        unique_moves=setup_payload["unique_moves"],
        all_basic_moves=setup_payload["all_basic_moves"],
        moveslots=setup_payload["moveslots"],
        equipped_move_ids=setup_payload["equipped_move_ids"],
        character_abilities=setup_payload["character_abilities"],
        party_slot=party_slot,
        battle_mode=battle_mode,
    )
    if party_battle_callbacks is not None:
        battle_view.party_battle_callbacks = party_battle_callbacks
    return battle_view


def _resolve_training_preflight_error(
    *,
    selected_stat: str,
    selected_difficulty: str,
    source_character: dict,
    party_member: dict,
) -> str | None:
    """Return a user-facing error when training cannot start for current inputs."""
    gain_preview = calculate_training_gain(
        selected_stat=selected_stat,
        selected_difficulty=selected_difficulty,
        source_character=source_character,
        party_member=party_member,
    )

    required_scaling = int(gain_preview.get("scaling_cost", 0) or 0)
    current_scaling = int(gain_preview.get("current_party_scaling_points", 0) or 0)
    if current_scaling < required_scaling:
        return (
            "❌ Not enough Scaling Points for this training difficulty. "
            f"Need {required_scaling}, but you only have {current_scaling}."
        )

    applied_gain = int(gain_preview.get("gain", 0) or 0)
    if applied_gain > 0:
        return None

    stat_display = str(gain_preview.get("stat_display") or selected_stat).strip()
    raw_gain = int(gain_preview.get("raw_gain", 0) or 0)
    if raw_gain <= 0:
        return (
            f"❌ {stat_display} training would have 0 gain at this difficulty. "
            "Choose another stat or difficulty."
        )

    return f"❌ {stat_display} is already at max training allocation (+99). Choose another stat."


class BasePartyView(discord.ui.View):
    """Base class for party views with common functionality"""
    
    def __init__(self, user_id: int, slot: int, current_name: str, current_type: str = None):
        super().__init__(timeout=120)  # 2 minute timeout
        self.user_id = user_id
        self.slot = slot
        self.current_name = current_name
        self.current_type = current_type

class PartyViewForViewing(BasePartyView):
    """View for /view-party command - shows name and type management buttons with navigation"""
    
    def __init__(self, user_id: int, slot: int, current_name: str, current_type: str = None, target_user_id: int = None, party_cog = None, starting_slot: int = None, is_viewing_other: bool = False, is_locked_slot: bool = False):
        super().__init__(user_id, slot, current_name, current_type)
        self.target_user_id = target_user_id if target_user_id is not None else user_id
        self.viewer_id = user_id  # The person viewing
        self.party_cog = party_cog  # Reference to Party cog for navigation
        self.starting_slot = starting_slot if starting_slot is not None else slot
        self.is_viewing_other = is_viewing_other  # True if viewing someone else's party
        self.is_locked_slot = is_locked_slot
        
        # Remove navigation buttons entirely if viewing another user's party
        if self.is_viewing_other:
            self.remove_item(self.prev_party)
            self.remove_item(self.next_party)

        # Keep arrows active, but make management buttons unclickable for locked slots.
        if self.is_locked_slot:
            self.set_active.disabled = True
            self.change_name.disabled = True
            self.change_type.disabled = True
    
    @discord.ui.button(label="◀", style=discord.ButtonStyle.primary, row=0)
    async def prev_party(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Navigate one slot left with wraparound
        new_slot = 10 if self.slot == 1 else self.slot - 1
        await self._navigate_to_slot(interaction, new_slot)
    
    @discord.ui.button(label="▶", style=discord.ButtonStyle.primary, row=0)
    async def next_party(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Navigate one slot right with wraparound
        new_slot = 1 if self.slot == 10 else self.slot + 1
        await self._navigate_to_slot(interaction, new_slot)
    
    @discord.ui.button(label="Set Active", style=discord.ButtonStyle.success, row=0)
    async def set_active(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Set this party as the active party"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        conn = await get_async_connection()
        
        try:
            # Get current party data
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            # Validate the party before setting it as active
            if 1 <= self.slot <= len(parties_list):
                current_party = parties_list[self.slot - 1]
                party_type = current_party.get("type")
                team = current_party.get("team", [])
                
                # Check if party has a valid type set
                if not party_type or party_type not in ["6", "12"]:
                    await interaction.response.send_message(
                        "❌ Cannot set as active: Party must have a type set (6 or 12 Characters).",
                        ephemeral=True
                    )
                    return
                
                # Check if party has at least 1 character
                if len(team) < 1:
                    await interaction.response.send_message(
                        "❌ Cannot set as active: Party must have at least 1 character.",
                        ephemeral=True
                    )
                    return
            
            # Set all parties to inactive
            for party in parties_list:
                party["is_active"] = False
            
            # Set current party to active
            if 1 <= self.slot <= len(parties_list):
                parties_list[self.slot - 1]["is_active"] = True
            
            # Save to database
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), self.user_id)
            )
            await conn.commit()
            
            # Defer and regenerate the embed to show the updated active status
            await interaction.response.defer()
            
            # Regenerate party display to update embed with active status
            if self.party_cog:
                embeds, files, view = await self.party_cog._generate_party_display(
                    self.user_id, self.slot, self.user_id, context="view", starting_slot=self.starting_slot
                )
                
                if embeds:
                    if files:
                        await interaction.edit_original_response(embeds=embeds, attachments=files, view=view)
                    else:
                        await interaction.edit_original_response(embeds=embeds, attachments=[], view=view)
            else:
                await interaction.followup.send("✅ Party set as active!", ephemeral=True)
        
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            await interaction.response.send_message("❌ Error setting active party.", ephemeral=True)
        finally:
            await conn.close()

    @discord.ui.button(label="Set Party Name", style=discord.ButtonStyle.secondary, row=1)
    async def change_name(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        modal = PartyNameModal(self.user_id, self.slot, self.current_name, interaction.message, interaction)
        await interaction.response.send_modal(modal)
    
    @discord.ui.button(label="Set Party Type", style=discord.ButtonStyle.secondary, row=1)
    async def change_type(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        view = PartyTypeView(self.user_id, self.slot, self.current_type, interaction.message, interaction)
        await interaction.response.send_message("Select party type:", view=view, ephemeral=True)
    
    async def _navigate_to_slot(self, interaction: discord.Interaction, new_slot: int):
        """Navigate to a different party slot"""
        if not self.party_cog:
            await interaction.response.send_message("❌ Error: Party system not loaded.", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Update slot to the new slot
        self.slot = new_slot
        
        # Generate new party display with same starting_slot to maintain nav order
        embeds, files, view = await self.party_cog._generate_party_display(
            self.target_user_id, new_slot, self.viewer_id, context="view", starting_slot=self.starting_slot
        )
        
        if not embeds:
            await interaction.followup.send("❌ Error loading party data.", ephemeral=True)
            return
        
        # Update the message
        if files:
            await interaction.edit_original_response(embeds=embeds, attachments=files, view=view)
        else:
            await interaction.edit_original_response(embeds=embeds, attachments=[], view=view)

class PartyViewForEditing(BasePartyView):
    """View for /edit-party command - shows add/remove/edit character buttons"""

    def __init__(self, user_id: int, slot: int, current_name: str, current_type: str = None, party_cog = None, is_locked_slot: bool = False):
        super().__init__(user_id, slot, current_name, current_type)
        self.party_cog = party_cog
        self.is_locked_slot = is_locked_slot
        
        # Disable all non-navigation actions for locked slots.
        if self.is_locked_slot:
            for item in self.children:
                if isinstance(item, discord.ui.Button) and item not in (self.prev_party, self.next_party):
                    item.disabled = True
        # Disable buttons if party has no type set
        elif current_type is None:
            for item in self.children:
                if isinstance(item, discord.ui.Button):
                    if item not in (self.prev_party, self.next_party):
                        item.disabled = True

    async def _ensure_unlocked_slot(self, interaction: discord.Interaction) -> bool:
        """Ensure character edits cannot be performed on locked slots."""
        if not self.party_cog:
            await interaction.response.send_message("❌ Error: Party system not loaded.", ephemeral=True)
            return False

        is_unlocked = await self.party_cog._check_slot_unlocked(self.user_id, self.slot)
        if not is_unlocked:
            await interaction.response.send_message(
                f"❌ Party slot {self.slot} is not unlocked yet.",
                ephemeral=True
            )
            return False

        return True

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, row=0)
    async def prev_party(self, interaction: discord.Interaction, button: discord.ui.Button):
        new_slot = 10 if self.slot == 1 else self.slot - 1
        await self._navigate_to_slot(interaction, new_slot)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, row=0)
    async def next_party(self, interaction: discord.Interaction, button: discord.ui.Button):
        new_slot = 1 if self.slot == 10 else self.slot + 1
        await self._navigate_to_slot(interaction, new_slot)

    @discord.ui.button(label="Add Character", style=discord.ButtonStyle.success, row=1)
    async def add_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        if not await self._ensure_unlocked_slot(interaction):
            return
        
        modal = PartySearchModal(self.user_id, self.slot, interaction.message)
        await interaction.response.send_modal(modal)
    
    @discord.ui.button(label="Remove Character", style=discord.ButtonStyle.danger, row=1)
    async def remove_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        if not await self._ensure_unlocked_slot(interaction):
            return
        
        modal = RemoveCharacterModal(self.user_id, self.slot, interaction.message)
        await interaction.response.send_modal(modal)
    
    @discord.ui.button(label="Edit Character", style=discord.ButtonStyle.primary, row=0)
    async def edit_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        if not await self._ensure_unlocked_slot(interaction):
            return
        
        party_name = self.current_name or "Unnamed Party"
        embed = discord.Embed(
            title=f"Edit Party — Slot {self.slot}: {party_name}",
            description="Choose an action below. These changes only affect this party.",
            color=discord.Color.magenta()
        )
        embed.add_field(
            name="**Change Moves**",
            value=(
                "Edit a character's equipped moves.\n\n"
                "**Swap**\n"
                "Swap two characters' positions."
            ),
            inline=True
        )
        embed.add_field(
            name="**Train Stats**",
            value=(
                "Train a character's stats.\n\n"
                "**Reset Stats**\n"
                "Reset all training done on a character."
            ),
            inline=True
        )
        
        view = EditPartyActionView(self.user_id, self.slot, interaction.message, interaction)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    async def _navigate_to_slot(self, interaction: discord.Interaction, new_slot: int):
        """Navigate to a different party slot in edit context."""
        if not self.party_cog:
            await interaction.response.send_message("❌ Error: Party system not loaded.", ephemeral=True)
            return

        await interaction.response.defer()
        self.slot = new_slot

        embeds, files, view = await self.party_cog._generate_party_display(
            self.user_id,
            new_slot,
            self.user_id,
            context="edit",
            starting_slot=new_slot,
        )

        if not embeds:
            await interaction.followup.send("❌ Error loading party data.", ephemeral=True)
            return

        if files:
            await interaction.edit_original_response(embeds=embeds, attachments=files, view=view)
        else:
            await interaction.edit_original_response(embeds=embeds, attachments=[], view=view)

def create_party_view(context: str, user_id: int, slot: int, current_name: str, current_type: str = None, viewer_id: int = None, party_cog = None, starting_slot: int = None, is_viewing_other: bool = False, gauntlet_version: int | None = None, is_locked_slot: bool = False) -> discord.ui.View:
    """
    Factory function to create the appropriate party view.
    
    Args:
        context: "view" for viewing parties, "add" for adding characters, "edit" for editing
        user_id: Discord user ID (owner of the party)
        slot: Party slot number
        current_name: Current party name
        current_type: Current party type ("6", "12", or None for typeless)
        viewer_id: The user viewing the party (None defaults to user_id - owner)
        party_cog: Reference to the Party cog instance (needed for navigation in view mode)
        starting_slot: The original starting slot (for navigation order consistency)
        is_viewing_other: True if viewing someone else's party (disables navigation)
    
    Returns:
        Appropriate view instance for the context
    """
    # Default viewer_id to user_id if not specified
    if viewer_id is None:
        viewer_id = user_id
    if starting_slot is None:
        starting_slot = slot
    
    # If the viewer is not the owner, only show base view (no edit buttons)
    if viewer_id != user_id:
        return BasePartyView(user_id, slot, current_name, current_type)
    
    # If the viewer is the owner, show context-specific view
    if context == "view":
        return PartyViewForViewing(viewer_id, slot, current_name, current_type, target_user_id=user_id, party_cog=party_cog, starting_slot=starting_slot, is_viewing_other=is_viewing_other, is_locked_slot=is_locked_slot)
    elif context == "gauntlet":
        return GauntletPartyView(user_id, slot, current_name, current_type, party_cog=party_cog, menu_version=gauntlet_version)
    elif context == "add" or context == "edit":
        # Both add and edit use the same editing view with all three buttons
        return PartyViewForEditing(user_id, slot, current_name, current_type, party_cog=party_cog, is_locked_slot=is_locked_slot)
    else:
        raise ValueError(f"Unknown context: {context}")

class PartySearchModal(discord.ui.Modal, title="Search Characters"):
    """Modal for searching characters by ID or name"""
    
    character_id_input = discord.ui.TextInput(
        label="Character ID",
        placeholder="Enter one or more IDs (e.g., 44 or 1, 2, 3)...",
        max_length=50,
        required=False
    )
    
    character_name_input = discord.ui.TextInput(
        label="Character Name",
        placeholder="Enter character name (e.g., Arisu, Ike)...",
        max_length=50,
        required=False
    )
    
    def __init__(self, user_id: int, slot: int, original_message: discord.Message):
        super().__init__()
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
    
    async def on_submit(self, interaction: discord.Interaction):
        char_id_query = self.character_id_input.value.strip()
        name_query = self.character_name_input.value.strip()
        
        if not char_id_query and not name_query:
            await interaction.response.send_message("❌ Please enter either a character ID or name!", ephemeral=True)
            return
        
        if char_id_query and name_query:
            await interaction.response.send_message("❌ Only one search method can be used at once!", ephemeral=True)
            return
        
        conn = await get_async_connection()
        
        try:
            # Get player's gacha_parties and gacha_collection
            async with conn.execute(
                "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0] or not row[1]:
                await interaction.response.send_message("❌ No characters owned yet.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            collection = json.loads(row[1])
            
            if not collection or not isinstance(collection, dict):
                await interaction.response.send_message("❌ No characters owned yet.", ephemeral=True)
                return
            
            character_ids = list(collection.keys())
            
            if not character_ids:
                await interaction.response.send_message("❌ No characters owned yet.", ephemeral=True)
                return
            
            # Get all characters from gacha database to map IDs to names
            all_chars = await gacha_db.get_all_characters()
            char_by_id = {str(c['id']): c for c in all_chars}
            
            # Build mapping: character_name -> character_id (only for owned characters)
            name_to_id = {}
            for char_id in character_ids:
                if char_id in char_by_id:
                    char_name = char_by_id[char_id]['name']
                    name_to_id[char_name] = char_id
            
            if not name_to_id:
                await interaction.response.send_message("❌ No valid characters found.", ephemeral=True)
                return
            
            # Handle character ID search (exact match or comma-separated list)
            if char_id_query:
                raw_ids = [token.strip() for token in char_id_query.split(",") if token.strip()]
                if not raw_ids:
                    await interaction.response.send_message("❌ Please enter at least one character ID!", ephemeral=True)
                    return

                # Validate party slot and type once for ID-based adds
                parties_list = parties_data.get("parties", [])
                if self.slot < 1 or self.slot > len(parties_list):
                    await interaction.response.send_message("❌ Invalid party slot.", ephemeral=True)
                    return

                party = parties_list[self.slot - 1]
                party_type = party.get("type")
                if party_type is None:
                    await interaction.response.send_message(
                        "❌ Please set a party type first before adding characters!",
                        ephemeral=True
                    )
                    return

                max_positions = int(party_type)
                team = party.get("team", [])
                occupied_positions = {m.get("position", 0) for m in team}
                available_positions = [pos for pos in range(1, max_positions + 1) if pos not in occupied_positions]
                team_character_ids = {str(m.get("character_id")) for m in team}

                def format_char_label(char_id: str) -> str:
                    return f"ID: {char_id}"

                # Collect validation errors first
                duplicates_in_input = []
                seen_ids = set()
                for char_id in raw_ids:
                    if char_id in seen_ids:
                        duplicates_in_input.append(char_id)
                    else:
                        seen_ids.add(char_id)

                invalid_ids = [char_id for char_id in raw_ids if char_id not in character_ids]
                already_in_party = list({char_id for char_id in raw_ids if char_id in team_character_ids})
                overflow_ids = []
                if len(raw_ids) > len(available_positions):
                    overflow_ids = raw_ids[len(available_positions):]

                error_chunks = []
                if invalid_ids:
                    invalid_list = ", ".join(format_char_label(char_id) for char_id in invalid_ids)
                    error_chunks.append(f"Not in your collection: {invalid_list}")
                if already_in_party:
                    already_list = ", ".join(format_char_label(char_id) for char_id in already_in_party)
                    error_chunks.append(f"IDs already in party: {already_list}")
                if duplicates_in_input:
                    duplicate_list = ", ".join(format_char_label(char_id) for char_id in duplicates_in_input)
                    error_chunks.append(f"Duplicate IDs in input: {duplicate_list}")
                if overflow_ids:
                    overflow_list = ", ".join(format_char_label(char_id) for char_id in overflow_ids)
                    error_chunks.append(f"Not enough free slots for IDs: {overflow_list}")

                if error_chunks:
                    await interaction.response.send_message(
                        "❌ Cannot add characters. " + " | ".join(error_chunks),
                        ephemeral=True
                    )
                    return

                # Single ID: skip confirmation and go straight to position select
                if len(raw_ids) == 1:
                    char_id = raw_ids[0]
                    char_name = char_by_id.get(char_id, {}).get("name", f"Character {char_id}")
                    view = PositionSelectView(
                        self.user_id,
                        self.slot,
                        char_id,
                        char_name,
                        max_positions,
                        list(occupied_positions),
                        self.original_message,
                        interaction,
                        interaction
                    )
                    await interaction.response.send_message(
                        f"Select position for **{char_name}** (1-{max_positions}):",
                        view=view,
                        ephemeral=True
                    )
                    return

                # Multiple IDs: auto-place into the next available slots
                await interaction.response.defer()

                for char_id, position in zip(raw_ids, available_positions):
                    collection_entry = collection.get(char_id, {})
                    character_entry = _build_party_member_snapshot(
                        character_id=char_id,
                        position=position,
                        collection_entry=collection_entry if isinstance(collection_entry, dict) else {},
                        moves=[],
                    )
                    team.append(character_entry)

                support_bonus = calculate_support_bonus(team)
                party["team"] = team
                party["support_bonus"] = support_bonus
                parties_list[self.slot - 1] = party
                parties_data["parties"] = parties_list

                await conn.execute(
                    "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                    (json.dumps(parties_data, indent=2), self.user_id)
                )
                await conn.commit()

                bot = cast(commands.Bot, interaction.client)
                cog = bot.get_cog("PartyCog")
                if isinstance(cog, PartyCog):
                    if await refresh_if_gauntlet_slot(cog, interaction, self.user_id, self.slot):
                        return

                    result = await cog._generate_party_display(self.user_id, self.slot, context="add")
                    if result:
                        embeds, files, view = result
                        try:
                            await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                        except (discord.NotFound, discord.HTTPException):
                            if files:
                                await interaction.followup.send(
                                    embeds=embeds,
                                    files=files,
                                    view=view,
                                    ephemeral=False,
                                )
                            else:
                                await interaction.followup.send(
                                    embeds=embeds,
                                    view=view,
                                    ephemeral=False,
                                )

                return
            
            # Handle character name search (fuzzy matching)
            if name_query:
                query_lower = name_query.lower()
                character_names = list(name_to_id.keys())
                character_names_lower = {name.lower(): name for name in character_names}
                
                matched_names_set = set()
                
                # Strategy 1: Exact full name match
                if query_lower in character_names_lower:
                    matched_names_set.add(character_names_lower[query_lower])
                
                # Strategy 2: Substring match (if query appears anywhere in name)
                for name_lower, name_original in character_names_lower.items():
                    if query_lower in name_lower:
                        matched_names_set.add(name_original)
                
                # Strategy 3: Fuzzy match on full names
                fuzzy_full_matches = get_close_matches(query_lower, list(character_names_lower.keys()), n=25, cutoff=0.6)
                for match in fuzzy_full_matches:
                    matched_names_set.add(character_names_lower[match])
                
                # Strategy 4: Fuzzy match on individual words (tokens)
                # Split character names into words and match against each word
                for name_lower, name_original in character_names_lower.items():
                    tokens = name_lower.split()
                    for token in tokens:
                        # Check if query matches any individual word
                        if query_lower == token:
                            matched_names_set.add(name_original)
                        else:
                            # Fuzzy match on individual tokens
                            token_matches = get_close_matches(query_lower, [token], n=1, cutoff=0.6)
                            if token_matches:
                                matched_names_set.add(name_original)
                
                # Convert set to list and limit to 25 results
                matched_names = list(matched_names_set)[:25]
                
                if not matched_names:
                    await interaction.response.send_message(
                        f"❌ No characters found matching '{name_query}'\n"
                        f"You have {len(character_names)} character(s). Try searching for: {', '.join(character_names[:5])}",
                        ephemeral=True
                    )
                    return
                
                # Convert matched names to character IDs
                matched_char_ids = [name_to_id[name] for name in matched_names]
                
                # Create character select view (pass character IDs, not names)
                view = CharacterSelectView(self.user_id, self.slot, matched_char_ids, char_by_id, self.original_message, interaction)
                await interaction.response.send_message(
                    f"Found {len(matched_names)} character(s). Select one:",
                    view=view,
                    ephemeral=True
                )
        
        except (json.JSONDecodeError, IndexError, TypeError, KeyError) as e:
            await interaction.response.send_message(f"❌ Error searching characters: {e}", ephemeral=True)
        finally:
            await conn.close()

class PartyNameModal(discord.ui.Modal, title="Set Party Name"):
    """Modal for changing party name"""
    
    party_name = discord.ui.TextInput(
        label="Party Name",
        placeholder="Enter party name (max 25 characters)",
        max_length=25,
        required=True
    )
    
    def __init__(self, user_id: int, slot: int, current_name: str, original_message: discord.Message | None, source_interaction: discord.Interaction | None = None):
        super().__init__()
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.source_interaction = source_interaction
        sanitized_name = str(current_name or "").strip()
        max_length = self.party_name.max_length or 25
        self.party_name.default = sanitized_name[:max_length]
    
    async def on_submit(self, interaction: discord.Interaction):
        new_name = self.party_name.value.strip()
        
        if not new_name:
            await interaction.response.send_message("❌ Party name cannot be empty!", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        
        conn = await get_async_connection()
        
        try:
            # Get current parties data
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.response.send_message("❌ Invalid party slot.", ephemeral=True)
                return
            
            # Update party name
            parties_list[self.slot - 1]["name"] = new_name
            parties_data["parties"] = parties_list
            
            # Save back to database with proper indentation
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), self.user_id)
            )
            await conn.commit()
            
            bot = cast(commands.Bot, interaction.client)
            cog = bot.get_cog("PartyCog")
            if isinstance(cog, PartyCog):
                embeds, files, view = await cog._generate_party_display(self.user_id, self.slot)
                if embeds:
                    try:
                        if self.source_interaction is not None:
                            await self.source_interaction.edit_original_response(embeds=embeds, attachments=files, view=view)
                        else:
                            if self.original_message is not None:
                                await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                            else:
                                raise RuntimeError("Original party message is unavailable.")
                    except Exception as e:
                        await interaction.followup.send(
                            f"❌ Name updated, but failed to refresh view: {e}",
                            ephemeral=True
                        )
        
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            await interaction.followup.send(f"❌ Error updating party name: {e}", ephemeral=True)
        finally:
            await conn.close()

class PartyTypeSelect(discord.ui.Select):
    """Select dropdown for changing party type"""
    
    def __init__(self, user_id: int, slot: int, current_type: str, original_message: discord.Message, type_select_interaction: discord.Interaction):
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.type_select_interaction = type_select_interaction
        
        options = [
            discord.SelectOption(
                label="6 Characters",
                value="6",
                description="Standard 6-character party",
                default=(current_type == "6")
            ),
            discord.SelectOption(
                label="12 Characters",
                value="12",
                description="Large 12-character party",
                default=(current_type == "12")
            )
        ]
        
        super().__init__(
            placeholder="Select party type...",
            options=options,
            min_values=1,
            max_values=1
        )
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        new_type = self.values[0]
        
        conn = await get_async_connection()
        
        try:
            # Get current parties data
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.response.send_message("❌ Invalid party slot.", ephemeral=True)
                return
            
            # Update party type (convert "None" string to actual None)
            parties_list[self.slot - 1]["type"] = None if new_type == "None" else new_type
            parties_data["parties"] = parties_list
            
            # Save back to database with proper indentation
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), self.user_id)
            )
            await conn.commit()
            
            bot = cast(commands.Bot, interaction.client)
            cog = bot.get_cog("PartyCog")
            if isinstance(cog, PartyCog):
                embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="view")
                if embeds:
                    try:
                        await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                        await interaction.response.defer()
                        
                        # Delete the ephemeral message
                        try:
                            await self.type_select_interaction.delete_original_response()
                        except:
                            pass  # Ignore if already deleted or timed out
                    except Exception as e:
                        await interaction.response.send_message(
                            f"❌ Type updated, but failed to refresh view: {e}",
                            ephemeral=True
                        )
                else:
                    await interaction.response.defer()
            else:
                await interaction.response.defer()
        
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            await interaction.response.send_message(f"❌ Error updating party type: {e}", ephemeral=True)
        finally:
            await conn.close()

class PartyTypeView(discord.ui.View):
    """View for selecting party type"""
    
    def __init__(self, user_id: int, slot: int, current_type: str, original_message: discord.Message, type_select_interaction: discord.Interaction):
        super().__init__(timeout=60)
        self.add_item(PartyTypeSelect(user_id, slot, current_type, original_message, type_select_interaction))

class CharacterSelect(discord.ui.Select):
    """Select dropdown for choosing a character"""
    
    def __init__(self, user_id: int, slot: int, character_ids: list, char_by_id: dict, original_message: discord.Message, modal_interaction: discord.Interaction):
        self.user_id = user_id
        self.slot = slot
        self.character_ids = character_ids
        self.char_by_id = char_by_id
        self.original_message = original_message
        self.modal_interaction = modal_interaction
        
        options = []
        for char_id in character_ids[:25]:  # Discord limit: 25 options max
            char_name = char_by_id.get(char_id, {}).get('name', f'Character {char_id}')
            options.append(
                discord.SelectOption(
                    label=char_name,
                    value=char_id,  # Store character ID as value
                )
            )
        
        super().__init__(
            placeholder="Choose a character...",
            options=options,
            min_values=1,
            max_values=1
        )
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        selected_character_id = self.values[0]  # This is now a character ID
        char_name = self.char_by_id.get(selected_character_id, {}).get('name', 'Unknown')
        
        # Get party type to determine max positions
        conn = await get_async_connection()
        
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.response.send_message("❌ Invalid party slot.", ephemeral=True)
                return
            
            party = parties_list[self.slot - 1]
            party_type = party.get("type")
            
            # Check if party type is set
            if party_type is None:
                await interaction.response.send_message(
                    "❌ Please set a party type first before adding characters!",
                    ephemeral=True
                )
                return
            
            max_positions = int(party_type)
            team = party.get("team", [])
            
            # Get occupied positions
            occupied_positions = [m.get("position", 0) for m in team]
            
            # Create position select view (pass character ID, not name, and current interaction, and modal interaction)
            view = PositionSelectView(self.user_id, self.slot, selected_character_id, char_name, max_positions, occupied_positions, self.original_message, self.modal_interaction, interaction)
            await interaction.response.send_message(
                f"Select position for **{char_name}** (1-{max_positions}):",
                view=view,
                ephemeral=True
            )
        
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            await interaction.response.send_message(f"❌ Error getting party info: {e}", ephemeral=True)
        finally:
            await conn.close()

class CharacterSelectView(discord.ui.View):
    """View for character select dropdown"""
    
    def __init__(self, user_id: int, slot: int, character_ids: list, char_by_id: dict, original_message: discord.Message, modal_interaction: discord.Interaction):
        super().__init__(timeout=60)
        self.add_item(CharacterSelect(user_id, slot, character_ids, char_by_id, original_message, modal_interaction))

class PositionSelect(discord.ui.Select):
    """Select dropdown for choosing a position"""
    
    def __init__(self, user_id: int, slot: int, character_id: str, character_name: str, max_positions: int, occupied_positions: list, original_message: discord.Message, modal_interaction: discord.Interaction, character_select_interaction: discord.Interaction):
        self.user_id = user_id
        self.slot = slot
        self.character_id = character_id
        self.character_name = character_name
        self.max_positions = max_positions
        self.occupied_positions = occupied_positions
        self.original_message = original_message
        self.modal_interaction = modal_interaction
        self.character_select_interaction = character_select_interaction
        
        options = []
        for pos in range(1, max_positions + 1):
            is_occupied = pos in occupied_positions
            label = f"Position {pos}" + (" (Occupied)" if is_occupied else "")
            options.append(
                discord.SelectOption(
                    label=label,
                    value=str(pos),
                )
            )
        
        super().__init__(
            placeholder="Choose position...",
            options=options,
            min_values=1,
            max_values=1
        )
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        position = int(self.values[0])
        
        # Defer immediately to prevent timeout
        await interaction.response.defer()
        
        conn = await get_async_connection()
        
        try:
            # Get current parties data
            async with conn.execute(
                "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.followup.send("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            collection = json.loads(row[1]) if row[1] else {}
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.followup.send("❌ Invalid party slot.", ephemeral=True)
                return
            
            party = parties_list[self.slot - 1]
            team = party.get("team", [])
            
            # Get character data from collection (using character_id)
            if self.character_id not in collection:
                await interaction.followup.send(
                    f"❌ Character '{self.character_name}' not found in collection.",
                    ephemeral=True
                )
                return
            
            # Check if character is already in the party (at any position)
            existing_character = next((m for m in team if m.get("character_id") == self.character_id), None)
            if existing_character:
                existing_position = existing_character.get("position", 0)
                await interaction.followup.send(
                    f"❌ **{self.character_name}** is already in this party at position {existing_position}!",
                    ephemeral=True
                )
                return
            
            # Check if position is already occupied and remove if so (auto-swap)
            team = [m for m in team if m.get("position", 0) != position]
            
            collection_entry = collection.get(self.character_id, {})

            # Store the player's collection snapshot in the party record.
            # Later stat changes should operate on this party copy.
            character_entry = _build_party_member_snapshot(
                character_id=self.character_id,
                position=position,
                collection_entry=collection_entry if isinstance(collection_entry, dict) else {},
                moves=[],
            )
            team.append(character_entry)
            
            # Calculate support bonus BEFORE saving
            support_bonus = calculate_support_bonus(team)
            
            # Update party with new team and support bonus
            party["team"] = team
            party["support_bonus"] = support_bonus
            parties_list[self.slot - 1] = party
            parties_data["parties"] = parties_list
            
            # Save back to database with proper indentation
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), self.user_id)
            )
            await conn.commit()
            
            # Refresh party display - edit the original message
            bot = cast(commands.Bot, interaction.client)
            cog = bot.get_cog("PartyCog")
            if isinstance(cog, PartyCog):
                result = await cog._generate_party_display(self.user_id, self.slot, context="add")
                if result:
                    embeds, files, view = result
                    # Edit the original party message with updated display
                    await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                    
                    # Delete the ephemeral messages (modal's character select message and position select message)
                    try:
                        await self.modal_interaction.delete_original_response()
                    except:
                        pass  # Ignore if already deleted or timed out
                    
                    try:
                        await interaction.delete_original_response()
                    except:
                        pass  # Ignore if already deleted or timed out
                else:
                    await interaction.followup.send(
                        "❌ Character added but failed to refresh view.",
                        ephemeral=True
                    )
            else:
                await interaction.followup.send(
                    "❌ Character added but cog not found.",
                    ephemeral=True
                )
        
        except (json.JSONDecodeError, IndexError, TypeError, ValueError) as e:
            await interaction.followup.send(f"❌ Error adding character: {e}", ephemeral=True)
        finally:
            await conn.close()

class PositionSelectView(discord.ui.View):
    """View for position select dropdown"""
    
    def __init__(self, user_id: int, slot: int, character_id: str, character_name: str, max_positions: int, occupied_positions: list, original_message: discord.Message, modal_interaction: discord.Interaction, character_select_interaction: discord.Interaction):
        super().__init__(timeout=60)
        self.add_item(PositionSelect(user_id, slot, character_id, character_name, max_positions, occupied_positions, original_message, modal_interaction, character_select_interaction))

class RemoveCharacterModal(discord.ui.Modal, title="Remove Character"):
    """Modal for removing a character from party by slot or name"""
    
    slot_input = discord.ui.TextInput(
        label="Slot Number",
        placeholder="Enter slot number(s) (e.g., 1, 2, 3 or ALL)...",
        required=False
    )
    
    name_input = discord.ui.TextInput(
        label="Character Name",
        placeholder="Enter character name (e.g., Arisu, Ike)...",
        max_length=50,
        required=False
    )
    
    def __init__(self, user_id: int, slot: int, original_message: discord.Message):
        super().__init__()
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
    
    async def on_submit(self, interaction: discord.Interaction):
        slot_str = self.slot_input.value.strip()
        name_str = self.name_input.value.strip()
        
        # Validate that at least one field is filled
        if not slot_str and not name_str:
            await interaction.response.send_message(
                "❌ Please provide either a slot number or character name!",
                ephemeral=True
            )
            return
        
        # Defer immediately
        await interaction.response.defer()
        
        conn = await get_async_connection()
        
        try:
            # Get current parties data
            async with conn.execute(
                "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.followup.send("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.followup.send("❌ Invalid party slot.", ephemeral=True)
                return
            
            party = parties_list[self.slot - 1]
            team = party.get("team", [])
            
            if slot_str:
                # Check for "ALL" to wipe party
                if slot_str.upper() == "ALL":
                    if not team:
                        await interaction.followup.send("❌ Your party is already empty!", ephemeral=True)
                        return
                    
                    # Show confirmation for wipe
                    view = WipePartyConfirmView(self.user_id, self.slot, team, party, parties_list, parties_data, self.original_message, conn)
                    await interaction.followup.send("**Wipe entire party?** This will remove all characters. Confirm below:", view=view, ephemeral=True)
                    return
                
                # Check if slot_str contains commas (batch removal)
                if "," in slot_str:
                    raw_slots = [token.strip() for token in slot_str.split(",") if token.strip()]
                    if not raw_slots:
                        await interaction.followup.send("❌ Please enter at least one slot number!", ephemeral=True)
                        return
                    
                    party_type = party.get("type")
                    max_positions = int(party_type) if party_type else 6
                    
                    # Validate all slots first
                    try:
                        slot_nums = [int(s) for s in raw_slots]
                    except ValueError:
                        await interaction.followup.send("❌ All slot numbers must be valid integers!", ephemeral=True)
                        return
                    
                    # Check for invalid ranges
                    invalid_slots = [s for s in slot_nums if s < 1 or s > max_positions]
                    if invalid_slots:
                        invalid_list = ", ".join(str(s) for s in invalid_slots)
                        await interaction.followup.send(
                            f"❌ Invalid slot number(s): {invalid_list}. Must be between 1 and {max_positions}.",
                            ephemeral=True
                        )
                        return
                    
                    # Check for duplicates
                    seen_slots = set()
                    duplicate_slots = []
                    for s in slot_nums:
                        if s in seen_slots:
                            duplicate_slots.append(s)
                        else:
                            seen_slots.add(s)
                    
                    if duplicate_slots:
                        duplicate_list = ", ".join(str(s) for s in sorted(set(duplicate_slots)))
                        await interaction.followup.send(
                            f"❌ Duplicate slot number(s): {duplicate_list}",
                            ephemeral=True
                        )
                        return
                    
                    # Check that each slot has a character
                    empty_slots = [s for s in slot_nums if not any(m.get("position") == s for m in team)]
                    if empty_slots:
                        empty_list = ", ".join(str(s) for s in empty_slots)
                        await interaction.followup.send(
                            f"❌ No character at position(s): {empty_list}",
                            ephemeral=True
                        )
                        return
                    
                    # Remove all characters in the list
                    for slot_num in sorted(slot_nums):
                        team = [m for m in team if m.get("position") != slot_num]
                    
                    # Recalculate support bonus
                    support_bonus = calculate_support_bonus(team)
                    
                    # Update party
                    party["team"] = team
                    party["support_bonus"] = support_bonus
                    parties_list[self.slot - 1] = party
                    parties_data["parties"] = parties_list
                    
                    # Save to database
                    await conn.execute(
                        "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                        (json.dumps(parties_data, indent=2), self.user_id)
                    )
                    await conn.commit()
                    
                    # Refresh party display
                    bot = cast(commands.Bot, interaction.client)
                    cog = bot.get_cog("PartyCog")
                    if isinstance(cog, PartyCog):
                        embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
                        if embeds:
                            try:
                                await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                            except Exception as e:
                                await interaction.followup.send(
                                    f"❌ Character(s) removed, but failed to refresh view: {e}",
                                    ephemeral=True
                                )
                    return
                
                # Single slot removal
                try:
                    slot_num = int(slot_str)
                    party_type = party.get("type")
                    max_positions = int(party_type) if party_type else 6
                    
                    if slot_num < 1 or slot_num > max_positions:
                        await interaction.followup.send(
                            f"❌ Invalid slot number. Must be between 1 and {max_positions}.",
                            ephemeral=True
                        )
                        return
                    
                    # Find character at this position
                    character_to_remove = next((m for m in team if m.get("position") == slot_num), None)
                    if not character_to_remove:
                        await interaction.followup.send(
                            f"❌ No character at position {slot_num}.",
                            ephemeral=True
                        )
                        return
                    
                    # Remove immediately for slot-based removal (no confirmation needed for exact position)
                    await self._remove_character(interaction, character_to_remove, team, party, parties_list, parties_data, conn)
                
                except ValueError:
                    await interaction.followup.send(
                        "❌ Slot number must be a valid integer!",
                        ephemeral=True
                    )
                    return
            
            # If slot is not provided, do fuzzy matching on name
            elif name_str:
                if not team:
                    await interaction.followup.send("❌ Your party is empty!", ephemeral=True)
                    return
                
                # Fetch character names from gacha database (same as add flow)
                all_chars = await gacha_db.get_all_characters()
                char_by_id = {str(c['id']): c for c in all_chars}
                
                # Build team options with names from gacha DB
                team_options = []
                for member in team:
                    char_id = str(member.get("character_id", ""))
                    char_name = char_by_id.get(char_id, {}).get('name', f'Character {char_id}')
                    position = member.get("position", 0)
                    team_options.append((char_name, position, member))
                
                # Build mapping of lowercase names to original names for team
                available_names = [name for name, _, _ in team_options]
                available_names_lower = {name.lower(): name for name in available_names}
                
                query_lower = name_str.lower()
                matched_names_set = set()
                
                # Strategy 1: Exact full name match
                if query_lower in available_names_lower:
                    matched_names_set.add(available_names_lower[query_lower])
                
                # Strategy 2: Substring match (if query appears anywhere in name)
                for name_lower, name_original in available_names_lower.items():
                    if query_lower in name_lower:
                        matched_names_set.add(name_original)
                
                # Strategy 3: Fuzzy match on full names
                fuzzy_full_matches = get_close_matches(query_lower, list(available_names_lower.keys()), n=25, cutoff=0.6)
                for match in fuzzy_full_matches:
                    matched_names_set.add(available_names_lower[match])
                
                # Strategy 4: Fuzzy match on individual words (tokens)
                # Split character names into words and match against each word
                for name_lower, name_original in available_names_lower.items():
                    tokens = name_lower.split()
                    for token in tokens:
                        # Check if query matches any individual word
                        if query_lower == token:
                            matched_names_set.add(name_original)
                        else:
                            # Fuzzy match on individual tokens
                            token_matches = get_close_matches(query_lower, [token], n=1, cutoff=0.6)
                            if token_matches:
                                matched_names_set.add(name_original)
                
                # Convert set to list
                matched_names = list(matched_names_set)
                
                if not matched_names:
                    await interaction.followup.send(
                        f"❌ No character found matching '{name_str}'.",
                        ephemeral=True
                    )
                    return
                
                # Show confirmation select for all matches
                view = RemoveCharacterSelectView(self.user_id, self.slot, matched_names, team_options, team, party, parties_list, parties_data, self.original_message, conn)
                await interaction.followup.send("Which character do you want to remove?", view=view, ephemeral=True)
        
        except (json.JSONDecodeError, IndexError, TypeError) as e:
            await interaction.followup.send(f"❌ Error removing character: {e}", ephemeral=True)
            await conn.close()
    
    async def _remove_character(self, interaction, character_to_remove, team, party, parties_list, parties_data, conn):
        """Helper method to remove a character and update the display"""
        team = [m for m in team if m.get("position") != character_to_remove.get("position")]
        
        # Recalculate support bonus
        support_bonus = calculate_support_bonus(team)
        
        # Update party
        party["team"] = team
        party["support_bonus"] = support_bonus
        parties_list[self.slot - 1] = party
        parties_data["parties"] = parties_list
        
        # Save to database
        await conn.execute(
            "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
            (json.dumps(parties_data, indent=2), self.user_id)
        )
        await conn.commit()
        
        # Refresh party display
        bot = cast(commands.Bot, interaction.client)
        cog = bot.get_cog("PartyCog")
        if isinstance(cog, PartyCog):
            embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
            if embeds:
                try:
                    await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                except Exception as e:
                    await interaction.followup.send(
                        f"❌ Character removed, but failed to refresh view: {e}",
                        ephemeral=True
                    )
    
    @staticmethod
    async def _remove_character_static(interaction, character_to_remove, team, party, parties_list, parties_data, original_message, conn, user_id, slot):
        """Static helper method to remove a character and update the display"""
        team = [m for m in team if m.get("position") != character_to_remove.get("position")]
        
        # Recalculate support bonus
        support_bonus = calculate_support_bonus(team)
        
        # Update party
        party["team"] = team
        party["support_bonus"] = support_bonus
        parties_list[slot - 1] = party
        parties_data["parties"] = parties_list
        
        # Save to database
        await conn.execute(
            "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
            (json.dumps(parties_data, indent=2), user_id)
        )
        await conn.commit()
        
        # Refresh party display
        bot = cast(commands.Bot, interaction.client)
        cog = bot.get_cog("PartyCog")
        if isinstance(cog, PartyCog):
            embeds, files, view = await cog._generate_party_display(user_id, slot, context="edit")
            if embeds:
                try:
                    await original_message.edit(embeds=embeds, attachments=files, view=view)
                except Exception as e:
                    await interaction.followup.send(
                        f"❌ Character removed, but failed to refresh view: {e}",
                        ephemeral=True
                    )

class RemoveCharacterSelectView(discord.ui.View):
    """View for character removal selection"""
    
    def __init__(self, user_id: int, slot: int, matches: list, team_options: list, team: list, party: dict, parties_list: list, parties_data: dict, original_message: discord.Message, conn):
        super().__init__(timeout=60)
        self.add_item(RemoveCharacterSelect(user_id, slot, matches, team_options, team, party, parties_list, parties_data, original_message, conn))

class RemoveCharacterSelect(discord.ui.Select):
    """Select dropdown for confirming which character to remove"""
    
    def __init__(self, user_id: int, slot: int, matches: list, team_options: list, team: list, party: dict, parties_list: list, parties_data: dict, original_message: discord.Message, conn):
        self.user_id = user_id
        self.slot = slot
        self.team_options = team_options
        self.team = team
        self.party = party
        self.parties_list = parties_list
        self.parties_data = parties_data
        self.original_message = original_message
        self.conn = conn
        
        # Create lookup dict for matched names
        match_positions = {}
        for name, position, member in team_options:
            if name in matches:
                match_positions[name] = position
        
        options = []
        for match_name in matches:
            if match_name in match_positions:
                options.append(
                    discord.SelectOption(
                        label=match_name,
                        value=str(match_positions[match_name]),
                        description=f"Position {match_positions[match_name]}"
                    )
                )
        
        super().__init__(
            placeholder="Choose character to remove...",
            options=options,
            min_values=1,
            max_values=1
        )
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        position = int(self.values[0])
        
        # Find character at this position
        character_to_remove = next((m for m in self.team if m.get("position") == position), None)
        
        if not character_to_remove:
            await interaction.response.send_message("❌ Character not found.", ephemeral=True)
            return
        
        # Defer immediately
        await interaction.response.defer()
        
        try:
            # Use the modal's removal helper
            await RemoveCharacterModal._remove_character_static(
                interaction, character_to_remove, self.team, self.party, 
                self.parties_list, self.parties_data, self.original_message, self.conn, self.user_id, self.slot
            )
        
        except Exception as e:
            await interaction.followup.send(f"❌ Error removing character: {e}", ephemeral=True)
        finally:
            await self.conn.close()

class WipePartyConfirmView(discord.ui.View):
    """View for wiping entire party confirmation"""
    
    def __init__(self, user_id: int, slot: int, team: list, party: dict, parties_list: list, parties_data: dict, original_message: discord.Message, conn):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.slot = slot
        self.team = team
        self.party = party
        self.parties_list = parties_list
        self.parties_data = parties_data
        self.original_message = original_message
        self.conn = conn
    
    @discord.ui.button(label="⚠️ Confirm Wipe", style=discord.ButtonStyle.danger)
    async def wipe_confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        try:
            # Clear the team
            team = []
            support_bonus = 0
            
            # Update party
            self.party["team"] = team
            self.party["support_bonus"] = support_bonus
            self.parties_list[self.slot - 1] = self.party
            self.parties_data["parties"] = self.parties_list
            
            # Save to database
            await self.conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(self.parties_data, indent=2), self.user_id)
            )
            await self.conn.commit()
            
            # Refresh party display
            bot = cast(commands.Bot, interaction.client)
            cog = bot.get_cog("PartyCog")
            if isinstance(cog, PartyCog):
                if await refresh_if_gauntlet_slot(cog, interaction, self.user_id, self.slot):
                    return

                embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
                if embeds:
                    try:
                        await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                    except (discord.NotFound, discord.HTTPException):
                        await interaction.followup.send(
                            "⚠️ Party wiped, but failed to refresh view.",
                            ephemeral=True
                        )
            
            # Delete the confirmation message
            try:
                await interaction.delete_original_response()
            except Exception:
                pass
        
        except Exception as e:
            await interaction.followup.send(f"❌ Error wiping party: {e}", ephemeral=True)
        finally:
            await self.conn.close()


RESETTABLE_STAT_KEYS = (
    "hp",
    "initiative",
    "physical",
    "mental",
    "social",
    "manipulation",
    "adaptability",
)


def _build_reset_stats_confirmation_text(total_targets: int, scope_text: str) -> str:
    """Build a simple confirmation message for reset actions."""
    return (
        f"Reset {scope_text}? This will remove all of the Stat Training done for "
        f"{total_targets} character{'s' if total_targets != 1 else ''}. Confirm below:"
    )


def _format_position_list(positions: list[int]) -> str:
    """Format position numbers using natural list grammar (A, B, and C)."""
    values = [str(position) for position in positions]
    if not values:
        return ""
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return f"{values[0]} and {values[1]}"
    return f"{', '.join(values[:-1])}, and {values[-1]}"


async def _delete_edit_character_embed(edit_menu_interaction: discord.Interaction | None) -> None:
    """Delete the Edit Character ephemeral action embed if it is still present."""
    if not isinstance(edit_menu_interaction, discord.Interaction):
        return

    try:
        await edit_menu_interaction.delete_original_response()
    except (discord.NotFound, discord.HTTPException):
        pass


async def _reset_party_member_training_stats(
    *,
    user_id: int,
    party_slot: int,
    target_positions: list[int] | None,
) -> tuple[int, str | None]:
    """Reset trained stats/scaling points for target members in one party."""
    conn = await get_async_connection()
    try:
        async with conn.execute(
            "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()

        if not row or not row[0]:
            return 0, "❌ Party data not found."

        parties_data = json.loads(row[0])
        collection: dict[str, Any] = {}
        if len(row) > 1 and row[1]:
            try:
                parsed_collection = json.loads(row[1])
                if isinstance(parsed_collection, dict):
                    collection = parsed_collection
            except (json.JSONDecodeError, TypeError):
                collection = {}
        parties_list = parties_data.get("parties", [])

        if party_slot < 1 or party_slot > len(parties_list):
            return 0, "❌ Invalid party slot."

        party = parties_list[party_slot - 1]
        team = party.get("team", [])
        if not team:
            return 0, "❌ No characters in this party!"

        if target_positions is None:
            position_filter = {int(member.get("position", 0) or 0) for member in team}
        else:
            position_filter = {int(position) for position in target_positions}

        all_chars = await gacha_db.get_all_characters()
        char_by_id = {str(c.get("id")): c for c in all_chars if isinstance(c, dict)}

        reset_count = 0
        for member in team:
            member_position = int(member.get("position", 0) or 0)
            if member_position not in position_filter:
                continue

            char_id = str(member.get("character_id", ""))
            source_character = char_by_id.get(char_id)
            if not isinstance(source_character, dict):
                continue

            collection_entry = collection.get(char_id, {}) if isinstance(collection, dict) else {}

            for stat_key in RESETTABLE_STAT_KEYS:
                try:
                    base_value = member.get(
                        f"base_{stat_key}",
                        collection_entry.get(stat_key, source_character.get(stat_key, member.get(stat_key, 0))),
                    )
                    member[stat_key] = int(base_value or 0)
                except (TypeError, ValueError):
                    member[stat_key] = int(member.get(stat_key, 0) or 0)

            try:
                base_scaling_points = member.get(
                    "base_scaling_points",
                    collection_entry.get("scaling_points", source_character.get("scaling_points", member.get("scaling_points", 0))),
                )
                current_scaling_points = int(base_scaling_points or 0)
            except (TypeError, ValueError):
                current_scaling_points = int(source_character.get("scaling_points", 0) or 0)

            member["scaling_points"] = max(0, current_scaling_points)
            reset_count += 1

        if reset_count <= 0:
            return 0, "❌ None of the selected characters could be reset."

        party["team"] = team
        parties_list[party_slot - 1] = party
        parties_data["parties"] = parties_list

        await conn.execute(
            "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
            (json.dumps(parties_data, indent=2), user_id)
        )
        await conn.commit()

        return reset_count, None
    except Exception as e:
        return 0, f"❌ Error resetting stats: {e}"
    finally:
        await conn.close()


class ResetStatsModal(discord.ui.Modal, title="Reset Stats"):
    """Modal for resetting trained stats by slot list or ALL."""

    slot_input = discord.ui.TextInput(
        label="Slot Number(s)",
        placeholder="Enter one slot, comma list (e.g., 1, 4, 2), or ALL...",
        required=True,
    )

    def __init__(
        self,
        user_id: int,
        slot: int,
        original_message: discord.Message,
        edit_menu_interaction: discord.Interaction | None = None,
    ):
        super().__init__()
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.edit_menu_interaction = edit_menu_interaction

    async def on_submit(self, interaction: discord.Interaction):
        slot_str = self.slot_input.value.strip()
        if not slot_str:
            await interaction.response.send_message("❌ Please provide slot number(s) or ALL!", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()

            if not row or not row[0]:
                await interaction.followup.send("❌ Party data not found.", ephemeral=True)
                return

            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.followup.send("❌ Invalid party slot.", ephemeral=True)
                return

            party = parties_list[self.slot - 1]
            team = party.get("team", [])
            if not team:
                await interaction.followup.send("❌ No characters in this party!", ephemeral=True)
                return

            if slot_str.upper() == "ALL":
                confirm_text = _build_reset_stats_confirmation_text(len(team), "entire party")
                view = ResetAllStatsConfirmView(
                    user_id=self.user_id,
                    slot=self.slot,
                    original_message=self.original_message,
                    edit_menu_interaction=self.edit_menu_interaction,
                )
                await interaction.followup.send(content=confirm_text, view=view, ephemeral=True)
                return

            raw_slots = [token.strip() for token in slot_str.split(",") if token.strip()] if "," in slot_str else [slot_str]
            if not raw_slots:
                await interaction.followup.send("❌ Please enter at least one slot number!", ephemeral=True)
                return

            party_type = party.get("type")
            max_positions = int(party_type) if party_type else 6

            try:
                slot_nums = [int(s) for s in raw_slots]
            except ValueError:
                await interaction.followup.send("❌ All slot numbers must be valid integers!", ephemeral=True)
                return

            invalid_slots = [s for s in slot_nums if s < 1 or s > max_positions]
            if invalid_slots:
                invalid_list = ", ".join(str(s) for s in invalid_slots)
                await interaction.followup.send(
                    f"❌ Invalid slot number(s): {invalid_list}. Must be between 1 and {max_positions}.",
                    ephemeral=True,
                )
                return

            seen_slots: set[int] = set()
            duplicate_slots: list[int] = []
            for slot_num in slot_nums:
                if slot_num in seen_slots:
                    duplicate_slots.append(slot_num)
                else:
                    seen_slots.add(slot_num)

            if duplicate_slots:
                duplicate_list = ", ".join(str(s) for s in sorted(set(duplicate_slots)))
                await interaction.followup.send(f"❌ Duplicate slot number(s): {duplicate_list}", ephemeral=True)
                return

            member_by_position = {
                int(member.get("position", 0) or 0): member
                for member in team
                if isinstance(member, dict)
            }

            empty_slots = [slot_num for slot_num in slot_nums if slot_num not in member_by_position]
            if empty_slots:
                empty_list = ", ".join(str(s) for s in empty_slots)
                await interaction.followup.send(f"❌ No character at position(s): {empty_list}", ephemeral=True)
                return

            all_chars = await gacha_db.get_all_characters()
            char_by_id = {str(c.get("id")): c for c in all_chars if isinstance(c, dict)}

            preview_entries: list[dict[str, Any]] = []
            for slot_num in slot_nums:
                member = member_by_position.get(slot_num)
                if not isinstance(member, dict):
                    continue
                char_id = str(member.get("character_id", ""))
                character = char_by_id.get(char_id)
                if not isinstance(character, dict):
                    await interaction.followup.send(
                        f"❌ Character data not found for slot {slot_num}.",
                        ephemeral=True,
                    )
                    return

                preview_entries.append(
                    {
                        "position": slot_num,
                        "char_id": char_id,
                        "character": character,
                        "member": member,
                    }
                )

            position_text = _format_position_list(slot_nums)
            if len(slot_nums) == 1:
                scope_text = f"stats for position {position_text}"
            else:
                scope_text = f"stats for positions {position_text}"

            confirm_text = _build_reset_stats_confirmation_text(len(preview_entries), scope_text)

            preview_view = ResetStatsPreviewView(
                user_id=self.user_id,
                preview_entries=preview_entries,
            )

            preview_embed = await preview_view.build_preview_embed()
            preview_message = await interaction.followup.send(
                embed=preview_embed,
                view=preview_view,
                ephemeral=True,
                wait=True,
            )

            confirm_view = ResetStatsConfirmView(
                user_id=self.user_id,
                slot=self.slot,
                original_message=self.original_message,
                target_positions=slot_nums,
                preview_message=preview_message,
                edit_menu_interaction=self.edit_menu_interaction,
            )
            await interaction.followup.send(
                content=confirm_text,
                view=confirm_view,
                ephemeral=True,
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Error preparing reset flow: {e}", ephemeral=True)
        finally:
            await conn.close()


class ResetStatsPreviewView(discord.ui.View):
    """Preview selected characters for stat reset pagination."""

    def __init__(
        self,
        *,
        user_id: int,
        preview_entries: list[dict[str, Any]],
    ):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.preview_entries = preview_entries
        self.current_index = 0
        if len(self.preview_entries) <= 1:
            self.remove_item(self.prev_character)
            self.remove_item(self.next_character)
        else:
            self._sync_nav_buttons()

    def _sync_nav_buttons(self) -> None:
        has_multiple = len(self.preview_entries) > 1
        self.prev_character.disabled = not has_multiple
        self.next_character.disabled = not has_multiple

    async def build_preview_embed(self) -> discord.Embed:
        if not self.preview_entries:
            return discord.Embed(
                title="Reset Stats",
                description="No preview characters available.",
                color=discord.Color.red(),
            )

        entry = self.preview_entries[self.current_index]
        char_list = [
            (
                int(item.get("position", 0) or 0),
                str(item.get("char_id", "")),
                item.get("member"),
            )
            for item in self.preview_entries
        ]

        return await TrainingNavigationView._create_training_embed(
            character=entry["character"],
            user_id=self.user_id,
            char_list=char_list,
            current_index=self.current_index,
            member=entry.get("member"),
        )

    async def _refresh_preview(self, interaction: discord.Interaction) -> None:
        preview_embed = await self.build_preview_embed()
        await interaction.response.edit_message(
            embed=preview_embed,
            view=self,
        )

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def prev_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        if self.preview_entries:
            self.current_index = (self.current_index - 1) % len(self.preview_entries)
        self._sync_nav_buttons()
        await self._refresh_preview(interaction)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        if self.preview_entries:
            self.current_index = (self.current_index + 1) % len(self.preview_entries)
        self._sync_nav_buttons()
        await self._refresh_preview(interaction)

class ResetStatsConfirmView(discord.ui.View):
    """Confirm/cancel controls for targeted stat reset."""

    def __init__(
        self,
        *,
        user_id: int,
        slot: int,
        original_message: discord.Message,
        target_positions: list[int],
        preview_message: discord.Message | None = None,
        edit_menu_interaction: discord.Interaction | None = None,
    ):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.target_positions = target_positions
        self.preview_message = preview_message
        self.edit_menu_interaction = edit_menu_interaction

    @discord.ui.button(label="⚠️ Confirm Reset", style=discord.ButtonStyle.danger)
    async def confirm_reset(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        await interaction.response.defer()
        if isinstance(self.preview_message, discord.Message):
            try:
                await self.preview_message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

        reset_count, error_message = await _reset_party_member_training_stats(
            user_id=self.user_id,
            party_slot=self.slot,
            target_positions=self.target_positions,
        )
        if error_message:
            await interaction.followup.send(error_message, ephemeral=True)
            return

        bot = cast(commands.Bot, interaction.client)
        cog = bot.get_cog("PartyCog")
        if isinstance(cog, PartyCog):
            if await refresh_if_gauntlet_slot(cog, interaction, self.user_id, self.slot):
                return

            embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
            if embeds:
                try:
                    await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                except (discord.NotFound, discord.HTTPException):
                    await interaction.followup.send(
                        "⚠️ Stats reset, but failed to refresh view.",
                        ephemeral=True,
                    )

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        await interaction.followup.send(
            f"✅ Reset training stats for {reset_count} character{'s' if reset_count != 1 else ''}.",
            ephemeral=True,
        )

        await _delete_edit_character_embed(self.edit_menu_interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_reset(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        await interaction.response.defer()
        if isinstance(self.preview_message, discord.Message):
            try:
                await self.preview_message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        await _delete_edit_character_embed(self.edit_menu_interaction)


class ResetAllStatsConfirmView(discord.ui.View):
    """Confirm reset for all party members."""

    def __init__(
        self,
        user_id: int,
        slot: int,
        original_message: discord.Message,
        edit_menu_interaction: discord.Interaction | None = None,
    ):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.edit_menu_interaction = edit_menu_interaction

    @discord.ui.button(label="⚠️ Confirm Reset", style=discord.ButtonStyle.danger)
    async def confirm_reset_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        await interaction.response.defer()
        reset_count, error_message = await _reset_party_member_training_stats(
            user_id=self.user_id,
            party_slot=self.slot,
            target_positions=None,
        )
        if error_message:
            await interaction.followup.send(error_message, ephemeral=True)
            return

        bot = cast(commands.Bot, interaction.client)
        cog = bot.get_cog("PartyCog")
        if isinstance(cog, PartyCog):
            if await refresh_if_gauntlet_slot(cog, interaction, self.user_id, self.slot):
                return

            embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
            if embeds:
                try:
                    await self.original_message.edit(embeds=embeds, attachments=files, view=view)
                except (discord.NotFound, discord.HTTPException):
                    await interaction.followup.send(
                        "⚠️ Stats reset, but failed to refresh view.",
                        ephemeral=True,
                    )

        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        await interaction.followup.send(
            f"✅ Reset training stats for {reset_count} character{'s' if reset_count != 1 else ''}.",
            ephemeral=True,
        )

        await _delete_edit_character_embed(self.edit_menu_interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_reset_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

        await _delete_edit_character_embed(self.edit_menu_interaction)

class EditPartyActionView(discord.ui.View):
    """View for selecting an edit party action"""
    
    def __init__(
        self,
        user_id: int,
        slot: int,
        original_message: discord.Message,
        edit_interaction,
        hidden_actions: set[str] | None = None,
    ):
        super().__init__(timeout=60)
        self.add_item(EditPartyActionSelect(user_id, slot, original_message, edit_interaction, hidden_actions or set()))

class EditPartyActionSelect(discord.ui.Select):
    """Select dropdown for choosing edit party action"""
    
    def __init__(
        self,
        user_id: int,
        slot: int,
        original_message: discord.Message,
        edit_interaction,
        hidden_actions: set[str] | None = None,
    ):
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.edit_interaction = edit_interaction
        self.hidden_actions = set(hidden_actions or set())
        
        options = [
            discord.SelectOption(
                label="Change Moves",
                value="change_moves",
            ),
            discord.SelectOption(
                label="Swap",
                value="swap",
            ),
            discord.SelectOption(
                label="Train Stats",
                value="train_stats",
            ),
            discord.SelectOption(
                label="Reset Stats",
                value="reset_stats",
            )
        ]
        
        visible_options = [option for option in options if option.value not in self.hidden_actions]

        super().__init__(
            placeholder="Choose an action...",
            options=visible_options,
            min_values=1,
            max_values=1
        )

    async def _reset_dropdown_state(self, interaction: discord.Interaction, *, hide_action: str | None = None):
        """Re-render the action menu so the select appears unselected after each choice."""
        hidden_actions = set(self.hidden_actions)
        if hide_action:
            hidden_actions.add(hide_action)

        reset_view = EditPartyActionView(
            self.user_id,
            self.slot,
            self.original_message,
            self.edit_interaction,
            hidden_actions=hidden_actions,
        )

        # The Edit Party action menu is sent as an interaction response (ephemeral),
        # so editing via the original response is the most reliable path.
        try:
            await self.edit_interaction.edit_original_response(view=reset_view)
            return
        except (discord.NotFound, discord.HTTPException):
            pass

        # Fallback for non-ephemeral or legacy flows.
        if interaction.message:
            try:
                await interaction.message.edit(view=reset_view)
            except (discord.NotFound, discord.HTTPException):
                pass
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        action = self.values[0]
        hide_action = "train_stats" if action == "train_stats" else None
        await self._reset_dropdown_state(interaction, hide_action=hide_action)
        
        if action == "swap":
            modal = SwapCharactersModal(self.user_id, self.slot, self.original_message, interaction)
            await interaction.response.send_modal(modal)
        elif action == "change_moves":
            # Get party data to show character selection
            conn = await get_async_connection()
            try:
                async with conn.execute(
                    "SELECT gacha_parties FROM players WHERE player_id = ?",
                    (self.user_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                
                if not row or not row[0]:
                    await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                    return
                
                parties_data = json.loads(row[0])
                parties_list = parties_data.get("parties", [])
                party = parties_list[self.slot - 1]
                team = party.get("team", [])
                
                if not team:
                    await interaction.response.send_message("❌ No characters in this party!", ephemeral=True)
                    return
                
                # Fetch character names from gacha database
                all_chars = await gacha_db.get_all_characters()
                char_by_id = {str(c['id']): c for c in all_chars}
                
                # Build character list sorted by position
                char_list = []
                for member in team:
                    char_id = str(member.get("character_id", ""))
                    position = member.get("position", 0)
                    char_list.append((position, char_id, member))
                
                # Sort by position
                char_list.sort(key=lambda x: x[0])
                
                # Show the first character with navigation
                first_char_id = char_list[0][1]
                character = char_by_id.get(first_char_id)
                
                if not character:
                    await interaction.response.send_message("❌ Character not found.", ephemeral=True)
                    return
                
                # Get character's moves
                moves = await gacha_db.get_character_specific_moves(int(first_char_id))
                
                # Create embed for first character
                embed = await CharacterNavigationView._create_moves_embed_for_navigation(character, moves, self.user_id, char_list, 0, char_list[0][2])
                
                # Create view with navigation buttons
                view = CharacterNavigationView(self.user_id, self.slot, char_list, 0, self.original_message, interaction, self.edit_interaction)
                
                await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            finally:
                await conn.close()
        elif action == "train_stats":
            # Get party data to show character selection
            conn = await get_async_connection()
            try:
                async with conn.execute(
                    "SELECT gacha_parties FROM players WHERE player_id = ?",
                    (self.user_id,)
                ) as cursor:
                    row = await cursor.fetchone()
                
                if not row or not row[0]:
                    await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                    return
                
                parties_data = json.loads(row[0])
                parties_list = parties_data.get("parties", [])
                party = parties_list[self.slot - 1]
                team = party.get("team", [])
                
                if not team:
                    await interaction.response.send_message("❌ No characters in this party!", ephemeral=True)
                    return
                
                # Fetch character names from gacha database
                all_chars = await gacha_db.get_all_characters()
                char_by_id = {str(c['id']): c for c in all_chars}
                
                # Build character list sorted by position
                char_list = []
                for member in team:
                    char_id = str(member.get("character_id", ""))
                    position = member.get("position", 0)
                    char_list.append((position, char_id, member))
                
                # Sort by position
                char_list.sort(key=lambda x: x[0])
                
                # Show the first character with navigation
                first_char_id = char_list[0][1]
                character = char_by_id.get(first_char_id)
                
                if not character:
                    await interaction.response.send_message("❌ Character not found.", ephemeral=True)
                    return
                
                # Create embed for first character
                embed = await TrainingNavigationView._create_training_embed(character, self.user_id, char_list, 0, char_list[0][2])
                
                # Create view with navigation buttons
                view = TrainingNavigationView(self.user_id, self.slot, char_list, 0, self.original_message, interaction, self.edit_interaction)
                
                await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            finally:
                await conn.close()
        elif action == "reset_stats":
            modal = ResetStatsModal(
                self.user_id,
                self.slot,
                self.original_message,
                self.edit_interaction,
            )
            await interaction.response.send_modal(modal)

class SwapCharactersModal(discord.ui.Modal, title="Swap Characters"):
    """Modal for swapping two characters in party"""
    
    slot1_input = discord.ui.TextInput(
        label="First Slot",
        placeholder="Enter first slot number (1-12)...",
        max_length=2,
        required=True
    )
    
    slot2_input = discord.ui.TextInput(
        label="Second Slot",
        placeholder="Enter second slot number (1-12)...",
        max_length=2,
        required=True
    )
    
    def __init__(self, user_id: int, slot: int, original_message, action_embed_interaction):
        super().__init__()
        self.user_id = user_id
        self.slot = slot
        self.original_message = original_message
        self.action_embed_interaction = action_embed_interaction
    
    async def on_submit(self, interaction: discord.Interaction):
        slot1_str = self.slot1_input.value.strip()
        slot2_str = self.slot2_input.value.strip()
        
        # Defer immediately
        await interaction.response.defer()
        
        conn = await get_async_connection()
        
        try:
            # Get current parties data
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.followup.send("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if self.slot < 1 or self.slot > len(parties_list):
                await interaction.followup.send("❌ Invalid party slot.", ephemeral=True)
                return
            
            party = parties_list[self.slot - 1]
            team = party.get("team", [])
            party_type = party.get("type")
            max_positions = int(party_type) if party_type else 6
            
            # Validate slot1
            try:
                slot1_num = int(slot1_str)
            except ValueError:
                await interaction.followup.send("❌ First slot must be a valid integer!", ephemeral=True)
                return
            
            if slot1_num < 1 or slot1_num > max_positions:
                await interaction.followup.send(
                    f"❌ First slot invalid. Must be between 1 and {max_positions}.",
                    ephemeral=True
                )
                return
            
            # Validate slot2
            try:
                slot2_num = int(slot2_str)
            except ValueError:
                await interaction.followup.send("❌ Second slot must be a valid integer!", ephemeral=True)
                return
            
            if slot2_num < 1 or slot2_num > max_positions:
                await interaction.followup.send(
                    f"❌ Second slot invalid. Must be between 1 and {max_positions}.",
                    ephemeral=True
                )
                return
            
            # Check if slots are different
            if slot1_num == slot2_num:
                await interaction.followup.send("❌ Slots must be different!", ephemeral=True)
                return
            
            # Get characters at both slots (or None if empty)
            char1 = next((m for m in team if m.get("position") == slot1_num), None)
            char2 = next((m for m in team if m.get("position") == slot2_num), None)
            
            # Fetch character names from gacha database
            all_chars = await gacha_db.get_all_characters()
            char_by_id = {str(c['id']): c for c in all_chars}
            
            char1_name = "Empty"
            if char1:
                char1_id = str(char1.get("character_id", ""))
                char1_name = char_by_id.get(char1_id, {}).get('name', f'Character {char1_id}')
            
            char2_name = "Empty"
            if char2:
                char2_id = str(char2.get("character_id", ""))
                char2_name = char_by_id.get(char2_id, {}).get('name', f'Character {char2_id}')
            
            # Show confirmation
            view = SwapConfirmView(self.user_id, self.slot, slot1_num, slot2_num, char1, char2, team, party, parties_list, parties_data, conn, self.original_message, self.action_embed_interaction)
            await interaction.followup.send(
                f"**Swap Slot {slot1_num}** ({char1_name}) ↔ **Slot {slot2_num}** ({char2_name})?",
                view=view,
                ephemeral=True
            )
        
        except Exception as e:
            await interaction.followup.send(f"❌ Error: {e}", ephemeral=True)
            await conn.close()

class SwapConfirmView(discord.ui.View):
    """View for swap confirmation"""
    
    def __init__(self, user_id: int, slot: int, slot1: int, slot2: int, char1, char2, team: list, party: dict, parties_list: list, parties_data: dict, conn, original_message, action_embed_interaction):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.slot = slot
        self.slot1 = slot1
        self.slot2 = slot2
        self.char1 = char1
        self.char2 = char2
        self.team = team
        self.party = party
        self.parties_list = parties_list
        self.parties_data = parties_data
        self.conn = conn
        self.original_message = original_message
        self.action_embed_interaction = action_embed_interaction
    
    @discord.ui.button(label="✓ Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        try:
            # Swap positions: update both team members' positions
            if self.char1:
                self.char1["position"] = self.slot2
            if self.char2:
                self.char2["position"] = self.slot1
            
            # If one slot is empty, we need to handle it
            # If char1 doesn't exist but char2 does, char2 needs slot1
            # If char2 doesn't exist but char1 does, char1 is already set to slot2
            
            # Recalculate support bonus (positions changed but same characters)
            support_bonus = calculate_support_bonus(self.team)
            
            # Update party
            self.party["team"] = self.team
            self.party["support_bonus"] = support_bonus
            self.parties_list[self.slot - 1] = self.party
            self.parties_data["parties"] = self.parties_list
            
            # Save to database
            await self.conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(self.parties_data, indent=2), self.user_id)
            )
            await self.conn.commit()
            
            # Refresh party display
            try:
                bot = cast(commands.Bot, interaction.client)
                cog = bot.get_cog("PartyCog")
                if isinstance(cog, PartyCog):
                    embeds, files, view = await cog._generate_party_display(self.user_id, self.slot, context="edit")
                    if embeds:
                        await self.original_message.edit(embeds=embeds, attachments=files or [], view=view)
            except Exception as e:
                await interaction.followup.send(f"⚠️ Swap successful, but couldn't refresh display: {e}", ephemeral=True)
            
            # Delete the confirmation message
            try:
                await interaction.delete_original_response()
            except Exception:
                pass
            
            # Delete the edit action dropdown embed
            try:
                if self.action_embed_interaction:
                    await self.action_embed_interaction.delete_original_response()
            except Exception:
                pass
        
        except Exception as e:
            await interaction.followup.send(f"❌ Error swapping: {e}", ephemeral=True)
        finally:
            await self.conn.close()
    
    @discord.ui.button(label="✗ Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except Exception:
            pass
        finally:
            await self.conn.close()

class CharacterNavigationView(discord.ui.View):
    """View for navigating through party characters with arrow buttons"""
    
    def __init__(self, user_id: int, slot: int, char_list: list, current_index: int, original_message: discord.Message, action_embed_interaction, edit_menu_interaction=None):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.slot = slot
        self.char_list = char_list  # List of (position, char_id, member) tuples
        self.current_index = current_index
        self.original_message = original_message
        self.action_embed_interaction = action_embed_interaction
        self.edit_menu_interaction = edit_menu_interaction  # The Edit Character button interaction that sent the action embed
    
    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def previous_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Wrap around to the last character
        self.current_index = (self.current_index - 1) % len(self.char_list)
        
        # Update the embed
        await self._update_character_display(interaction)
    
    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Wrap around to the first character
        self.current_index = (self.current_index + 1) % len(self.char_list)
        
        # Update the embed
        await self._update_character_display(interaction)
    
    @discord.ui.button(label="Equip Moves", style=discord.ButtonStyle.primary)
    async def equip_moves(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        try:
            # Get current character data
            _, char_id, member = self.char_list[self.current_index]
            
            # Get character from gacha database
            all_chars = await gacha_db.get_all_characters()
            character = next((c for c in all_chars if str(c['id']) == char_id), None)
            
            if not character:
                await interaction.followup.send("❌ Character not found.", ephemeral=True)
                return
            
            # Get character's type IDs
            type_ids = await gacha_db.get_character_type_ids(int(char_id))
            if not type_ids:
                await interaction.followup.send("❌ Character has no types assigned.", ephemeral=True)
                return
            
            # Get all types and build a mapping
            all_types = await gacha_db.get_all_types()
            type_id_to_name = {t['id']: t['name'] for t in all_types}
            
            # Build type_names in the same order as type_ids
            type_names = [type_id_to_name.get(tid, f"Type {tid}") for tid in type_ids]
            
            # Get character's unique moves
            unique_moves = await gacha_db.get_character_specific_moves(int(char_id))
            unique_move_names = [m['name'] for m in unique_moves]

            # Get all basic moves
            all_basic_moves = await gacha_db.get_basic_moves()
            
            # Organize required moves by type, including unique moves
            moves_by_type = {}
            for type_id in type_ids:
                # Add basic moves of this type
                moves_by_type[type_id] = [m for m in all_basic_moves if m['type_id'] == type_id]
                # Add character's unique moves of this type
                for unique_move in unique_moves:
                    if unique_move['type_id'] == type_id:
                        moves_by_type[type_id].append(unique_move)

            # Get moveslots from collection (user's upgrades), fall back to base
            conn = await get_async_connection()
            try:
                async with conn.execute(
                    "SELECT gacha_collection FROM players WHERE player_id = ?",
                    (interaction.user.id,)
                ) as cursor:
                    row = await cursor.fetchone()
                
                moveslots = character.get('moveslots', 1)  # Default from base
                if row and row[0]:
                    collection = json.loads(row[0])
                    char_data = collection.get(str(char_id), {})
                    moveslots = char_data.get('moveslots', moveslots)
            finally:
                await conn.close()
            
            # Create the Equip Moves embed and view
            view = EquipMovesView(
                user_id=interaction.user.id,
                character=character,
                type_ids=type_ids,
                type_names=type_names,
                moves_by_type=moves_by_type,
                all_basic_moves=all_basic_moves,
                unique_moves=unique_moves,
                unique_move_names=unique_move_names,
                member=member,
                moveslots=moveslots,
                original_message=self.original_message,
                action_embed_interaction=self.action_embed_interaction,
                navigation_view=self,
                navigation_interaction=interaction,
            )
            
            embed = await view.create_equip_embed()
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
            
        except Exception as e:
            await interaction.followup.send(f"❌ Error opening move equipment: {e}", ephemeral=True)
    
    @discord.ui.button(label="Save", style=discord.ButtonStyle.success)
    async def save_changes(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        conn = await get_async_connection()
        
        try:
            # Get current party data from database
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (self.user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                await interaction.followup.send("❌ Party data not found.", ephemeral=True)
                return
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            party = parties_list[self.slot - 1]
            team = party.get("team", [])
            
            # Track if any changes were made
            changes_made = False
            
            # Check each character in the party for moveset changes
            for position, char_id, member in self.char_list:
                # Find the corresponding member in the team
                db_member = next((m for m in team if m.get("position") == position), None)
                
                if db_member:
                    # Get current moves from the member object (may have been updated)
                    current_moves = member.get("moves", [])
                    db_moves = db_member.get("moves", [])
                    
                    # Check if moves changed
                    if current_moves != db_moves:
                        db_member["moves"] = current_moves
                        changes_made = True
            
            # If no changes, show error
            if not changes_made:
                await interaction.followup.send("❌ Error: No changes to be saved.", ephemeral=True)
                return
            
            # Update support bonus
            support_bonus = calculate_support_bonus(team)
            party["support_bonus"] = support_bonus
            party["team"] = team
            
            # Save to database
            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), self.user_id)
            )
            await conn.commit()
            
            # Delete the navigation embed (moveset viewer)
            try:
                await interaction.delete_original_response()
            except Exception:
                pass
            
            # Delete the action menu embed (sent by Edit Character button interaction)
            try:
                if self.edit_menu_interaction:
                    await self.edit_menu_interaction.delete_original_response()
            except Exception:
                pass
            
            await interaction.followup.send("✅ Changes saved!", ephemeral=True)
        
        except Exception as e:
            await interaction.followup.send(f"❌ Error saving changes: {e}", ephemeral=True)
        finally:
            await conn.close()
    
    async def _update_character_display(self, interaction: discord.Interaction):
        """Update the embed to show the current character"""
        await interaction.response.defer()
        
        # Get current character data
        _, char_id, member = self.char_list[self.current_index]
        
        # Get character from gacha database
        all_chars = await gacha_db.get_all_characters()
        character = next((c for c in all_chars if str(c['id']) == char_id), None)
        
        if not character:
            await interaction.followup.send("❌ Character not found.", ephemeral=True)
            return
        
        # Get character's moves
        moves = await gacha_db.get_character_specific_moves(int(char_id))
        
        # Create embed
        embed = await self._create_moves_embed_for_navigation(character, moves, self.user_id, self.char_list, self.current_index, member)
        
        # Update the message
        try:
            await interaction.edit_original_response(embed=embed, view=self)
        except Exception as e:
            await interaction.followup.send(f"❌ Failed to update display: {e}", ephemeral=True)
    
    @staticmethod
    async def _create_moves_embed_for_navigation(character: dict, moves: list, user_id: int, char_list: list, current_index: int, member: dict | None = None) -> discord.Embed:
        """Create a simplified character embed for move editing"""
        # Get character metadata
        rarity_value = character.get('rarity', 1)
        try:
            rarity_key = int(rarity_value)
        except (TypeError, ValueError):
            rarity_key = 1
        
        name_value = character.get('name', 'Unknown')
        
        # Get character's star data from user's collection
        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_collection FROM players WHERE player_id = ?",
                (user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            star_power = 0
            if row and row[0]:
                collection = json.loads(row[0])
                char_data = collection.get(str(character['id']), {})
                star_power = char_data.get('star_power', 0)
        finally:
            await conn.close()
        
        # Format star display
        star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
        star_count = star_power // STAR_POWER_PER_STAR
        
        # Get current position for display
        current_position = char_list[current_index][0]
        
        # Build title with rarity emoji, name, and stars
        title_parts = [RARITY_EMOJI.get(rarity_key, ""), f"**{name_value}**"]
        if star_display:
            title_parts.append(star_display)
            if star_count > 0:
                title_parts.append(f"({star_count})")
        title = " ".join(part for part in title_parts if part)
        
        # Build description with types and moveslots
        description_lines = []
        
        # Types
        types = await gacha_db.get_character_types(character['id'])
        if types:
            description_lines.append(_format_wrapped_metadata_line("Types", types))
        
        # Moveslots - check collection for user's upgrades
        moveslots = character.get('moveslots', 1)  # Base from gacha_db
        if row and row[0]:
            collection = json.loads(row[0])
            char_data = collection.get(str(character['id']), {})
            moveslots = char_data.get('moveslots', moveslots)  # Use upgraded value if available
        
        if moveslots:
            description_lines.append(f"**Moveslots:** {moveslots}")
        
        # Unique Moves section
        if moves:
            description_lines.append("\n**Unique Moves**")
            for move in moves:
                description_lines.append(move['name'])
        
        # Current Moveset section
        member_moves = member.get('moves', []) if member else []
        if member_moves:
            all_basic_moves = await gacha_db.get_basic_moves()
            all_available_moves = all_basic_moves + moves
            move_by_name = {
                str(move.get("name")): move
                for move in all_available_moves
                if move.get("name")
            }
            move_by_id = {
                int(move["id"]): move
                for move in all_available_moves
                if move.get("id") is not None
            }

            display_moves = []

            for member_move in member_moves:
                move_data = None
                if isinstance(member_move, int):
                    move_data = move_by_id.get(member_move)
                elif isinstance(member_move, str):
                    move_data = move_by_name.get(member_move)

                if not move_data:
                    display_moves.append(str(member_move))
                    continue

                move_name = move_data.get("name", "Unknown Move")
                display_moves.append(move_name)

            description_lines.append("\n**Current Moveset**")
            if display_moves:
                for move_name in display_moves:
                    description_lines.append(f"• {move_name}")
            else:
                description_lines.append("• None")
        else:
            description_lines.append("\n**Current Moveset**\nNo moves equipped")
        
        embed = discord.Embed(
            title=title,
            description="\n".join(description_lines),
            color=discord.Color.from_rgb(*RARITY_COLORS.get(rarity_key, RARITY_COLORS[1]))
        )
        
        # Add character image
        if character.get('image_url'):
            embed.set_image(url=character['image_url'])
        
        # Add footer showing position and character ID
        embed.set_footer(text=f"Character {current_index + 1}/{len(char_list)} • Position {current_position} • ID: {character['id']}")
        
        return embed

class TrainingNavigationView(discord.ui.View):
    """View for navigating through party characters for stat training"""
    
    def __init__(self, user_id: int, slot: int, char_list: list, current_index: int, original_message: discord.Message, action_embed_interaction, edit_menu_interaction=None):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.slot = slot
        self.char_list = char_list  # List of (position, char_id, member) tuples
        self.current_index = current_index
        self.original_message = original_message
        self.action_embed_interaction = action_embed_interaction
        self.edit_menu_interaction = edit_menu_interaction  # The Edit Character button interaction
    
    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def previous_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Wrap around to the last character
        self.current_index = (self.current_index - 1) % len(self.char_list)
        
        # Update the embed
        await self._update_character_display(interaction)
    
    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Wrap around to the first character
        self.current_index = (self.current_index + 1) % len(self.char_list)
        
        # Update the embed
        await self._update_character_display(interaction)
    
    @discord.ui.button(label="Stat Train", style=discord.ButtonStyle.success)
    async def train_stats(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        
        # Get current character data
        _, char_id, member = self.char_list[self.current_index]
        
        # Get character from gacha database
        all_chars = await gacha_db.get_all_characters()
        character = next((c for c in all_chars if str(c['id']) == char_id), None)
        
        if not character:
            await interaction.followup.send("❌ Character not found.", ephemeral=True)
            return
        
        # Create stat training view and embed
        view = StatTrainingView(
            user_id=self.user_id,
            character=character,
            member=member,
            navigation_view=self,
            navigation_interaction=interaction
        )
        
        embed = await view.create_training_embed()
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)
    
    async def _update_character_display(self, interaction: discord.Interaction):
        """Update the embed to show the current character"""
        await interaction.response.defer()
        
        # Get current character data
        _, char_id, member = self.char_list[self.current_index]
        
        # Get character from gacha database
        all_chars = await gacha_db.get_all_characters()
        character = next((c for c in all_chars if str(c['id']) == char_id), None)
        
        if not character:
            await interaction.followup.send("❌ Character not found.", ephemeral=True)
            return
        
        # Create embed
        embed = await self._create_training_embed(character, self.user_id, self.char_list, self.current_index, member)
        
        # Update the message
        try:
            await interaction.edit_original_response(embed=embed, view=self)
        except Exception as e:
            await interaction.followup.send(f"❌ Failed to update display: {e}", ephemeral=True)
    
    @staticmethod
    async def _create_training_embed(character: dict, user_id: int, char_list: list, current_index: int, member: dict | None = None) -> discord.Embed:
        """Create a character embed for stat training display"""
        # Get character metadata
        rarity_value = character.get('rarity', 1)
        try:
            rarity_key = int(rarity_value)
        except (TypeError, ValueError):
            rarity_key = 1
        
        name_value = character.get('name', 'Unknown')
        
        # Get character's star data from user's collection
        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_collection FROM players WHERE player_id = ?",
                (user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            star_power = 0
            if row and row[0]:
                collection = json.loads(row[0])
                char_data = collection.get(str(character['id']), {})
                star_power = char_data.get('star_power', 0)
        finally:
            await conn.close()
        
        # Format star display
        star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
        star_count = star_power // STAR_POWER_PER_STAR
        
        # Get current position for display
        current_position = char_list[current_index][0]
        
        # Build title with rarity emoji, name, and stars
        title_parts = [RARITY_EMOJI.get(rarity_key, ""), f"**{name_value}**"]
        if star_display:
            title_parts.append(star_display)
            if star_count > 0:
                title_parts.append(f"({star_count})")
        title = " ".join(part for part in title_parts if part)
        
        # Build description with tags and types
        description_lines = []

        # Tags
        tags = await gacha_db.get_character_tags(character['id'])
        if tags:
            description_lines.append(_format_wrapped_metadata_line("Tags", tags))
        
        # Types
        types = await gacha_db.get_character_types(character['id'])
        if types:
            description_lines.append(_format_wrapped_metadata_line("Types", types))
        
        embed = discord.Embed(
            title=title,
            description="\n".join(description_lines),
            color=discord.Color.from_rgb(*RARITY_COLORS.get(rarity_key, RARITY_COLORS[1]))
        )

        # Show only trained boosts (party stat - DB stat), hiding zero values.
        trained_lines: list[str] = []
        display_character = dict(character)
        if isinstance(member, dict):
            display_character["scaling_points"] = member.get("scaling_points", character.get("scaling_points", 0))
        if isinstance(member, dict):
            for label, key in [
                ("HP", "hp"),
                ("Initiative", "initiative"),
                ("Mental", "mental"),
                ("Physical", "physical"),
                ("Social", "social"),
                ("Manipulation", "manipulation"),
                ("Adaptability", "adaptability"),
            ]:
                try:
                    party_stat = int(member.get(key, character.get(key, 0)) or 0)
                    db_stat = int(character.get(key, 0) or 0)
                except (TypeError, ValueError):
                    continue

                # Party stats are the effective stats that should be shown and used.
                display_character[key] = party_stat

                trained_amount = party_stat - db_stat
                if trained_amount > 0:
                    trained_lines.append(f"{label}: +{trained_amount}/99")

        if trained_lines:
            embed.add_field(name="Training Boosts", value="\n".join(trained_lines), inline=False)

        # Add stats field under Training Boosts using merged party stats.
        stats_table = construct_stat_table(display_character, show_gain=False, round_scaling=False)
        embed.add_field(
            name="Stats",
            value=f"```prolog\n{stats_table}```",
            inline=False
        )
        
        # Add character image
        if character.get('image_url'):
            embed.set_image(url=character['image_url'])
        
        # Add footer showing position and character ID
        embed.set_footer(text=f"Character {current_index + 1}/{len(char_list)} • Position {current_position} • ID: {character['id']}")
        
        return embed

class StatTrainingView(discord.ui.View):
    """View for training character stats"""
    
    def __init__(self, user_id: int, character: dict, member: dict, navigation_view, navigation_interaction):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.character = character
        self.member = member
        self.navigation_view = navigation_view
        self.navigation_interaction = navigation_interaction
        
        # Track selections
        self.selected_stat = None
        self.selected_difficulty = None
        
        # Add stat selection dropdown
        self._add_stat_select()
        
        # Add difficulty selection dropdown
        self._add_difficulty_select()
        
        # Add confirm button (initially disabled)
        self._add_confirm_button()
    
    def _add_stat_select(self):
        """Add stat selection dropdown"""
        stat_options = [
            discord.SelectOption(label="HP", value="hp"),
            discord.SelectOption(label="Initiative", value="initiative"),
            discord.SelectOption(label="Mental", value="mental"),
            discord.SelectOption(label="Physical", value="physical"),
            discord.SelectOption(label="Social", value="social"),
            discord.SelectOption(label="Manipulation", value="manipulation"),
            discord.SelectOption(label="Adaptability", value="adaptability"),
        ]
        
        select = discord.ui.Select(
            placeholder="Choose a stat to train...",
            options=stat_options,
            custom_id="stat_select",
            min_values=1,
            max_values=1
        )
        select.callback = self._stat_select_callback
        self.add_item(select)
    
    def _add_difficulty_select(self):
        """Add difficulty selection dropdown"""
        difficulty_options = [
            discord.SelectOption(label="Easy (+1)", value="easy", description="Your opponent is equal to you."),
            discord.SelectOption(label="Medium (+5)", value="medium", description="Your opponent is a little stronger than you."),
            discord.SelectOption(label="Hard (+10)", value="hard", description="Your opponent is much stronger than you."),
        ]
        
        select = discord.ui.Select(
            placeholder="Choose difficulty...",
            options=difficulty_options,
            custom_id="difficulty_select",
            min_values=1,
            max_values=1
        )
        select.callback = self._difficulty_select_callback
        self.add_item(select)
    
    def _add_confirm_button(self):
        """Add confirm button"""
        button = discord.ui.Button(
            label="✓ Begin Training",
            style=discord.ButtonStyle.success,
            custom_id="begin_training",
            disabled=True
        )
        button.callback = self._begin_training
        self.add_item(button)
    
    def _update_confirm_button(self):
        """Update confirm button state based on selections"""
        # Find the confirm button and update its disabled state
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.custom_id == "begin_training":
                item.disabled = not (self.selected_stat and self.selected_difficulty)
                break

    def _sync_select_defaults(self):
        """Keep dropdown selections visible after the message view is updated."""
        for item in self.children:
            if not isinstance(item, discord.ui.Select):
                continue

            if item.custom_id == "stat_select":
                for option in item.options:
                    option.default = option.value == self.selected_stat
            elif item.custom_id == "difficulty_select":
                for option in item.options:
                    option.default = option.value == self.selected_difficulty
    
    async def _stat_select_callback(self, interaction: discord.Interaction):
        """Handle stat selection"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your training!", ephemeral=True)
            return
        
        data = interaction.data or {}
        values = data.get('values', []) if isinstance(data, dict) else []
        if values:
            self.selected_stat = values[0]
        
        self._update_confirm_button()
        self._sync_select_defaults()
        embed = await self.create_training_embed()

        await interaction.response.edit_message(embed=embed, view=self)
    
    async def _difficulty_select_callback(self, interaction: discord.Interaction):
        """Handle difficulty selection"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your training!", ephemeral=True)
            return
        
        data = interaction.data or {}
        values = data.get('values', []) if isinstance(data, dict) else []
        if values:
            self.selected_difficulty = values[0]
        
        self._update_confirm_button()
        self._sync_select_defaults()
        embed = await self.create_training_embed()

        await interaction.response.edit_message(embed=embed, view=self)
    
    async def _begin_training(self, interaction: discord.Interaction):
        """Confirm and apply stat training"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your training!", ephemeral=True)
            return

        if not self.selected_stat or not self.selected_difficulty:
            await interaction.response.send_message("❌ Select both stat and difficulty first.", ephemeral=True)
            return

        preflight_error = _resolve_training_preflight_error(
            selected_stat=self.selected_stat,
            selected_difficulty=self.selected_difficulty,
            source_character=self.character,
            party_member=self.member,
        )
        if preflight_error is not None:
            await interaction.response.send_message(preflight_error, ephemeral=True)
            return

        lock_name = "training_battle"
        if not can_open_menu(lock_name, self.user_id):
            await interaction.response.send_message(
                "❌ You already have a training battle in progress. Finish it before starting another.",
                ephemeral=True,
            )
            return

        battle_started = False

        try:
            await interaction.response.defer()
        
            party_slot = getattr(self.navigation_view, "slot", None)
            party_battle_callbacks = build_training_party_battle_callbacks(
                source_party_character_and_member=_source_training_party_character_and_member,
                validate_party_slot=_validate_training_party_slot,
                return_to_party_panel=_return_to_party_panel_from_training,
            )

            # Create training battle view and embeds from shared constructor logic.
            battle_view = await build_training_battle_view(
                user_id=self.user_id,
                character=self.character,
                member=self.member,
                selected_stat=self.selected_stat,
                selected_difficulty=self.selected_difficulty,
                party_slot=party_slot,
                battle_mode="training",
                party_battle_callbacks=party_battle_callbacks,
            )

            # Reuse shared turn-zero setup so startup and rematch paths stay identical.
            initial_lines = await bootstrap_training_turn_zero_effects(
                battle_state=battle_view.battle_state,
            )
            for line in initial_lines:
                battle_view._append_battle_log(line)

            # CPU chooses its action at turn start so readiness shows before player input.
            await battle_view._ensure_cpu_action_selected()
            
            log_embed, battle_embed, actions_embed = battle_view.create_battle_embeds(interaction.user)

            use_ephemeral_battle = should_use_ephemeral_training_battle(party_slot)
            
            # Send the battle embeds (log only if it exists)
            # Gauntlet battles must stay private; regular training battles keep current visibility.
            if log_embed:
                battle_message = await interaction.followup.send(
                    embeds=[battle_embed, log_embed, actions_embed],
                    view=battle_view,
                    ephemeral=use_ephemeral_battle,
                )
            else:
                battle_message = await interaction.followup.send(
                    embeds=[battle_embed, actions_embed],
                    view=battle_view,
                    ephemeral=use_ephemeral_battle,
                )
            
            # Store the battle message for updates
            battle_view.battle_message = battle_message
            battle_view.battle_user = interaction.user
            battle_started = True

            # Close all setup embeds once battle starts:
            # 1) Stat Training embed (this interaction)
            # 2) Train Stats character embed (navigation interaction)
            # 3) Edit Character action embed (edit menu interaction)
            related_interactions = [
                interaction,
                getattr(self, "navigation_interaction", None),
                getattr(self.navigation_view, "action_embed_interaction", None),
                getattr(self.navigation_view, "edit_menu_interaction", None),
            ]

            seen_interaction_ids: set[int] = set()
            for related_interaction in related_interactions:
                if not isinstance(related_interaction, discord.Interaction):
                    continue

                interaction_id = getattr(related_interaction, "id", None)
                if isinstance(interaction_id, int) and interaction_id in seen_interaction_ids:
                    continue
                if isinstance(interaction_id, int):
                    seen_interaction_ids.add(interaction_id)

                try:
                    await related_interaction.delete_original_response()
                except (discord.NotFound, discord.HTTPException):
                    pass

            # In edit-party flow, the main panel is a persistent message object rather than
            # an interaction response. Delete it too once battle starts.
            persistent_party_message = getattr(self.navigation_view, "original_message", None)
            if isinstance(persistent_party_message, discord.Message):
                try:
                    await persistent_party_message.delete()
                except (discord.NotFound, discord.HTTPException):
                    pass
        except Exception:
            if not battle_started:
                close_menu(lock_name, self.user_id)

            if interaction.response.is_done():
                await interaction.followup.send(
                    "❌ Couldn't start training battle. Please try again.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    "❌ Couldn't start training battle. Please try again.",
                    ephemeral=True,
                )
            return
    
    async def create_training_embed(self) -> discord.Embed:
        """Create the stat training interface embed"""
        rarity_value = self.character.get('rarity', 1)
        try:
            rarity_key = int(rarity_value)
        except (TypeError, ValueError):
            rarity_key = 1
        
        name_value = self.character.get('name', 'Unknown')
        
        # Build description
        description_lines = []
        description_lines.append("**Training Selection**")
        description_lines.append("Select both a stat to train and difficulty to train at in order to proceed.")
        description_lines.append("")

        # Character metadata for training context.
        types = await gacha_db.get_character_types(self.character['id'])
        if types:
            description_lines.append(_format_wrapped_metadata_line("Types", types))

        moveslots_value = self.character.get('moveslots', 1)
        if isinstance(self.member, dict):
            moveslots_value = self.member.get('moveslots', moveslots_value)
        description_lines.append(f"**Moveslots:** {moveslots_value}")

        member_moves = self.member.get('moves', []) if isinstance(self.member, dict) else []
        display_moves: list[str] = []
        if member_moves:
            unique_moves = await gacha_db.get_character_specific_moves(int(self.character['id']))
            all_basic_moves = await gacha_db.get_basic_moves()
            all_moves = [*unique_moves, *all_basic_moves]

            move_by_id: dict[int, dict[str, Any]] = {}
            move_by_name: dict[str, dict[str, Any]] = {}
            for move in all_moves:
                if not isinstance(move, dict):
                    continue
                raw_id = move.get("id")
                move_name = move.get("name")
                try:
                    if raw_id is not None:
                        move_by_id[int(raw_id)] = move
                except (TypeError, ValueError):
                    pass
                if isinstance(move_name, str) and move_name.strip():
                    move_by_name[move_name] = move

            for member_move in member_moves:
                resolved_name: str | None = None
                if isinstance(member_move, int):
                    move_data = move_by_id.get(member_move)
                    resolved_name = move_data.get("name") if isinstance(move_data, dict) else None
                elif isinstance(member_move, str):
                    move_data = None
                    if member_move.strip().isdigit():
                        move_data = move_by_id.get(int(member_move.strip()))
                    if not isinstance(move_data, dict):
                        move_data = move_by_name.get(member_move)
                    resolved_name = move_data.get("name") if isinstance(move_data, dict) else member_move

                if isinstance(resolved_name, str) and resolved_name.strip():
                    display_moves.append(resolved_name.strip())

        if display_moves:
            description_lines.append("\n**Current Moveset**")
            for move_name in display_moves:
                description_lines.append(f"• {move_name}")
        else:
            description_lines.append("\n**Current Moveset**\nNo moves equipped")
        
        embed = discord.Embed(
            title=f"{RARITY_EMOJI.get(rarity_key, '')} {name_value} - Stat Train",
            description="\n".join(description_lines),
            color=discord.Color.from_rgb(*RARITY_COLORS.get(rarity_key, RARITY_COLORS[1]))
        )
        
        # Set thumbnail to character icon
        if self.character.get('icon_url'):
            embed.set_thumbnail(url=self.character['icon_url'])
        
        # Add footer
        can_proceed = self.selected_stat and self.selected_difficulty
        if can_proceed:
            embed.set_footer(text="✓ Confirmed! Click Begin Training to start the battle!")
        
        return embed

class TrainingBattleView(discord.ui.View):
    """View for training battle interface"""
    
    def __init__(self, user_id: int, character: dict, member: dict, selected_stat: str, selected_difficulty: str,
                 type_ids: list, unique_moves: list, all_basic_moves: list, moveslots: int,
                 equipped_move_ids: list[int] | None = None,
                 character_abilities: list[dict] | None = None,
                 party_slot: int | None = None,
                 battle_mode: str = "training"):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.party_slot = party_slot
        self.party_battle_callbacks = build_training_party_battle_callbacks(
            source_party_character_and_member=_source_training_party_character_and_member,
            validate_party_slot=_validate_training_party_slot,
            return_to_party_panel=_return_to_party_panel_from_training,
        )
        self.battle_mode = str(battle_mode).strip().lower() or "training"
        self.character = character
        self.member = member
        self.selected_stat = selected_stat
        self.selected_difficulty = selected_difficulty
        self.character_abilities = [ability for ability in (character_abilities or []) if isinstance(ability, dict)]
        self._training_seed: dict[str, Any] = {
            "user_id": user_id,
            "character": copy.deepcopy(character),
            "member": copy.deepcopy(member),
            "selected_stat": selected_stat,
            "selected_difficulty": selected_difficulty,
            "type_ids": copy.deepcopy(type_ids),
            "unique_moves": copy.deepcopy(unique_moves),
            "all_basic_moves": copy.deepcopy(all_basic_moves),
            "moveslots": moveslots,
            "equipped_move_ids": list(equipped_move_ids or []),
            "character_abilities": copy.deepcopy(self.character_abilities),
            "party_slot": party_slot,
            "battle_mode": self.battle_mode,
        }
        
        # Store move-related data
        self.type_ids = type_ids
        self.unique_moves = unique_moves
        self.all_basic_moves = all_basic_moves
        self.moveslots = moveslots
        self.cpu_strategy = "random"
        runtime_payload = build_training_battle_runtime_state(
            character=self.character,
            member=self.member,
            selected_stat=self.selected_stat,
            selected_difficulty=self.selected_difficulty,
            type_ids=self.type_ids,
            unique_moves=self.unique_moves,
            all_basic_moves=self.all_basic_moves,
            moveslots=self.moveslots,
            equipped_move_ids=list(equipped_move_ids or []),
            character_abilities=self.character_abilities,
            user_id=self.user_id,
            cpu_strategy=self.cpu_strategy,
        )
        self.move_lookup_by_id = runtime_payload["move_lookup_by_id"]
        self.player_equipped_move_ids = runtime_payload["player_equipped_move_ids"]
        self.player_moves = runtime_payload["player_moves"]
        self.cpu_moves = runtime_payload["cpu_moves"]
        self.character = runtime_payload["character"]
        self.opponent = runtime_payload["opponent"]
        
        # Battle state tracking
        self.turn = 1
        self.battle_message = None
        self.battle_user = None
        self.ephemeral_messages = []  # Track ephemeral messages to delete
        self.battle_log_entries = []
        self.action_submission_lock = asyncio.Lock()
        self.player_action_selected = False  # Track if player has selected their action for current turn
        self.cpu_action_selected = False  # Track if CPU has selected its action for current turn
        self.selected_action_character_ids: set[str] = set()  # Track selected actions per active character
        self.selected_action_character_order: list[str] = []  # Keep selection order for last-action undo.
        self.character_actions = {}  # Store move + target for each character: {char_id: {move, target}}
        self.action_selector_avatar_url: str | None = None
        self.cpu_selected_move = None
        self.cpu_selected_target = None
        self.last_training_result: dict[str, int | bool] | None = None
        self.last_player_won: bool = False

        # Create persistent BattleState for this battle.
        self.battle_state = runtime_payload["battle_state"]

        # Abilities are already loaded and applied in _begin_training before creating this view
        # They were passed as character_abilities parameter and applied to self.character and self.opponent

        # Add buttons
        self._add_buttons()

    async def _ensure_cpu_action_selected(self) -> tuple[bool, str | None]:
        """Select and cache CPU move/target for the current turn if not already chosen."""
        if self.cpu_selected_move is not None and isinstance(self.cpu_selected_target, dict):
            self.cpu_action_selected = True
            return True, None

        cpu_ready, cpu_error, cpu_move, cpu_target = await select_training_cpu_action(
            battle_state=self.battle_state,
            opponent=self.opponent,
            cpu_moves=self.cpu_moves,
            all_basic_moves=self.all_basic_moves,
            user_side="opponent",
        )
        if not cpu_ready or cpu_move is None or not isinstance(cpu_target, dict):
            self.cpu_action_selected = False
            self.cpu_selected_move = None
            self.cpu_selected_target = None
            return False, cpu_error or "❌ No usable CPU moves available."

        self.cpu_selected_move = cpu_move
        self.cpu_selected_target = cpu_target
        self.cpu_action_selected = True
        return True, None

    async def _apply_training_stat_gain(self) -> dict[str, int | bool]:
        """Calculate and apply post-win training gain for the selected stat."""
        stat = self.selected_stat
        source_character = self._training_seed.get("character", self.character)
        return await apply_training_gain_and_persist(
            user_id=self.user_id,
            stat=stat,
            selected_difficulty=self.selected_difficulty,
            source_character=source_character,
            party_member=self.member,
            party_slot=self.party_slot,
            fallback_character=self.character,
        )

    def build_export_log_text(self) -> str:
        """Build the full plain-text log export with a header."""
        challenger_name = "Unknown Challenger"
        if self.battle_user is not None:
            challenger_name = self.battle_user.display_name

        challenged_name = resolve_training_opponent_owner_name(self)
        return build_training_export_log_text(
            battle_format=getattr(self.battle_state, "battle_format", None),
            challenger_name=challenger_name,
            challenged_name=challenged_name,
            battle_log_entries=self.battle_log_entries,
        )

    async def send_logs_to_user(self, interaction: discord.Interaction) -> None:
        """Send current battle logs as a txt file through DM."""
        export_text = self.build_export_log_text()
        await send_battle_logs_to_user(interaction, export_text)

    async def _build_fresh_battle_view_from_seed(self) -> "TrainingBattleView | None":
        """Rebuild a training battle view from current source data (party + gacha DB)."""
        seed = self._training_seed
        user_id = seed["user_id"]
        selected_stat = seed["selected_stat"]
        selected_difficulty = seed["selected_difficulty"]
        party_slot = seed.get("party_slot")
        battle_mode = seed.get("battle_mode", "training")

        character, member = await self.party_battle_callbacks.source_party_character_and_member(
            user_id=user_id,
            seed_character=seed["character"],
            seed_member=seed["member"],
            party_slot=party_slot,
        )

        preflight_error = _resolve_training_preflight_error(
            selected_stat=selected_stat,
            selected_difficulty=selected_difficulty,
            source_character=character,
            party_member=member,
        )
        if preflight_error is not None:
            self._train_again_preflight_error = preflight_error
            return None

        self._train_again_preflight_error = None

        return await build_training_battle_view(
            user_id=user_id,
            character=character,
            member=member,
            selected_stat=selected_stat,
            selected_difficulty=selected_difficulty,
            party_slot=party_slot,
            battle_mode=battle_mode,
            party_battle_callbacks=self.party_battle_callbacks,
        )

    def _build_seed_fallback_battle_view(self) -> "TrainingBattleView":
        """Fallback reconstruction from cached training seed when refresh fails."""
        seed = self._training_seed
        battle_view = TrainingBattleView(
            user_id=seed["user_id"],
            character=copy.deepcopy(seed["character"]),
            member=copy.deepcopy(seed["member"]),
            selected_stat=seed["selected_stat"],
            selected_difficulty=seed["selected_difficulty"],
            type_ids=copy.deepcopy(seed["type_ids"]),
            unique_moves=copy.deepcopy(seed["unique_moves"]),
            all_basic_moves=copy.deepcopy(seed["all_basic_moves"]),
            moveslots=seed["moveslots"],
            equipped_move_ids=list(seed["equipped_move_ids"]),
            character_abilities=copy.deepcopy(seed["character_abilities"]),
            party_slot=seed.get("party_slot"),
            battle_mode=seed.get("battle_mode", "training"),
        )
        battle_view.party_battle_callbacks = self.party_battle_callbacks
        return battle_view

    async def _return_to_party_panel_from_end(self, interaction: discord.Interaction) -> None:
        """Return to party display after training battle completion."""
        party_slot = self.party_slot
        is_valid_slot, validation_message = self.party_battle_callbacks.validate_party_slot(
            self.user_id,
            party_slot,
        )
        if not is_valid_slot or not isinstance(party_slot, int):
            await interaction.response.send_message(
                validation_message or "❌ Could not determine party slot for this training battle.",
                ephemeral=True,
            )
            return

        await self.party_battle_callbacks.return_to_party_panel(
            interaction,
            self.user_id,
            party_slot,
        )

    async def _bootstrap_turn_zero_state(self) -> None:
        """Apply initial switch/field setup exactly like first battle creation."""
        initial_lines = await bootstrap_training_turn_zero_effects(
            battle_state=self.battle_state,
        )
        for line in initial_lines:
            self._append_battle_log(line)

        await self._ensure_cpu_action_selected()

    def _build_battle_end_embed(
        self,
        winner_name: str,
        loser_name: str,
        rematch_ready: dict[str, bool] | None = None,
        training_result: dict[str, int | bool] | None = None,
        player_won: bool = False,
        character_name: str | None = None
    ) -> discord.Embed:
        """Build minimal post-battle summary embed with optional rematch readiness and training gains."""
        return build_training_battle_end_embed(
            winner_name=winner_name,
            loser_name=loser_name,
            selected_stat=self.selected_stat,
            battle_mode=self.battle_mode,
            rematch_ready=rematch_ready,
            training_result=training_result,
            player_won=player_won,
            character_name=character_name or str(self.character.get("name", "Character")),
        )
    
    def _add_buttons(self):
        """Add battle action buttons"""
        # Act button
        attack_button = discord.ui.Button(
            label="Act",
            style=discord.ButtonStyle.success,
            custom_id="attack_button",
            row=0,
        )
        attack_button.callback = self._attack_callback
        self.add_item(attack_button)
        
        # Forfeit button
        forfeit_button = discord.ui.Button(
            label="Forfeit",
            style=discord.ButtonStyle.danger,
            custom_id="forfeit_button",
            row=0,
        )
        forfeit_button.callback = self._forfeit_callback
        self.add_item(forfeit_button)

        # View Stats button
        stats_button = discord.ui.Button(
            label="View Stats",
            style=discord.ButtonStyle.secondary,
            custom_id="stats_button",
            row=1,
        )
        stats_button.callback = self._stats_callback
        self.add_item(stats_button)
        
        # View Field button
        field_button = discord.ui.Button(
            label="View Field",
            style=discord.ButtonStyle.secondary,
            custom_id="field_button",
            row=1,
        )
        field_button.callback = self._field_callback
        self.add_item(field_button)

        # View Logs button
        logs_button = discord.ui.Button(
            label="View Logs",
            style=discord.ButtonStyle.secondary,
            custom_id="logs_button",
            row=1,
        )
        logs_button.callback = self._logs_callback
        self.add_item(logs_button)

    async def _apply_battle_outcome_if_resolved(self, turn_results: dict[str, Any]) -> bool:
        """Finalize the training battle if execute_battle_turn reported a terminal KO outcome."""
        challenger_name = getattr(self.battle_user, "display_name", "Player") if self.battle_user is not None else "Player"
        challenged_name = resolve_training_opponent_owner_name(self)
        outcome_payload = resolve_training_battle_outcome_payload(
            turn_results=turn_results,
            current_turn=self.turn,
            battle_log_entries=self.battle_log_entries,
            challenger_name=str(challenger_name),
            challenged_name=challenged_name,
        )
        if not isinstance(outcome_payload, dict):
            return False
        winner_name = str(outcome_payload.get("winner_name", "CPU"))
        loser_name = str(outcome_payload.get("loser_name", "CPU"))
        for line in outcome_payload.get("lines_to_append", []):
            self._append_battle_log(str(line))

        # Apply training stat gains if player won
        training_result = None
        player_won = bool(outcome_payload.get("player_won", False))
        if player_won:
            training_result = await self._apply_training_stat_gain()

        self.last_training_result = training_result
        self.last_player_won = player_won
        if self.battle_message is not None and self.battle_user is not None:
            # Freeze combat controls but keep the final turn log visible briefly.
            for item in self.children:
                item.disabled = True

            log_embed, battle_embed, actions_embed = self.create_battle_embeds(self.battle_user)
            if log_embed:
                await self.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
            else:
                await self.battle_message.edit(embeds=[battle_embed, actions_embed], view=self)

            await asyncio.sleep(5)

            # Build initial rematch readiness (CPU=True, Player=False)
            initial_rematch_ready = {}
            for name in [winner_name, loser_name]:
                if name.lower() == "cpu":
                    initial_rematch_ready["cpu"] = True
                else:
                    initial_rematch_ready[name.lower()] = False

            end_embed = self._build_battle_end_embed(
                winner_name, 
                loser_name, 
                rematch_ready=initial_rematch_ready, 
                training_result=training_result,
                player_won=player_won,
                character_name=self.character.get("name", "Character")
            )
            end_view = TrainingBattleEndView(
                training_battle_view=self,
                user_id=self.user_id,
                winner_name=winner_name,
                loser_name=loser_name,
                build_fresh_battle_view_cb=self._build_fresh_battle_view_from_seed,
                build_seed_fallback_battle_view_cb=self._build_seed_fallback_battle_view,
                return_to_party_cb=self._return_to_party_panel_from_end,
                use_ephemeral_training_battle_cb=should_use_ephemeral_training_battle,
            )
            await self.battle_message.edit(embed=end_embed, view=end_view)

        close_menu("training_battle", self.user_id)
        self.stop()

        return True

    async def on_timeout(self) -> None:
        """Release training lock if the battle view times out before resolution."""
        close_menu("training_battle", self.user_id)
    
    async def _attack_callback(self, interaction: discord.Interaction):
        """Handle Act button - show action selection before move selection."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        cpu_ready, cpu_error = await self._ensure_cpu_action_selected()
        if not cpu_ready:
            await interaction.response.send_message(cpu_error or "❌ CPU could not select an action.", ephemeral=True)
            return

        # Refresh main embeds so Selection Progress shows CPU as ready before player acts.
        if self.battle_message is not None and self.battle_user is not None:
            log_embed, battle_embed, actions_embed = self.create_battle_embeds(self.battle_user)
            try:
                if log_embed:
                    await self.battle_message.edit(embeds=[battle_embed, log_embed, actions_embed], view=self)
                else:
                    await self.battle_message.edit(embeds=[battle_embed, actions_embed], view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

        can_act, reason = can_character_act(self.character, self.battle_state)
        if not can_act and "ko" in str(reason or "").strip().lower():
            # KO characters skip move/target selection and immediately advance the turn.
            attack_view = AttackSelectionView(
                user_id=self.user_id,
                character=self.character,
                opponent=self.opponent,
                equipped_moves=list(self.player_moves),
                all_basic_moves=self.all_basic_moves,
                battle_view=self,
                battle_state=self.battle_state
            )

            fallback_move = self.player_moves[0] if self.player_moves else next(
                (move for move in self.all_basic_moves if str(move.get("name", "")).strip().lower() == "struggle"),
                None,
            )
            if fallback_move is None:
                fallback_move = {
                    "id": "ko_skip",
                    "name": "Skip",
                    "power": 0,
                    "accuracy": 100,
                    "type_id": 0,
                    "effects": "[]",
                }

            target_id = str(self.opponent.get("id", "opponent_target"))
            attack_view.selected_move = fallback_move
            attack_view.selected_target = target_id
            attack_view.target_option_map[target_id] = self.opponent

            await attack_view._confirm_attack(interaction)
            return
        
        await interaction.response.defer(ephemeral=True)

        active_characters = [char for char in self.battle_state.player_active if isinstance(char, dict)]
        if not active_characters:
            await interaction.followup.send("❌ No active characters available.", ephemeral=True)
            return

        action_view = ActionCharacterSelectionView(
            user_id=self.user_id,
            battle_view=self,
            active_characters=active_characters,
            interaction=interaction,
            actor_avatar_url=str(interaction.user.display_avatar.url),
            action_character=self.character,
            action_opponent=self.opponent,
            action_player_moves=list(self.player_moves),
            action_cpu_moves=list(self.cpu_moves),
            action_battle_state=self.battle_state,
        )
        action_view._sync_ready_buttons()
        self.action_selector_avatar_url = str(interaction.user.display_avatar.url)
        embed = self._build_action_selection_embed(active_characters, actor_avatar_url=self.action_selector_avatar_url)
        ephemeral_msg = await interaction.followup.send(embed=embed, view=action_view, ephemeral=True)
        action_view.message = ephemeral_msg
        self.ephemeral_messages.append(ephemeral_msg)

    def _build_action_selection_embed(
        self,
        active_characters: list[dict],
        editing_char_id: str | None = None,
        actor_avatar_url: str | None = None,
    ) -> discord.Embed:
        """Build intermediary action selection embed for active player characters."""
        thumbnail_url = actor_avatar_url or self.action_selector_avatar_url
        return build_training_action_selection_embed(
            active_characters=active_characters,
            selected_action_character_ids=self.selected_action_character_ids,
            character_actions=self.character_actions,
            actor_avatar_url=thumbnail_url,
        )

    async def _forfeit_callback(self, interaction: discord.Interaction):
        """Handle forfeit button - show confirmation dialog."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your battle!", ephemeral=True)
            return

        view = ForfeitConfirmationView(self, interaction.user)
        await interaction.response.send_message(
            build_forfeit_confirmation_prompt(),
            view=view,
            ephemeral=True
        )
    
    async def _field_callback(self, interaction: discord.Interaction):
        """Handle view field button - show paginated field state (hazards, protections, delayed effects)."""
        await handle_training_field_callback(
            interaction=interaction,
            battle_state=self.battle_state,
            battle_user=self.battle_user,
        )

    async def _stats_callback(self, interaction: discord.Interaction):
        """Handle view stats button - show paginated character stats for all active field characters."""
        await handle_training_stats_callback(
            interaction=interaction,
            user_id=self.user_id,
            character=self.character,
            battle_state=self.battle_state,
            battle_user=self.battle_user,
            player_moves=list(self.player_moves),
            cpu_moves=list(self.cpu_moves),
        )

    async def _logs_callback(self, interaction: discord.Interaction):

        """Show the full battle log in an ephemeral embed."""
        await handle_training_logs_callback(
            interaction=interaction,
            training_battle_view=self,
            battle_log_entries=self.battle_log_entries,
            battle_state=self.battle_state,
        )

    def _append_battle_log(self, line: str) -> None:
        """Append a non-empty line to the training battle log."""
        text = str(line).strip()
        if text:
            self.battle_log_entries.append(text)
    
    def create_battle_embeds(self, user: discord.User) -> tuple[discord.Embed | None, discord.Embed, discord.Embed]:
        """Create training battle embeds (1v1 template) - returns (log_embed, battle_embed, actions_embed)"""

        # Battle log embed (top)
        initial_flavor_lines = None
        if not self.battle_log_entries:
            initial_flavor_lines = collect_training_initial_flavor_lines(self.battle_state)
        log_embed = build_training_battle_log_embed(
            battle_log_entries=self.battle_log_entries,
            show_full_log=False,
            initial_flavor_lines=initial_flavor_lines,
        )

        # Render from persistent battle state so HP/status changes are preserved across turns.
        self.opponent = self.battle_state.opponent_active[0]

        battle_embed = build_training_battle_embed(
            user=user,
            player_character=self.battle_state.player_active[0],
            opponent_character=self.battle_state.opponent_active[0],
            selected_stat=self.selected_stat,
            selected_difficulty=self.selected_difficulty,
            turn=self.turn,
        )

        opponent_name = resolve_training_opponent_owner_name(self) if isinstance(self.opponent, dict) else "CPU"
        actions_embed = build_training_selection_progress_embed(
            user_display_name=user.display_name,
            opponent_display_name=opponent_name,
            player_action_selected=self.player_action_selected,
            cpu_action_selected=self.cpu_action_selected,
        )
        
        return (log_embed, battle_embed, actions_embed)

class MoveSearchModal(discord.ui.Modal, title="Search Moves"):
    """Modal for fuzzy-searching available bonus moves"""

    move_name_input = discord.ui.TextInput(
        label="Move Name",
        placeholder="Enter move name (e.g., Handshake, Trailblaze)...",
        max_length=50,
        required=True
    )

    def __init__(self, equip_view: 'EquipMovesView', button_interaction: discord.Interaction):
        super().__init__()
        self.equip_view = equip_view
        self.button_interaction = button_interaction

    async def on_submit(self, interaction: discord.Interaction):
        query = self.move_name_input.value.strip()

        equipped = list(self.equip_view.selected_moves.values()) + self.equip_view.bonus_moves
        all_available_moves = self.equip_view.all_basic_moves + self.equip_view.unique_moves
        available_moves = [m for m in all_available_moves if m['name'] not in equipped and m.get('type_id', 0) != 0]

        query_lower = query.lower()
        move_names_lower = {m['name'].lower(): m['name'] for m in available_moves}

        matched_names_set = set()

        # Exact match
        if query_lower in move_names_lower:
            matched_names_set.add(move_names_lower[query_lower])

        # Substring match
        for name_lower, name_original in move_names_lower.items():
            if query_lower in name_lower:
                matched_names_set.add(name_original)

        # Fuzzy match
        fuzzy = get_close_matches(query_lower, list(move_names_lower.keys()), n=25, cutoff=0.5)
        for match in fuzzy:
            matched_names_set.add(move_names_lower[match])

        matched_names = list(matched_names_set)[:25]

        if not matched_names:
            await interaction.response.send_message(f"❌ No moves found matching '{query}'.", ephemeral=True)
            return

        view = MoveResultSelectView(self.equip_view, self.button_interaction, matched_names)
        await interaction.response.send_message(
            f"Found {len(matched_names)} move(s). Select one:",
            view=view,
            ephemeral=True
        )


class MoveResultSelect(discord.ui.Select):
    """Dropdown of move search results"""

    def __init__(self, equip_view: 'EquipMovesView', button_interaction: discord.Interaction, matched_moves: list):
        self.equip_view = equip_view
        self.button_interaction = button_interaction
        options = [discord.SelectOption(label=name, value=name) for name in matched_moves[:25]]
        super().__init__(placeholder="Choose a move...", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.equip_view.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return

        move_name = self.values[0]

        # Equip the move (replace oldest if bonus slots are full)
        bonus_slots_available = self.equip_view.moveslots - len(self.equip_view.type_ids)
        if len(self.equip_view.bonus_moves) >= bonus_slots_available:
            self.equip_view.bonus_moves.pop(0)
        self.equip_view.bonus_moves.append(move_name)

        await interaction.response.defer()

        # Update the equip view
        embed = await self.equip_view.create_equip_embed()
        self.equip_view._update_bonus_selects()
        await self.button_interaction.edit_original_response(embed=embed, view=self.equip_view)

        # Delete this search results message
        try:
            await interaction.delete_original_response()
        except Exception:
            pass


class MoveResultSelectView(discord.ui.View):
    """View wrapping the move search result dropdown"""

    def __init__(self, equip_view: 'EquipMovesView', button_interaction: discord.Interaction, matched_moves: list):
        super().__init__(timeout=60)
        self.add_item(MoveResultSelect(equip_view, button_interaction, matched_moves))


class EquipMovesView(discord.ui.View):
    """View for equipping moves with type-based selection"""
    
    def __init__(self, user_id: int, character: dict, type_ids: list, type_names: list, moves_by_type: dict,
                 all_basic_moves: list, unique_moves: list, unique_move_names: list, member: dict, moveslots: int,
                 original_message: discord.Message, action_embed_interaction, navigation_view, navigation_interaction):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.character = character
        self.type_ids = type_ids
        self.type_names = type_names
        self.moves_by_type = moves_by_type
        self.all_basic_moves = all_basic_moves
        self.unique_moves = unique_moves
        self.unique_move_names = unique_move_names
        self.member = member
        self.moveslots = moveslots
        self.original_message = original_message
        self.action_embed_interaction = action_embed_interaction
        self.navigation_view = navigation_view
        self.navigation_interaction = navigation_interaction
        
        # Track selected moves: {type_id: move_name} for types, bonus_moves[] for extras
        self.selected_moves = {}
        self.bonus_moves = []

        # Preload currently equipped moves so the editor reflects existing loadout.
        self._initialize_existing_moves()
        
        # Add select menus for each type
        self._add_type_selects()
        self._add_bonus_moves_button()

    def _initialize_existing_moves(self):
        """Populate selected coverage/bonus moves from the current loadout."""
        all_available_moves = self.all_basic_moves + self.unique_moves
        move_by_id = {
            int(move["id"]): move
            for move in all_available_moves
            if move.get("id") is not None
        }
        move_by_name = {
            str(move.get("name")): move
            for move in all_available_moves
            if move.get("name")
        }

        normalized_move_names = []

        # Party member moves are the primary source.
        for member_move in self.member.get("moves", []):
            move_data = None
            if isinstance(member_move, int):
                move_data = move_by_id.get(member_move)
            elif isinstance(member_move, str):
                move_data = move_by_name.get(member_move)

            if move_data and move_data.get("name"):
                normalized_move_names.append(move_data["name"])

        # Remove duplicates while preserving order.
        deduped_move_names = list(dict.fromkeys(normalized_move_names))

        coverage_by_type = {}
        bonus_moves = []
        for move_name in deduped_move_names:
            move_data = move_by_name.get(move_name)
            if not move_data:
                continue

            move_type_id = move_data.get("type_id")
            if move_type_id in self.type_ids and move_type_id not in coverage_by_type:
                coverage_by_type[move_type_id] = move_name
            else:
                bonus_moves.append(move_name)

        bonus_slots_available = max(0, self.moveslots - len(self.type_ids))
        self.selected_moves = coverage_by_type
        self.bonus_moves = bonus_moves[:bonus_slots_available]
    
    def _add_type_selects(self):
        """Add a select menu for each character type"""
        for idx, type_id in enumerate(self.type_ids):
            moves = self.moves_by_type.get(type_id, [])
            
            # Create options for this type's moves, capped at 25 (Discord limit)
            options = [discord.SelectOption(label=m['name'], value=f"{type_id}:{m['name']}") for m in moves][:25]
            
            if options:
                select = discord.ui.Select(
                    placeholder=f"Select {self.type_names[idx]} move...",
                    options=options,
                    custom_id=f"type_select_{type_id}",
                    min_values=1,
                    max_values=1
                )
                select.callback = self._create_type_select_callback(type_id)
                self.add_item(select)
    
    def _add_bonus_moves_button(self):
        """Add button to enter bonus moves mode if all types are covered"""
        # Check if all types are covered and we have bonus slots
        if len(self.selected_moves) < len(self.type_ids):
            return
        
        bonus_slots_available = self.moveslots - len(self.type_ids)
        if bonus_slots_available <= 0:
            return
        
        # Remove existing bonus moves button if present
        items_to_remove = [item for item in self.children if isinstance(item, discord.ui.Button) and item.custom_id == 'enter_bonus_moves']
        for item in items_to_remove:
            self.remove_item(item)
        
        # Add the button
        if len(self.children) < 25:
            bonus_button = discord.ui.Button(
                label="Bonus Moves",
                style=discord.ButtonStyle.primary,
                custom_id="enter_bonus_moves",
                row=4
            )
            bonus_button.callback = self._enter_bonus_moves
            self.add_item(bonus_button)
    
    def _update_bonus_selects(self):
        """Show up to 4 bonus move dropdowns simultaneously — no pagination needed."""
        # Check if all types are covered
        if len(self.selected_moves) < len(self.type_ids):
            return  # Not all types covered yet

        bonus_slots_available = self.moveslots - len(self.type_ids)
        if bonus_slots_available <= 0:
            return  # No bonus slots

        # Get already equipped moves (to avoid duplicates)
        equipped = list(self.selected_moves.values()) + self.bonus_moves
        # Bonus slots can have basic moves + this character's unique moves
        all_available_moves = self.all_basic_moves + self.unique_moves
        available_bonus_moves = [
            m for m in all_available_moves
            if m['name'] not in equipped and m.get('type_id', 0) != 0
        ]
        available_bonus_moves.sort(key=lambda m: m.get('type_id', 0))

        # Remove old bonus selects, type selects, and any bonus-mode buttons
        items_to_remove = []
        for item in self.children:
            if isinstance(item, discord.ui.Select):
                if item.custom_id and ('bonus' in item.custom_id or 'type_select' in item.custom_id):
                    items_to_remove.append(item)
            elif isinstance(item, discord.ui.Button):
                if item.custom_id in ['bonus_prev', 'bonus_next', 'back_to_types', 'enter_bonus_moves', 'bonus_search']:
                    items_to_remove.append(item)
        
        for item in items_to_remove:
            self.remove_item(item)

        # Spread available moves across up to 4 dropdowns (25 moves each)
        moves_per_dropdown = 25
        num_dropdowns = (
            min(4, (len(available_bonus_moves) + moves_per_dropdown - 1) // moves_per_dropdown)
            if available_bonus_moves else 0
        )
        is_replacing = len(self.bonus_moves) >= bonus_slots_available

        for i in range(num_dropdowns):
            start_idx = i * moves_per_dropdown
            page_moves = available_bonus_moves[start_idx:start_idx + moves_per_dropdown]
            if not page_moves:
                break

            if num_dropdowns > 1:
                placeholder = (
                    f"Replace Bonus Move (Page {i + 1}/{num_dropdowns})..."
                    if is_replacing
                    else f"Select Bonus Move (Page {i + 1}/{num_dropdowns})..."
                )
            else:
                placeholder = "Replace Bonus Move..." if is_replacing else "Select Bonus Move..."

            select = discord.ui.Select(
                placeholder=placeholder,
                options=[discord.SelectOption(label=m['name'], value=m['name']) for m in page_moves],
                custom_id=f"bonus_select_{i}",
                min_values=0,
                max_values=1,
                row=i
            )
            select.callback = self._bonus_select_callback
            self.add_item(select)

        # Back and Search buttons share row 4 with the persistent Confirm button
        back_button = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.danger,
            custom_id="back_to_types",
            row=4
        )
        back_button.callback = self._back_to_type_coverage
        self.add_item(back_button)

        search_button = discord.ui.Button(
            label="Search",
            style=discord.ButtonStyle.secondary,
            custom_id="bonus_search",
            row=4
        )
        search_button.callback = self._bonus_search
        self.add_item(search_button)
    
    async def _enter_bonus_moves(self, interaction: discord.Interaction):
        """Enter bonus moves selection mode"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        await interaction.response.defer()
        embed = await self.create_equip_embed()
        self._update_bonus_selects()
        await interaction.edit_original_response(embed=embed, view=self)
    
    async def _back_to_type_coverage(self, interaction: discord.Interaction):
        """Go back to type coverage view from bonus moves view"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Remove all bonus selects, pagination buttons, and back button
        items_to_remove = []
        for item in self.children:
            if isinstance(item, discord.ui.Select):
                if item.custom_id and 'bonus' in item.custom_id:
                    items_to_remove.append(item)
            elif isinstance(item, discord.ui.Button):
                if item.custom_id in ['back_to_types', 'bonus_prev', 'bonus_next', 'bonus_search']:
                    items_to_remove.append(item)
        
        for item in items_to_remove:
            self.remove_item(item)
        
        # Rebuild type select dropdowns and bonus moves button
        self._add_type_selects()
        self._add_bonus_moves_button()
        
        await interaction.response.defer()
        embed = await self.create_equip_embed()
        await interaction.edit_original_response(embed=embed, view=self)
    
    def _create_type_select_callback(self, type_id: int):
        """Factory function to create callbacks for type selects"""
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.user_id:
                await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
                return
            
            # Get selected move name from select values
            values = interaction.data.get('values', [])
            if not values:
                return
            
            selected_value = values[0]  # e.g., "1:Move Name"
            _, move_name = selected_value.split(':', 1)
            
            self.selected_moves[type_id] = move_name
            
            await interaction.response.defer()
            embed = await self.create_equip_embed()
            
            # Check if all types are now covered and add bonus moves button
            if len(self.selected_moves) == len(self.type_ids):
                self._add_bonus_moves_button()
            
            await interaction.edit_original_response(embed=embed, view=self)
        
        return callback
    
    async def _bonus_select_callback(self, interaction: discord.Interaction):
        """Callback for bonus slot select"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        values = interaction.data.get('values', [])
        
        if values:
            move_name = values[0]
            
            # Check if we have room for another bonus move
            bonus_slots_available = self.moveslots - len(self.type_ids)
            if len(self.bonus_moves) >= bonus_slots_available:
                # Swap with the earliest added move (remove first, add new)
                self.bonus_moves.pop(0)
            
            self.bonus_moves.append(move_name)

        await interaction.response.defer()
        embed = await self.create_equip_embed()
        self._update_bonus_selects()  # Rebuild bonus select
        await interaction.edit_original_response(embed=embed, view=self)
    
    async def _bonus_search(self, interaction: discord.Interaction):
        """Open the move search modal for bonus slot assignment."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        await interaction.response.send_modal(MoveSearchModal(self, interaction))

    async def create_equip_embed(self) -> discord.Embed:
        """Create the move equipment embed"""
        rarity_value = self.character.get('rarity', 1)
        try:
            rarity_key = int(rarity_value)
        except (TypeError, ValueError):
            rarity_key = 1
        
        name_value = self.character.get('name', 'Unknown')
        
        # Build description with type coverage status
        description_lines = [f"**Moveslots:** {self.moveslots}", ""]

        # Show unique moves
        if self.unique_move_names:
            description_lines.append("**Unique Moves:**")
            for move in self.unique_move_names:
                description_lines.append(f"• {move}")
            description_lines.append("")

        description_lines.append("**Type Coverage:**")
        for type_id, type_name in zip(self.type_ids, self.type_names):
            if type_id in self.selected_moves:
                move_name = self.selected_moves[type_id]
                description_lines.append(f"✅ {type_name}: {move_name}")
            else:
                description_lines.append(f"⚠️ {type_name}: NOT COVERED")

        # Show bonus slots progress
        types_covered = len(self.selected_moves)
        bonus_slots_available = self.moveslots - len(self.type_ids)
        bonus_slots_filled = len(self.bonus_moves)
        description_lines.append("")
        description_lines.append(f"**Bonus Slots:** {bonus_slots_filled}/{bonus_slots_available}")
        if self.bonus_moves:
            for i, move in enumerate(self.bonus_moves, 1):
                description_lines.append(f"{i}. {move}")
        
        embed = discord.Embed(
            title=f"{name_value} - Equip Moves",
            description="\n".join(description_lines),
            color=discord.Color.from_rgb(*RARITY_COLORS.get(rarity_key, RARITY_COLORS[1]))
        )
        
        # Set thumbnail to character icon
        if self.character.get('icon_url'):
            embed.set_thumbnail(url=self.character['icon_url'])
        
        # Add progress footer
        total_equipped = types_covered + bonus_slots_filled
        embed.set_footer(text=f"Type Coverage: {types_covered}/{len(self.type_ids)} | Total Equipped: {total_equipped}/{self.moveslots}")
        
        return embed
    
    @discord.ui.button(label="✓ Confirm", style=discord.ButtonStyle.success, row=4)
    async def confirm_moves(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party!", ephemeral=True)
            return
        
        # Check if all types are covered
        if len(self.selected_moves) < len(self.type_ids):
            await interaction.response.send_message("⚠️ You must cover all types before confirming!", ephemeral=True)
            return
        
        # Build final moveset
        final_moves = list(self.selected_moves.values()) + self.bonus_moves
        
        # Update the member's moves temporarily (will be saved with Save button)
        self.member['moves'] = final_moves
        
        await interaction.response.defer()
        
        # Update the navigation view's embed to show new moveset
        try:
            # Get character's unique moves for the embed
            unique_moves = await gacha_db.get_character_specific_moves(int(self.character['id']))
            
            # Recreate the navigation embed with updated member data
            updated_embed = await self.navigation_view._create_moves_embed_for_navigation(
                self.character, 
                unique_moves, 
                self.user_id, 
                self.navigation_view.char_list, 
                self.navigation_view.current_index, 
                self.member
            )
            
            # Update the navigation message
            await self.navigation_interaction.edit_original_response(embed=updated_embed, view=self.navigation_view)
        except Exception as e:
            await interaction.followup.send(f"⚠️ Moves updated but couldn't refresh display: {e}", ephemeral=True)
        
        # Close the equip moves interface
        try:
            await interaction.delete_original_response()
        except Exception:
            pass

# ===== TRAINING BATTLE PARTY INTEGRATION =====
async def _source_training_party_character_and_member(
    user_id: int,
    party_slot: int | None,
    seed_character: dict,
    seed_member: dict,
) -> tuple[dict, dict]:
    """Entry-point for sourcing the current training character/member."""
    return await refresh_training_seed_character_and_member(
        user_id=user_id,
        seed_character=seed_character,
        seed_member=seed_member,
        party_slot=party_slot,
    )


def _validate_training_party_slot(
    user_id: int,
    party_slot: int | None,
) -> tuple[bool, str | None]:
    """Entry-point for validating party slot context used by training battles."""
    if not isinstance(party_slot, int) or party_slot <= 0:
        return False, "❌ Could not determine party slot for this training battle."

    if party_slot > 10:
        return False, "❌ Party slot is no longer valid."

    # Keep validation lightweight; detailed membership checks are handled by
    # existing party display and training setup flows.
    _ = user_id

    return True, None


async def _return_to_party_panel_from_training(
    interaction: discord.Interaction,
    user_id: int,
    party_slot: int,
) -> None:
    """Entry-point for returning to the party panel from training end state."""
    bot = cast(commands.Bot, interaction.client)
    cog = bot.get_cog("PartyCog")
    if not isinstance(cog, PartyCog):
        await interaction.response.send_message("❌ Error: Party system not loaded.", ephemeral=True)
        return

    is_ephemeral = should_use_ephemeral_party_panel("edit")
    await interaction.response.defer(ephemeral=is_ephemeral)

    if interaction.message is not None:
        try:
            await interaction.message.delete()
        except (discord.NotFound, discord.HTTPException):
            pass

    gauntlet_version = None
    if should_use_ephemeral_party_panel("edit"):
        gauntlet_version = bump_gauntlet_menu_version(user_id)

    embeds, files, view = await cog._generate_party_display(
        user_id,
        party_slot,
        interaction.user.id,
        context="edit",
        starting_slot=party_slot,
        is_viewing_other=False,
        gauntlet_version=gauntlet_version,
    )

    if not embeds:
        await interaction.followup.send("Error loading party data.", ephemeral=is_ephemeral)
        return

    if files:
        if view is not None:
            await interaction.followup.send(embeds=embeds, files=files, view=view, ephemeral=is_ephemeral)
        else:
            await interaction.followup.send(embeds=embeds, files=files, ephemeral=is_ephemeral)
    else:
        if view is not None:
            await interaction.followup.send(embeds=embeds, view=view, ephemeral=is_ephemeral)
        else:
            await interaction.followup.send(embeds=embeds, ephemeral=is_ephemeral)


def _build_copy_party_slot_option(slot: int, party: dict) -> discord.SelectOption:
    """Build a readable select option for one legal standard party slot."""
    raw_name = str(party.get("name") or "Unnamed Party").strip()
    party_name = raw_name if raw_name else "Unnamed Party"
    team = party.get("team", [])
    member_count = len(team) if isinstance(team, list) else 0
    party_type = str(party.get("type") or "No Type")
    description = f"{party_name} | Party Type: {party_type} | Characters: {member_count}"
    if len(description) > 100:
        description = description[:97] + "..."

    return discord.SelectOption(
        label=f"Slot {slot}",
        value=str(slot),
        description=description,
    )


class CopyPartySlotSelect(discord.ui.Select):
    """Select dropdown for choosing source/target slot in /copy-party."""

    def __init__(
        self,
        *,
        selection_type: str,
        options: list[discord.SelectOption],
        preset_slot: int | None,
        preset_slot_label: str | None,
        hardened: bool,
    ):
        self.selection_type = selection_type
        slot_label = "source" if selection_type == "from" else "destination"
        fixed_label = str(preset_slot_label or f"Slot {preset_slot}").strip()
        placeholder = (
            f"{slot_label.title()} fixed to {fixed_label}"
            if hardened and preset_slot is not None
            else f"Choose {slot_label} party..."
        )

        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options,
            disabled=hardened,
            row=0 if selection_type == "from" else 1,
        )

        if preset_slot is not None:
            preset_value = str(preset_slot)
            for option in self.options:
                option.default = option.value == preset_value

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        if not isinstance(view, CopyPartySelectionView):
            await interaction.response.send_message("❌ Copy party menu is unavailable.", ephemeral=True)
            return

        if interaction.user.id != view.user_id:
            await interaction.response.send_message("❌ This is not your party menu!", ephemeral=True)
            return

        selected_slot = int(self.values[0])
        if self.selection_type == "from":
            view.copy_from_slot = selected_slot
        else:
            view.copy_to_slot = selected_slot

        await view.refresh(interaction)


class CopyPartySelectionView(discord.ui.View):
    """View for selecting source/target party slots and confirming copy."""

    def __init__(
        self,
        *,
        user_id: int,
        slot_options: list[discord.SelectOption],
        slot_party_map: dict[int, dict],
        copy_from_slot: int | None,
        copy_to_slot: int | None,
        hardened_from: bool,
        hardened_to: bool,
    ):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.slot_party_map = slot_party_map
        self.copy_from_slot = copy_from_slot
        self.copy_to_slot = copy_to_slot

        self.add_item(
            CopyPartySlotSelect(
                selection_type="from",
                options=copy.deepcopy(slot_options),
                preset_slot=copy_from_slot,
                preset_slot_label=self._slot_name(copy_from_slot) if copy_from_slot is not None else None,
                hardened=hardened_from,
            )
        )
        self.add_item(
            CopyPartySlotSelect(
                selection_type="to",
                options=copy.deepcopy(slot_options),
                preset_slot=copy_to_slot,
                preset_slot_label=self._slot_name(copy_to_slot) if copy_to_slot is not None else None,
                hardened=hardened_to,
            )
        )
        self._sync_button_state()

    def _slot_name(self, slot: int | None) -> str:
        if slot is None:
            return "Not selected"
        party = self.slot_party_map.get(slot, {})
        party_name = str(party.get("name") or "Unnamed Party").strip() or "Unnamed Party"
        return f"Slot {slot} ({party_name})"

    def _selection_ready(self) -> bool:
        return self.copy_from_slot is not None and self.copy_to_slot is not None

    def _gauntlet_copy_validation_error(self) -> str | None:
        if self.copy_from_slot is None or self.copy_to_slot is None:
            return None
        if int(self.copy_to_slot) != GAUNTLET_SLOT:
            return None

        source_party = self.slot_party_map.get(int(self.copy_from_slot), {})
        source_type = str(source_party.get("type") or "").strip()
        gauntlet_format = get_current_gauntlet_format()
        required_type = resolve_gauntlet_party_type_for_format(gauntlet_format)
        if source_type == required_type:
            return None

        return (
            "❌ Selected source party type is incompatible with the active gauntlet format "
            f"({gauntlet_format}). Required party type: {required_type}."
        )

    def _sync_button_state(self) -> None:
        is_same_slot = (
            self.copy_from_slot is not None
            and self.copy_to_slot is not None
            and self.copy_from_slot == self.copy_to_slot
        )
        has_validation_error = self._gauntlet_copy_validation_error() is not None
        self.confirm_copy.disabled = (not self._selection_ready()) or is_same_slot or has_validation_error

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            color=discord.Color.magenta(),
        )
        embed.add_field(name="Copy From", value=self._slot_name(self.copy_from_slot), inline=False)
        embed.add_field(name="Copy To", value=self._slot_name(self.copy_to_slot), inline=False)

        if not self._selection_ready():
            embed.set_footer(text="Select both party slots to continue.")
            return embed

        if self.copy_from_slot == self.copy_to_slot:
            embed.set_footer(text="❌ Source and target cannot be the same slot.")
            return embed

        gauntlet_validation_error = self._gauntlet_copy_validation_error()
        if gauntlet_validation_error:
            embed.set_footer(text=gauntlet_validation_error)
            return embed

        embed.set_footer(text=(
            f"Copy party from slot {self.copy_from_slot} to slot {self.copy_to_slot}? "
            "Confirm below:"
        ))
        return embed

    async def refresh(self, interaction: discord.Interaction) -> None:
        self._sync_button_state()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="✅ Confirm Copy", style=discord.ButtonStyle.success, row=2)
    async def confirm_copy(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This is not your party menu!", ephemeral=True)
            return

        if not self._selection_ready():
            await interaction.response.send_message("❌ Please select both slots first.", ephemeral=True)
            return

        if self.copy_from_slot == self.copy_to_slot:
            await interaction.response.send_message("❌ Source and target cannot be the same slot.", ephemeral=True)
            return

        gauntlet_validation_error = self._gauntlet_copy_validation_error()
        if gauntlet_validation_error:
            await interaction.response.send_message(gauntlet_validation_error, ephemeral=True)
            return

        await interaction.response.defer()

        bot = cast(commands.Bot, interaction.client)
        cog = bot.get_cog("PartyCog")
        if not isinstance(cog, PartyCog):
            await interaction.followup.send("❌ Error: Party system not loaded.", ephemeral=True)
            return

        success, message = await cog._copy_party_slot(
            user_id=self.user_id,
            source_slot=int(self.copy_from_slot),
            target_slot=int(self.copy_to_slot),
        )

        if success:
            try:
                await interaction.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass

            target_slot = int(self.copy_to_slot)
            context = "gauntlet" if target_slot == GAUNTLET_SLOT else "view"
            is_ephemeral = should_use_ephemeral_party_panel(context)
            embeds, files, view = await cog._generate_party_display(
                self.user_id,
                target_slot,
                self.user_id,
                context=context,
                starting_slot=target_slot,
                is_viewing_other=False,
            )

            if not embeds:
                await interaction.followup.send("Error loading party data.", ephemeral=is_ephemeral)
                return

            if files:
                await interaction.followup.send(embeds=embeds, files=files, view=view, ephemeral=is_ephemeral)
            else:
                await interaction.followup.send(embeds=embeds, view=view, ephemeral=is_ephemeral)
            return

        await interaction.followup.send(message, ephemeral=True)
        
# ===== PARTY COG =====
class PartyCog(commands.Cog):
    """Party commands and management"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view-party", description="View someone's parties")
    @app_commands.describe(
        user="User whose party to view (leave blank to view your own)",
        slot="Party slot to start on (1-10)"
    )
    async def party_view(
        self,
        interaction: discord.Interaction,
        user: discord.User | None = None,
        slot: app_commands.Range[int, 1, 10] | None = None,
    ):
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        # If no user specified, default to the command user
        target_user = user if user else interaction.user
        
        # If viewing someone else's party, only show their active party
        if target_user.id != interaction.user.id:
            active_slot = await self._find_active_party_slot(target_user.id)
            if not active_slot:
                await interaction.response.send_message(
                    f"❌ {target_user.mention} has no active party set.",
                    ephemeral=True
                )
                return
            await self._show_party_view(interaction, target_user.id, slot=active_slot, is_viewing_other=True)
        else:
            # Viewing your own parties - start on requested slot, active slot, or slot 1
            if slot is not None:
                is_unlocked = await self._check_slot_unlocked(target_user.id, slot)
                if not is_unlocked:
                    await interaction.response.send_message(
                        f"❌ Party slot {slot} is not unlocked yet.",
                        ephemeral=True
                    )
                    return
                start_slot = slot
            else:
                active_slot = await self._find_active_party_slot(target_user.id)
                start_slot = active_slot if active_slot else 1

            await self._show_party_view(interaction, target_user.id, slot=start_slot, is_viewing_other=False)

    @app_commands.command(name="edit-party", description="Edit a party (add/remove/edit characters)")
    @app_commands.describe(slot="Party slot to start on (1-10)")
    async def party_edit_command(
        self,
        interaction: discord.Interaction,
        slot: app_commands.Range[int, 1, 10] | None = None,
    ):
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        if slot is None:
            active_slot = await self._find_active_party_slot(interaction.user.id)
            slot = active_slot if active_slot else 1

        is_unlocked = await self._check_slot_unlocked(interaction.user.id, slot)
        if not is_unlocked:
            await interaction.response.send_message(
                f"❌ Party slot {slot} is not unlocked yet.",
                ephemeral=True
            )
            return

        await self._show_party_view(interaction, interaction.user.id, slot, context="edit")

    @app_commands.command(name="copy-party", description="Copy one party slot into another")
    @app_commands.describe(
        copy_from="Party slot to copy from (optional)",
        copy_to="Party slot to copy to (optional)",
    )
    async def copy_party_command(
        self,
        interaction: discord.Interaction,
        copy_from: app_commands.Range[int, 1, 10] | None = None,
        copy_to: app_commands.Range[int, 1, 10] | None = None,
    ):
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (interaction.user.id,),
            ) as cursor:
                row = await cursor.fetchone()

            if not row or not row[0]:
                await interaction.response.send_message("❌ Party data not found.", ephemeral=True)
                return

            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            standard_parties = parties_list[:10]

            if not standard_parties:
                await interaction.response.send_message("❌ No standard party slots found.", ephemeral=True)
                return

            unlocked_slots = [
                slot_index
                for slot_index, party in enumerate(standard_parties, start=1)
                if isinstance(party, dict) and party.get("is_unlocked", False)
            ]
            slot_party_map = {
                slot_index: party
                for slot_index, party in enumerate(standard_parties, start=1)
                if isinstance(party, dict) and slot_index in unlocked_slots
            }

            if len(unlocked_slots) < 2:
                await interaction.response.send_message(
                    "❌ You need at least two unlocked party slots to use copy-party.",
                    ephemeral=True,
                )
                return

            if copy_from is not None and copy_from not in unlocked_slots:
                await interaction.response.send_message(
                    f"❌ Party slot {copy_from} is locked or not a legal standard slot.",
                    ephemeral=True,
                )
                return

            if copy_to is not None and copy_to not in unlocked_slots:
                await interaction.response.send_message(
                    f"❌ Party slot {copy_to} is locked or not a legal standard slot.",
                    ephemeral=True,
                )
                return

            if copy_from is not None and copy_to is not None and copy_from == copy_to:
                await interaction.response.send_message(
                    "❌ Source and target cannot be the same slot.",
                    ephemeral=True,
                )
                return

            slot_options = [
                _build_copy_party_slot_option(slot_index, slot_party_map[slot_index])
                for slot_index in unlocked_slots
                if slot_index in slot_party_map
            ]

            view = CopyPartySelectionView(
                user_id=interaction.user.id,
                slot_options=slot_options,
                slot_party_map=slot_party_map,
                copy_from_slot=copy_from,
                copy_to_slot=copy_to,
                hardened_from=copy_from is not None,
                hardened_to=copy_to is not None,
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

    # ---------- HELPER METHODS ----------
    
    async def _find_active_party_slot(self, user_id: int) -> int | None:
        """
        Find the active party slot for a user.
        Returns the slot number (1-10) if found, None otherwise.
        """
        conn = await get_async_connection()
        
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                return None
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            # Only standard party slots (1-10) can be selected as active.
            for idx, party in enumerate(parties_list[:10], 1):
                if party.get("is_active", False):
                    return idx
            
            return None
        
        except (json.JSONDecodeError, IndexError, TypeError):
            return None
        finally:
            await conn.close()

    async def _check_slot_unlocked(self, user_id: int, slot: int) -> bool:
        """
        Check if a party slot is unlocked for a user.
        Returns True if unlocked, False if locked or invalid.
        """
        # Validate slot number
        if slot < 1 or slot > 10:
            return False
        
        conn = await get_async_connection()
        
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (user_id,)
            ) as cursor:
                row = await cursor.fetchone()
            
            if not row or not row[0]:
                return False
            
            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            
            if slot < 1 or slot > len(parties_list):
                return False
            
            party = parties_list[slot - 1]
            return party.get("is_unlocked", False)
        
        except (json.JSONDecodeError, IndexError, TypeError):
            return False
        finally:
            await conn.close()

    async def _copy_party_slot(self, *, user_id: int, source_slot: int, target_slot: int) -> tuple[bool, str]:
        """Copy one legal standard party slot into another for a user."""
        if source_slot == target_slot:
            return False, "❌ Source and target cannot be the same slot."

        if source_slot < 1 or source_slot > 10:
            return False, "❌ Source slot must be a standard slot between 1 and 10."

        if target_slot < 1 or target_slot > GAUNTLET_SLOT:
            return False, f"❌ Target slot must be between 1 and {GAUNTLET_SLOT}."

        conn = await get_async_connection()
        try:
            async with conn.execute(
                "SELECT gacha_parties FROM players WHERE player_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()

            if not row or not row[0]:
                return False, "❌ Party data not found."

            parties_data = json.loads(row[0])
            parties_list = parties_data.get("parties", [])
            if len(parties_list) < 10:
                return False, "❌ Standard party data is incomplete."

            while len(parties_list) < target_slot:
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

            source_party = parties_list[source_slot - 1]
            target_party = parties_list[target_slot - 1]

            if not source_party.get("is_unlocked", False):
                return False, f"❌ Party slot {source_slot} is locked."

            if target_slot != GAUNTLET_SLOT and not target_party.get("is_unlocked", False):
                return False, f"❌ Party slot {target_slot} is locked."

            if target_slot == GAUNTLET_SLOT:
                gauntlet_format = get_current_gauntlet_format()
                required_type = resolve_gauntlet_party_type_for_format(gauntlet_format)
                source_type = str(source_party.get("type") or "").strip()
                if source_type != required_type:
                    return (
                        False,
                        "❌ Source party type is incompatible with the active gauntlet format "
                        f"({gauntlet_format}). Required party type: {required_type}.",
                    )

            copied_party = copy.deepcopy(source_party)
            copied_party["slot"] = target_slot
            copied_party["is_unlocked"] = target_party.get("is_unlocked", False)
            copied_party["is_active"] = target_party.get("is_active", False)

            if target_slot == GAUNTLET_SLOT:
                copied_party["name"] = "Gauntlet Party"
                copied_party["is_unlocked"] = True
                copied_party["is_active"] = False

            parties_list[target_slot - 1] = copied_party
            parties_data["parties"] = parties_list

            await conn.execute(
                "UPDATE players SET gacha_parties = ? WHERE player_id = ?",
                (json.dumps(parties_data, indent=2), user_id),
            )
            await conn.commit()

            return True, f"✅ Copied party from slot {source_slot} to slot {target_slot}."
        except (json.JSONDecodeError, TypeError):
            return False, "❌ Failed to read party data."
        except Exception as e:
            return False, f"❌ Error copying party: {e}"
        finally:
            await conn.close()

    @staticmethod
    def _resolve_party_context(slot: int, context: str) -> str:
        """Resolve specialized slot context via extension hooks."""
        return resolve_party_context(slot, context)

    async def _generate_party_display(self, user_id: int, slot: int, viewer_id: int = None, context: str = "view", starting_slot: int = None, is_viewing_other: bool = False, gauntlet_version: int | None = None):
        """
        Generate party display embeds, files, and view for a given slot.
        Returns (embeds, files, view) or (None, None, None) on error.
        
        Args:
            user_id: The user whose party to display
            viewer_id: The user viewing the party (None defaults to user_id)
            context: "view" for viewing parties, "add" for adding characters
            starting_slot: The original starting slot (for navigation order consistency)
            is_viewing_other: True if viewing someone else's party (disables navigation)
        """
        # Default viewer_id and starting_slot if not specified
        if viewer_id is None:
            viewer_id = user_id
        if starting_slot is None:
            starting_slot = slot

        context = self._resolve_party_context(slot, context)
        gauntlet_version = resolve_menu_version_for_display(slot, user_id, gauntlet_version)
            
        conn = await get_async_connection()
        
        # Get player's gacha_parties AND gacha_collection
        async with conn.execute(
            "SELECT gacha_parties, gacha_collection FROM players WHERE player_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        
        await conn.close()
        
        if not row or not row[0]:
            return None, None, None
        
        try:
            parties_data = json.loads(row[0])
            collection = json.loads(row[1]) if row[1] else {}
            parties_list = parties_data.get("parties", [])
            
            if slot < 1 or slot > len(parties_list):
                return None, None, None
            
            party = parties_list[slot - 1]
        except (json.JSONDecodeError, IndexError, TypeError):
            return None, None, None
        
        # Get party properties
        party_name = resolve_party_name(slot, party.get("name"), party.get("is_active", False))
        is_locked_slot = slot <= 10 and not party.get("is_unlocked", False)
        
        party_type_raw = party.get("type")
        
        # Build display string for party type
        if party_type_raw:
            party_type = f"{party_type_raw} Characters"
            is_12_char = party_type_raw == "12"
        else:
            party_type = "Not set"
            is_12_char = False
        
        team = party.get("team", [])
        
        # Get support bonus from party data (stored in gacha_parties JSON)
        support_bonus = party.get("support_bonus", 0)
        
        # Build display string for support bonus
        support_bonus_str = f"{support_bonus}%" if support_bonus > 0 else "0%"
        
        # Create view for party management using factory - pass viewer_id to determine if edit buttons should show
        view = create_party_view(
            context,
            user_id,
            slot,
            party_name,
            party_type_raw,
            viewer_id,
            party_cog=self,
            starting_slot=starting_slot,
            is_viewing_other=is_viewing_other,
            gauntlet_version=gauntlet_version,
            is_locked_slot=is_locked_slot,
        )
        
        # Create embeds based on party type
        embeds = []
        files = []

        if is_locked_slot:
            embed = discord.Embed(
                title="❌ Locked Party",
                color=discord.Color.greyple()
            )
            embed.add_field(name="Status", value="Progress in the `campaign` to unlock this party!", inline=False)
            embed.set_footer(text=f"Slot {slot}/10")
            embeds.append(embed)
            return embeds, files, view
        
        if is_12_char:
            # Generate TWO images: one for slots 1-6, one for slots 7-12
            team_first_half = [m for m in team if m.get("position", 0) <= 6]
            team_second_half_raw = [m for m in team if m.get("position", 0) > 6]
            team_second_half = [
                {**m, "position": m.get("position", 0) - 6}
                for m in team_second_half_raw
            ]
            
            party_image_file1 = None
            party_image_file2 = None
            
            # Always generate both images for 12-character parties (even if empty, will show background)
            try:
                party_image_file1 = await generate_party_card_image(team_first_half, collection)
            except Exception as e:
                print(f"Failed to generate first party image for slot {slot}: {e}")
            
            try:
                party_image_file2 = await generate_party_card_image(team_second_half, collection)
            except Exception as e:
                print(f"Failed to generate second party image for slot {slot}: {e}")
            
            # First embed: title, support bonus, first 6 characters
            embed1 = discord.Embed(
                title=party_name,
                color=discord.Color.magenta()
            )
            embed1.add_field(name="Support Bonus", value=support_bonus_str, inline=True)
            if party_image_file1:
                embed1.set_image(url="attachment://party_card_1.png")
            embeds.append(embed1)
            
            # Second embed: last 6 characters, footer
            embed2 = discord.Embed(
                color=discord.Color.magenta()
            )
            if party_image_file2:
                embed2.set_image(url="attachment://party_card_2.png")
            embed2.set_footer(text=format_party_footer(slot, party_type))
            embeds.append(embed2)
            
            # Prepare files for 12-character party
            if party_image_file1:
                party_image_file1.filename = "party_card_1.png"
                files.append(party_image_file1)
            if party_image_file2:
                party_image_file2.filename = "party_card_2.png"
                files.append(party_image_file2)
        elif party_type_raw:
            # 6 character party: single embed with title, type, footer
            party_image_file = None
            
            # Always generate party image (even if empty, will show background)
            try:
                party_image_file = await generate_party_card_image(team, collection)
            except Exception as e:
                print(f"Failed to generate party image for slot {slot}: {e}")
            
            embed = discord.Embed(
                title=party_name,
                color=discord.Color.magenta()
            )
            embed.add_field(name="Support Bonus", value=support_bonus_str, inline=True)
            embed.set_footer(text=format_party_footer(slot, party_type))
            if party_image_file:
                embed.set_image(url="attachment://party_card.png")
            
            embeds.append(embed)
            if party_image_file:
                files.append(party_image_file)
        else:
            # Type is not set: show simple embed without image
            embed = discord.Embed(
                title=party_name,
                color=discord.Color.greyple()
            )
            status_text = (
                "⚠️ Use `/view-party` to set a party type to add characters"
                if context in ("edit", "add")
                else "⚠️ Set a party type to add characters"
            )
            embed.add_field(name="Status", value=status_text, inline=False)
            embed.add_field(name="Support Bonus", value=support_bonus_str, inline=True)
            embed.set_footer(text=format_party_footer(slot, party_type))
            
            embeds.append(embed)

        # Gauntlet-only safety: if image generation failed (e.g., after wipe),
        # retry with explicit empty-party renders so the panel still shows card backgrounds.
        if should_attach_gauntlet_fallback(slot, bool(party_type_raw), bool(files), bool(embeds)):
            if is_12_char and len(embeds) >= 2:
                fallback1 = await generate_party_card_image([], collection)
                fallback2 = await generate_party_card_image([], collection)
                if not fallback1:
                    fallback1 = _build_local_party_fallback_file("party_card_1.png")
                if not fallback2:
                    fallback2 = _build_local_party_fallback_file("party_card_2.png")
                if fallback1:
                    fallback1.filename = "party_card_1.png"
                    embeds[0].set_image(url="attachment://party_card_1.png")
                    files.append(fallback1)
                if fallback2:
                    fallback2.filename = "party_card_2.png"
                    embeds[1].set_image(url="attachment://party_card_2.png")
                    files.append(fallback2)
            else:
                fallback = await generate_party_card_image([], collection)
                if not fallback:
                    fallback = _build_local_party_fallback_file("party_card.png")
                if fallback:
                    fallback.filename = "party_card.png"
                    embeds[0].set_image(url="attachment://party_card.png")
                    files.append(fallback)
        
        return embeds, files, view

    async def _show_party_view(self, interaction: discord.Interaction, user_id: int, slot: int, context: str = "view", starting_slot: int = None, is_viewing_other: bool = False):
        """Display the party view for a given slot.
        
        Args:
            user_id: The user whose party to display
            context: "view" for viewing parties, "add" for adding characters
            starting_slot: The original starting slot (for navigation order consistency)
            is_viewing_other: True if viewing someone else's party (disables navigation)
        """
        if starting_slot is None:
            starting_slot = slot
        
        is_ephemeral = should_use_ephemeral_party_panel(context)
        await interaction.response.defer(ephemeral=is_ephemeral)

        gauntlet_version = None
        if should_use_ephemeral_party_panel(context):
            gauntlet_version = bump_gauntlet_menu_version(user_id)
        
        viewer_id = interaction.user.id  # The person running the command
        embeds, files, view = await self._generate_party_display(
            user_id,
            slot,
            viewer_id,
            context=context,
            starting_slot=starting_slot,
            is_viewing_other=is_viewing_other,
            gauntlet_version=gauntlet_version,
        )
        
        if not embeds:
            await interaction.followup.send("Error loading party data.", ephemeral=is_ephemeral)
            return
        
        # Send embeds with files and view
        if files:
            await interaction.followup.send(embeds=embeds, files=files, view=view, ephemeral=is_ephemeral)
        else:
            await interaction.followup.send(embeds=embeds, view=view, ephemeral=is_ephemeral)

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        """
        print("👥 Party cog loaded successfully!")

async def setup(bot: commands.Bot):
    await bot.add_cog(PartyCog(bot))