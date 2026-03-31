"""
Admin Cog
Contains admin/debug commands for managing the bot
Requires administrator permissions
"""

import discord
import importlib
from discord import app_commands
from discord.ext import commands
import json
from cogs.fote import in_faction_category
from data_utils.fote_database import get_connection
from utils.logger import log_event
from utils.autocomplete import character_name_autocomplete
from utils.gacha_utils import format_star_display, clear_all_render_caches
from data_utils import fote_database as fote_db
from data_utils import gacha_database as gacha_db

from config import (
    CATEGORY_ERROR_MESSAGE,
    LEADERBOARD_CHANNEL_ID,
    FACTION_ROLES,
    FACE_CARDS,
    ACE_ITEM,
    ALL_ITEMS,
    MAX_STARS,
    STAR_POWER_PER_STAR,
    SCALING_PER_STAR,
    RARITY_EMOJI,
    STAR_EMOJI
)

class AdminCog(commands.Cog):
    """Admin and debug commands"""

    def __init__(self, bot: commands.Bot):
        # Store reference to the bot instance
        self.bot = bot

    @staticmethod
    def _iter_registered_views(client: discord.Client) -> set[discord.ui.View]:
        """Collect currently registered view instances from discord.py internal store."""
        views: set[discord.ui.View] = set()
        connection = getattr(client, "_connection", None)
        view_store = getattr(connection, "_view_store", None)
        if view_store is None:
            return views

        mapped_views = getattr(view_store, "_views", None)
        if isinstance(mapped_views, dict):
            for value in mapped_views.values():
                view_obj = None
                if isinstance(value, tuple) and value:
                    if isinstance(value[0], discord.ui.View):
                        view_obj = value[0]
                    elif hasattr(value[0], "view"):
                        view_obj = getattr(value[0], "view", None)
                elif hasattr(value, "view"):
                    view_obj = getattr(value, "view", None)
                elif isinstance(value, discord.ui.View):
                    view_obj = value

                if isinstance(view_obj, discord.ui.View):
                    views.add(view_obj)

        synced_views = getattr(view_store, "_synced_message_views", None)
        if isinstance(synced_views, dict):
            for view_obj in synced_views.values():
                if isinstance(view_obj, discord.ui.View):
                    views.add(view_obj)

        return views

    @staticmethod
    def _view_belongs_to_user(view: discord.ui.View, user_id: int) -> bool:
        """Best-effort ownership check across known view owner fields."""
        owner_attr_names = (
            "user_id",
            "viewer_id",
            "target_user_id",
            "challenger_user_id",
            "challengee_user_id",
        )
        for attr_name in owner_attr_names:
            value = getattr(view, attr_name, None)
            if isinstance(value, int) and value == user_id:
                return True
            if isinstance(value, str) and value.isdigit() and int(value) == user_id:
                return True

        user_obj = getattr(view, "user", None)
        if getattr(user_obj, "id", None) == user_id:
            return True

        battle_user = getattr(view, "battle_user", None)
        if getattr(battle_user, "id", None) == user_id:
            return True

        return False

    # ===================== INJECT-STARDUST =====================

    @app_commands.command(name="inject-stardust", description="[ADMIN] Add or remove Stardust from a user")
    @app_commands.describe(
        user="The user to modify",
        action="Add or remove Stardust",
        amount="Amount of Stardust"
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.checks.has_permissions(administrator=True)
    async def inject_stardust(self, interaction: discord.Interaction, user: discord.Member, action: app_commands.Choice[str], amount: int):
        """
        Add or remove stardust from a user's balance
        Admin only - for testing and rewards
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        if amount <= 0:
            await interaction.response.send_message(
                "❌ Amount must be positive!",
                ephemeral=True
            )
            return
        
        if action.value == "add":
            await fote_db.add_stardust(str(user.id), amount)
            verb = "Added"
        else:
            success = await fote_db.remove_stardust(str(user.id), amount)
            if not success:
                await interaction.response.send_message(
                    f"⚠️ {user.mention} only has insufficient Stardust.",
                    ephemeral=True
                )
                return
            verb = "Removed"
                
        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🛠️ Stardust Inject",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}\n"
                f"**Action:** {verb}\n"
                f"**Amount:** {amount:,} Stardust"
            ),
            color=discord.Color.purple()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=(
                    f"{verb} **{amount:,} Stardust** for {user.mention}.\n"
                ),
                color=discord.Color.purple()
            )
        )

    # ===================== EDIT-COLLECTION =====================

    @app_commands.command(name="edit-collection", description="[ADMIN] Add or remove a character from a user's collection")
    @app_commands.describe(
        user="The user to modify",
        action="Add or remove character",
        character_name="Name of the character from gacha.db",
        stars="When adding: initial star count (1-25)"
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.autocomplete(character_name=character_name_autocomplete)
    @app_commands.checks.has_permissions(administrator=True)
    async def edit_collection(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        action: app_commands.Choice[str],
        character_name: str,
        stars: int | None = None
    ):
        """
        Add or remove a character from a user's gacha collection
        Admin only
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        # Defer response as this requires database queries
        await interaction.response.defer(ephemeral=True)
        
        # Get character from gacha.db by name
        character = await gacha_db.get_character_by_name(character_name)
        
        if not character:
            await interaction.followup.send(
                f"❌ Character **{character_name}** not found in gacha database.",
                ephemeral=True
            )
            return
        
        character_id = character['id']
        char_display = f"{RARITY_EMOJI[character['rarity']]}**{character['name']}**"
        
        if action.value == "add":
            await fote_db.add_to_collection(str(user.id), character_id)
            # If stars specified, override star power and derived fields
            if stars is not None:
                desired_stars = max(1, min(int(stars), MAX_STARS))
                desired_star_power = desired_stars * STAR_POWER_PER_STAR
                # Calculate moveslots: base (type_count + 1) + bonuses at 10 and 25 stars
                types = await gacha_db.get_character_types(character_id)
                type_count = len(types) if types else 1
                moveslots = type_count + 1 + (1 if desired_stars >= 15 else 0) + (1 if desired_stars >= 25 else 0)
                # Scaling points = base value + bonus from stars
                base_scaling = character['scaling_points']
                total_scaling = base_scaling + round(desired_stars * SCALING_PER_STAR, 2)
                await fote_db.update_character_stats(
                    str(user.id),
                    character_id,
                    {
                        'star_power': desired_star_power,
                        'stars': desired_stars,
                        'scaling_points': total_scaling,
                        'moveslots': moveslots,
                        'has_item_slot': 1 if desired_stars >= 5 else 0
                    }
                )
            verb = "Added"
        else:
            success = await fote_db.remove_from_inventory(str(user.id), character_id)
            if not success:
                await interaction.followup.send(
                    f"⚠️ {user.mention} doesn't have **{character['name']}** in their collection.",
                    ephemeral=True
                )
                return
            verb = "Removed"
        
        # -------- LOG EVENT --------
        log_desc_lines = [
            f"**Admin:** {interaction.user.mention}",
            f"**Player:** {user.mention}",
            f"**Action:** {verb}",
            f"**Character:** {character['name']}"
        ]
        if action.value == "add" and stars is not None:
            log_desc_lines.append(f"**Stars:** {max(1, min(int(stars), MAX_STARS))}")
        await log_event(
            interaction.client,
            title="🗂️ Collection Edit",
            description="\n".join(log_desc_lines),
            color=discord.Color.red()
        )

        # Build confirmation message
        if action.value == "add" and stars is not None:
            final_stars = max(1, min(int(stars), MAX_STARS))
            star_power = final_stars * STAR_POWER_PER_STAR
            star_emoji_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
            char_display = f"{RARITY_EMOJI[character['rarity']]}**{character['name']}** {star_emoji_display}"
        
        await interaction.followup.send(
            f"✅ {verb} {char_display} from {user.mention}'s collection"
        )

    # ===================== DELETE-COLLECTION =====================

    @app_commands.command(name="delete-collection", description="[ADMIN] Delete all characters from a user's collection")
    @app_commands.describe(user="The user whose collection to delete")
    @app_commands.checks.has_permissions(administrator=True)
    async def delete_collection(self, interaction: discord.Interaction, user: discord.Member):
        """
        Completely wipe a user's gacha collection
        Admin only - use with caution!
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        # Get current inventory count
        inventory = await fote_db.get_user_inventory(str(user.id))
        count = len(inventory)
        
        if count == 0:
            await interaction.response.send_message(
                f"ℹ️ {user.mention}'s collection is already empty.",
                ephemeral=True
            )
            return
        
        # Wipe collection
        await fote_db.wipe_user_inventory(str(user.id))
        
        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🗑️ Delete Collection",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}\n"
                f"**Removed:** {count} character(s)"
            ),
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            f"🗑️ Deleted **{count}** character(s) from {user.mention}'s collection!"
        )

    # ===================== MAX-COLLECTION =====================

    @app_commands.command(name="max-collection", description="[ADMIN] Add every character to a user's collection")
    @app_commands.describe(user="The user to give all characters to")
    @app_commands.checks.has_permissions(administrator=True)
    async def max_collection(self, interaction: discord.Interaction, user: discord.Member):
        """
        Add all characters from gacha.db to a user's collection
        Admin only - for testing
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        # Defer response as this may take a moment
        await interaction.response.defer(ephemeral=True)
        
        # Get all characters from gacha.db
        all_characters = await gacha_db.get_all_characters()
        
        if not all_characters:
            await interaction.followup.send(
                "❌ No characters found in gacha database.",
                ephemeral=True
            )
            return
        
        # Add each character to the user's collection at max star power
        for character in all_characters:
            char_id = character['id']
            await fote_db.add_to_collection(str(user.id), char_id)
            # Force max stars and derived fields
            # Calculate moveslots: base (type_count + 1) + bonuses at 10 and 25 stars
            types = await gacha_db.get_character_types(char_id)
            type_count = len(types) if types else 1
            moveslots = type_count + 1 + 1 + 1  # +1 at 15 stars, +1 at 25 stars (at MAX_STARS)
            # Scaling points = base value + bonus from stars
            base_scaling = character['scaling_points']
            total_scaling = base_scaling + round(MAX_STARS * SCALING_PER_STAR, 2)
            await fote_db.update_character_stats(
                str(user.id),
                char_id,
                {
                    'star_power': MAX_STARS * STAR_POWER_PER_STAR,
                    'stars': MAX_STARS,
                    'scaling_points': total_scaling,
                    'moveslots': moveslots,
                    'has_item_slot': 1
                }
            )
        
        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🏆 Max Collection",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}\n"
                f"**Characters:** {len(all_characters)} (all at max stars)"
            ),
            color=discord.Color.red()
        )

        await interaction.followup.send(
            f"✅ Maxed **{user.mention}'s** collection!"
        )

    # ===================== EDIT-PITY =====================

    @app_commands.command(name="edit-pity", description="[ADMIN] Set a user's pity meter")
    @app_commands.describe(
        user="The user to edit pity for",
        amount="The pity meter value (must be positive)"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def edit_pity(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        amount: int
    ):
        """
        Set a user's pity meter to a specific value
        Admin only - pity meter is positive integer
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        if amount < 0:
            await interaction.response.send_message(
                "❌ Amount must be positive!",
                ephemeral=True
            )
            return
        
        # Set the pity meter
        await fote_db.set_pity_meter(str(user.id), amount)
        
        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🎯 Edit Pity",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}\n"
                f"**Meter:** {amount}"
            ),
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"✅ Set {user.mention}'s pity meter to **{amount}**.",
                color=discord.Color.purple()
            ),
            ephemeral=True
        )

    # ===================== RESTORE-FREEBIE =====================

    @app_commands.command(name="restore-freebie", description="[ADMIN] Restore a user's daily freebie")
    @app_commands.describe(user="The user to restore freebie for")
    @app_commands.checks.has_permissions(administrator=True)
    async def restore_freebie(self, interaction: discord.Interaction, user: discord.Member):
        """
        Restore a user's daily freebie
        Admin only - sets their freebie to 1 (available)
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        
        # Restore the freebie
        success = await fote_db.initialize_user_freebie(str(user.id))
        
        if not success:
            await interaction.response.send_message(
                f"❌ {user.mention} is not registered in the database. They need to use a command first to create their account.",
                ephemeral=True
            )
            return

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🎁 Restore Freebie",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}"
            ),
            color=discord.Color.purple()
        )

        await interaction.response.send_message(
            f"✅ Restored {user.mention}'s daily freebie!",
            ephemeral=True
        )

    # ===================== FORCE-EXIT =====================

    @app_commands.command(name="force-exit", description="[ADMIN] Force-close all active menus for a player")
    @app_commands.describe(user="The user to force-exit from active menus")
    @app_commands.checks.has_permissions(administrator=True)
    async def force_exit(self, interaction: discord.Interaction, user: discord.Member):
        """Force-stop all active views and clear menu locks for a user."""
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        # Pull the live tracker from cogs.fote so this still works after cog reloads.
        fote_module = importlib.import_module("cogs.fote")
        active_menus = getattr(fote_module, "_active_menus", {})
        close_menu_fn = getattr(fote_module, "close_menu", None)

        closed_menu_names: list[str] = []
        if isinstance(active_menus, dict) and callable(close_menu_fn):
            for command_name in list(active_menus.keys()):
                tracked_users = active_menus.get(command_name, set())
                had_int_id = user.id in tracked_users
                had_str_id = str(user.id) in tracked_users

                if had_int_id:
                    close_menu_fn(command_name, user.id)
                if had_str_id:
                    close_menu_fn(command_name, str(user.id))

                if had_int_id or had_str_id:
                    closed_menu_names.append(command_name)

        stopped_views = 0
        for view in self._iter_registered_views(interaction.client):
            if not self._view_belongs_to_user(view, user.id):
                continue
            try:
                view.stop()
                stopped_views += 1
            except Exception:
                pass

        closed_count = len(closed_menu_names)

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="Force Exit",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {user.mention}"
            ),
            color=discord.Color.red()
        )

        if closed_count == 0 and stopped_views == 0:
            await interaction.followup.send(
                f"❌ Nothing active was found for {user.mention}.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"✅ Force-exit complete for {user.mention}.",
            ephemeral=True,
        )

    # ===================== CLEAR-CACHE =====================

    @app_commands.command(name="clear-cache", description="[ADMIN] Clear gacha image caches")
    @app_commands.checks.has_permissions(administrator=True)
    async def clear_cache(self, interaction: discord.Interaction):
        """Clear all in-memory render caches used for gacha images."""
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        clear_all_render_caches()

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🧹 Cache Clear",
            description=(
                f"**Admin:** {interaction.user.mention}"
            ),
            color=discord.Color.purple()
        )

        await interaction.response.send_message(
            "✅ Cleared gacha image caches.",
            ephemeral=True
        )

    # ===================== INJECT =====================

    @app_commands.command(name="inject", description="[ADMIN] Add or remove PPts")
    @app_commands.choices(action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.checks.has_permissions(administrator=True)
    async def inject(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        action: app_commands.Choice[str],
        amount: int
    ):
        """Add or remove private points from a player (admin only)"""        # Admin permission enforced by decorator

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        # -------- AMOUNT CHECK --------
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "add" else -amount
        verb = "Added" if action.value == "add" else "Removed"

        conn = get_connection()
        cursor = conn.cursor()

        # -------- PLAYER EXISTS CHECK --------
        cursor.execute(
            "SELECT 1 FROM players WHERE player_id = ?",
            (member.id,)
        )
        exists = cursor.fetchone()

        if not exists:
            conn.close()
            await interaction.response.send_message(
                "That player is **not in any faction**.",
                ephemeral=True
            )
            return

        # -------- UPDATE POINTS --------
        cursor.execute(
            "UPDATE players SET private_points = private_points + ? WHERE player_id = ?",
            (sign, member.id)
        )

        conn.commit()
        conn.close()

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🛠️ PPts Inject",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {member.mention}\n"
                f"**Action:** {verb}\n"
                f"**Amount:** {amount:,} PPts"
            ),
            color=discord.Color.purple()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{amount:,} PPts** for {member.mention}.",
                color=discord.Color.purple()
            )
        )

    # ===================== ALLOCATE =====================

    @app_commands.command(name="allocate", description="[ADMIN] Add or remove FPts")
    @app_commands.choices(
        faction=[app_commands.Choice(name=k, value=k) for k in FACTION_ROLES],
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ]
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def allocate(
        self,
        interaction: discord.Interaction,
        faction: app_commands.Choice[str],
        action: app_commands.Choice[str],
        amount: int
    ):
        """Add or remove faction points (admin only)"""


        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        # -------- AMOUNT CHECK --------
        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be positive.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "add" else -amount
        verb = "Added" if action.value == "add" else "Removed"

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "UPDATE factions SET faction_points = faction_points + ? WHERE faction_name = ?",
            (sign, faction.value)
        )

        conn.commit()
        conn.close()

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🏦 FPts Allocation",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Faction:** **{faction.value}**\n"
                f"**Action:** {verb}\n"
                f"**Amount:** {amount:,} FPts"
            ),
            color=discord.Color.teal()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{amount:,} FPts** for **{faction.value}**.",
                color=discord.Color.teal()
            )
        )

    # ===================== DEBUG =====================

    @app_commands.command(
        name="debug",
        description="[ADMIN] Add or remove cards/items"
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ],
        item=[app_commands.Choice(name=i, value=i) for i in ALL_ITEMS]
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def debug(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        action: app_commands.Choice[str],
        item: app_commands.Choice[str]
    ):
        """Add or remove items/cards from a player (admin only)"""


        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction, items, ace_cards, face_card, has_face_card
            FROM players
            WHERE player_id = ?
        """, (member.id,))
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "Player not found in database.",
                ephemeral=True
            )
            return

        faction, items_json, ace_cards, face_card, has_face_card = row
        items = json.loads(items_json) if items_json else {}

        faction_delta = 0

        # ===================== ACE CARD =====================
        if item.value == ACE_ITEM:
            if action.value == "add":
                ace_cards += 1
            else:
                ace_cards = max(0, ace_cards - 1)

        # ===================== FACE CARD =====================
        elif item.value in FACE_CARDS:
            if action.value == "add":
                if has_face_card == 0:
                    has_face_card = 1
                    faction_delta = 1
                face_card = item.value
            else:
                if has_face_card == 1:
                    has_face_card = 0
                    faction_delta = -1
                face_card = None

        # ===================== NORMAL ITEMS =====================
        else:
            current_qty = items.get(item.value, 0)

            if action.value == "add":
                items[item.value] = current_qty + 1
            else:
                if current_qty <= 1:
                    items.pop(item.value, None)
                else:
                    items[item.value] = current_qty - 1

        # -------- UPDATE PLAYER --------
        cursor.execute("""
            UPDATE players
            SET items = ?, ace_cards = ?, face_card = ?, has_face_card = ?
            WHERE player_id = ?
        """, (
            json.dumps(items),
            ace_cards,
            face_card,
            has_face_card,
            member.id
        ))

        # -------- UPDATE FACTION FACE CARD COUNT --------
        if faction_delta != 0:
            cursor.execute("""
                UPDATE factions
                SET face_card_count = face_card_count + ?
                WHERE faction_name = ?
            """, (faction_delta, faction))

        conn.commit()
        conn.close()

        verb = "Added" if action.value == "add" else "Removed"

        # -------- LOG EVENT --------
        await log_event(
            interaction.client,
            title="🧪 Debug Action",
            description=(
                f"**Admin:** {interaction.user.mention}\n"
                f"**Player:** {member.mention}\n"
                f"**Action:** {verb}\n"
                f"**Item:** {item.value}"
            ),
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{item.value}** for {member.mention}.",
                color=discord.Color.red()
            ),
            ephemeral=True
        )

    # ===================== KICK =====================

    @app_commands.command(
        name="kick",
        description="[ADMIN] Remove a player from their faction (member or user ID)"
    )
    @app_commands.describe(
        member="Kick a current server member",
        user_id="Kick by Discord user ID (use if user already left)"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def kick(
        self,
        interaction: discord.Interaction,
        member: discord.Member | None = None,
        user_id: str | None = None
    ):
        """Kick a player from their faction (admin only)"""


        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        # -------- INPUT VALIDATION --------
        if member is None and user_id is None:
            await interaction.response.send_message(
                "You must provide **either a member or a user ID**.",
                ephemeral=True
            )
            return

        if member is not None and user_id is not None:
            await interaction.response.send_message(
                "Provide **only one**: member **or** user ID, not both.",
                ephemeral=True
            )
            return

        # -------- RESOLVE TARGET ID --------
        if member:
            target_id = member.id
            target_label = member.mention
        else:
            if not user_id.isdigit():
                await interaction.response.send_message(
                    "Discord user ID must contain **only numbers**.",
                    ephemeral=True
                )
                return

            target_id = int(user_id)
            target_label = f"`{user_id}`"

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT faction FROM players WHERE player_id = ?",
            (target_id,)
        )
        row = cursor.fetchone()

        if not row:
            conn.close()
            await interaction.response.send_message(
                "That player is not in any faction.",
                ephemeral=True
            )
            return

        faction = row[0]

        # -------- DELETE PLAYER --------
        cursor.execute(
            "DELETE FROM players WHERE player_id = ?",
            (target_id,)
        )

        cursor.execute("""
            UPDATE factions
            SET member_count = member_count - 1
            WHERE faction_name = ?
        """, (faction,))

        conn.commit()
        conn.close()

        # -------- REMOVE ROLE IF MEMBER EXISTS --------
        if member:
            role_id = FACTION_ROLES.get(faction)
            if role_id:
                role = interaction.guild.get_role(role_id)
                if role:
                    await member.remove_roles(role)

        # -------- RESPONSE --------
        embed = discord.Embed(
            description=f"{target_label} was kicked from **{faction}**.",
            color=discord.Color.red()
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    # ===================== MONTHLY =====================

    @app_commands.command(
        name="monthly",
        description="[ADMIN] Distribute monthly income to all factions"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def monthly(self, interaction: discord.Interaction):
        """Distribute monthly income to all players (admin only)"""


        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction_name, faction_points, income_multiplier
            FROM factions
        """)
        factions = cursor.fetchall()

        embed = discord.Embed(
            title="📅 Monthly Income Distributed",
            color=discord.Color.gold()
        )

        for faction_name, fpts, faction_multiplier in factions:

            base_income = fpts * 100
            faction_multiplier = faction_multiplier if faction_multiplier else 1

            # -------- FETCH PLAYERS --------
            cursor.execute("""
                SELECT player_id, has_face_card
                FROM players
                WHERE faction = ?
            """, (faction_name,))
            players = cursor.fetchall()

            normal_count = 0
            face_count = 0

            for player_id, has_face_card in players:

                if has_face_card:
                    face_count += 1
                    personal_multiplier = 1.5
                else:
                    normal_count += 1
                    personal_multiplier = 1

                final_income = int(
                    base_income * faction_multiplier * personal_multiplier
                )

                cursor.execute("""
                    UPDATE players
                    SET private_points = private_points + ?
                    WHERE player_id = ?
                """, (final_income, player_id))

            # -------- CALCULATE DISPLAY VALUES --------
            normal_income = int(base_income * faction_multiplier)
            face_income = int(base_income * faction_multiplier * 1.5)

            lines = []

            if normal_count > 0:
                lines.append(
                    f"• **{normal_count} members** received **{normal_income:,} PPts**"
                )

            if face_count > 0:
                lines.append(
                    f"• **{face_count} face-card holders** received **{face_income:,} PPts**"
                )

            if faction_multiplier != 1:
                lines.append(
                    f"• Faction bonus applied: **{faction_multiplier}×**"
                )

            embed.add_field(
                name=faction_name,
                value="\n".join(lines),
                inline=False
            )

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            embed=embed
        )
        
    # ===================== EMBED =====================

    @app_commands.command(
        name="embed",
        description="[ADMIN] Send a custom embed message"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def embed_cmd(
        self,
        interaction: discord.Interaction,
        message: str
    ):
        """Send a custom embed message (admin only)"""


        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        embed = discord.Embed(
            description=message,
            color=discord.Color.blurple()
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=False
        )

    # ===================== CAP =====================

    @app_commands.command(name="cap", description="[ADMIN] Increase or decrease faction member cap")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Increase", value="increase"),
            app_commands.Choice(name="Decrease", value="decrease"),
        ],
        faction=[app_commands.Choice(name=k, value=k) for k in FACTION_ROLES.keys()]
    )
    
    @app_commands.checks.has_permissions(administrator=True)
    async def cap(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        faction: app_commands.Choice[str],
        amount: int
    ):
        """Change the member cap for a faction (admin only)"""

        # -------- CATEGORY CHECK --------
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return

        if amount <= 0:
            await interaction.response.send_message(
                "Amount must be a positive number.",
                ephemeral=True
            )
            return

        sign = amount if action.value == "increase" else -amount

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE factions
            SET member_cap = MAX(member_cap + ?, 0)
            WHERE faction_name = ?
        """, (sign, faction.value))

        conn.commit()
        conn.close()

        verb = "Increased" if action.value == "increase" else "Decreased"

        await interaction.response.send_message(
            embed=discord.Embed(
                description=f"{verb} **{faction.value}** cap by **{amount}**.",
                color=discord.Color.teal()
            ),
            ephemeral=True
        )

    # ===================== LEADERBOARD =====================

    @app_commands.command(
        name="leaderboard",
        description="[ADMIN] Show faction rankings by FPts"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def leaderboard(self, interaction: discord.Interaction):
        """Show the faction leaderboard (admin only)"""

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != LEADERBOARD_CHANNEL_ID:
            await interaction.response.send_message(
                "This command can only be used in the **leaderboard channel**.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT faction_name, faction_points
            FROM factions
            ORDER BY faction_points DESC
        """)
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            await interaction.response.send_message(
                "No faction data available.",
                ephemeral=True
            )
            return

        # -------- BUILD TABLE --------
        lines = []
        lines.append("+---+--------------+-----------+\n")
        lines.append("| # | Faction      | FPts      |\n")
        lines.append("+---+--------------+-----------+\n")

        for idx, (name, fpts) in enumerate(rows, start=1):
            lines.append(
                f"| {idx:<1} | {name:<12} | {fpts:<9,} |\n"
            )
            lines.append("+---+--------------+-----------+\n")

        table = "".join(lines)

        embed = discord.Embed(
            title="🏆 Faction Leaderboard",
            description=f"```prolog\n{table}```",
            color=discord.Color.gold()
        )

        await interaction.response.send_message(embed=embed)

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        """
        print("🔧 Admin cog loaded successfully!")

async def setup(bot: commands.Bot):
    """
    Load the AdminCog into the bot
    
    Args:
        bot: The bot instance
    """
    await bot.add_cog(AdminCog(bot))