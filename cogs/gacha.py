"""
Gacha Cog
Contains all gacha-related commands and features
Features: character rolls, inventory management, banner system
"""
import discord
from discord import app_commands
from discord.ext import commands, tasks
import random
import json
from typing import Optional
from datetime import datetime, timezone
from utils.logger import log_event
from cogs.fote import in_faction_category, ensure_not_faction_chat_channel
from data_utils import gacha_database as gacha_db
from data_utils import fote_database as fote_db
from utils import autocomplete
from utils.gacha_utils import format_star_display, construct_stat_table

from config import (
    CATEGORY_ERROR_MESSAGE,
    FACTION_ICONS,
    PULL_RATES,
    SPIN_COST,
    MULTI_SPIN_COST,
    RARITY_EMOJI,
    RARITY_EMOJI_IMAGE,
    STAR_EMOJI,
    STAR_EMOJI_IMAGE,
    RARITY_COLORS,
    STAR_POWER_PER_STAR,
    MAX_STARS,
    STARDUST_REFUND,
    SCALING_PER_STAR,
    BOOSTER_ROLE_ID,
    BOOSTER_CHARACTERS,
)

class GachaCog(commands.Cog):
    """Gacha system commands"""

    def __init__(self, bot: commands.Bot):
        # Store reference to the bot instance
        self.bot = bot
        # Start the hourly freebie reset task
        self.reset_freebies_hourly.start()

    # ----- BACKGROUND TASKS -----

    @tasks.loop(hours=1)
    async def reset_freebies_hourly(self):
        """Check hourly if it's midnight UTC, and reset freebies if so"""
        now_utc = datetime.now(timezone.utc)
        
        # If it's midnight UTC (00:00), reset all freebies
        if now_utc.hour == 0:
            await self._reset_daily_freebies(now_utc)
            await self._reconcile_daily_faction_gacha_stats(now_utc)

    async def _reset_daily_freebies(self, now_utc: datetime):
        """Reset all freebies and log the daily reset event."""
        await fote_db.reset_all_freebies()
        print("✅ Daily freebies reset at midnight UTC")

        await log_event(
            bot=self.bot,
            title="Daily Freebie Reset",
            description="All user freebies have been reset.",
            color=discord.Color.green(),
            fields=[
                {"name": "Reset Time", "value": f"<t:{int(now_utc.timestamp())}:F>", "inline": False}
            ]
        )

    async def _reconcile_daily_faction_gacha_stats(self, now_utc: datetime):
        """Reconcile faction gacha stats from player aggregates and log the event."""
        reconciliation = await fote_db.reconcile_all_faction_gacha_stats()
        print(
            "✅ Daily faction gacha stats reconciliation completed "
            f"({reconciliation.get('factions_updated', 0)} factions, "
            f"{reconciliation.get('players_processed', 0)} players)"
        )

    @reset_freebies_hourly.before_loop
    async def before_reset_freebies(self):
        """Wait until bot is ready before starting the task"""
        await self.bot.wait_until_ready()

    async def cog_unload(self):
        """Cancel the task when the cog is unloaded"""
        self.reset_freebies_hourly.cancel()

    # ===================== SPIN =====================

    @app_commands.command(name="spin", description="Perform a single gacha pull")
    @app_commands.describe(banner="Which banner to roll on")
    @app_commands.autocomplete(banner=autocomplete.banner_autocomplete)
    async def spin(self, interaction: discord.Interaction, banner: str):
        """
        Perform a single gacha spin
        Uses stardust or private_points from fote.db (stardust priority)
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        user_id = str(interaction.user.id)
        roll_count = 1
        total_cost = SPIN_COST * roll_count
        
        # Check both currencies
        stardust = await fote_db.get_stardust(user_id)
        private_points = await fote_db.get_private_points(user_id)
        
        # Determine which currency to use
        use_stardust = stardust >= total_cost
        use_private_points = private_points >= total_cost
        
        if not use_stardust and not use_private_points:
            await interaction.response.send_message(
                f"❌ Not enough currency!\n"
                f"You have **{stardust}** Stardust and **{private_points}** PPts.\n"
                f"You need **{total_cost}** of either currency.",
                ephemeral=True
            )
            return
        
        # Deduct currency (priority: stardust > private_points)
        if use_stardust:
            success = await fote_db.remove_stardust(user_id, total_cost)
            currency_used = "Stardust"
        else:
            success = await fote_db.remove_private_points(user_id, total_cost)
            currency_used = "PPts"
        
        if not success:
            await interaction.response.send_message(
                "❌ Failed to deduct currency. Please try again.",
                ephemeral=True
            )
            return
        
        # Get banner ID from banner name
        banners = await gacha_db.get_active_banners()
        selected_banner = next((b for b in banners if b['name'].lower() == banner.lower()), None)
        
        if not selected_banner:
            await interaction.response.send_message(
                f"❌ Banner '{banner}' not found! Use `/banners` to see available banners.",
                ephemeral=True
            )
            return
        
        banner_id = selected_banner['id']
        
        # Check if pity is ready before rolling
        pity_char_id = await fote_db.get_pity_character(user_id)
        pity_cost = await fote_db.get_pity_character_cost(user_id)
        current_pity = await fote_db.get_pity_meter(user_id)
        pity_ready = (pity_char_id is not None and 
                     pity_cost is not None and 
                     current_pity >= pity_cost)
        
        # Perform the roll
        pity_claimed = False
        refund_amount = 0
        pre_char_data = None
        if pity_ready:
            pre_char_data = await fote_db.get_character_data(user_id, pity_char_id)
            max_power = MAX_STARS * STAR_POWER_PER_STAR
            is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
            character = await self._claim_pity(user_id, banner_id, pity_char_id, pity_cost, is_maxed)
            if is_maxed:
                refund_amount = STARDUST_REFUND
            pity_claimed = True
        else:
            character = await self._perform_roll(banner_id)
            if character:
                pre_char_data = await fote_db.get_character_data(user_id, character['id'])
                max_power = MAX_STARS * STAR_POWER_PER_STAR
                is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
                if is_maxed:
                    await fote_db.add_stardust(user_id, STARDUST_REFUND)
                    refund_amount = STARDUST_REFUND
                else:
                    await fote_db.add_to_collection(user_id, character['id'], banner_id)
        
        if not character:
            await interaction.response.send_message(
                "❌ Roll failed! Please contact an admin.",
                ephemeral=True
            )
            return
        
        # Update stats
        await fote_db.update_gacha_stats(user_id, 1, pity_drops=1 if pity_claimed else 0)


        # Build star display from the updated collection entry
        char_data = await fote_db.get_character_data(user_id, character['id'])
        
        # Get star_power, ensuring it's an integer
        if char_data and 'star_power' in char_data:
            star_power = int(char_data['star_power'])
        elif refund_amount:
            star_power = MAX_STARS * STAR_POWER_PER_STAR
        else:
            star_power = 0
        
        star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
        # Calculate scaling points delta based on stars earned
        old_stars = int(pre_char_data.get('stars', 0)) if pre_char_data else 0
        new_stars = int(char_data.get('stars', 0)) if char_data else 0
        stars_earned = new_stars - old_stars
        scaling_gained = stars_earned * SCALING_PER_STAR
        
        
        # Merge user's collection stats into character for display
        if char_data:
            character = {**character, **char_data}
        # Attach scaling gain so the stats table can show it
        if scaling_gained > 0:
            character['scaling_points_gained'] = scaling_gained
        
        # Calculate star count and combine with emoji display
        star_count = star_power // STAR_POWER_PER_STAR
        combined_star_display = f"{star_display} ({star_count})" if star_count > 0 else ""
        
        # Build description with moveslots gain if applicable
        description_lines = []
        if character.get('home_series'):
            description_lines.append(f"**Series:** {character['home_series']}")
        tags = await gacha_db.get_character_tags(character['id'])
        if tags:
            description_lines.append(f"**Tags:** {', '.join(tags)}")
        types = await gacha_db.get_character_types(character['id'])
        if types:
            description_lines.append(f"**Types:** {', '.join(types)}")
        # Calculate moveslots gain for display
        prev_moveslots = pre_char_data.get('moveslots', None) if pre_char_data else None
        new_moveslots = character.get('moveslots', None)
        moveslots_gained = (new_moveslots - prev_moveslots) if (prev_moveslots is not None and new_moveslots is not None) else 0
        if new_moveslots is not None:
            if moveslots_gained > 0:
                description_lines.append(f"**Moveslots:** {new_moveslots} (+{moveslots_gained})")
            else:
                description_lines.append(f"**Moveslots:** {new_moveslots}")
        pity_message = "🎉 **PITY DROP!!!**" if pity_claimed else ""
        embed = await self._create_character_embed(
            character,
            pity_message,
            combined_star_display,
            refund_amount=refund_amount,
            stat_options={"show_gain": True, "round_scaling": True},
            add_stats_field=False,
        )
        if pity_message:
            embed.description = f"{pity_message}\n" + ("\n".join(description_lines) if description_lines else "")
        elif description_lines:
            embed.description = "\n".join(description_lines)
        stats_table = construct_stat_table(character, show_gain=True, round_scaling=True)
        embed.add_field(
            name="Stats",
            value=f"```prolog\n{stats_table}```",
            inline=False
        )
        spinner_name = interaction.user.display_name if hasattr(interaction, "user") and interaction.user else interaction.user.name
        footer_text = f"Spun by {spinner_name} • Paid with {currency_used} • ID: {character['id']}"
        if interaction.user and getattr(interaction.user, "display_avatar", None):
            embed.set_footer(text=footer_text, icon_url=interaction.user.display_avatar.url)
        else:
            embed.set_footer(text=footer_text)
        
        # Increment pity meter using the latest value (pity claim may have adjusted it)
        updated_pity = await fote_db.get_pity_meter(user_id)
        new_pity = updated_pity + total_cost
        await fote_db.set_pity_meter(user_id, new_pity)
        
        # Log the spin
        await log_event(
            bot=self.bot,
            title="Spin Used",
            description=f"{interaction.user.mention} performed a spin.",
            color=discord.Color.blue(),
            fields=[
                {"name": "Currency Used", "value": currency_used.title(), "inline": True}
            ]
        )
        
        await interaction.response.send_message(embed=embed)

    # ===================== MULTISPIN =====================

    @app_commands.command(name="multispin", description="Perform 10 gacha pulls")
    @app_commands.describe(banner="Which banner to roll on")
    @app_commands.autocomplete(banner=autocomplete.banner_autocomplete)
    async def multispin(self, interaction: discord.Interaction, banner: str):
        """
        Perform a 10x gacha spin
        Uses stardust or private_points from fote.db (stardust priority)
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        user_id = str(interaction.user.id)
        roll_count = 10
        total_cost = MULTI_SPIN_COST
        
        # Check both currencies
        stardust = await fote_db.get_stardust(user_id)
        private_points = await fote_db.get_private_points(user_id)
        
        # Determine which currency to use
        use_stardust = stardust >= total_cost
        use_private_points = private_points >= total_cost
        
        if not use_stardust and not use_private_points:
            await interaction.response.send_message(
                f"❌ Not enough currency!\n"
                f"You have **{stardust}** Stardust and **{private_points}** PPts.\n"
                f"You need **{total_cost}** of either currency for a 10x roll.",
                ephemeral=True
            )
            return
        
        # Deduct currency (priority: stardust > private_points)
        if use_stardust:
            success = await fote_db.remove_stardust(user_id, total_cost)
            currency_used = "Stardust"
        else:
            success = await fote_db.remove_private_points(user_id, total_cost)
            currency_used = "PPts"
        
        if not success:
            await interaction.response.send_message(
                "❌ Failed to deduct currency. Please try again.",
                ephemeral=True
            )
            return
        
        # Get banner ID from banner name
        banners = await gacha_db.get_active_banners()
        selected_banner = next((b for b in banners if b['name'].lower() == banner.lower()), None)
        
        if not selected_banner:
            await interaction.response.send_message(
                f"❌ Banner '{banner}' not found! Use `/banners` to see available banners.",
                ephemeral=True
            )
            return
        
        banner_id = selected_banner['id']
        
        # Check if pity is ready before rolling
        pity_char_id = await fote_db.get_pity_character(user_id)
        pity_cost = await fote_db.get_pity_character_cost(user_id)
        current_pity = await fote_db.get_pity_meter(user_id)
        pity_ready = (pity_char_id is not None and 
                     pity_cost is not None and 
                     current_pity >= pity_cost)
        
        # Perform the rolls
        characters = []
        pity_claimed = False
        total_refund = 0
        
        for i in range(roll_count):
            # First roll: check if pity is ready
            if i == 0 and pity_ready:
                pre_char_data = await fote_db.get_character_data(user_id, pity_char_id)
                max_power = MAX_STARS * STAR_POWER_PER_STAR
                is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
                character = await self._claim_pity(user_id, banner_id, pity_char_id, pity_cost, is_maxed)
                if is_maxed:
                    total_refund += STARDUST_REFUND
                pity_claimed = True
            else:
                character = await self._perform_roll(banner_id)
                if character:
                    # Check if character is already maxed
                    pre_char_data = await fote_db.get_character_data(user_id, character['id'])
                    max_power = MAX_STARS * STAR_POWER_PER_STAR
                    is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
                    if is_maxed:
                        await fote_db.add_stardust(user_id, STARDUST_REFUND)
                        total_refund += STARDUST_REFUND
                    else:
                        await fote_db.add_to_collection(user_id, character['id'], banner_id)
            
            if character:
                # Capture the star power at the moment of this pull
                char_data = await fote_db.get_character_data(user_id, character['id'])
                star_power = int(char_data['star_power']) if char_data and 'star_power' in char_data else 0
                character['_pull_star_power'] = star_power  # Store with a marker
                characters.append(character)
        
        if not characters:
            await interaction.response.send_message(
                "❌ Roll failed! Please contact an admin.",
                ephemeral=True
            )
            return
        
        # Update stats
        await fote_db.update_gacha_stats(user_id, roll_count, pity_drops=1 if pity_claimed else 0)
        
        # Create summary embed with color matching the highest rarity pulled
        max_rarity = max((char['rarity'] for char in characters), default=1)
        embed_color = discord.Color.from_rgb(*RARITY_COLORS.get(max_rarity, RARITY_COLORS[1]))
        embed = discord.Embed(
            title="✨ 10x Spin Results",
            color=embed_color
        )
        
        # Build character list
        character_list = []
        for idx, char in enumerate(characters):
            star_power = char.get('_pull_star_power', 0)
            star_count = star_power // STAR_POWER_PER_STAR
            star_display = f"★{star_count}" if star_count > 0 else ""
            
            # Add 🎉 emoji to first character if it was from pity
            if idx == 0 and pity_claimed:
                line = f"{RARITY_EMOJI[char['rarity']]} **{char['name']}** {star_display} • 🎉 **PITY DROP!!!**"
            else:
                line = f"{RARITY_EMOJI[char['rarity']]} **{char['name']}** {star_display}"
            
            character_list.append(line)
        
        # Show all characters
        character_value = "\n".join(character_list)
        embed.add_field(
            name="Characters Obtained",
            value=character_value,
            inline=False
        )
        
        # Show maxed duplicates refund if any
        if total_refund > 0:
            embed.add_field(
                name="Maxed Duplicate(s)",
                value=f"Converted to {total_refund} Stardust",
                inline=False
            )
        
        spinner_name = interaction.user.display_name if hasattr(interaction, "user") and interaction.user else interaction.user.name
        footer_text = f"Spun by {spinner_name} • Paid with {currency_used}"
        if interaction.user and getattr(interaction.user, "display_avatar", None):
            embed.set_footer(text=footer_text, icon_url=interaction.user.display_avatar.url)
        else:
            embed.set_footer(text=footer_text)
        
        # Increment pity meter using the latest value (pity claim may have adjusted it)
        updated_pity = await fote_db.get_pity_meter(user_id)
        new_pity = updated_pity + total_cost
        await fote_db.set_pity_meter(user_id, new_pity)
        
        # Log the multispin
        await log_event(
            bot=self.bot,
            title="Multispin Used",
            description=f"{interaction.user.mention} performed a 10x spin.",
            color=discord.Color.blue(),
            fields=[
                {"name": "Currency Used", "value": currency_used.title(), "inline": True}
            ]
        )
        
        await interaction.response.send_message(embed=embed)

    # ===================== FREEBIE =====================

    @app_commands.command(name="freebie", description="Use your free daily roll")
    async def freebie(self, interaction: discord.Interaction):
        """
        Perform a freebie
        No currency cost
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        user_id = str(interaction.user.id)
        
        # Check if freebie is available
        has_daily = await fote_db.has_user_freebie(user_id)
        if not has_daily:
            await interaction.response.send_message(
                "❌ You've already used your freebie! Come back tomorrow.",
                ephemeral=True
            )
            return
        
        # Check if pity character is set
        pity_char_id = await fote_db.get_pity_character(user_id)
        if pity_char_id is None:
            await interaction.response.send_message(
                "❌ You need to set a pity character first! Use `/pity` to select one.",
                ephemeral=True
            )
            return
        
        # Find which banners contain the pity character
        all_banners = await gacha_db.get_all_banners()
        valid_banners = []
        
        for banner in all_banners:
            banner_chars = await gacha_db.get_banner_characters(banner['id'])
            if pity_char_id in banner_chars:
                valid_banners.append(banner)
        
        if not valid_banners:
            await interaction.response.send_message(
                "❌ Your pity character is not available in any active banner!",
                ephemeral=True
            )
            return
        
        # Pick random banner if multiple contain the pity character
        selected_banner = random.choice(valid_banners)
        banner_id = selected_banner['id']
        
        # Check if pity is ready before rolling
        pity_cost = await fote_db.get_pity_character_cost(user_id)
        current_pity = await fote_db.get_pity_meter(user_id)
        pity_ready = (pity_cost is not None and current_pity >= pity_cost)
        
        # Use the freebie atomically so concurrent invocations cannot both roll
        if not await fote_db.use_freebie(user_id):
            await interaction.response.send_message(
                "❌ You've already used your freebie! Come back tomorrow.",
                ephemeral=True
            )
            return
        
        # Perform the roll
        pity_claimed = False
        refund_amount = 0
        pre_char_data = None
        if pity_ready:
            pre_char_data = await fote_db.get_character_data(user_id, pity_char_id)
            max_power = MAX_STARS * STAR_POWER_PER_STAR
            is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
            character = await self._claim_pity(user_id, banner_id, pity_char_id, pity_cost, is_maxed)
            if is_maxed:
                refund_amount = STARDUST_REFUND
            pity_claimed = True
        else:
            character = await self._perform_roll(banner_id)
            if character:
                pre_char_data = await fote_db.get_character_data(user_id, character['id'])
                max_power = MAX_STARS * STAR_POWER_PER_STAR
                is_maxed = bool(pre_char_data and pre_char_data.get('star_power', 0) >= max_power)
                if is_maxed:
                    await fote_db.add_stardust(user_id, STARDUST_REFUND)
                    refund_amount = STARDUST_REFUND
                else:
                    await fote_db.add_to_collection(user_id, character['id'], banner_id)
        
        if not character:
            await interaction.response.send_message(
                "❌ Roll failed! Please contact an admin.",
                ephemeral=True
            )
            return
        
        # Update stats
        await fote_db.update_gacha_stats(user_id, 1, pity_drops=1 if pity_claimed else 0)

        # Build star display from the updated collection entry
        char_data = await fote_db.get_character_data(user_id, character['id'])
        
        # Get star_power, ensuring it's an integer
        if char_data and 'star_power' in char_data:
            star_power = int(char_data['star_power'])
        elif refund_amount:
            star_power = MAX_STARS * STAR_POWER_PER_STAR
        else:
            star_power = 0
        
        star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
        # Calculate scaling points delta based on stars earned in this pull.
        old_stars = int(pre_char_data.get('stars', 0)) if pre_char_data else 0
        new_stars = int(char_data.get('stars', 0)) if char_data else 0
        stars_earned = new_stars - old_stars
        scaling_gained = stars_earned * SCALING_PER_STAR
        
        # Merge user's collection stats into character for display
        if char_data:
            character = {**character, **char_data}
        # Attach scaling gain so the stats table can show it
        if scaling_gained > 0:
            character['scaling_points_gained'] = scaling_gained
        
        # Add banner name for freebie display
        character['banner_name'] = selected_banner['name']
        
        # Calculate star count and combine with emoji display
        star_count = star_power // STAR_POWER_PER_STAR
        combined_star_display = f"{star_display} ({star_count})" if star_count > 0 else ""
        
        # Build description with moveslots gain if applicable
        description_lines = []
        if character.get('home_series'):
            description_lines.append(f"**Series:** {character['home_series']}")
        tags = await gacha_db.get_character_tags(character['id'])
        if tags:
            description_lines.append(f"**Tags:** {', '.join(tags)}")
        types = await gacha_db.get_character_types(character['id'])
        if types:
            description_lines.append(f"**Types:** {', '.join(types)}")
        # Calculate moveslots gain for display
        prev_moveslots = pre_char_data.get('moveslots', None) if pre_char_data else None
        new_moveslots = character.get('moveslots', None)
        moveslots_gained = (new_moveslots - prev_moveslots) if (prev_moveslots is not None and new_moveslots is not None) else 0
        if new_moveslots is not None:
            if moveslots_gained > 0:
                description_lines.append(f"**Moveslots:** {new_moveslots} (+{moveslots_gained})")
            else:
                description_lines.append(f"**Moveslots:** {new_moveslots}")
        pity_message = "🎉 **PITY DROP!!!**" if pity_claimed else ""
        embed = await self._create_character_embed(
            character,
            pity_message,
            combined_star_display,
            refund_amount=refund_amount,
            stat_options={"show_gain": True, "round_scaling": True},
            add_stats_field=False,
        )
        if pity_message:
            embed.description = f"{pity_message}\n" + ("\n".join(description_lines) if description_lines else "")
        elif description_lines:
            embed.description = "\n".join(description_lines)
        # Now add the stats field
        stats_table = construct_stat_table(character, show_gain=True, round_scaling=True)
        embed.add_field(
            name="Stats",
            value=f"```prolog\n{stats_table}```",
            inline=False
        )
        
        footer_text = f"Claimed by {interaction.user.display_name} • Daily freebie • ID: {character['id']}"
        if interaction.user and getattr(interaction.user, "display_avatar", None):
            embed.set_footer(text=footer_text, icon_url=interaction.user.display_avatar.url)
        else:
            embed.set_footer(text=footer_text)
        
        # Log the freebie
        await log_event(
            bot=self.bot,
            title="Freebie Used",
            description=f"{interaction.user.mention} used their daily freebie.",
            color=discord.Color.blue(),
            fields=[
                {"name": "Banner", "value": selected_banner['name'], "inline": True}
            ]
        )
        
        await interaction.response.send_message(embed=embed)

    # ===================== COLLECTION =====================

    @app_commands.command(name="collection", description="View your character collection")
    @app_commands.describe(user="The user's collection to view (leave blank to view your own)")
    async def collection(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        """
        View someone's collected characters from gacha rolls
        Browse one character at a time
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        
        # Use provided user or default to interaction user
        target_user = user or interaction.user
        user_id = str(target_user.id)
        
        # Get user's inventory
        inventory = await fote_db.get_user_inventory(user_id)
        
        collection_owner = "Your" if target_user == interaction.user else f"{target_user.display_name}'s"
        if not inventory:
            await interaction.response.send_message(
                f"📦 {collection_owner} collection is empty! Use `/spin`, `/multispin`, or `/freebie` to get characters.",
                ephemeral=True
            )
            return
        
        # Get character details for all IDs in inventory
        all_chars = await gacha_db.get_all_characters()
        char_by_id = {c['id']: c for c in all_chars}
        
        collection_chars = []
        for char_id in inventory:
            if char_id in char_by_id:
                collection_chars.append(char_by_id[char_id])
        
        if not collection_chars:
            await interaction.response.send_message(
                f"📦 {collection_owner} collection is empty!",
                ephemeral=True
            )
            return
        
        # Create paginated view
        class CollectionView(discord.ui.View):
            def __init__(self, cog):
                super().__init__(timeout=180)
                self.page = 0
                self.cog = cog
                self.current_sort = None  # Track current sort method
                self.original_collection = list(collection_chars)  # Store original list
                self.source_message = None  # The main collection message to edit after ephemeral filter flows
                self.filter_control_interaction = None  # Interaction that owns the ephemeral filter response
            
            def apply_sort(self):
                """Apply the current sort to collection_chars"""
                if not self.current_sort:
                    return
                
                if self.current_sort == "rarity_asc":
                    collection_chars.sort(key=lambda c: c['rarity'])
                elif self.current_sort == "rarity_desc":
                    collection_chars.sort(key=lambda c: c['rarity'], reverse=True)
            
            async def apply_sort_async(self):
                """Apply sort that requires async operations"""
                if not self.current_sort:
                    return
                
                if self.current_sort in ["star_asc", "star_desc"]:
                    # Get star power for all characters
                    char_star_pairs = []
                    for char in collection_chars:
                        char_data = await fote_db.get_character_data(user_id, char['id'])
                        star_power = int(char_data.get('star_power', 0)) if char_data else 0
                        char_star_pairs.append((char, star_power))
                    
                    # Sort by star power
                    char_star_pairs.sort(key=lambda x: x[1], reverse=(self.current_sort == "star_desc"))
                    
                    # Update collection_chars
                    collection_chars.clear()
                    collection_chars.extend([pair[0] for pair in char_star_pairs])
                else:
                    self.apply_sort()

            async def get_star_level(self, character: dict) -> int:
                """Return star level (0-25) for a character in collection."""
                char_data = await fote_db.get_character_data(user_id, character['id'])
                star_power = int(char_data.get('star_power', 0)) if char_data else 0
                return star_power // STAR_POWER_PER_STAR

            async def get_available_filter_values(self, mode: str) -> list[str]:
                """Build filter options from characters the user owns."""
                values = set()
                for char in self.original_collection:
                    if mode == "series":
                        series = char.get('home_series')
                        if series:
                            values.add(series)
                    elif mode == "tag":
                        tags = await gacha_db.get_character_tags(char['id'])
                        for tag in tags:
                            if tag:
                                values.add(tag)
                    elif mode == "type":
                        types = await gacha_db.get_character_types(char['id'])
                        for char_type in types:
                            if char_type:
                                values.add(char_type)
                return sorted(values, key=str.lower)

            async def apply_value_filter(self, mode: str, selected_value: str):
                """Apply a Series/Tag/Type filter using owned collection data only."""
                selected_norm = selected_value.lower()
                filtered = []

                for char in self.original_collection:
                    if mode == "series":
                        series = (char.get('home_series') or "").lower()
                        if series == selected_norm:
                            filtered.append(char)
                    elif mode == "tag":
                        tags = await gacha_db.get_character_tags(char['id'])
                        if any((tag or "").lower() == selected_norm for tag in tags):
                            filtered.append(char)
                    elif mode == "type":
                        types = await gacha_db.get_character_types(char['id'])
                        if any((char_type or "").lower() == selected_norm for char_type in types):
                            filtered.append(char)

                filtered.sort(key=lambda c: c['name'].lower())
                collection_chars.clear()
                collection_chars.extend(filtered)

            async def apply_min_star_level_filter(self, min_star_level: int):
                """Filter collection to characters with star level >= min_star_level."""
                filtered = []
                for char in self.original_collection:
                    star_level = await self.get_star_level(char)
                    if star_level >= min_star_level:
                        filtered.append(char)

                filtered.sort(key=lambda c: c['name'].lower())
                collection_chars.clear()
                collection_chars.extend(filtered)

            async def _create_empty_collection_embed(self) -> discord.Embed:
                """Create placeholder embed when no characters match active filter."""
                embed = discord.Embed(
                    title="📦 Collection",
                    description="No characters match the current filter.",
                    color=discord.Color.orange()
                )
                if target_user and getattr(target_user, "display_avatar", None):
                    embed.set_footer(
                        text=f"{target_user.display_name}'s collection",
                        icon_url=target_user.display_avatar.url
                    )
                else:
                    embed.set_footer(text=f"{target_user.display_name}'s collection")
                return embed

            async def refresh_main_collection_message(self):
                """Refresh the main collection message after filtering/sorting actions."""
                self.page = max(0, min(self.page, max(0, len(collection_chars) - 1)))
                self.update_buttons()

                if collection_chars:
                    embed = await self._create_collection_embed(collection_chars[self.page], self.page)
                else:
                    embed = await self._create_empty_collection_embed()

                if self.source_message:
                    await self.source_message.edit(embed=embed, view=self)
            
            def update_buttons(self):
                is_empty = len(collection_chars) == 0
                self.back_button.disabled = is_empty
                self.next_button.disabled = is_empty
                self.details_button.disabled = is_empty
            
            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray, row=0)
            async def back_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if not collection_chars:
                    await btn_interaction.response.send_message("No characters to display.", ephemeral=True)
                    return
                self.page = (self.page - 1) % len(collection_chars)
                self.update_buttons()
                
                char = collection_chars[self.page]
                embed = await self._create_collection_embed(char, self.page)
                await btn_interaction.response.edit_message(embed=embed, view=self)
            
            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray, row=0)
            async def next_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if not collection_chars:
                    await btn_interaction.response.send_message("No characters to display.", ephemeral=True)
                    return
                self.page = (self.page + 1) % len(collection_chars)
                self.update_buttons()
                
                char = collection_chars[self.page]
                embed = await self._create_collection_embed(char, self.page)
                await btn_interaction.response.edit_message(embed=embed, view=self)

            @discord.ui.button(label="🔀 Sort", style=discord.ButtonStyle.primary, row=0)
            async def sort_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != interaction.user.id:
                    await btn_interaction.response.send_message(
                        "You cannot control this collection.",
                        ephemeral=True
                    )
                    return
                
                # Create sort select menu
                class SortSelect(discord.ui.Select):
                    def __init__(self):
                        options = [
                            discord.SelectOption(label="Rarity (Low to High)", value="rarity_asc", emoji="⬆️"),
                            discord.SelectOption(label="Rarity (High to Low)", value="rarity_desc", emoji="⬇️"),
                            discord.SelectOption(label="Star Power (Low to High)", value="star_asc", emoji="⭐"),
                            discord.SelectOption(label="Star Power (High to Low)", value="star_desc", emoji="🌟"),
                        ]
                        super().__init__(
                            placeholder="Choose sort method...",
                            options=options,
                            min_values=1,
                            max_values=1
                        )
                    
                    async def callback(self, interaction: discord.Interaction):
                        # Update sort method
                        parent_view.current_sort = self.values[0]
                        
                        # Apply sort
                        await parent_view.apply_sort_async()
                        
                        # Reset to first page
                        parent_view.page = 0
                        await parent_view.refresh_main_collection_message()

                        # Close the ephemeral sort menu after successful apply
                        await interaction.response.defer()
                        try:
                            await interaction.delete_original_response()
                        except Exception:
                            pass
                
                # Store reference to parent view
                parent_view = self
                
                # Create temporary view with select menu
                select_view = discord.ui.View()
                select_view.add_item(SortSelect())
                
                await btn_interaction.response.send_message(
                    view=select_view,
                    ephemeral=True
                )
            
            @discord.ui.button(label="📚 Filter", style=discord.ButtonStyle.primary, row=0)
            async def filter_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != interaction.user.id:
                    await btn_interaction.response.send_message(
                        "You cannot control this collection.",
                        ephemeral=True
                    )
                    return

                parent_view = self
                parent_view.source_message = btn_interaction.message

                class StarLevelModal(discord.ui.Modal, title="Filter by Star Level"):
                    star_level = discord.ui.TextInput(
                        label="Minimum Star Level (1-25)",
                        placeholder="Enter a number between 1 and 25",
                        required=True,
                        max_length=2
                    )

                    async def on_submit(self, modal_interaction: discord.Interaction):
                        if modal_interaction.user.id != interaction.user.id:
                            await modal_interaction.response.send_message(
                                "You cannot control this collection.",
                                ephemeral=True
                            )
                            return

                        try:
                            level = int((self.star_level.value or "").strip())
                        except ValueError:
                            await modal_interaction.response.send_message(
                                "Please enter a valid number from 1 to 25.",
                                ephemeral=True
                            )
                            return

                        if level < 1 or level > 25:
                            await modal_interaction.response.send_message(
                                "Star level must be between 1 and 25.",
                                ephemeral=True
                            )
                            return

                        await modal_interaction.response.defer(ephemeral=True)

                        await parent_view.apply_min_star_level_filter(level)
                        parent_view.page = 0
                        await parent_view.refresh_main_collection_message()
                        if parent_view.filter_control_interaction:
                            try:
                                await parent_view.filter_control_interaction.delete_original_response()
                            except Exception:
                                pass

                class FilterValueView(discord.ui.View):
                    def __init__(self, filter_mode: str, values: list[str], page: int = 0):
                        super().__init__(timeout=180)
                        self.filter_mode = filter_mode
                        self.values = values
                        self.page = page
                        self.per_page = 25
                        self.total_pages = max(1, (len(self.values) + self.per_page - 1) // self.per_page)

                        self.value_select = discord.ui.Select(
                            placeholder=f"Choose {self.filter_mode}...",
                            min_values=1,
                            max_values=1,
                            options=[]
                        )
                        self.value_select.callback = self._on_value_selected
                        self.add_item(self.value_select)
                        self._refresh_select()

                    def _refresh_select(self):
                        start = self.page * self.per_page
                        end = min(start + self.per_page, len(self.values))
                        current_page_values = self.values[start:end]
                        self.value_select.options = [
                            discord.SelectOption(label=v[:100], value=v[:100]) for v in current_page_values
                        ]
                        self.prev_values.disabled = self.page <= 0
                        self.next_values.disabled = self.page >= (self.total_pages - 1)

                    async def _on_value_selected(self, select_interaction: discord.Interaction):
                        if select_interaction.user.id != interaction.user.id:
                            await select_interaction.response.send_message(
                                "You cannot control this collection.",
                                ephemeral=True
                            )
                            return

                        selected = self.value_select.values[0]
                        await parent_view.apply_value_filter(self.filter_mode, selected)
                        parent_view.page = 0
                        await parent_view.refresh_main_collection_message()
                        await select_interaction.response.defer()
                        try:
                            await select_interaction.delete_original_response()
                        except Exception:
                            pass

                    @discord.ui.button(label="◀", style=discord.ButtonStyle.gray, row=1)
                    async def prev_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return
                        self.page = max(0, self.page - 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                    @discord.ui.button(label="▶", style=discord.ButtonStyle.gray, row=1)
                    async def next_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return
                        self.page = min(self.total_pages - 1, self.page + 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                class FilterModeSelect(discord.ui.Select):
                    def __init__(self):
                        options = [
                            discord.SelectOption(label="Series", value="series"),
                            discord.SelectOption(label="Tag", value="tag"),
                            discord.SelectOption(label="Type", value="type"),
                            discord.SelectOption(label="Star Level", value="star_level"),
                        ]

                        super().__init__(
                            placeholder="Choose filter mode...",
                            options=options,
                            min_values=1,
                            max_values=1
                        )

                    async def callback(self, select_interaction: discord.Interaction):
                        if select_interaction.user.id != interaction.user.id:
                            await select_interaction.response.send_message(
                                "You cannot control this collection.",
                                ephemeral=True
                            )
                            return

                        parent_view.filter_control_interaction = select_interaction

                        mode = self.values[0]
                        if mode == "star_level":
                            await select_interaction.response.send_modal(StarLevelModal())
                            return

                        available_values = await parent_view.get_available_filter_values(mode)
                        if not available_values:
                            await select_interaction.response.send_message(
                                f"No available {mode} values found in your owned characters.",
                                ephemeral=True
                            )
                            return

                        value_view = FilterValueView(mode, available_values)
                        await select_interaction.response.edit_message(content=None, embed=None, view=value_view)

                # Create temporary view with select menu
                select_view = discord.ui.View()
                select_view.add_item(FilterModeSelect())

                await btn_interaction.response.send_message(
                    view=select_view,
                    ephemeral=True
                )

            @discord.ui.button(label="ℹ️ Details", style=discord.ButtonStyle.primary, row=0)
            async def details_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != interaction.user.id:
                    await btn_interaction.response.send_message(
                        "You cannot control this collection.",
                        ephemeral=True
                    )
                    return

                if not collection_chars:
                    await btn_interaction.response.send_message(
                        "No character selected. Update your filter first.",
                        ephemeral=True
                    )
                    return

                # Use the current page's character name to invoke view-character
                current_char = collection_chars[self.page]
                btn_interaction.extras["force_ephemeral"] = True
                await self.cog.view_character.callback(self.cog, btn_interaction, current_char["name"])

            async def _create_collection_embed(self, character: dict, index: int) -> discord.Embed:
                """Create an embed for a single character in collection"""
                # Fetch collection-specific stats for this character
                char_data = await fote_db.get_character_data(user_id, character['id'])
                
                # Merge collection stats with base character data
                if char_data:
                    character = {**character, **char_data}
                # Build title with rarity emoji, character name, and star power display
                star_power = int(character.get('star_power', 0))
                star_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS) if star_power > 0 else ""
                star_count = star_power // STAR_POWER_PER_STAR if star_power > 0 else 0
                star_display_text = f"({star_count})" if star_count > 0 else ""
                
                # Title: rarity emoji + character name + stars
                title_parts = [RARITY_EMOJI[character['rarity']], character['name']]
                if star_display:
                    title_parts.append(f"{star_display} {star_display_text}".strip())
                title = " ".join(title_parts)
                
                embed = discord.Embed(
                    title=title,
                    color=discord.Color.from_rgb(*RARITY_COLORS[character['rarity']])
                )
                
                if character.get('image_url'):
                    embed.set_image(url=character['image_url'])
                
                # Get tags for inline display
                tags = await gacha_db.get_character_tags(character['id'])
                
                # Build description with inline format
                description_lines = []
                if character.get('home_series'):
                    description_lines.append(f"**Series:** {character['home_series']}")
                if tags:
                    description_lines.append(f"**Tags:** {', '.join(tags)}")
                
                if description_lines:
                    embed.description = "\n".join(description_lines)
                
                # Stats using the construct stat table function with integer scaling values.
                stats_table = construct_stat_table(character, show_gain=False, round_scaling=True)
                embed.add_field(
                    name="Stats",
                    value=f"```prolog\n{stats_table}```",
                    inline=False
                )
                
                # Footer with collection owner and character count
                footer_text = f"{target_user.display_name}'s collection • Character {index + 1} of {len(collection_chars)} • ID: {character['id']}"
                if target_user and getattr(target_user, "display_avatar", None):
                    embed.set_footer(text=footer_text, icon_url=target_user.display_avatar.url)
                else:
                    embed.set_footer(text=footer_text)
                
                return embed
        
        # Create initial embed and send with view
        view = CollectionView(self)
        view.update_buttons()
        
        char = collection_chars[0]
        embed = await view._create_collection_embed(char, 0)
        
        await interaction.response.send_message(embed=embed, view=view)
        view.source_message = await interaction.original_response()

    # ===================== VIEW-CHARACTER =====================

    @app_commands.command(name="view-character", description="View detailed info about a character")
    @app_commands.describe(name="The name of the character")
    @app_commands.autocomplete(name=autocomplete.character_name_autocomplete)
    async def view_character(self, interaction: discord.Interaction, name: str):
        """
        Display detailed information about a specific character
        Shows stats, tags, types, and rarity
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        
        # Defer the response to avoid timeout.
        # When opened from /collection -> Details, force ephemeral output.
        force_ephemeral = bool(getattr(interaction, "extras", {}).get("force_ephemeral", False))
        await interaction.response.defer(ephemeral=force_ephemeral)
        
        # Get all characters
        characters = await gacha_db.get_all_characters()
        
        # Find character by name (case-insensitive)
        character = next(
            (c for c in characters if c['name'].lower() == name.lower()),
            None
        )
        
        if not character:
            await interaction.followup.send(
                f"❌ Character '{name}' not found!",
                ephemeral=True
            )
            return
        
        # Check if user owns this character (in collection)
        user_id = str(interaction.user.id)
        inventory = await fote_db.get_user_inventory(user_id)
        owns_character = character['id'] in inventory if inventory else False
        char_data = await fote_db.get_character_data(user_id, character['id'])
        
        # If user owns the character, merge their stats
        star_display = ""
        if char_data:
            character = {**character, **char_data}
            # Build star display
            star_power = int(char_data.get('star_power', 0))
            if star_power > 0:
                star_emoji_display = format_star_display(star_power, STAR_EMOJI, STAR_POWER_PER_STAR, MAX_STARS)
                star_count = star_power // STAR_POWER_PER_STAR
                star_display = f" {star_emoji_display} ({star_count})"
        
        # Get character tags, types, and moveslots
        tags = await gacha_db.get_character_tags(character['id'])
        types = await gacha_db.get_character_types(character['id'])
        moveslots = char_data.get('moveslots') if char_data else None
        
        # Get unique moves and abilities
        unique_moves = await gacha_db.get_character_specific_moves(character['id'])
        ability_list = await gacha_db.get_character_ability(character['id'])
        
        # Build compact stats table with dynamic column widths (show_gain=False for view-character)
        stats_table = construct_stat_table(character, show_gain=False, round_scaling=True)

        embed = discord.Embed(
            title=f"{RARITY_EMOJI[character['rarity']]} {character['name']}{star_display}",
            description="",
            color=discord.Color.from_rgb(*RARITY_COLORS[character['rarity']])
        )
        
        # Build description with inline format (like collection)
        description_lines = []
        if character.get('home_series'):
            description_lines.append(f"**Series:** {character['home_series']}")
        if tags:
            description_lines.append(f"**Tags:** {', '.join(tags)}")
        if types:
            description_lines.append(f"**Types:** {', '.join(types)}")
        # Moveslots display logic
        if moveslots is not None:
            description_lines.append(f"**Moveslots:** {moveslots}")
        else:
            type_count = len(types) if types else 1
            stars = char_data.get('stars', 0) if char_data else 0
            fallback_moveslots = type_count + 1 + (1 if stars >= 15 else 0) + (1 if stars >= 25 else 0)
            description_lines.append(f"**Moveslots:** {fallback_moveslots}")
        
        if description_lines:
            embed.description = "\n".join(description_lines)
        
        # Only show unique move and ability if user owns the character (in collection)
        show_extras = owns_character

        # Add unique moves if any
        if show_extras and unique_moves:
            move_names = [move['name'] for move in unique_moves]
            embed.add_field(
                name="Unique Moves",
                value="\n".join(move_names),
                inline=False
            )

        # Add abilities if any
        if show_extras and ability_list:
            ability_names = [ab['name'] for ab in ability_list]
            embed.add_field(
                name="Abilities",
                value="\n".join(ability_names),
                inline=False
            )
        
        # Add stats field
        embed.add_field(
            name="Stats",
            value=f"```prolog\n{stats_table}```",
            inline=False
        )

        # Set the image 
        if character.get('image_url'):
            embed.set_image(url=character['image_url'])
        
        # Add footer indicating ownership status
        if owns_character:
            footer_text = f"Owned by {interaction.user.display_name} • ID: {character['id']}"
            if interaction.user and getattr(interaction.user, "display_avatar", None):
                embed.set_footer(text=footer_text, icon_url=interaction.user.display_avatar.url)
            else:
                embed.set_footer(text=footer_text)
        else:
            embed.set_footer(text=f"❌ You don't own this character • ID: {character['id']}")
        
        # Create a view with max star power button
        class MaxStarView(discord.ui.View):
            def __init__(self, parent_cog, character_data):
                super().__init__(timeout=300)  # 5 minute timeout
                self.parent_cog = parent_cog
                self.character_data = character_data

            @discord.ui.button(
                label="View Max",
                style=discord.ButtonStyle.primary,
                emoji=STAR_EMOJI[5]
            )
            async def show_max_stats(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                """Show what the character's stats would be at max star power, with collection-style info and extras if owned."""
                max_character = self.character_data.copy()

                # Calculate current stars and remaining stars to max
                current_star_power = max_character.get('star_power', 0)
                current_stars = current_star_power // STAR_POWER_PER_STAR if current_star_power > 0 else 0
                remaining_stars = MAX_STARS - current_stars

                # Current scaling already includes scaling from current stars
                current_scaling = int(float(max_character.get('scaling_points', 0) or 0))
                # Add only the remaining scaling points to reach max
                additional_scaling = int(round(remaining_stars * SCALING_PER_STAR))
                max_scaling_total = current_scaling + additional_scaling
                max_character['scaling_points'] = max_scaling_total
                max_character['scaling_points_gained'] = 0
                
                # Build the max stats table (show_gain=False to not display the gain)
                max_stats_table = construct_stat_table(
                    max_character, show_gain=False, round_scaling=True
                )
                star_display = STAR_EMOJI[5] * 5
                # Get tags, types, moveslots
                tags = await gacha_db.get_character_tags(max_character['id'])
                types = await gacha_db.get_character_types(max_character['id'])
                # Calculate moveslots at max star level (preview)
                # Use type count from DB, add bonuses for 10/25 stars
                type_count = len(types) if types else 1
                # Get unique moves and abilities (now lists)
                unique_moves = await gacha_db.get_character_specific_moves(max_character['id'])
                ability_list = await gacha_db.get_character_ability(max_character['id'])
                # Check if user owns this character (in collection)
                user_id = str(btn_interaction.user.id)
                inventory = await fote_db.get_user_inventory(user_id)
                owns_character = max_character['id'] in inventory if inventory else False
                # Build description lines (collection style)
                description_lines = []
                if max_character.get('home_series'):
                    description_lines.append(f"**Series:** {max_character['home_series']}")
                if tags:
                    description_lines.append(f"**Tags:** {', '.join(tags)}")
                if types:
                    description_lines.append(f"**Types:** {', '.join(types)}")
                # Use user's collection moveslots ONLY if owned and at max stars
                if owns_character and char_data and 'moveslots' in char_data:
                    # Check if user is at max stars
                    user_stars = char_data.get('stars', 0)
                    if user_stars >= MAX_STARS:
                        description_lines.append(f"**Moveslots:** {char_data['moveslots']}")
                    else:
                        preview_moveslots = type_count + 1 + (1 if MAX_STARS >= 10 else 0) + (1 if MAX_STARS >= 25 else 0)
                        description_lines.append(f"**Moveslots:** {preview_moveslots}")
                else:
                    # Calculate preview moveslots for max star
                    preview_moveslots = type_count + 1 + (1 if MAX_STARS >= 10 else 0) + (1 if MAX_STARS >= 25 else 0)
                    description_lines.append(f"**Moveslots:** {preview_moveslots}")
                # Create embed
                max_embed = discord.Embed(
                    title=f"{RARITY_EMOJI[max_character['rarity']]} {max_character['name']} {star_display}",
                    description="\n".join(description_lines) if description_lines else None,
                    color=discord.Color.from_rgb(*RARITY_COLORS[max_character['rarity']])
                )
                # Only show unique moves and abilities if user owns the character
                if owns_character and unique_moves:
                    move_names = [move['name'] for move in unique_moves]
                    max_embed.add_field(
                        name="Unique Moves",
                        value="\n".join(move_names),
                        inline=False
                    )
                if owns_character and ability_list:
                    ability_names = [ab['name'] for ab in ability_list]
                    max_embed.add_field(
                        name="Abilities",
                        value="\n".join(ability_names),
                        inline=False
                    )
                # Add stats field
                max_embed.add_field(
                    name="Stats",
                    value=f"```prolog\n{max_stats_table}```",
                    inline=False
                )
                # Set the image
                if max_character.get('image_url'):
                    max_embed.set_image(url=max_character['image_url'])
                # Set footer with max star info
                footer_text = f"Max Star Power ({MAX_STARS} Stars) • ID: {max_character['id']}"
                max_embed.set_footer(
                    text=footer_text,
                    icon_url=STAR_EMOJI_IMAGE[5]
                )
                await btn_interaction.response.send_message(embed=max_embed, ephemeral=True)
        
        view = MaxStarView(self, character)
        await interaction.followup.send(embed=embed, view=view, ephemeral=force_ephemeral)

    # ===================== BANNERS =====================

    @app_commands.command(name="banners", description="View available gacha banners")
    async def banners(self, interaction: discord.Interaction):
        """
        Display all active gacha banners
        Shows featured banners and their rates
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        banners = await gacha_db.get_active_banners()
        
        if not banners:
            await interaction.response.send_message(
                "❌ No active banners available!",
                ephemeral=True
            )
            return
        
        # Dropdown to let users inspect a specific banner's characters
        class BannerSelect(discord.ui.View):
            def __init__(self, banner_list):
                super().__init__(timeout=300)  # 5 minutes
                options = []
                for b in banner_list[:25]:  # Discord limit
                    desc_text = (b.get('description') or "")
                    if desc_text and len(desc_text) > 90:
                        desc_text = desc_text[:90] + "…"
                    # Use emoji property for featured banners so custom emoji renders
                    opt_emoji = None
                    try:
                        if b.get('featured'):
                            opt_emoji = discord.PartialEmoji.from_str(STAR_EMOJI[5])
                    except Exception:
                        opt_emoji = None
                    options.append(
                        discord.SelectOption(
                            label=b['name'],
                            description=desc_text or None,
                            value=str(b['id']),
                            emoji=opt_emoji
                        )
                    )
                select = discord.ui.Select(
                    placeholder="Choose a banner to view its characters",
                    options=options,
                    min_values=1,
                    max_values=1
                )
                select.callback = self.handle_select
                self.add_item(select)
                self.banner_map = {str(b['id']): b for b in banner_list}

            async def handle_select(self, select_interaction: discord.Interaction):
                banner_id = select_interaction.data.get("values", [None])[0]
                banner = self.banner_map.get(banner_id)
                if not banner:
                    await select_interaction.response.send_message("❌ Banner not found.", ephemeral=True)
                    return

                # Fetch characters for the selected banner
                char_ids = await gacha_db.get_banner_characters(banner['id'])
                if not char_ids:
                    await select_interaction.response.send_message(
                        f"No characters configured for {banner['name']} yet.",
                        ephemeral=True
                    )
                    return

                all_chars = await gacha_db.get_all_characters()
                char_by_id = {c['id']: c for c in all_chars}
                chars = [char_by_id[cid] for cid in char_ids if cid in char_by_id and char_by_id[cid].get('rarity') != 5]

                # Sort by rarity desc then name
                chars.sort(key=lambda c: (-c['rarity'], c['name']))

                if not chars:
                    await select_interaction.response.send_message(
                        "No characters found.",
                        ephemeral=True
                    )
                    return

                class BannerCharsPager(discord.ui.View):
                    def __init__(self, banner_info: dict, character_list: list[dict], per_page: int = 15):
                        super().__init__(timeout=300)
                        self.banner = banner_info
                        self.chars = character_list
                        self.per_page = per_page
                        self.page = 0
                        self.total_pages = (len(self.chars) + self.per_page - 1) // self.per_page
                        # Choose thumbnail from highest rarity once
                        self.thumbnail_url = None
                        if self.chars:
                            try:
                                max_rarity_local = max(c.get('rarity', 0) for c in self.chars)
                                top_chars_local = [c for c in self.chars if c.get('rarity', 0) == max_rarity_local and c.get('image_url')]
                                if top_chars_local:
                                    self.thumbnail_url = random.choice(top_chars_local).get('image_url')
                            except Exception:
                                pass

                    def _build_embed(self) -> discord.Embed:
                        start = self.page * self.per_page
                        end = min(start + self.per_page, len(self.chars))
                        lines = [f"{RARITY_EMOJI.get(c['rarity'], '')} {c['name']}" for c in self.chars[start:end]]
                        description = "\n".join(lines) if lines else "No characters on this page."
                        # Include rainbow star in title if the banner is featured
                        title_prefix = f"{STAR_EMOJI[5]} " if self.banner.get('featured') else ""
                        embed = discord.Embed(
                            title=f"{title_prefix}{self.banner['name']} Characters",
                            description=description,
                            color=discord.Color.from_rgb(*RARITY_COLORS[5])
                        )
                        if self.thumbnail_url:
                            embed.set_thumbnail(url=self.thumbnail_url)
                        # Footer: Page X-Y • Characters A-B
                        page_display = f"Page {self.page + 1}-{self.total_pages}"
                        char_range_display = f"Characters {start + 1}-{end}"
                        embed.set_footer(text=f"{page_display} • {char_range_display}")
                        return embed

                    def _update_button_states(self):
                        self.prev_button.disabled = self.page <= 0
                        self.next_button.disabled = self.page >= (self.total_pages - 1)

                    @discord.ui.button(label="◀", style=discord.ButtonStyle.gray)
                    async def prev_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                        if btn_interaction.user.id != select_interaction.user.id:
                            await btn_interaction.response.send_message("This pager is not yours.", ephemeral=True)
                            return
                        if self.page > 0:
                            self.page -= 1
                        self._update_button_states()
                        await btn_interaction.response.edit_message(embed=self._build_embed(), view=self)

                    @discord.ui.button(label="▶", style=discord.ButtonStyle.gray)
                    async def next_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                        if btn_interaction.user.id != select_interaction.user.id:
                            await btn_interaction.response.send_message("This pager is not yours.", ephemeral=True)
                            return
                        if self.page < (self.total_pages - 1):
                            self.page += 1
                        self._update_button_states()
                        await btn_interaction.response.edit_message(embed=self._build_embed(), view=self)

                pager_view = BannerCharsPager(banner, chars)
                pager_view._update_button_states()
                initial_embed = pager_view._build_embed()
                await select_interaction.response.send_message(embed=initial_embed, view=pager_view, ephemeral=True)

        embed = discord.Embed(
            title="🎲 Available Banners",
            description="Roll on these banners to get characters!",
            color=discord.Color.from_rgb(*RARITY_COLORS[5])
        )
        
        for banner in banners:
            featured_text = f"{STAR_EMOJI[5]} FEATURED" if banner['featured'] else ""
            embed.add_field(
                name=f"{banner['name']} {featured_text}",
                value=banner['description'],
                inline=False
            )
        
        embed.set_footer(text=f"Spin: {SPIN_COST} | Multispin: {MULTI_SPIN_COST} PPts or Stardust")
        
        view = BannerSelect(banners)
        await interaction.response.send_message(embed=embed, view=view)

    # ===================== PITY =====================

    @app_commands.command(name="pity", description="Set or remove your pity character")
    @app_commands.choices(action=[
        app_commands.Choice(name="Set", value="set"),
        app_commands.Choice(name="Remove", value="remove"),
    ])
    @app_commands.describe(character="The character to pity (non-SP rarity)")
    @app_commands.autocomplete(character=autocomplete.pity_character_autocomplete)
    async def pity(self, interaction: discord.Interaction, action: app_commands.Choice[str], character: Optional[str] = None):
        """
        Set or remove your pity character.
        Only non-SP (rarity < 5) characters can be selected.
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        user_id = str(interaction.user.id)

        # Validation: check for conflicting parameters
        if action.value == "remove" and character:
            await interaction.response.send_message(
                "❌ If you're trying to remove your pity, type `/pity remove`.",
                ephemeral=True
            )
            return

        if action.value == "set" and not character:
            await interaction.response.send_message(
                "❌ If you're trying to set your pity, type `/pity set {character_name}`.",
                ephemeral=True
            )
            return

        if action.value == "remove":
            # Capture current pity character before removal for logging
            prev_char_id = await fote_db.get_pity_character(user_id)
            prev_char_name = "None"
            if prev_char_id:
                prev_char = await gacha_db.get_character_by_id(prev_char_id)
                if prev_char:
                    prev_char_name = prev_char.get('name', str(prev_char_id))

            await fote_db.remove_pity_character(user_id)
            await interaction.response.send_message(
                "✅ Your pity character has been cleared!\nType `/view-pity` to check your meter progress.",
                ephemeral=True
            )

            # Log the pity removal
            await log_event(
                bot=self.bot,
                title="Pity Updated",
                description=f"{interaction.user.mention} used /pity.",
                color=discord.Color.blue(),
                fields=[
                    {"name": "Action", "value": "Remove", "inline": True},
                    {"name": "Character", "value": prev_char_name, "inline": True},
                ]
            )
            return

        # Set pity: look up the character by ID
        char_id = int(character)
        char = await gacha_db.get_character_by_id(char_id)

        if not char:
            await interaction.response.send_message(
                "❌ Character not found!",
                ephemeral=True
            )
            return

        # Validate it's not SP rarity
        if char.get("rarity") == 5:
            await interaction.response.send_message(
                "❌ Cannot pity SP rarity characters!",
                ephemeral=True
            )
            return

        # Set the pity character
        await fote_db.set_pity_character(user_id, char_id)

        char_name = char['name']
        rarity = char['rarity']

        # Calculate pity cost for this character
        # Use the first active banner
        banners = await gacha_db.get_active_banners()
        if banners:
            banner_id = banners[0]['id']
            pity_cost = await gacha_db.calculate_pity_cost(banner_id, rarity)
            await fote_db.set_pity_character_cost(user_id, pity_cost)

        await interaction.response.send_message(
            f"✅ Set your pity to **{char_name}** {RARITY_EMOJI[rarity]}\nType `/view-pity` to check your meter progress.",
            ephemeral=True
        )

        # Log the pity set
        await log_event(
            bot=self.bot,
            title="Pity Updated",
            description=f"{interaction.user.mention} used /pity.",
            color=discord.Color.blue(),
            fields=[
                {"name": "Action", "value": "Set", "inline": True},
                {"name": "Character", "value": char_name, "inline": True},
            ]
        )   

    # ===================== VIEW-PITY =====================

    @app_commands.command(name="view-pity", description="View your pity meter and selection")
    async def view_pity(self, interaction: discord.Interaction):
        """
        Show current pity status: meter value, selected pity character, and pity cost.
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        user_id = str(interaction.user.id)

        # Fetch pity data
        meter = await fote_db.get_pity_meter(user_id)
        pity_char_id = await fote_db.get_pity_character(user_id)
        pity_cost = await fote_db.get_pity_character_cost(user_id)

        # Resolve character details if set
        char_name = "None"
        char_rarity = None
        rarity_display = ""
        if pity_char_id:
            character = await gacha_db.get_character_by_id(pity_char_id)
            if character:
                char_name = character.get('name', 'Unknown')
                char_rarity = character.get('rarity', 1)
                rarity_display = RARITY_EMOJI.get(char_rarity, "")
        else:
            pity_cost = 0

        # Build progress text
        if pity_cost and pity_cost > 0:
            percent = min(100, int((meter * 100) / pity_cost))
            progress_text = f"{meter} / {pity_cost} ({percent}%)"
        else:
            progress_text = f"{meter} / {pity_cost or 0}"

        # Compose embed
        color = discord.Color.from_rgb(*RARITY_COLORS.get(char_rarity, RARITY_COLORS[1]))
        embed = discord.Embed(
            title="🎯 Pity Status",
            description="Your current pity progress and selection",
            color=color
        )
        # Display 'None' alone when no character is selected
        pity_char_value = char_name if not rarity_display else f"{rarity_display} {char_name}"
        embed.add_field(name="Pity Character", value=pity_char_value, inline=False)
        embed.add_field(name="Pity Cost", value=str(pity_cost if pity_cost is not None else 0), inline=True)
        embed.add_field(name="Current Meter", value=str(meter), inline=True)
        embed.add_field(name="Progress", value=progress_text, inline=False)

        # Footer: guide user to set or remove pity depending on current state
        if pity_char_id:
            footer_text = "Use `/pity remove` to clear your pity"
        else:
            footer_text = "Use `/pity set {character_name}` to set your pity"
        embed.set_footer(text=footer_text)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ===================== CLAIM-BOOST =====================

    @app_commands.command(name="claim-boost", description="Claim your server booster rewards")
    async def claim_boost(self, interaction: discord.Interaction):
        """
        Grant booster characters to users with the server booster role
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return
        
        # Check if booster role is configured
        if BOOSTER_ROLE_ID == 0 or not BOOSTER_CHARACTERS:
            await interaction.response.send_message(
                "❌ Booster rewards are not configured yet. Please contact an administrator.",
                ephemeral=True
            )
            return
        
        # Check if user has the booster role
        user_roles = [role.id for role in interaction.user.roles]
        if BOOSTER_ROLE_ID not in user_roles:
            await interaction.response.send_message(
                "❌ This command is only available to server boosters!\n"
                "Boost the server to unlock exclusive characters! 🚀",
                ephemeral=True
            )
            return
        
        user_id = str(interaction.user.id)
        
        # Check if user exists in the players database
        conn = await fote_db.get_async_connection()
        async with conn.execute(
            "SELECT 1 FROM players WHERE player_id = ?",
            (interaction.user.id,)
        ) as cursor:
            player_exists = await cursor.fetchone()
        await conn.close()
        
        if not player_exists:
            await interaction.response.send_message(
                "❌ You need to join a faction first!\n"
                "Use `/join` to get started.",
                ephemeral=True
            )
            return
        
        # Check if user has already claimed booster rewards
        inventory = await fote_db.get_user_inventory(user_id)
        already_owns_all = all(char_id in inventory for char_id in BOOSTER_CHARACTERS) if inventory else False
        
        if already_owns_all:
            await interaction.response.send_message(
                "✅ You've already claimed your booster rewards!\n"
                "Thank you for supporting the server! 💖",
                ephemeral=True
            )
            return
        
        # Grant the characters
        added_characters = []
        all_chars = await gacha_db.get_all_characters()
        char_by_id = {c['id']: c for c in all_chars}
        
        for char_id in BOOSTER_CHARACTERS:
            if char_id not in inventory:
                # Use first active banner for tracking purposes
                banners = await gacha_db.get_active_banners()
                banner_id = banners[0]['id'] if banners else 1
                
                await fote_db.add_to_collection(user_id, char_id, banner_id)
                
                if char_id in char_by_id:
                    added_characters.append(char_by_id[char_id])
        
        if not added_characters:
            await interaction.response.send_message(
                "❌ No new characters to claim!",
                ephemeral=True
            )
            return
        
        # Create paginated view for granted characters
        class BoosterRewardsView(discord.ui.View):
            def __init__(self, cog, characters: list, claimer: discord.User):
                super().__init__(timeout=180)
                self.cog = cog
                self.characters = characters
                self.claimer = claimer
                self.page = 0
                self.update_buttons()
            
            def update_buttons(self):
                self.back_button.disabled = self.page == 0
                self.next_button.disabled = self.page == len(self.characters) - 1
            
            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray)
            async def back_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.claimer.id:
                    await btn_interaction.response.send_message("This is not your claim!", ephemeral=True)
                    return
                self.page = max(0, self.page - 1)
                self.update_buttons()
                embed = await self._create_reward_embed(self.characters[self.page], self.page)
                await btn_interaction.response.edit_message(embed=embed, view=self)
            
            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray)
            async def next_button(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.claimer.id:
                    await btn_interaction.response.send_message("This is not your claim!", ephemeral=True)
                    return
                self.page = min(len(self.characters) - 1, self.page + 1)
                self.update_buttons()
                embed = await self._create_reward_embed(self.characters[self.page], self.page)
                await btn_interaction.response.edit_message(embed=embed, view=self)
            
            async def _create_reward_embed(self, character: dict, index: int) -> discord.Embed:
                """Create an embed for a single booster reward character"""
                # Fetch collection-specific stats for this character
                char_data = await fote_db.get_character_data(user_id, character['id'])
                
                # Merge collection stats with base character data
                if char_data:
                    character = {**character, **char_data}
                                
                embed = discord.Embed(
                    title="🎉 Booster Rewards Claimed!",
                    color=discord.Color.from_rgb(*RARITY_COLORS[5])
                )
                
                if character.get('image_url'):
                    embed.set_image(url=character['image_url'])
                
                # Get tags and types for inline display
                tags = await gacha_db.get_character_tags(character['id'])
                types = await gacha_db.get_character_types(character['id'])
                
                # Build info section
                info_lines = []
                if character.get('home_series'):
                    info_lines.append(f"**Series:** {character['home_series']}")
                if tags:
                    info_lines.append(f"**Tags:** {', '.join(tags)}")
                if types:
                    info_lines.append(f"**Types:** {', '.join(types)}")
                if character.get('moveslots'):
                    info_lines.append(f"**Moveslots:** {character['moveslots']}")
                
                if info_lines:
                    embed.description = "\n".join(info_lines)
                
                # Stats table
                stats_table = construct_stat_table(character, show_gain=False, round_scaling=True)
                embed.add_field(
                    name="Stats",
                    value=f"```prolog\n{stats_table}```",
                    inline=False
                )
                
                # Footer with character name and rarity icon
                footer_text = f"{character['name']} • {index + 1} of {len(self.characters)}"
                rarity_icon = RARITY_EMOJI_IMAGE.get(character['rarity'])
                embed.set_footer(text=footer_text, icon_url=rarity_icon)
                
                return embed
        
        # Create initial embed and view
        view = BoosterRewardsView(self, added_characters, interaction.user)
        embed = await view._create_reward_embed(added_characters[0], 0)
        
        # Log the claim
        await log_event(
            bot=self.bot,
            title="Booster Rewards Claimed",
            description=f"{interaction.user.mention} claimed their booster rewards.",
            color=discord.Color.magenta(),
            fields=[
                {"name": "Characters Granted", "value": str(len(added_characters)), "inline": True}
            ]
        )
        
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # ===================== VIEW-MOVES =====================

    @app_commands.command(name="view-moves", description="View details about moves with filters")
    @app_commands.describe(name="The name of the move to view (optional)")
    @app_commands.autocomplete(name=autocomplete.move_name_autocomplete)
    async def view_moves(self, interaction: discord.Interaction, name: Optional[str] = None):
        """View all moves in a paginated embed with button-based filters."""
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        # If name is provided, show only that move with no pagination buttons.
        if name:
            move_data = await gacha_db.get_move_by_name(name)
            if not move_data:
                # Fallback to case-insensitive exact matching.
                all_moves_for_name = await gacha_db.get_all_moves()
                move_data = next((m for m in all_moves_for_name if m["name"].lower() == name.lower()), None)

            if not move_data:
                await interaction.response.send_message(
                    f"❌ Move '{name}' not found.",
                    ephemeral=True
                )
                return

            user_id = str(interaction.user.id)
            inventory = await fote_db.get_user_inventory(user_id)
            characters_with_move = await gacha_db.get_characters_learning_move(move_data["id"])

            thumbnail_url = None
            if characters_with_move and inventory:
                owned_chars = [c for c in characters_with_move if c["id"] in inventory]
                if owned_chars:
                    char_to_use = max(owned_chars, key=lambda c: c["id"])
                    thumbnail_url = char_to_use.get("icon_url")

            embed = await self._create_move_embed(move_data, interaction.user, thumbnail_url)
            await interaction.response.send_message(embed=embed)
            return

        all_moves = await gacha_db.get_all_moves()
        if not all_moves:
            await interaction.response.send_message(
                "❌ No moves found.",
                ephemeral=True
            )
            return

        class MovesPageView(discord.ui.View):
            """Paginated move browser with tag/type filtering controls."""

            def __init__(self, moves_list: list, cog_ref, user_obj: discord.User, requester: discord.User):
                super().__init__(timeout=180)
                self.all_moves = list(moves_list)
                self.filtered_moves = list(moves_list)
                self.cog_ref = cog_ref
                self.current_page = 0
                self.user = user_obj
                self.requester = requester
                self.tag_filter: Optional[str] = None
                self.type_filter: Optional[str] = None
                self.source_message: Optional[discord.Message] = None
                self._update_button_states()

            def _move_has_tag(self, move: dict, tag_name: str) -> bool:
                raw_tags = move.get("tags") or ""
                parsed_tags = [t.strip().lower() for t in str(raw_tags).split(",") if t.strip()]
                return tag_name.lower() in parsed_tags

            def _apply_filters(self):
                filtered = []
                for move in self.all_moves:
                    if self.tag_filter and not self._move_has_tag(move, self.tag_filter):
                        continue
                    if self.type_filter and (move.get("type") or "").lower() != self.type_filter.lower():
                        continue
                    filtered.append(move)

                self.filtered_moves = filtered
                if self.current_page >= len(self.filtered_moves):
                    self.current_page = max(0, len(self.filtered_moves) - 1)

            def _get_available_tags(self) -> list[str]:
                tags_set = set()
                for move in self.all_moves:
                    raw_tags = move.get("tags") or ""
                    for tag in str(raw_tags).split(","):
                        parsed = tag.strip()
                        if parsed:
                            tags_set.add(parsed)
                return sorted(tags_set, key=str.lower)

            def _get_available_types(self) -> list[str]:
                return sorted({(move.get("type") or "") for move in self.all_moves if move.get("type")}, key=str.lower)

            def _update_button_states(self):
                is_empty = len(self.filtered_moves) == 0
                has_multiple_pages = len(self.filtered_moves) > 1
                self.prev_page.disabled = is_empty or not has_multiple_pages
                self.next_page.disabled = is_empty or not has_multiple_pages
                self.clear_filters.disabled = not (self.tag_filter or self.type_filter)

            async def _get_owned_thumbnail_url(self, move_data: dict) -> Optional[str]:
                user_id = str(self.user.id)
                inventory = await fote_db.get_user_inventory(user_id)
                characters_with_move = await gacha_db.get_characters_learning_move(move_data["id"])

                if characters_with_move and inventory:
                    owned_chars = [c for c in characters_with_move if c["id"] in inventory]
                    if owned_chars:
                        char_to_use = max(owned_chars, key=lambda c: c["id"])
                        return char_to_use.get("icon_url")
                return None

            async def get_embed(self) -> discord.Embed:
                move_data = self.filtered_moves[self.current_page]
                thumbnail_url = await self._get_owned_thumbnail_url(move_data)
                embed = await self.cog_ref._create_move_embed(move_data, self.user, thumbnail_url)

                move_counter = f"Move {self.current_page + 1} of {len(self.filtered_moves)}"
                current_footer = embed.footer.text if embed.footer and embed.footer.text else None
                embed.set_footer(text=f"{current_footer} • {move_counter}" if current_footer else move_counter)
                return embed

            async def refresh_main_message(self):
                self._apply_filters()
                self._update_button_states()

                if not self.filtered_moves:
                    await self.source_message.edit(
                        content="⚠️ No moves match the active filters.",
                        view=self,
                        embed=None
                    )
                    return

                embed = await self.get_embed()
                await self.source_message.edit(content=None, embed=embed, view=self)

            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray, row=0)
            async def prev_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                total_pages = len(self.filtered_moves)
                if total_pages > 0:
                    self.current_page = (self.current_page - 1) % total_pages
                self._update_button_states()
                embed = await self.get_embed()
                await btn_interaction.response.edit_message(embed=embed, view=self)

            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray, row=0)
            async def next_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                total_pages = len(self.filtered_moves)
                if total_pages > 0:
                    self.current_page = (self.current_page + 1) % total_pages
                self._update_button_states()
                embed = await self.get_embed()
                await btn_interaction.response.edit_message(embed=embed, view=self)

            @discord.ui.button(label="Tag", style=discord.ButtonStyle.primary, row=0)
            async def filter_tag(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                available_tags = self._get_available_tags()
                if not available_tags:
                    await btn_interaction.response.send_message("No tags found to filter by.", ephemeral=True)
                    return

                parent_view = self
                parent_view.source_message = btn_interaction.message

                class FilterValueView(discord.ui.View):
                    def __init__(self, values: list[str], mode: str, page: int = 0):
                        super().__init__(timeout=180)
                        self.values = values
                        self.mode = mode
                        self.page = page
                        self.per_page = 25
                        self.total_pages = max(1, (len(self.values) + self.per_page - 1) // self.per_page)

                        self.value_select = discord.ui.Select(
                            placeholder=f"Choose {self.mode}...",
                            min_values=1,
                            max_values=1,
                            options=[]
                        )
                        self.value_select.callback = self._on_selected
                        self.add_item(self.value_select)
                        self._refresh_select()

                    @staticmethod
                    def _prettify_tag(tag: str) -> str:
                        normalized = tag.strip()
                        if normalized.lower() in {"aoe"}:
                            return normalized.upper()
                        return " ".join(word.capitalize() for word in normalized.replace("_", " ").split())

                    def _refresh_select(self):
                        start = self.page * self.per_page
                        end = min(start + self.per_page, len(self.values))
                        current_page_values = self.values[start:end]
                        self.value_select.options = [
                            discord.SelectOption(
                                label=(self._prettify_tag(v) if self.mode == "tag" else v)[:100],
                                value=v[:100]
                            )
                            for v in current_page_values
                        ]
                        self.prev_values.disabled = self.page <= 0
                        self.next_values.disabled = self.page >= (self.total_pages - 1)

                    async def _on_selected(self, select_interaction: discord.Interaction):
                        if select_interaction.user.id != interaction.user.id:
                            await select_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        selected = self.value_select.values[0]
                        if self.mode == "tag":
                            parent_view.tag_filter = selected
                        else:
                            parent_view.type_filter = selected

                        parent_view.current_page = 0
                        await parent_view.refresh_main_message()
                        await select_interaction.response.defer()
                        try:
                            await select_interaction.delete_original_response()
                        except Exception:
                            pass

                    @discord.ui.button(label="◀", style=discord.ButtonStyle.gray, row=1)
                    async def prev_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        self.page = max(0, self.page - 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                    @discord.ui.button(label="▶", style=discord.ButtonStyle.gray, row=1)
                    async def next_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        self.page = min(self.total_pages - 1, self.page + 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                await btn_interaction.response.send_message(
                    view=FilterValueView(available_tags, "tag"),
                    ephemeral=True
                )

            @discord.ui.button(label="Type", style=discord.ButtonStyle.primary, row=0)
            async def filter_type(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                available_types = self._get_available_types()
                if not available_types:
                    await btn_interaction.response.send_message("No types found to filter by.", ephemeral=True)
                    return

                parent_view = self
                parent_view.source_message = btn_interaction.message

                class FilterTypeView(discord.ui.View):
                    def __init__(self, values: list[str], page: int = 0):
                        super().__init__(timeout=180)
                        self.values = values
                        self.page = page
                        self.per_page = 25
                        self.total_pages = max(1, (len(self.values) + self.per_page - 1) // self.per_page)

                        self.value_select = discord.ui.Select(
                            placeholder="Choose type...",
                            min_values=1,
                            max_values=1,
                            options=[]
                        )
                        self.value_select.callback = self._on_selected
                        self.add_item(self.value_select)
                        self._refresh_select()

                    def _refresh_select(self):
                        start = self.page * self.per_page
                        end = min(start + self.per_page, len(self.values))
                        current_page_values = self.values[start:end]
                        self.value_select.options = [
                            discord.SelectOption(label=v[:100], value=v[:100]) for v in current_page_values
                        ]
                        self.prev_values.disabled = self.page <= 0
                        self.next_values.disabled = self.page >= (self.total_pages - 1)

                    async def _on_selected(self, select_interaction: discord.Interaction):
                        if select_interaction.user.id != interaction.user.id:
                            await select_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        parent_view.type_filter = self.value_select.values[0]
                        parent_view.current_page = 0
                        await parent_view.refresh_main_message()
                        await select_interaction.response.defer()
                        try:
                            await select_interaction.delete_original_response()
                        except Exception:
                            pass

                    @discord.ui.button(label="◀", style=discord.ButtonStyle.gray, row=1)
                    async def prev_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        self.page = max(0, self.page - 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                    @discord.ui.button(label="▶", style=discord.ButtonStyle.gray, row=1)
                    async def next_values(self, page_interaction: discord.Interaction, button: discord.ui.Button):
                        if page_interaction.user.id != interaction.user.id:
                            await page_interaction.response.send_message("This filter menu is not yours.", ephemeral=True)
                            return

                        self.page = min(self.total_pages - 1, self.page + 1)
                        self._refresh_select()
                        await page_interaction.response.edit_message(view=self)

                await btn_interaction.response.send_message(
                    view=FilterTypeView(available_types),
                    ephemeral=True
                )

            @discord.ui.button(label="Clear", style=discord.ButtonStyle.danger, row=0)
            async def clear_filters(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                self.tag_filter = None
                self.type_filter = None
                self.current_page = 0
                self.source_message = btn_interaction.message
                await self.refresh_main_message()
                await btn_interaction.response.defer()

        view = MovesPageView(all_moves, self, user_obj=interaction.user, requester=interaction.user)
        embed = await view.get_embed()
        await interaction.response.send_message(embed=embed, view=view)
        view.source_message = await interaction.original_response()

    # ===================== VIEW-ABILITIES =====================

    @app_commands.command(name="view-abilities", description="View details about abilities")
    @app_commands.describe(name="The name of the ability to view (optional)")
    @app_commands.autocomplete(name=autocomplete.ability_name_autocomplete)
    async def view_abilities(self, interaction: discord.Interaction, name: Optional[str] = None):
        """
        Display detailed information about abilities.
        - Name provided: show one ability (no buttons)
        - Name omitted: show paginated ability browser
        """
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        user_id = str(interaction.user.id)
        inventory = await fote_db.get_user_inventory(user_id)

        async def _create_ability_embed(ability_data: dict) -> discord.Embed:
            embed = discord.Embed(
                title=ability_data['name'],
                description="",
                color=discord.Color.magenta()
            )

            if ability_data.get('description'):
                embed.add_field(
                    name="Description",
                    value=ability_data['description'],
                    inline=False
                )

            characters_with_ability = await gacha_db.get_characters_with_ability(ability_data['id'])
            if characters_with_ability:
                user_owns_any = any(c['id'] in inventory for c in characters_with_ability) if inventory else False
                if user_owns_any:
                    owned_chars = [c for c in characters_with_ability if c['id'] in inventory]
                    owned_char_names = [c['name'] for c in owned_chars]
                    embed.set_footer(text=f"✨ Belongs to: {', '.join(owned_char_names)}")

                    char_to_use = max(owned_chars, key=lambda c: c['id'])
                    if char_to_use.get('icon_url'):
                        embed.set_thumbnail(url=char_to_use['icon_url'])

            return embed

        # Single-ability mode (no buttons)
        if name:
            ability_data = await gacha_db.get_ability_by_name(name)
            if not ability_data:
                all_abilities = await gacha_db.get_all_abilities()
                ability_data = next((a for a in all_abilities if a['name'].lower() == name.lower()), None)

            if not ability_data:
                await interaction.response.send_message(
                    f"❌ Ability '{name}' not found.",
                    ephemeral=True
                )
                return

            embed = await _create_ability_embed(ability_data)
            await interaction.response.send_message(embed=embed)
            return

        # Paginated browsing mode
        all_abilities = await gacha_db.get_all_abilities()
        if not all_abilities:
            await interaction.response.send_message(
                "❌ No abilities found.",
                ephemeral=True
            )
            return

        class AbilitiesPageView(discord.ui.View):
            def __init__(self, abilities_list: list, page: int = 0):
                super().__init__(timeout=180)
                self.abilities = abilities_list
                self.current_page = page
                self._update_button_states()

            def _update_button_states(self):
                has_multiple_pages = len(self.abilities) > 1
                self.prev_page.disabled = not has_multiple_pages
                self.next_page.disabled = not has_multiple_pages

            async def get_embed(self) -> discord.Embed:
                ability_data = self.abilities[self.current_page]
                embed = await _create_ability_embed(ability_data)

                counter = f"Ability {self.current_page + 1} of {len(self.abilities)}"
                current_footer = embed.footer.text if embed.footer and embed.footer.text else None
                embed.set_footer(text=f"{current_footer} • {counter}" if current_footer else counter)
                return embed

            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray)
            async def prev_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != interaction.user.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                total_pages = len(self.abilities)
                if total_pages > 0:
                    self.current_page = (self.current_page - 1) % total_pages
                self._update_button_states()
                embed = await self.get_embed()
                await btn_interaction.response.edit_message(embed=embed, view=self)

            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray)
            async def next_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != interaction.user.id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return

                total_pages = len(self.abilities)
                if total_pages > 0:
                    self.current_page = (self.current_page + 1) % total_pages
                self._update_button_states()
                embed = await self.get_embed()
                await btn_interaction.response.edit_message(embed=embed, view=self)

        view = AbilitiesPageView(all_abilities)
        embed = await view.get_embed()
        await interaction.response.send_message(embed=embed, view=view)

    # ===================== GACHA-STATS =====================
    @app_commands.command(name="gacha-stats", description="View player or faction gacha stats")
    @app_commands.describe(
        faction="Faction to view",
        user="Specific user to view stats for",
    )
    @app_commands.autocomplete(faction=autocomplete.faction_name_autocomplete)
    async def view_gacha_stats(
        self,
        interaction: discord.Interaction,
        faction: Optional[str] = None,
        user: Optional[discord.User] = None,
    ):
        """View paginated gacha stats for a user or faction."""
        if not in_faction_category(interaction):
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE,
                ephemeral=True
            )
            return
        if not await ensure_not_faction_chat_channel(interaction):
            return

        async def _fetch_player_stats(target_user_id: str) -> tuple[Optional[str], Optional[str], dict, int]:
            conn = await fote_db.get_async_connection()
            try:
                async with conn.execute(
                    "SELECT username, faction, player_gacha_stats, gauntlet_points FROM players WHERE player_id = ?",
                    (target_user_id,),
                ) as cursor:
                    row = await cursor.fetchone()
            finally:
                await conn.close()

            if not row:
                return None, None, {}, 0

            username = row[0]
            faction_name = row[1]
            raw_stats = row[2]
            try:
                parsed = json.loads(raw_stats) if raw_stats else {}
            except (json.JSONDecodeError, TypeError):
                parsed = {}
            gauntlet_points = _safe_int(row[3])
            return username, faction_name, parsed if isinstance(parsed, dict) else {}, gauntlet_points

        async def _fetch_faction_stats(target_faction_name: str) -> tuple[Optional[str], dict]:
            conn = await fote_db.get_async_connection()
            try:
                async with conn.execute(
                    "SELECT faction_name, faction_gacha_stats FROM factions WHERE LOWER(faction_name) = LOWER(?)",
                    (target_faction_name,),
                ) as cursor:
                    row = await cursor.fetchone()
            finally:
                await conn.close()

            if not row:
                return None, {}

            raw_stats = row[1]
            try:
                parsed = json.loads(raw_stats) if raw_stats else {}
            except (json.JSONDecodeError, TypeError):
                parsed = {}
            return str(row[0]), parsed if isinstance(parsed, dict) else {}

        def _safe_int(value: object) -> int:
            try:
                return int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return 0

        def _safe_float(value: object) -> float:
            try:
                return float(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return 0.0

        def _overall_mode_stats(stats_payload: dict) -> dict:
            base_modes = ["1v1", "singles", "doubles"]
            base_stats = [
                _mode_stats(stats_payload, mode)
                for mode in base_modes
            ]
            if not base_stats:
                return {
                    "wins": 0,
                    "losses": 0,
                    "win_loss_ratio": 0.0,
                    "kos": 0,
                    "defeats": 0,
                    "ko_defeat_ratio": 0.0,
                }

            total_wins = sum(_safe_int(item.get("wins", 0)) for item in base_stats)
            total_losses = sum(_safe_int(item.get("losses", 0)) for item in base_stats)
            total_kos = sum(_safe_int(item.get("kos", 0)) for item in base_stats)
            total_defeats = sum(_safe_int(item.get("defeats", 0)) for item in base_stats)

            return {
                "wins": total_wins,
                "losses": total_losses,
                "win_loss_ratio": round((total_wins / total_losses) if total_losses > 0 else float(total_wins), 2),
                "kos": total_kos,
                "defeats": total_defeats,
                "ko_defeat_ratio": round((total_kos / total_defeats) if total_defeats > 0 else float(total_kos), 2),
            }

        def _mode_stats(stats_payload: dict, mode: str) -> dict:
            pvp = stats_payload.get("pvp") if isinstance(stats_payload, dict) else {}
            if not isinstance(pvp, dict):
                pvp = {}
            # Always derive overall from summed base modes to avoid stale/averaged stored values.
            bucket = _overall_mode_stats(stats_payload) if mode == "overall" else pvp.get(mode)
            if not isinstance(bucket, dict):
                bucket = {}
            if mode == "overall":
                wins = _safe_int(bucket.get("wins", 0))
                losses = _safe_int(bucket.get("losses", 0))
                kos = _safe_int(bucket.get("kos", 0))
                defeats = _safe_int(bucket.get("defeats", 0))
            else:
                wins = _safe_int(bucket.get("wins", 0))
                losses = _safe_int(bucket.get("losses", 0))
                kos = _safe_int(bucket.get("kos", 0))
                defeats = _safe_int(bucket.get("defeats", 0))
            wl = _safe_float(bucket.get("win_loss_ratio", (wins / losses if losses > 0 else float(wins))))
            kd = _safe_float(bucket.get("ko_defeat_ratio", (kos / defeats if defeats > 0 else float(kos))))
            return {
                "wins": wins,
                "losses": losses,
                "win_loss_ratio": round(wl, 2),
                "kos": kos,
                "defeats": defeats,
                "ko_defeat_ratio": round(kd, 2),
            }

        def _gauntlet_stats(stats_payload: dict) -> dict:
            if not isinstance(stats_payload, dict):
                return {
                    "wins": 0,
                    "losses": 0,
                    "win_loss_ratio": 0.0,
                    "kos": 0,
                    "defeats": 0,
                    "ko_defeat_ratio": 0.0,
                }

            bucket = stats_payload.get("gauntlet")
            if not isinstance(bucket, dict):
                bucket = {}

            wins = _safe_int(bucket.get("wins", 0))
            losses = _safe_int(bucket.get("losses", 0))
            kos = _safe_int(bucket.get("kos", 0))
            defeats = _safe_int(bucket.get("defeats", 0))

            wl = _safe_float(bucket.get("win_loss_ratio", (wins / losses if losses > 0 else float(wins))))
            kd = _safe_float(bucket.get("ko_defeat_ratio", (kos / defeats if defeats > 0 else float(kos))))

            return {
                "wins": wins,
                "losses": losses,
                "win_loss_ratio": round(wl, 2),
                "kos": kos,
                "defeats": defeats,
                "ko_defeat_ratio": round(kd, 2),
            }

        target_scope = "user"
        resolved_name = ""
        resolved_faction_name: str | None = None
        thumbnail_url: str | None = None
        stats_payload: dict = {}
        lifetime_gauntlet_points: int | None = None

        # Hierarchy: user > faction > self
        if user is not None:
            target_scope = "user"
            resolved_name = user.display_name
            thumbnail_url = str(user.display_avatar.url)
            db_username, db_faction, stats_payload, lifetime_gauntlet_points = await _fetch_player_stats(str(user.id))
            if db_username is None:
                await interaction.response.send_message(
                    f"❌ No player record found for {user.mention}.",
                    ephemeral=True,
                )
                return
            if db_faction:
                resolved_faction_name = str(db_faction)
        elif faction:
            target_scope = "faction"
            fetched_faction_name, stats_payload = await _fetch_faction_stats(faction)
            if not fetched_faction_name:
                await interaction.response.send_message(
                    f"❌ Faction '{faction}' not found.",
                    ephemeral=True,
                )
                return
            resolved_name = fetched_faction_name

            faction_icon = None
            for faction_key, icon_url in FACTION_ICONS.items():
                if str(faction_key).strip().lower() == str(resolved_name).strip().lower():
                    faction_icon = icon_url
                    break
            thumbnail_url = str(faction_icon) if faction_icon else None
        else:
            target_scope = "user"
            resolved_name = interaction.user.display_name
            thumbnail_url = str(interaction.user.display_avatar.url)
            db_username, db_faction, stats_payload, lifetime_gauntlet_points = await _fetch_player_stats(str(interaction.user.id))
            if db_username is None:
                await interaction.response.send_message(
                    "❌ You don't have a player record yet.",
                    ephemeral=True,
                )
                return
            if db_faction:
                resolved_faction_name = str(db_faction)

        total_rolls = _safe_int(stats_payload.get("total_rolls", 0)) if isinstance(stats_payload, dict) else 0
        pity_drops = _safe_int(stats_payload.get("pity_drops", 0)) if isinstance(stats_payload, dict) else 0

        page_titles = ["🎲 Pull Stats", "⚔️ Battle Stats", "🗻 Gauntlet Stats"]

        class GachaStatsView(discord.ui.View):
            def __init__(self, requester_id: int):
                super().__init__(timeout=180)
                self.requester_id = requester_id
                self.page = 0
                self._update_buttons()

            def _update_buttons(self):
                self.prev_page.disabled = self.page == 0
                self.next_page.disabled = self.page == 2

            def _build_pull_embed(self) -> discord.Embed:
                embed = discord.Embed(
                    title=f"{page_titles[0]} • {resolved_name}",
                    color=discord.Color.magenta(),
                )
                embed.add_field(name="Total Rolls", value=f"**{total_rolls}**", inline=False)
                embed.add_field(name="Pity Drops", value=f"**{pity_drops}**", inline=False)
                return embed

            def _build_battle_embed(self) -> discord.Embed:
                embed = discord.Embed(
                    title=f"{page_titles[1]} • {resolved_name}",
                    color=discord.Color.magenta(),
                )

                for mode in ["overall", "1v1", "singles", "doubles"]:
                    mode_stats = _mode_stats(stats_payload, mode)
                    label = "Overall" if mode == "overall" else ("1v1" if mode == "1v1" else mode.title())

                    def _fmt_metric(metric_value: object) -> str:
                        return str(_safe_int(metric_value))

                    value = "\n".join(
                        [
                            f"Wins: **{_fmt_metric(mode_stats['wins'])}**",
                            f"Losses: **{_fmt_metric(mode_stats['losses'])}**",
                            f"Win/Loss Ratio: **{mode_stats['win_loss_ratio']:.2f}**",
                            f"KOs: **{_fmt_metric(mode_stats['kos'])}**",
                            f"Defeats: **{_fmt_metric(mode_stats['defeats'])}**",
                            f"KO/Defeat Ratio: **{mode_stats['ko_defeat_ratio']:.2f}**",
                        ]
                    )
                    embed.add_field(name=label, value=value, inline=False)

                return embed

            def _build_gauntlet_embed(self) -> discord.Embed:
                embed = discord.Embed(
                    title=f"{page_titles[2]} • {resolved_name}",
                    color=discord.Color.magenta(),
                )

                gauntlet = _gauntlet_stats(stats_payload)

                value = "\n".join(
                    [
                        f"Wins: **{_safe_int(gauntlet['wins'])}**",
                        f"Losses: **{_safe_int(gauntlet['losses'])}**",
                        f"Win/Loss Ratio: **{gauntlet['win_loss_ratio']:.2f}**",
                        f"KOs: **{_safe_int(gauntlet['kos'])}**",
                        f"Defeats: **{_safe_int(gauntlet['defeats'])}**",
                        f"KO/Defeat Ratio: **{gauntlet['ko_defeat_ratio']:.2f}**",
                    ]
                )
                embed.add_field(name="Overall", value=value, inline=False)

                gp_value = str(lifetime_gauntlet_points) if lifetime_gauntlet_points is not None else "N/A"
                embed.add_field(name="Lifetime Gauntlet Points", value=f"**{gp_value}**", inline=False)
                return embed

            def build_embed(self) -> discord.Embed:
                if self.page == 0:
                    embed = self._build_pull_embed()
                elif self.page == 1:
                    embed = self._build_battle_embed()
                else:
                    embed = self._build_gauntlet_embed()

                if thumbnail_url:
                    embed.set_thumbnail(url=thumbnail_url)

                footer_text = f"Page {self.page + 1} of 3"
                if target_scope == "user" and resolved_faction_name:
                    footer_text = f"Faction: {resolved_faction_name} • {footer_text}"
                embed.set_footer(text=footer_text)
                return embed

            @discord.ui.button(label="◀", style=discord.ButtonStyle.gray)
            async def prev_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester_id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return
                self.page = max(0, self.page - 1)
                self._update_buttons()
                await btn_interaction.response.edit_message(embed=self.build_embed(), view=self)

            @discord.ui.button(label="▶", style=discord.ButtonStyle.gray)
            async def next_page(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                if btn_interaction.user.id != self.requester_id:
                    await btn_interaction.response.send_message("This is not your command!", ephemeral=True)
                    return
                self.page = min(2, self.page + 1)
                self._update_buttons()
                await btn_interaction.response.edit_message(embed=self.build_embed(), view=self)

        view = GachaStatsView(requester_id=interaction.user.id)
        await interaction.response.send_message(embed=view.build_embed(), view=view)
    

    # ----- HELPER METHODS -----

    async def _perform_roll(self, banner_id: int) -> Optional[dict]:
        """
        Perform a single gacha roll
        Returns a random character based on rarity rates
        """
        # Get characters in the banner
        character_ids = await gacha_db.get_banner_characters(banner_id)
        
        if not character_ids:
            return None
        
        # Determine rarity based on pull rates
        rand = random.randint(1, 100)
        cumulative = 0
        selected_rarity = 1
        
        for rarity, rate in sorted(PULL_RATES.items(), reverse=True):
            cumulative += rate
            if rand <= cumulative:
                selected_rarity = rarity
                break
        
        # Get all characters of the selected rarity in this banner
        all_chars = await gacha_db.get_all_characters()
        banner_chars = [c for c in all_chars if c['id'] in character_ids and c['rarity'] == selected_rarity]
        
        if not banner_chars:
            # Fallback to any character in banner if no match
            banner_chars = [c for c in all_chars if c['id'] in character_ids]
        
        # Select random character
        return random.choice(banner_chars) if banner_chars else None

    async def _claim_pity(self, user_id: str, banner_id: int, pity_char_id: int, pity_cost: int, is_maxed: bool = False) -> Optional[dict]:
        """Claim a pity guarantee character"""
        # Subtract pity cost from pity meter
        current_pity = await fote_db.get_pity_meter(user_id)
        new_pity = current_pity - pity_cost
        await fote_db.set_pity_meter(user_id, new_pity)
        
        # Add pity character to inventory (or refund if maxed)
        if is_maxed:
            await fote_db.add_stardust(user_id, STARDUST_REFUND)
        else:
            await fote_db.add_to_collection(user_id, pity_char_id, banner_id)
        
        # Recalculate pity cost in case banner changed
        character = await gacha_db.get_character_by_id(pity_char_id)
        if character:
            target_rarity = character['rarity']
            new_pity_cost = await gacha_db.calculate_pity_cost(banner_id, target_rarity)
            await fote_db.set_pity_character_cost(user_id, new_pity_cost)
        
        return character

    async def _create_character_embed(self, character: dict, title: str, star_display: str = "", *, refund_amount: int = 0, stat_options: Optional[dict] = None, add_stats_field: bool = True) -> discord.Embed:
        """
        Create a formatted embed for displaying a character
        If add_stats_field is False, caller is responsible for adding stats field later
        """
        stat_options = stat_options or {}
        # Build description with name+rarity first, then series, tags, types, and stats table
        tags = await gacha_db.get_character_tags(character['id'])
        types = await gacha_db.get_character_types(character['id'])
        # Header: character name and rarity shown first
        rarity_value = character.get('rarity', 1)
        try:
            rarity_key = int(rarity_value)
        except (TypeError, ValueError):
            rarity_key = 1
        name_value = character.get('name', 'Unknown')
        header_parts = [RARITY_EMOJI.get(rarity_key, ""), f"**{name_value}**"]
        if star_display:
            header_parts.append(star_display)
        if refund_amount:
            header_parts.append(f"(+{refund_amount} Stardust)")
        header_line = " ".join(part for part in header_parts if part)

        description_lines = []
        if title:
            description_lines.append(title)
        if character.get('home_series'):
            description_lines.append(f"**Series:** {character['home_series']}")
        if tags:
            description_lines.append(f"**Tags:** {', '.join(tags)}")
        if types:
            description_lines.append(f"**Types:** {', '.join(types)}")
        if character.get('moveslots'):
            description_lines.append(f"**Moveslots:** {character['moveslots']}")
        if character.get('banner_name'):
            description_lines.append(f"Banner: {character['banner_name']}")

        embed = discord.Embed(
            title=header_line,
            description="\n".join(description_lines),
            color=discord.Color.from_rgb(*RARITY_COLORS.get(rarity_key, RARITY_COLORS[1]))
        )
        
        # Add stats as a field if requested
        if add_stats_field:
            stats_table = construct_stat_table(character, **stat_options)
            embed.add_field(
                name="Stats",
                value=f"```prolog\n{stats_table}```",
                inline=False
            )

        # Use full image like view-character when available
        if character.get('image_url'):
            embed.set_image(url=character['image_url'])

        return embed
    
    async def _create_move_embed(self, move_data: dict, user: discord.User, thumbnail_url: str = None) -> discord.Embed:
        """Helper method to create a move embed"""
        # Get type information
        type_info = await gacha_db.get_type_info(move_data['type_id'])
        type_name = type_info['type_name'] if type_info else "Unknown"
        attribute = move_data.get('attribute', 'Unknown')
        
        # Build description
        description_parts = []
        description_parts.append(f"**Type:** {type_name}")
        description_parts.append(f"**Attribute:** {attribute.capitalize()}")
        
        # Power and Accuracy
        power = move_data.get('power')
        accuracy = move_data.get('accuracy')
        
        if power is not None:
            description_parts.append(f"**Power:** {power}")
        
        if accuracy is not None:
            description_parts.append(f"**Accuracy:** {accuracy}%")
        
        # Cooldown
        cooldown = move_data.get('cooldown', 0)
        cooldown_display = f"{cooldown}" if cooldown > 0 else "0"
        description_parts.append(f"**Cooldown:** {cooldown_display}")
        
        # Create embed with magenta color
        embed = discord.Embed(
            title=move_data['name'],
            description="\n".join(description_parts),
            color=discord.Color.magenta()
        )
        
        # Set thumbnail if provided
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)
        
        # Add move description if available
        if move_data.get('description'):
            embed.add_field(
                name="Description",
                value=move_data['description'],
                inline=False
            )
        
        # Add tags if available (replace underscores with spaces and capitalize)
        if move_data.get('tags'):
            tags = move_data['tags']
            # Split by comma, replace underscores with spaces, capitalize each word, and rejoin
            if isinstance(tags, str):
                def prettify_tag(tag):
                    # Replace underscores with spaces and capitalize each word
                    return ' '.join(word.capitalize() for word in tag.strip().replace('_', ' ').split())
                prettified_tags = ", ".join(prettify_tag(tag) for tag in tags.split(","))
            else:
                prettified_tags = tags
            embed.add_field(
                name="Tags",
                value=prettified_tags,
                inline=False
            )
        
        # Check if this is a unique (character-specific) move
        if move_data.get('is_character_specific'):
            # Check if user owns any character that learns this move
            user_id = str(user.id)
            inventory = await fote_db.get_user_inventory(user_id)
            
            characters_learning = await gacha_db.get_characters_learning_move(move_data['id'])
            if characters_learning:
                # Only show who learns it if user owns at least one of them
                user_owns_any = any(c['id'] in inventory for c in characters_learning) if inventory else False
                
                if user_owns_any:
                    # Only show characters the user owns
                    owned_char_names = [c['name'] for c in characters_learning if c['id'] in inventory]
                    footer_text = f"✨ Unique Move • {', '.join(owned_char_names)}"
                    embed.set_footer(text=footer_text)
                else:
                    # Show generic unique move indicator if user doesn't own anyone who learns it
                    embed.set_footer(text="✨ Unique Move")
        
        return embed

# =============== COG SETUP ===============

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        Initializes gacha database
        """
        print("🎲 Gacha cog loaded successfully!")

async def setup(bot: commands.Bot):
    """
    Load the GachaCog into the bot
    
    Args:
        bot: The bot instance
    """
    await bot.add_cog(GachaCog(bot))