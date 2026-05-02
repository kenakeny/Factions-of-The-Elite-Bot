"""
Main Discord Cog for The Dragon's Awakening game
Handles game commands and interactions.

Key rules enforced here:
  • An admin must run /activate_game before anyone can play in this guild.
  • Each player gets exactly MAX_BOARDS (5) boards per game session.
  • The game ends ONLY when the player cashes out on their 5th board.
  • Face card abilities are activated at start_game(ability=True), not mid-game.
  • During an active exam, the pre-game Hoard shows 3 random items only.
"""

import discord
from discord.ext import commands
from discord import app_commands
import random
import asyncio
from typing import Optional, Dict
from cogs.exams.game_logic import (
    GameState, Grid, Tile, TileType, FaceCardAbilities,
    PrinceProfile, HoardItem, Contract, MAX_BOARDS,
)
from cogs.exams.data_manager import DataManager
from cogs.exams.ui_builder import UIBuilder
from config import FACTION_ROLES, FACTION_CATEGORY_ID, CATEGORY_ERROR_MESSAGE
from utils.dragon_logger import log_event, log_to_thread, create_session_thread, log_game_event

# Maps FOTE DB face_card strings to Dragon's Awakening ability enums.
# Only these three cards have Dragon's Awakening abilities.
DRAGON_CARD_ABILITIES: dict[str, FaceCardAbilities] = {
    "King of Diamonds": FaceCardAbilities.KING_OF_DIAMONDS,
    "Queen of Spades":  FaceCardAbilities.QUEEN_OF_SPADES,
    "Jack of Clubs":    FaceCardAbilities.JACK_OF_CLUBS,
}

# Correct starting charges for each hoard item
ITEM_CHARGES: dict[HoardItem, int] = {
    HoardItem.IMPERIAL_COMMISSIONER_LENS: 1,
    HoardItem.EMPERORS_SURVEY:            1,
    HoardItem.EMPERORS_GOWN:              1,
    HoardItem.DRAGON_QI_SHIELD:           2,
    HoardItem.DRAGONS_GREED_SEAL:         2,
    HoardItem.FORBIDDEN_HOARD_TOKEN:      1,
}


class DragonAwakening(commands.Cog):
    """Main cog for The Dragon's Awakening game"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.data = DataManager()
        self.ui = UIBuilder()
        self.active_games: Dict[int, GameState] = {}
        self.princes: Dict[int, PrinceProfile] = {}

    # ── Helper: activation guard ──────────────────────────────────────────

    async def _check_activated(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This game can only be played inside a server.",
                ephemeral=True,
            )
            return False
        channel = interaction.channel
        if channel is None or channel.category_id != FACTION_CATEGORY_ID:
            await interaction.response.send_message(
                CATEGORY_ERROR_MESSAGE, ephemeral=True
            )
            return False
        if not self.data.is_game_activated(interaction.guild_id):
            await interaction.response.send_message(
                "🔒 The Dragon's Awakening hasn't been activated in this server yet.\n"
                "Ask a server admin to run `/activate_game` first.",
                ephemeral=True,
            )
            return False
        return True

    def _get_game_state(self, user_id: int) -> "GameState | None":
        if user_id in self.active_games:
            return self.active_games[user_id]
        game_state = self.data.load_game_state(user_id)
        if game_state:
            self.active_games[user_id] = game_state
        return game_state

    # ── Admin Commands ────────────────────────────────────────────────────

    @app_commands.command(
        name="activate_game",
        description="[Admin] Activate The Dragon's Awakening in this server"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def activate_game(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command must be used inside a server.", ephemeral=True,
            )
            return
        activated = self.data.activate_game(interaction.guild_id, interaction.user.id)
        exam_started = self.data.start_exam(interaction.guild_id, interaction.user.id)

        if not activated and not exam_started:
            await interaction.response.send_message(
                "⚠️ The game is already activated and an exam is already running.", ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="🐉 Dragon's Awakening — Activated!",
            description=(
                "The game is now live in this server.\n"
                f"Players may start a session with `/start_game`.\n\n"
                f"Each player has **{MAX_BOARDS} boards** per session. "
                "The game ends after cashing out the final board.\n\n"
                "⚔️ **Competitive exam is now active.** "
                "Rankings and accolades are tracked automatically."
            ),
            color=discord.Color.from_rgb(255, 100, 0),
        )
        embed.set_footer(text=f"Activated by {interaction.user.display_name}")
        await interaction.response.send_message(embed=embed)
        asyncio.create_task(log_event(self.bot,
            title="🐉 Game Activated",
            description=f"Dragon's Awakening activated in **{interaction.guild.name}**",
            color=discord.Color.green(),
            fields=[{"name": "Admin", "value": str(interaction.user), "inline": True}],
        ))

    @app_commands.command(
        name="deactivate_game",
        description="[Admin] Deactivate The Dragon's Awakening in this server"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def deactivate_game(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command must be used inside a server.", ephemeral=True,
            )
            return
        success = self.data.deactivate_game(interaction.guild_id)
        if success:
            await interaction.response.send_message(
                "🔒 The Dragon's Awakening has been deactivated. "
                "No new sessions can be started until re-activated.",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🔒 Game Deactivated",
                description=f"Dragon's Awakening deactivated in **{interaction.guild.name}**",
                color=discord.Color.dark_grey(),
                fields=[{"name": "Admin", "value": str(interaction.user), "inline": True}],
            ))
        else:
            await interaction.response.send_message(
                "⚠️ The game isn't currently activated in this server.", ephemeral=True,
            )

    @activate_game.error
    @deactivate_game.error
    async def admin_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message(
                "❌ You need **Administrator** permissions to use this command.",
                ephemeral=True,
            )

    # ── Exam Commands ──────────────────────────────────────────────────────

    @app_commands.command(
        name="end_exam",
        description="[Admin] End the active exam and reveal final results"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def end_exam(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("❌ Server-only command.", ephemeral=True)
            return

        # Force-cashout any mid-game participants before closing the exam
        exam_session = self.data.get_exam_session(interaction.guild_id)
        if exam_session and exam_session.get("active"):
            for uid_str in exam_session.get("participants", {}):
                uid = int(uid_str)
                game = self._get_game_state(uid)
                if game is None:
                    continue
                if not game.board_cashed_out:
                    game.cash_out()
                unsynced = game.total_influence - game.influence_synced
                if unsynced > 0:
                    self.data.add_influence(uid, unsynced)
                    game.influence_synced = game.total_influence
                self.data.update_exam_result(
                    interaction.guild_id, uid,
                    game.total_influence, game.total_disaster_penalty,
                )
                self.data.mark_session_completed(uid)
                self.active_games.pop(uid, None)
                self.data.delete_game_state(uid)

        results = self.data.end_exam(interaction.guild_id)
        if results is None:
            await interaction.response.send_message(
                "⚠️ No active exam found.", ephemeral=True
            )
            return
        standings = self.data.get_exam_standings(interaction.guild_id)
        karma = self.data.get_exam_karma_leader(interaction.guild_id)
        embed = self.ui.create_exam_results_embed(standings, karma)
        await interaction.response.send_message(embed=embed)

        # Post accolades as a follow-up so they're prominent and public
        final_influence = results.get("final_influence", {})
        disaster_totals = results.get("disaster_totals", {})
        usernames = results.get("usernames", {})
        participants = results.get("participants", {})
        if final_influence and usernames:
            accolades = discord.Embed(
                title="🏅 Exam Accolades",
                color=discord.Color.purple(),
            )
            top_uid = max(final_influence, key=lambda k: final_influence[k])
            accolades.add_field(
                name="👑 Most Influential — Heir to the Dragon Throne",
                value=f"<@{top_uid}> — **{final_influence[top_uid]}** influence",
                inline=False,
            )
            if disaster_totals:
                karma_uid = max(disaster_totals, key=lambda k: disaster_totals[k])
                accolades.add_field(
                    name="💀 Hated by Karma — Lady Karma's Favourite",
                    value=f"<@{karma_uid}> — **{disaster_totals[karma_uid]}** total disaster penalty",
                    inline=False,
                )
            rows = sorted(
                [(uid_str, final_influence.get(uid_str, 0)) for uid_str in participants],
                key=lambda x: x[1], reverse=True,
            )
            medals = ["🥇", "🥈", "🥉"]
            lines = []
            for i, (uid_str, inf) in enumerate(rows):
                prefix = medals[i] if i < 3 else f"{i+1}."
                faction = participants.get(uid_str, "?")
                lines.append(f"{prefix} <@{uid_str}> [{faction}] — {inf} influence")
            accolades.add_field(name="📋 Final Standings", value="\n".join(lines), inline=False)

            # Faction rankings — group exam participants by their registered faction
            faction_scores: dict[str, list[int]] = {}
            for uid_str, faction in participants.items():
                faction_scores.setdefault(faction, []).append(final_influence.get(uid_str, 0))
            faction_ranked = sorted(
                [
                    (faction, sorted(scores, reverse=True))
                    for faction, scores in faction_scores.items()
                ],
                key=lambda x: sum(x[1][:8]) / 8 if x[1] else 0,
                reverse=True,
            )
            if faction_ranked:
                faction_lines = []
                for i, (faction, scores) in enumerate(faction_ranked):
                    top8 = scores[:8]
                    avg = sum(top8) / 8 if top8 else 0.0
                    prefix = medals[i] if i < 3 else f"{i+1}."
                    faction_lines.append(f"{prefix} **{faction}** — avg **{avg:.1f}** inf ({len(top8)} members)")
                accolades.add_field(name="⚔️ Faction Rankings", value="\n".join(faction_lines), inline=False)

            await interaction.followup.send(embed=accolades)

        winner = standings[0] if standings else None
        asyncio.create_task(log_event(self.bot,
            title="🏁 Exam Ended",
            description=f"Exam concluded in **{interaction.guild.name}**",
            color=discord.Color.gold(),
            fields=[
                {"name": "Ended by", "value": str(interaction.user), "inline": True},
                {"name": "Participants", "value": str(len(standings)), "inline": True},
                {"name": "Winner", "value": f"{winner[0]} — {winner[1]} inf" if winner else "N/A", "inline": True},
            ],
        ))

    @end_exam.error
    async def exam_admin_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message(
                "❌ You need **Administrator** permissions to use this command.",
                ephemeral=True,
            )

    @app_commands.command(
        name="dragonleaderboard",
        description="View current exam standings and influence rankings"
    )
    async def dragonleaderboard(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return
        if not self.data.is_exam_active(interaction.guild_id):
            await interaction.response.send_message(
                "❌ No active exam right now.", ephemeral=True
            )
            return
        session = self.data.get_exam_session(interaction.guild_id) or {}
        participants = session.get("participants", {})
        usernames = session.get("usernames", {})
        final_influence = session.get("final_influence", {})
        rows = []
        for uid_str, faction in participants.items():
            uid = int(uid_str)
            name = usernames.get(uid_str, f"Player {uid}")
            game = self.active_games.get(uid) or self.data.load_game_state(uid)
            if game:
                stats_live = self.data.get_player_stats(uid)
                unsynced = game.total_influence - game.influence_synced
                effective = stats_live.total_influence + unsynced
            else:
                effective = final_influence.get(uid_str, 0)
            rows.append((name, effective, faction))
        rows.sort(key=lambda x: x[1], reverse=True)
        embed = self.ui.create_exam_standings_embed(rows, exam_active=True)
        await interaction.response.send_message(embed=embed)

    # ── Game Commands ─────────────────────────────────────────────────────

    @app_commands.command(
        name="start_game",
        description="Start or advance a Dragon's Awakening session"
    )
    @app_commands.describe(
        ability="Activate your face card ability on this board (checked against your FOTE card)"
    )
    async def start_game(
        self,
        interaction: discord.Interaction,
        ability: Optional[bool] = False,
    ):
        if not await self._check_activated(interaction):
            return

        user_id = interaction.user.id

        # ── Hard block after session completion ───────────────────────────
        stats = self.data.get_player_stats(user_id)
        if stats.session_completed:
            await interaction.response.send_message(
                "🔒 Your Dragon's Awakening session is complete.\n"
                "You have played all 5 boards. Wait for an admin to open the next event.",
                ephemeral=True,
            )
            return

        # ── Continue an existing cashed-out session ───────────────────────
        existing = self._get_game_state(user_id)
        if existing and existing.board_cashed_out:
            # Block if waiting for Jack's linked board to complete
            pending_link = self.data.get_pending_link(user_id)
            if pending_link and pending_link["partner_id"] == user_id and pending_link["partner_accepted"]:
                await interaction.response.send_message(
                    "⏳ You've accepted a board link — wait for the Jack of Clubs holder to "
                    "complete the shared board. Your slot will be consumed automatically.",
                    ephemeral=True,
                )
                return

            if existing.is_game_over():
                await interaction.response.send_message(
                    "⚠️ Your session is already complete. Check `/dragonleaderboard`!",
                    ephemeral=True,
                )
                return

            prince = self.princes.get(user_id)

            # Recover PrinceProfile from FOTE DB if it was lost (e.g. bot restart)
            if prince is None:
                fote_card_name = await self.data.get_fote_face_card(user_id)
                recovered_ability = DRAGON_CARD_ABILITIES.get(fote_card_name) if fote_card_name else None
                prince = PrinceProfile(
                    user_id=user_id,
                    face_card=recovered_ability,
                    ability_used=existing.face_card_ability_used,
                )
                self.princes[user_id] = prince

            # Auto-force Jack link: if a ready link exists and ability not yet used,
            # treat it as ability=True so the player doesn't have to remember the flag
            if (
                not ability
                and prince.face_card == FaceCardAbilities.JACK_OF_CLUBS
                and not prince.ability_used
            ):
                _auto_link = self.data.get_pending_link(user_id)
                if _auto_link and self.data.is_link_ready(user_id):
                    ability = True

            # Validate ability request
            if ability:
                if not prince.face_card:
                    await interaction.response.send_message(
                        "❌ No face card ability available for this session.", ephemeral=True
                    )
                    return
                if prince.ability_used:
                    await interaction.response.send_message(
                        "❌ You've already used your face card ability this session.", ephemeral=True
                    )
                    return
                if prince.face_card == FaceCardAbilities.JACK_OF_CLUBS:
                    link = self.data.get_pending_link(user_id)
                    if not link or not self.data.is_link_ready(user_id):
                        await interaction.response.send_message(
                            "❌ No accepted board link ready.\n"
                            "Use `/link_board @partner` and have them run `/accept_link` first.",
                            ephemeral=True,
                        )
                        return

            # Build new grid
            link = self.data.get_pending_link(user_id)
            if ability and prince and prince.face_card == FaceCardAbilities.JACK_OF_CLUBS and link and self.data.is_link_ready(user_id):
                new_grid = GameState.deserialize_grid(link["grid_data"])
                existing.jack_partner_id = (
                    link["partner_id"] if link["initiator_id"] == user_id
                    else link["initiator_id"]
                )
            else:
                new_grid = Grid()
                existing.jack_partner_id = None

            existing.advance_to_next_board(new_grid)

            # Apply pending hoard item (in-memory or persisted to DB)
            pending_item = getattr(prince, "pending_hoard_item", None) if prince else None
            if pending_item is None:
                stats = self.data.get_player_stats(user_id)
                if stats.pending_hoard_item:
                    try:
                        pending_item = HoardItem(stats.pending_hoard_item)
                    except ValueError:
                        pending_item = None
            if pending_item is not None:
                existing.active_items[pending_item.value] = ITEM_CHARGES.get(pending_item, 1)
                self.data.clear_pending_hoard_item(user_id)
                if prince:
                    prince.pending_hoard_item = None

            # Apply Queen buff before saving
            if ability and prince.face_card == FaceCardAbilities.QUEEN_OF_SPADES:
                existing.queen_mode_active = True
                existing.face_card_ability_used = True
                prince.use_ability()

            self.data.save_game_state(user_id, existing)

            # King: auto-solve the new board immediately
            if ability and prince.face_card == FaceCardAbilities.KING_OF_DIAMONDS:
                existing.face_card_ability_used = True
                prince.use_ability()
                await self._king_solve_board(interaction, existing)
                return

            # Jack: mark ability used (link already applied to grid above)
            if ability and prince.face_card == FaceCardAbilities.JACK_OF_CLUBS:
                existing.face_card_ability_used = True
                prince.use_ability()

            boards_left = MAX_BOARDS - existing.round_number + 1
            embed = discord.Embed(
                title=f"🗺️ Board {existing.round_number} of {MAX_BOARDS} — Begin!",
                description=(
                    f"A new territory awaits. Good luck!\n\n"
                    f"👑 Influence carried over: **{existing.total_influence}**"
                ),
                color=discord.Color.from_rgb(255, 100, 0),
            )
            embed.add_field(
                name="🗺️ Boards remaining",
                value=f"**{boards_left}** board(s) left in this session.",
                inline=False,
            )
            if existing.queen_mode_active:
                embed.add_field(
                    name="🎲 Queen of Spades Active",
                    value="Wealth **doubled** · Disaster penalties **halved** this board.",
                    inline=False,
                )
            if existing.jack_partner_id:
                embed.add_field(
                    name="🤝 Linked Board",
                    value="This board is shared with your Jack of Clubs partner!",
                    inline=False,
                )
            view = GameStartView(self, user_id)
            await interaction.response.send_message(embed=embed, view=view)
            asyncio.create_task(log_game_event(self.bot, existing,
                title=f"🗺️ Board {existing.round_number} Started",
                description=f"**{interaction.user.display_name}** advanced to board **{existing.round_number}/{MAX_BOARDS}**",
                color=discord.Color.from_rgb(255, 100, 0),
                fields=[
                    {"name": "Board", "value": f"{existing.round_number}/{MAX_BOARDS}", "inline": True},
                    {"name": "Influence", "value": str(existing.total_influence), "inline": True},
                    {"name": "Face Card", "value": prince.face_card.value if prince and prince.face_card else "None", "inline": True},
                    {"name": "Ability Activated", "value": str(ability), "inline": True},
                ],
            ))
            return

        # ── Block if a live game is already in progress ───────────────────
        if user_id in self.active_games:
            await interaction.response.send_message(
                "⚠️ You have an active board in progress!\n"
                "Use `/cashout` to finish it, then `/start_game` to advance.",
                ephemeral=True,
            )
            return

        # ── Look up face card from FOTE DB ────────────────────────────────
        fote_card_name = await self.data.get_fote_face_card(user_id)
        card_ability = DRAGON_CARD_ABILITIES.get(fote_card_name) if fote_card_name else None

        # Auto-force Jack link on new sessions too: if Jack has a ready link, use it
        if not ability and card_ability == FaceCardAbilities.JACK_OF_CLUBS:
            _auto_link = self.data.get_pending_link(user_id)
            if _auto_link and self.data.is_link_ready(user_id):
                ability = True

        # Validate ability request for a brand-new session
        if ability:
            if not fote_card_name:
                await interaction.response.send_message(
                    "❌ You don't have a face card in FOTE.", ephemeral=True
                )
                return
            if not card_ability:
                await interaction.response.send_message(
                    f"❌ **{fote_card_name}** doesn't have a Dragon's Awakening ability.\n"
                    "Only **King of Diamonds**, **Queen of Spades**, and **Jack of Clubs** have abilities.",
                    ephemeral=True,
                )
                return
            if card_ability == FaceCardAbilities.JACK_OF_CLUBS:
                link = self.data.get_pending_link(user_id)
                if not link or not self.data.is_link_ready(user_id):
                    await interaction.response.send_message(
                        "❌ No accepted board link ready.\n"
                        "Use `/link_board @partner` and have them run `/accept_link` first.",
                        ephemeral=True,
                    )
                    return

        # ── Check for Jack link grid ──────────────────────────────────────
        link = self.data.get_pending_link(user_id)
        linked_partner_id = None
        if ability and card_ability == FaceCardAbilities.JACK_OF_CLUBS and link and self.data.is_link_ready(user_id):
            grid = GameState.deserialize_grid(link["grid_data"])
            linked_partner_id = (
                link["partner_id"] if link["initiator_id"] == user_id
                else link["initiator_id"]
            )
        else:
            grid = Grid()

        # ── Auto-register for active exam using Discord faction role ─────
        if interaction.guild and self.data.is_exam_active(interaction.guild_id):
            member = interaction.guild.get_member(user_id)
            if member:
                faction_name = next(
                    (name for name, role_id in FACTION_ROLES.items()
                     if any(r.id == role_id for r in member.roles)),
                    "Unknown",
                )
                self.data.register_exam_player(
                    interaction.guild_id, user_id,
                    interaction.user.display_name, faction_name,
                )

        # ── Initialise brand-new session ──────────────────────────────────
        game_state = GameState(user_id=user_id, grid=grid)
        game_state.jack_partner_id = linked_partner_id

        if ability and card_ability == FaceCardAbilities.QUEEN_OF_SPADES:
            game_state.queen_mode_active = True

        if ability and card_ability:
            game_state.face_card_ability_used = True

        # Carry over pending hoard item purchased between sessions.
        # Check in-memory first, fall back to DB (survives bot restarts).
        existing_prince = self.princes.get(user_id)
        pending_item = getattr(existing_prince, "pending_hoard_item", None)
        if pending_item is None:
            # Recover from persistent store in case bot restarted since purchase
            stats = self.data.get_player_stats(user_id)
            if stats.pending_hoard_item:
                try:
                    pending_item = HoardItem(stats.pending_hoard_item)
                except ValueError:
                    pending_item = None
        if pending_item is not None:
            game_state.active_items[pending_item.value] = ITEM_CHARGES.get(pending_item, 1)
            self.data.clear_pending_hoard_item(user_id)

        self.active_games[user_id] = game_state

        # Create a dedicated log thread in the log channel for this player's session
        _exam_suffix = " — Exam" if (interaction.guild and self.data.is_exam_active(interaction.guild_id)) else ""
        _thread = await create_session_thread(
            self.bot,
            name=f"🐉 {interaction.user.display_name}{_exam_suffix}",
        )
        if _thread:
            game_state.log_thread_id = _thread.id
        self.data.save_game_state(user_id, game_state)

        prince = PrinceProfile(user_id=user_id, face_card=card_ability)
        if ability and card_ability:
            prince.use_ability()
        self.princes[user_id] = prince

        # King: auto-solve the first board
        if ability and card_ability == FaceCardAbilities.KING_OF_DIAMONDS:
            await self._king_solve_board(interaction, game_state)
            return

        embed = self.ui.create_game_start_embed(
            interaction.user, face_card_ability=card_ability
        )
        embed.add_field(
            name="🗺️ Boards",
            value=f"You have **{MAX_BOARDS} boards** to maximise your influence. "
                  "Cash out each board, then use `/start_game` to advance. No turning back!",
            inline=False,
        )
        if pending_item:
            embed.add_field(
                name="🎒 Starting Item",
                value=f"**{pending_item.value}** is loaded into your hoard.",
                inline=False,
            )
        if ability and card_ability == FaceCardAbilities.QUEEN_OF_SPADES:
            embed.add_field(
                name="🎲 Queen of Spades Active",
                value="Wealth **doubled** · Disaster penalties **halved** this board.",
                inline=False,
            )
        if linked_partner_id:
            embed.add_field(
                name="🤝 Linked Board (Jack of Clubs)",
                value="This board is shared with your partner!",
                inline=False,
            )
        if self.data.is_exam_active(interaction.guild_id):
            embed.add_field(
                name="Exam On",
                value="Rankings tracked live.",
                inline=False,
            )
        view = GameStartView(self, user_id)
        await interaction.response.send_message(embed=embed, view=view)
        # Announce in main log channel
        asyncio.create_task(log_event(self.bot,
            title="🐉 New Session Started",
            description=f"<@{user_id}> began a Dragon's Awakening session",
            color=discord.Color.from_rgb(255, 100, 0),
            fields=[
                {"name": "Player", "value": str(interaction.user), "inline": True},
                {"name": "Face Card", "value": card_ability.value if card_ability else "None", "inline": True},
                {"name": "Ability Activated", "value": str(ability and card_ability is not None), "inline": True},
                {"name": "Starting Item", "value": pending_item.value if pending_item else "None", "inline": True},
            ],
        ))
        # Open the player's thread with a session header
        asyncio.create_task(log_game_event(self.bot, game_state,
            title="🐉 Session Opened — Board 1",
            description=f"**{interaction.user.display_name}** started a new Dragon's Awakening session.",
            color=discord.Color.from_rgb(255, 100, 0),
            fields=[
                {"name": "Face Card", "value": card_ability.value if card_ability else "None", "inline": True},
                {"name": "Ability", "value": str(ability and card_ability is not None), "inline": True},
                {"name": "Starting Item", "value": pending_item.value if pending_item else "None", "inline": True},
            ],
        ))

    @app_commands.command(
        name="board",
        description="View your current 5×5 grid with row and column totals"
    )
    async def view_board(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return
        user_id = interaction.user.id
        game_state = self._get_game_state(user_id)
        if not game_state:
            await interaction.response.send_message(
                "❌ You don't have an active game. Use `/start_game` first.",
                ephemeral=True,
            )
            return
        embed = self.ui.create_board_embed(game_state)
        embed.set_footer(
            text=f"Board {game_state.round_number} of {MAX_BOARDS} — "
                 "Use /flip <row,col> to reveal a tile"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="flip",
        description="Flip a tile on your grid (e.g. 1,1 or 3,5)"
    )
    @app_commands.describe(coordinates="Grid coordinates as row,col (e.g. 2,4)")
    async def flip(self, interaction: discord.Interaction, coordinates: str):
        if not await self._check_activated(interaction):
            return
        await self._flip_tile_logic(interaction, coordinates)

    async def _flip_tile_logic(self, interaction: discord.Interaction, coordinates: str):
        """Internal logic for flipping a tile — applies all active hoard items."""
        user_id = interaction.user.id

        game_state = self._get_game_state(user_id)
        if not game_state:
            await interaction.response.send_message(
                "❌ No active game. Use `/start_game` first.", ephemeral=True,
            )
            return

        if game_state.board_cashed_out:
            await interaction.response.send_message(
                "✅ You've already cashed out this board! Use `/start_game` to advance.",
                ephemeral=True,
            )
            return

        try:
            parts = coordinates.split(",")
            if len(parts) != 2:
                raise ValueError
            row = int(parts[0].strip()) - 1
            col = int(parts[1].strip()) - 1
            if not (0 <= row < 5 and 0 <= col < 5):
                raise ValueError
        except (IndexError, ValueError):
            await interaction.response.send_message(
                "❌ Invalid coordinates. Use format: row,col  (e.g. 1,2 or 3,5)",
                ephemeral=True,
            )
            return

        tile = game_state.grid.grid[row][col]
        if tile.revealed:
            await interaction.response.send_message(
                "❌ That tile is already revealed!", ephemeral=True,
            )
            return

        # ── Forbidden Hoard Token ─────────────────────────────────────────
        token_active = game_state.has_item(HoardItem.FORBIDDEN_HOARD_TOKEN)
        token_is_disaster = False
        if token_active:
            game_state.consume_item(HoardItem.FORBIDDEN_HOARD_TOKEN)
            if random.random() < 0.5:
                tile.tile_type = TileType.DISASTER
                token_is_disaster = True
            else:
                tile.tile_type = TileType.MAJOR_CITY

        revealed_tile = game_state.grid.reveal_tile(row, col)
        game_state.flips_this_round += 1

        item_notes = []

        if revealed_tile.is_disaster():
            # Imperial Favour Forgery karma block
            if game_state.active_items.get("karma_tainted"):
                del game_state.active_items["karma_tainted"]
                item_notes.append("📜 **Imperial Favour Forgery** negated the disaster!")
                result_embed = self.ui.create_flip_result_embed(
                    interaction.user, revealed_tile, 0
                )
                result_embed.title = "📜 Disaster Negated!"
                result_embed.color = discord.Color.from_rgb(0, 200, 100)
                result_embed.description = (
                    "Your Imperial Favour Forgery absorbed the disaster — no penalty.\n"
                    "*(Future disasters may be more frequent — karma is watching.)*"
                )

            # Emperor's Gown
            elif game_state.has_item(HoardItem.EMPERORS_GOWN):
                game_state.consume_item(HoardItem.EMPERORS_GOWN)
                item_notes.append("👗 **Emperor's Gown** blocked the disaster!")
                result_embed = self.ui.create_flip_result_embed(
                    interaction.user, revealed_tile, 0
                )
                result_embed.title = "👗 Disaster Blocked!"
                result_embed.color = discord.Color.from_rgb(0, 200, 100)
                result_embed.description = "Your Emperor's Gown absorbed the disaster — no penalty."

            # Dragon's Qi Shield
            elif game_state.is_shielded():
                game_state.use_shield_charge()
                charges_left = game_state.active_items.get(HoardItem.DRAGON_QI_SHIELD.value, 0)
                item_notes.append(
                    f"🛡️ **Dragon's Qi Shield** absorbed the disaster! "
                    f"({charges_left} charge(s) left)"
                )
                result_embed = self.ui.create_flip_result_embed(
                    interaction.user, revealed_tile, 0
                )
                result_embed.title = "🛡️ Shield Absorbed!"
                result_embed.color = discord.Color.from_rgb(0, 200, 100)
                result_embed.description = "Your Qi Shield tanked the hit — no wealth or influence lost."

            else:
                # No protection — apply full disaster
                nominal_penalty, actual_deduction = game_state.lose_wealth_to_disaster()

                # Sync penalty to persistent storage (disasters can make influence negative)
                if actual_deduction > 0 and game_state.influence_synced > 0:
                    synced_portion = min(actual_deduction, game_state.influence_synced)
                    if synced_portion > 0:
                        self.data.apply_disaster_penalty(user_id, synced_portion)
                        game_state.influence_synced -= synced_portion

                # Linked partner shares the same disaster penalty
                if game_state.jack_partner_id:
                    self._sync_partner_disaster(game_state.jack_partner_id, nominal_penalty)

                queen_note = " *(Queen of Spades: penalty halved)*" if game_state.queen_mode_active else ""
                partner_note = "\n🤝 *Linked partner took the same penalty.*" if game_state.jack_partner_id else ""
                result_embed = self.ui.create_disaster_embed(interaction.user)
                result_embed.add_field(
                    name="👑 Influence Penalty",
                    value=f"-{actual_deduction} influence{queen_note}{partner_note}",
                    inline=False,
                )
                if token_active:
                    result_embed.add_field(
                        name="❓ Forbidden Token",
                        value="The transformed tile turned into a disaster!",
                        inline=False,
                    )
        else:
            # ── Wealth tile ───────────────────────────────────────────────
            if token_active and not token_is_disaster:
                wealth_gained = 3
                item_notes.append("❓ **Forbidden Token** — flat +3 wealth!")
            else:
                base_wealth = revealed_tile.get_wealth()
                multiplier = game_state.greed_multiplier()
                wealth_gained = int(base_wealth * multiplier)

                if multiplier > 1.0:
                    key = HoardItem.DRAGONS_GREED_SEAL.value
                    if game_state.active_items.get(key, 0) > 1:
                        game_state.active_items[key] -= 1
                        charges_left = game_state.active_items[key]
                        item_notes.append(
                            f"💎 **Dragon's Greed Seal** ×1.5 wealth! "
                            f"({charges_left} charge(s) left)"
                        )
                    else:
                        game_state.active_items.pop(key, None)
                        item_notes.append("💎 **Dragon's Greed Seal** ×1.5 wealth! *(last charge)*")

            # Queen of Spades: double wealth
            if game_state.queen_mode_active:
                wealth_gained *= 2
                item_notes.append("🎲 **Queen of Spades** — wealth doubled!")

            game_state.add_wealth(wealth_gained)
            result_embed = self.ui.create_flip_result_embed(
                interaction.user, revealed_tile, wealth_gained
            )

        if item_notes:
            result_embed.add_field(
                name="🎒 Item Effects",
                value="\n".join(item_notes),
                inline=False,
            )

        result_embed.add_field(
            name="📊 Current Board",
            value=self.ui.get_board_mini_display(game_state),
            inline=False,
        )
        self.ui.add_totals_to_embed(result_embed, game_state)
        result_embed.add_field(
            name="📈 Stats",
            value=(
                f"💰 Round Wealth: **{game_state.current_wealth}**\n"
                f"👑 Total Influence: **{game_state.total_influence}**\n"
                f"📍 Flips This Round: **{game_state.flips_this_round}**\n"
                f"🗺️ Board: **{game_state.round_number} / {MAX_BOARDS}**"
            ),
            inline=False,
        )

        view = GameContinueView(self, user_id)
        await interaction.response.send_message(embed=result_embed, view=view)
        self.data.save_game_state(user_id, game_state)
        if revealed_tile.is_disaster():
            asyncio.create_task(log_game_event(self.bot, game_state,
                title="💥 Disaster",
                description=f"**({row+1},{col+1})** — Board {game_state.round_number}",
                color=discord.Color.red(),
                fields=[
                    {"name": "Wealth After", "value": str(game_state.current_wealth), "inline": True},
                    {"name": "Influence After", "value": str(game_state.total_influence), "inline": True},
                ],
            ))
        else:
            asyncio.create_task(log_game_event(self.bot, game_state,
                title=f"✨ {revealed_tile.tile_type.name.replace('_', ' ').title()}",
                description=f"**({row+1},{col+1})** — Board {game_state.round_number}",
                color=discord.Color.green(),
                fields=[
                    {"name": "Wealth Gained", "value": str(wealth_gained), "inline": True},
                    {"name": "Board Wealth", "value": str(game_state.current_wealth), "inline": True},
                    {"name": "Influence", "value": str(game_state.total_influence), "inline": True},
                ],
            ))

    @app_commands.command(
        name="cashout",
        description="End your current board and convert wealth to influence"
    )
    async def cashout(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return
        await self._cashout_logic(interaction)

    async def _cashout_logic(self, interaction: discord.Interaction):
        user_id = interaction.user.id

        game_state = self._get_game_state(user_id)
        if not game_state:
            await interaction.response.send_message(
                "❌ No active game. Use `/start_game` first.", ephemeral=True,
            )
            return

        if game_state.board_cashed_out:
            await interaction.response.send_message(
                "⚠️ You've already cashed out this board.", ephemeral=True,
            )
            return

        # Capture partner before cash_out (which resets board state)
        jack_partner_id = game_state.jack_partner_id
        if jack_partner_id:
            self.data.clear_link(user_id)
            game_state.jack_partner_id = None

        influence_gained = game_state.cash_out()  # sets board_cashed_out = True
        is_final = game_state.is_last_board()

        # Jack of Clubs: advance partner's board now that ours is complete
        if jack_partner_id:
            await self._advance_jack_partner(interaction, jack_partner_id, influence_gained)

        if is_final:
            await self._end_game(interaction, game_state, influence_gained)
        else:
            self.data.add_influence(user_id, influence_gained)
            game_state.influence_synced += influence_gained

            boards_left = MAX_BOARDS - game_state.round_number
            embed = self.ui.create_cashout_embed(
                interaction.user, influence_gained, game_state
            )
            if jack_partner_id:
                embed.add_field(
                    name="🤝 Jack of Clubs — Partner Board Consumed",
                    value="Your partner received the same influence and had a board slot consumed.",
                    inline=False,
                )
            embed.add_field(
                name="🗺️ Board Progress",
                value=(
                    f"Board **{game_state.round_number} of {MAX_BOARDS}** complete!\n"
                    f"**{boards_left}** board(s) remaining.\n\n"
                    f"Use `/start_game` when you're ready for the next board.\n"
                    f"Use `/hoard` to spend your influence on items before continuing!"
                ),
                inline=False,
            )
            await interaction.response.send_message(embed=embed)
            self.data.save_game_state(user_id, game_state)
            asyncio.create_task(log_game_event(self.bot, game_state,
                title=f"💎 Board {game_state.round_number} Cashed Out",
                description=f"**{interaction.user.display_name}** cashed out — {boards_left} board(s) remaining",
                color=discord.Color.gold(),
                fields=[
                    {"name": "Influence Gained", "value": f"+{influence_gained}", "inline": True},
                    {"name": "Total Influence", "value": str(game_state.total_influence), "inline": True},
                    {"name": "Boards Left", "value": str(boards_left), "inline": True},
                ],
            ))

    async def _end_game(
        self,
        interaction: discord.Interaction,
        game_state: GameState,
        last_influence_gained: int,
    ):
        user_id = interaction.user.id
        prince = self.princes.get(user_id)
        face_card_name = prince.face_card.value if (prince and prince.face_card) else None

        self.data.record_game_completion(
            user_id=user_id,
            username=interaction.user.display_name,
            last_board_influence=last_influence_gained,
            rounds_played=game_state.round_number,
            total_influence_earned=game_state.total_influence,
            face_card=face_card_name,
        )

        if interaction.guild and self.data.is_exam_active(interaction.guild_id):
            self.data.update_exam_result(
                interaction.guild_id,
                user_id,
                game_state.total_influence,
                game_state.total_disaster_penalty,
            )

        self.active_games.pop(user_id, None)
        self.princes.pop(user_id, None)
        self.data.delete_game_state(user_id)
        self.data.mark_session_completed(user_id)

        embed = discord.Embed(
            title="🏆 Game Complete — The Dragon is Satisfied",
            description=(
                f"You have survived all **{MAX_BOARDS} boards** of the Dragon's Fever!\n"
                "Your dynasty's legacy has been recorded."
            ),
            color=discord.Color.from_rgb(255, 215, 0),
        )
        embed.set_author(
            name=interaction.user.display_name,
            icon_url=interaction.user.avatar.url if interaction.user.avatar else None,
        )
        embed.add_field(
            name="✨ Final Board Gain",
            value=f"+{last_influence_gained} influence",
            inline=True,
        )
        embed.add_field(
            name="👑 Total Influence",
            value=f"**{game_state.total_influence}**",
            inline=True,
        )
        embed.add_field(
            name="📋 Session Summary",
            value=(
                f"Boards completed: **{MAX_BOARDS}**\n"
                f"Face card: **{face_card_name or 'None'}**\n"
                f"Total disaster penalty: **{game_state.total_disaster_penalty}**"
            ),
            inline=False,
        )
        embed.set_footer(text="Use /start_game to begin a new session • /dragonleaderboard to see rankings")
        await interaction.response.send_message(embed=embed)
        # Thread: full session summary
        asyncio.create_task(log_game_event(self.bot, game_state,
            title="🏆 Session Complete",
            description=f"**{interaction.user.display_name}** finished all {MAX_BOARDS} boards.",
            color=discord.Color.from_rgb(255, 215, 0),
            fields=[
                {"name": "Total Influence", "value": str(game_state.total_influence), "inline": True},
                {"name": "Disaster Penalty", "value": str(game_state.total_disaster_penalty), "inline": True},
                {"name": "Face Card", "value": face_card_name or "None", "inline": True},
                {"name": "Last Board Gain", "value": f"+{last_influence_gained}", "inline": True},
            ],
        ))
        # Main channel: public announcement
        asyncio.create_task(log_event(self.bot,
            title="🏆 Session Complete",
            description=f"<@{user_id}> finished all {MAX_BOARDS} boards — **{game_state.total_influence}** influence",
            color=discord.Color.from_rgb(255, 215, 0),
            fields=[
                {"name": "Player", "value": str(interaction.user), "inline": True},
                {"name": "Total Influence", "value": str(game_state.total_influence), "inline": True},
                {"name": "Face Card", "value": face_card_name or "None", "inline": True},
            ],
        ))

    @app_commands.command(
        name="stats",
        description="View your current game statistics"
    )
    async def view_stats(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return
        user_id = interaction.user.id
        game_state = self._get_game_state(user_id)
        if not game_state:
            await interaction.response.send_message(
                "❌ No active game. Use `/start_game` first.", ephemeral=True,
            )
            return
        prince = self.princes.get(user_id, PrinceProfile(user_id=user_id))
        embed = self.ui.create_stats_embed(game_state, prince)
        embed.add_field(
            name="🗺️ Board Progress",
            value=f"Board **{game_state.round_number}** of **{MAX_BOARDS}**",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Jack of Clubs shared-risk helpers ────────────────────────────────

    def _sync_partner_disaster(self, partner_id: int, penalty: int):
        """Mirror a disaster penalty onto the linked partner."""
        partner_game = self._get_game_state(partner_id)
        if not partner_game:
            self.data.apply_disaster_penalty(partner_id, penalty)
            return
        partner_game.total_influence -= penalty
        partner_game.total_disaster_penalty += penalty
        synced_portion = min(penalty, partner_game.influence_synced)
        if synced_portion > 0:
            self.data.apply_disaster_penalty(partner_id, synced_portion)
            partner_game.influence_synced -= synced_portion
        self.active_games[partner_id] = partner_game
        self.data.save_game_state(partner_id, partner_game)

    # ── Jack of Clubs partner advancement ────────────────────────────────

    async def _advance_jack_partner(
        self,
        interaction: discord.Interaction,
        partner_id: int,
        influence_gained: int,
    ):
        """
        Called when Jack cashes out a linked board.
        Advances the partner's round counter, awards them the same influence,
        and handles session completion if it was their last board.
        """
        partner_game = self._get_game_state(partner_id)

        # Resolve username for any record_game_completion call
        try:
            partner_user = self.bot.get_user(partner_id) or await self.bot.fetch_user(partner_id)
            partner_username = partner_user.display_name if partner_user else f"Player {partner_id}"
        except Exception:
            partner_user = None
            partner_username = f"Player {partner_id}"

        session_ended = False

        if partner_game:
            # Award the linked board's influence
            partner_game.total_influence += influence_gained
            partner_game.influence_synced += influence_gained
            partner_game.jack_partner_id = None
            self.data.add_influence(partner_id, influence_gained)

            if partner_game.round_number >= MAX_BOARDS:
                # This was the partner's final board — end their session
                partner_prince = self.princes.get(partner_id)
                face_card_name = (
                    partner_prince.face_card.value
                    if (partner_prince and partner_prince.face_card)
                    else None
                )
                self.data.record_game_completion(
                    user_id=partner_id,
                    username=partner_username,
                    last_board_influence=influence_gained,
                    rounds_played=partner_game.round_number,
                    total_influence_earned=partner_game.total_influence,
                    face_card=face_card_name,
                )
                if interaction.guild and self.data.is_exam_active(interaction.guild_id):
                    self.data.update_exam_result(
                        interaction.guild_id,
                        partner_id,
                        partner_game.total_influence,
                        partner_game.total_disaster_penalty,
                    )
                self.active_games.pop(partner_id, None)
                self.princes.pop(partner_id, None)
                self.data.delete_game_state(partner_id)
                self.data.mark_session_completed(partner_id)
                session_ended = True
            else:
                # Auto-advance to next board — partner doesn't need /start_game
                partner_game.board_cashed_out = True
                partner_game.queen_mode_active = False
                # Decay active items (mirrors cash_out logic)
                items_to_remove = [
                    k for k, v in partner_game.active_items.items() if v <= 1
                ]
                for k in items_to_remove:
                    del partner_game.active_items[k]
                for k in partner_game.active_items:
                    partner_game.active_items[k] -= 1
                partner_game.advance_to_next_board(Grid())
                self.active_games[partner_id] = partner_game
                self.data.save_game_state(partner_id, partner_game)
        else:
            # Partner never started a game — linked board was their first
            self.data.add_influence(partner_id, influence_gained)
            if MAX_BOARDS <= 1:
                self.data.mark_session_completed(partner_id)
                session_ended = True
            else:
                # Create a fresh GameState at round 2, ready to flip immediately
                partner_game = GameState(
                    user_id=partner_id,
                    grid=Grid(),
                    round_number=2,
                    total_influence=influence_gained,
                    influence_synced=influence_gained,
                    board_cashed_out=False,
                )
                self.active_games[partner_id] = partner_game
                self.data.save_game_state(partner_id, partner_game)

        # DM the partner
        if partner_user:
            try:
                if session_ended:
                    outcome = "That was your final board — your session is complete! Check `/dragonleaderboard`."
                elif partner_game:
                    boards_left = MAX_BOARDS - partner_game.round_number + 1
                    outcome = f"**{boards_left}** board(s) remaining — your next board is ready, use `/flip` to begin!"
                else:
                    outcome = "Use `/start_game` to begin your session."

                dm_embed = discord.Embed(
                    title="🤝 Linked Board Complete!",
                    description=(
                        f"The Jack of Clubs linked board has been completed.\n\n"
                        f"**+{influence_gained}** influence awarded to you.\n"
                        f"One board slot has been consumed.\n\n"
                        f"{outcome}"
                    ),
                    color=discord.Color.green(),
                )
                await partner_user.send(embed=dm_embed)
            except discord.Forbidden:
                pass

        _jack_game = self.active_games.get(interaction.user.id)
        asyncio.create_task(log_game_event(self.bot, _jack_game,
            title="🤝 Linked Board — Partner Advanced",
            description=f"Jack cashed out → <@{partner_id}> awarded **+{influence_gained}** influence",
            color=discord.Color.blurple(),
            fields=[
                {"name": "Partner", "value": f"<@{partner_id}>", "inline": True},
                {"name": "Influence Awarded", "value": f"+{influence_gained}", "inline": True},
                {"name": "Partner Session Ended", "value": str(session_ended), "inline": True},
            ],
        ))

    # ── King / Queen ability internals ────────────────────────────────────

    @staticmethod
    def _build_king_board() -> Grid:
        """Special King board: 10–12 disasters, mixed wealth tiles, total 19–22."""
        while True:
            disasters = random.randint(10, 12)
            row_q = Grid._random_budgets_with_sum(5, disasters, 1, 3)
            col_q = Grid._random_budgets_with_sum(5, disasters, 1, 3) if row_q else None
            if not row_q or not col_q:
                continue

            disaster_positions: set = set()
            row_used = [0] * 5
            col_used = [0] * 5
            all_cells = [(i, j) for i in range(5) for j in range(5)]
            while len(disaster_positions) < disasters:
                weights = []
                for i, j in all_cells:
                    if (i, j) in disaster_positions or row_used[i] >= row_q[i] or col_used[j] >= col_q[j]:
                        weights.append(0.0)
                        continue
                    nbrs = sum(
                        1 for dr, dc in ((-1,0),(1,0),(0,-1),(0,1))
                        if 0 <= i+dr < 5 and 0 <= j+dc < 5 and (i+dr,j+dc) in disaster_positions
                    )
                    weights.append(0.35 ** nbrs)
                if sum(weights) == 0.0:
                    break
                ci, cj = random.choices(all_cells, weights=weights, k=1)[0]
                disaster_positions.add((ci, cj))
                row_used[ci] += 1
                col_used[cj] += 1

            if len(disaster_positions) == disasters:
                break

        # Wealth mix: surplus above all-farmland baseline, distributed randomly.
        n_tiles = 25 - disasters
        target = random.randint(19, 22)
        surplus = max(0, target - n_tiles)
        n_major = random.randint(0, surplus // 2) if surplus > 0 else 0
        n_border = surplus - 2 * n_major
        n_farm = n_tiles - n_major - n_border

        wealth_tiles = (
            [Tile(TileType.MAJOR_CITY) for _ in range(n_major)]
            + [Tile(TileType.BORDER_CITY) for _ in range(n_border)]
            + [Tile(TileType.FARMLAND) for _ in range(n_farm)]
        )
        random.shuffle(wealth_tiles)

        g = object.__new__(Grid)
        g.grid = [[None] * 5 for _ in range(5)]
        w_idx = 0
        for i in range(5):
            for j in range(5):
                if (i, j) in disaster_positions:
                    g.grid[i][j] = Tile(TileType.DISASTER)
                else:
                    g.grid[i][j] = wealth_tiles[w_idx]
                    w_idx += 1
        return g

    async def _king_solve_board(
        self, interaction: discord.Interaction, game_state: GameState
    ):
        """Replace board with a King board (10–12 disasters, 19–22 wealth), then auto-reveal all."""
        game_state.grid = self._build_king_board()
        total_wealth = 0
        tiles_flipped = 0
        for i in range(5):
            for j in range(5):
                tile = game_state.grid.grid[i][j]
                if tile.revealed or tile.is_disaster():
                    continue
                game_state.grid.reveal_tile(i, j)
                base_wealth = tile.get_wealth()
                multiplier = game_state.greed_multiplier()
                wealth_gained = int(base_wealth * multiplier)

                # Queen + King stack
                if game_state.queen_mode_active:
                    wealth_gained *= 2

                if multiplier > 1.0:
                    key = HoardItem.DRAGONS_GREED_SEAL.value
                    if game_state.active_items.get(key, 0) > 1:
                        game_state.active_items[key] -= 1
                    else:
                        game_state.active_items.pop(key, None)

                game_state.current_wealth += wealth_gained
                total_wealth += wealth_gained
                tiles_flipped += 1
                game_state.flips_this_round += 1

        self.data.save_game_state(interaction.user.id, game_state)

        embed = self.ui.create_king_solve_embed(tiles_flipped, total_wealth, game_state)
        view = GameContinueView(self, interaction.user.id)
        await interaction.response.send_message(embed=embed, view=view)

    # ── Jack of Clubs Link Commands ────────────────────────────────────────

    @app_commands.command(
        name="link_board",
        description="Jack of Clubs: create a board link with a partner for your next board"
    )
    @app_commands.describe(partner="The player you want to share a board with")
    async def link_board(self, interaction: discord.Interaction, partner: discord.Member):
        if not await self._check_activated(interaction):
            return

        user_id = interaction.user.id
        if partner.id == user_id:
            await interaction.response.send_message(
                "❌ You can't link with yourself.", ephemeral=True
            )
            return

        # Verify caller holds Jack of Clubs in FOTE DB
        fote_card = await self.data.get_fote_face_card(user_id)
        if fote_card != "Jack of Clubs":
            await interaction.response.send_message(
                "❌ Only the **Jack of Clubs** holder can create a board link.", ephemeral=True
            )
            return

        # Check ability hasn't been used this session
        prince = self.princes.get(user_id)
        if prince and prince.ability_used:
            await interaction.response.send_message(
                "❌ You've already used your face card ability this session.", ephemeral=True
            )
            return

        # Check partner eligibility
        partner_game = self._get_game_state(partner.id)
        if partner_game:
            if not partner_game.board_cashed_out:
                await interaction.response.send_message(
                    "❌ That player has a board in progress. They must finish it before you can link.",
                    ephemeral=True,
                )
                return
            if partner_game.board_cashed_out and partner_game.round_number >= MAX_BOARDS:
                await interaction.response.send_message(
                    "❌ That player has already completed all their boards.",
                    ephemeral=True,
                )
                return

        shared_grid = Grid(
            wealth_count=random.randint(12, 18),
            disaster_count=random.randint(5, 9),
        )
        dummy_gs = GameState(user_id=user_id, grid=shared_grid)
        grid_data = dummy_gs.serialize_grid()

        ok = self.data.create_link_request(user_id, partner.id, grid_data)
        if not ok:
            await interaction.response.send_message(
                "❌ One of you already has a pending link request.", ephemeral=True
            )
            return

        # Initiator auto-accepts their own side
        self.data.accept_link(user_id)

        embed = self.ui.create_jack_link_request_embed()
        await interaction.response.send_message(embed=embed)

        try:
            dm_embed = discord.Embed(
                title="🤝 Board Link Invitation",
                description=(
                    "A fellow Prince wants to link boards with you!\n\n"
                    "If you accept, the Jack of Clubs holder will **play the shared board solo**. "
                    "When they cash out, **you both receive the same influence** and "
                    "**one board slot is consumed** from your session.\n\n"
                    f"Run `/accept_link` in **{interaction.guild.name}** to accept."
                ),
                color=discord.Color.blurple(),
            )
            await partner.send(embed=dm_embed)
        except discord.Forbidden:
            pass

    @app_commands.command(
        name="accept_link",
        description="Accept a Jack of Clubs board link invitation"
    )
    async def accept_link(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return

        user_id = interaction.user.id
        link = self.data.get_pending_link(user_id)

        if not link or link["partner_id"] != user_id:
            await interaction.response.send_message(
                "❌ You don't have a pending link invitation.", ephemeral=True
            )
            return

        # Block if mid-board (any board) — must finish first
        existing = self._get_game_state(user_id)
        if existing and not existing.board_cashed_out:
            await interaction.response.send_message(
                "❌ You have a board in progress. Finish it first before accepting a link.",
                ephemeral=True,
            )
            return

        # Block if all boards already completed
        if existing and existing.board_cashed_out and existing.round_number >= MAX_BOARDS:
            await interaction.response.send_message(
                "❌ You've already completed all your boards for this session.",
                ephemeral=True,
            )
            return

        # Mark partner as accepted — link is now fully ready
        self.data.accept_link(user_id)

        embed = discord.Embed(
            title="🤝 Link Accepted!",
            description=(
                "You've accepted the board link.\n\n"
                "The Jack of Clubs holder will start and play the shared board solo.\n"
                "Once they cash out, **you'll both receive the same influence** and "
                "**one board slot will be consumed** from your session.\n\n"
                "You'll receive a DM when it's done."
            ),
            color=discord.Color.green(),
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="cancel_link",
        description="Cancel a pending Jack of Clubs board link invitation you sent"
    )
    async def cancel_link(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return

        user_id = interaction.user.id
        link = self.data.get_pending_link(user_id)

        if not link:
            await interaction.response.send_message(
                "❌ You don't have a pending link request.", ephemeral=True
            )
            return

        if link["initiator_id"] != user_id:
            await interaction.response.send_message(
                "❌ You can only cancel links you initiated.\n"
                "If you want to decline an invitation, simply don't run `/accept_link`.",
                ephemeral=True,
            )
            return

        if self.data.is_link_ready(user_id):
            await interaction.response.send_message(
                "❌ Your partner already accepted this link — it's ready to use.\n"
                "Use `/start_game` to play the linked board, or ask an admin to reset it.",
                ephemeral=True,
            )
            return

        partner_id = link["partner_id"]
        self.data.clear_link(user_id)

        await interaction.response.send_message(
            "✅ Board link cancelled. You can now send a new `/link_board` request.",
            ephemeral=True,
        )

        # Try to DM the partner so they know the invite is off
        try:
            partner_user = self.bot.get_user(partner_id) or await self.bot.fetch_user(partner_id)
            if partner_user:
                await partner_user.send(
                    embed=discord.Embed(
                        title="🚫 Board Link Cancelled",
                        description=(
                            f"The Jack of Clubs board link invitation from "
                            f"**{interaction.user.display_name}** has been cancelled.\n\n"
                            "No action needed on your part."
                        ),
                        color=discord.Color.red(),
                    )
                )
        except (discord.Forbidden, discord.HTTPException):
            pass

    # ── Faction Dragon Leaderboard ────────────────────────────────────────

    @app_commands.command(
        name="faction_dragon_leaderboard",
        description="Rank factions by average influence of their top 8 Dragon's Awakening players"
    )
    async def faction_dragon_leaderboard(self, interaction: discord.Interaction):
        if not await self._check_activated(interaction):
            return
        await interaction.response.defer()

        # Exam-scoped: use only current exam participants grouped by their registered faction
        session = self.data.get_exam_session(interaction.guild_id)
        if not session or not session.get("participants"):
            await interaction.followup.send(
                "❌ No exam participants yet.", ephemeral=True
            )
            return
        participants = session.get("participants", {})   # uid_str -> faction
        usernames = session.get("usernames", {})
        final_influence = session.get("final_influence", {})

        # Build effective influence for each participant
        effective_by_uid: dict[int, int] = {}
        for uid_str in participants:
            uid = int(uid_str)
            game = self.active_games.get(uid) or self.data.load_game_state(uid)
            if game:
                stats_live = self.data.get_player_stats(uid)
                unsynced = game.total_influence - game.influence_synced
                effective_by_uid[uid] = stats_live.total_influence + unsynced
            else:
                effective_by_uid[uid] = final_influence.get(uid_str, 0)

        # Group scores by the faction stored in the exam session
        faction_scores: dict[str, list[int]] = {}
        for uid_str, faction in participants.items():
            inf = effective_by_uid.get(int(uid_str), 0)
            faction_scores.setdefault(faction, []).append(inf)

        faction_results = {}
        for faction_name in FACTION_ROLES:
            scores = sorted(faction_scores.get(faction_name, []), reverse=True)
            top8 = scores[:8]
            avg = sum(top8) / 8 if top8 else 0.0
            faction_results[faction_name] = (avg, len(top8), top8)

        ranked = sorted(faction_results.items(), key=lambda x: x[1][0], reverse=True)

        embed = discord.Embed(
            title="🐉 Dragon's Awakening — Faction Standings (Exam)",
            description="Ranked by average influence of top 8 members in this exam",
            color=discord.Color.from_rgb(255, 215, 0),
        )
        medals = ["🥇", "🥈", "🥉", "4️⃣"]
        lines = []
        for i, (name, (avg, count, scores)) in enumerate(ranked):
            prefix = medals[i] if i < len(medals) else f"{i+1}."
            if count == 0:
                lines.append(f"{prefix} **{name}** — no participants")
            else:
                lines.append(f"{prefix} **{name}** — avg **{avg:.1f}** influence ({count} members)")
        embed.description = "\n".join(lines) if lines else "No data yet."
        await interaction.followup.send(embed=embed)

    # ── Admin: Accolade Tracker ───────────────────────────────────────────

    @app_commands.command(
        name="admin_accolades",
        description="[ADMIN] View current accolade leaders for the active exam"
    )
    @app_commands.default_permissions(administrator=True)
    async def admin_accolades(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message("❌ Guild-only command.", ephemeral=True)
            return

        if not self.data.is_game_activated(interaction.guild_id):
            await interaction.response.send_message(
                "❌ The game hasn't been activated in this server yet.", ephemeral=True
            )
            return

        session = self.data.get_exam_session(interaction.guild_id)
        if not session or not session.get("active"):
            await interaction.response.send_message(
                "❌ No active exam session found. Use `/activate_game` to start one.", ephemeral=True
            )
            return

        participants = session.get("participants", {})
        usernames = session.get("usernames", {})
        final_influence = session.get("final_influence", {})
        disaster_totals = session.get("disaster_totals", {})

        embed = discord.Embed(
            title="🏅 Live Accolade Tracker",
            description="Current leaders — updated in real time",
            color=discord.Color.purple(),
        )

        if not participants:
            embed.description = "Exam is active but no players have started yet."
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        # Build live influence map using effective influence (DB + unsynced delta),
        # matching the same formula used for hoard buying power.
        live_influence: dict[str, int] = {}
        live_disaster: dict[str, int] = {}
        for uid_str in participants:
            uid = int(uid_str)
            game = self.active_games.get(uid) or self.data.load_game_state(uid)
            if game:
                stats_live = self.data.get_player_stats(uid)
                unsynced = game.total_influence - game.influence_synced
                live_influence[uid_str] = stats_live.total_influence + unsynced
                live_disaster[uid_str] = game.total_disaster_penalty
            else:
                live_influence[uid_str] = final_influence.get(uid_str, 0)
                live_disaster[uid_str] = disaster_totals.get(uid_str, 0)

        # Most Influential
        top_uid = max(live_influence, key=lambda k: live_influence[k])
        top_inf = live_influence[top_uid]
        embed.add_field(
            name="👑 Most Influential — Heir to the Dragon Throne",
            value=f"<@{top_uid}> — **{top_inf}** influence",
            inline=False,
        )

        # Hated by Karma
        karma_uid = max(live_disaster, key=lambda k: live_disaster[k])
        karma_penalty = live_disaster[karma_uid]
        embed.add_field(
            name="💀 Hated by Karma — Lady Karma's Favourite",
            value=f"<@{karma_uid}> — **{karma_penalty}** total disaster penalty",
            inline=False,
        )

        # Full standings
        rows = sorted(
            [(uid_str, live_influence.get(uid_str, 0)) for uid_str in participants],
            key=lambda x: x[1], reverse=True,
        )
        lines = []
        for i, (uid_str, inf) in enumerate(rows):
            player_stats = self.data.get_player_stats(int(uid_str))
            status = "✅" if player_stats.session_completed else "🎮"
            lines.append(f"{i+1}. <@{uid_str}> — {inf} inf {status}")
        embed.add_field(
            name="📋 All Participants",
            value="\n".join(lines),
            inline=False,
        )

        embed.set_footer(text="✅ = session complete  🎮 = still playing")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ── Admin: Test Injection ─────────────────────────────────────────────

    @app_commands.command(
        name="dragon_add",
        description="[ADMIN] Inject influence, wealth, items, or contracts for testing"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        member="Target player",
        category="What to inject",
        value="Item or contract name — start typing to see options",
        amount="Amount to add (for influence/wealth; default 10)",
    )
    @app_commands.choices(category=[
        app_commands.Choice(name="influence", value="influence"),
        app_commands.Choice(name="wealth",    value="wealth"),
        app_commands.Choice(name="item",      value="item"),
        app_commands.Choice(name="contract",  value="contract"),
    ])
    async def dragon_add(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        category: str,
        value: Optional[str] = None,
        amount: Optional[int] = 10,
    ):
        uid = member.id

        if category == "influence":
            self.data.add_influence(uid, amount)
            game = self._get_game_state(uid)
            if game:
                game.total_influence += amount
                self.data.save_game_state(uid, game)
            new_total = self.data.get_player_stats(uid).total_influence
            await interaction.response.send_message(
                f"✅ +**{amount} influence** → {member.mention}  (total: {new_total})",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🛠️ [ADMIN] dragon_add — influence",
                description=f"{interaction.user} injected **+{amount} influence** → {member}",
                color=discord.Color.teal(),
                fields=[{"name": "New Total", "value": str(new_total), "inline": True}],
            ))

        elif category == "wealth":
            game = self._get_game_state(uid)
            if not game or game.board_cashed_out:
                await interaction.response.send_message(
                    f"❌ {member.mention} has no active board in progress.", ephemeral=True
                )
                return
            game.current_wealth += amount
            self.data.save_game_state(uid, game)
            await interaction.response.send_message(
                f"✅ +**{amount} wealth** → {member.mention}  (board wealth: {game.current_wealth})",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🛠️ [ADMIN] dragon_add — wealth",
                description=f"{interaction.user} injected **+{amount} wealth** → {member}",
                color=discord.Color.teal(),
                fields=[{"name": "Board Wealth After", "value": str(game.current_wealth), "inline": True}],
            ))

        elif category == "item":
            item_map = {item.value.lower(): item for item in HoardItem}
            matched = None
            if value:
                # Exact match first, then partial
                matched = item_map.get(value.lower())
                if not matched:
                    matched = next(
                        (item for key, item in item_map.items() if value.lower() in key), None
                    )
            if not matched:
                names = "\n".join(f"• `{item.value}`" for item in HoardItem)
                await interaction.response.send_message(
                    f"❌ Unknown item. Valid options:\n{names}", ephemeral=True
                )
                return
            game = self._get_game_state(uid)
            if not game:
                await interaction.response.send_message(
                    f"❌ {member.mention} has no active game.", ephemeral=True
                )
                return
            charges = ITEM_CHARGES.get(matched, 1)
            game.active_items[matched.value] = charges
            self.data.save_game_state(uid, game)
            await interaction.response.send_message(
                f"✅ Added **{matched.value}** ({charges} charge(s)) to {member.mention}'s hoard.",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🛠️ [ADMIN] dragon_add — item",
                description=f"{interaction.user} injected **{matched.value}** → {member}",
                color=discord.Color.teal(),
                fields=[{"name": "Charges", "value": str(charges), "inline": True}],
            ))

        elif category == "contract":
            contract_map = {c.value.lower(): c for c in Contract}
            matched = None
            if value:
                matched = contract_map.get(value.lower())
                if not matched:
                    matched = next(
                        (c for key, c in contract_map.items() if value.lower() in key), None
                    )
            if not matched:
                names = "\n".join(f"• `{c.value}`" for c in Contract)
                await interaction.response.send_message(
                    f"❌ Unknown contract. Valid options:\n{names}", ephemeral=True
                )
                return
            game = self._get_game_state(uid)
            if not game or game.board_cashed_out:
                await interaction.response.send_message(
                    f"❌ {member.mention} has no active board in progress.", ephemeral=True
                )
                return

            # Apply contract effects without charging the player
            if matched == Contract.IMPERIAL_DEBT_INJECTION:
                game.current_wealth += 6
                game.active_items["debt_penalty"] = 1
                effect = "+6 wealth · next disaster penalty doubled"

            elif matched == Contract.IMPERIAL_FAVOR_FORGERY:
                game.active_items["karma_tainted"] = 1
                effect = "next disaster negated (karma_tainted armed)"

            elif matched == Contract.DIVINE_INSPECTION_OVERRIDE:
                unrevealed = game.grid.get_unrevealed_tiles()
                if not unrevealed:
                    await interaction.response.send_message(
                        "❌ No unrevealed tiles left on that board.", ephemeral=True
                    )
                    return
                r, c = random.choice(unrevealed)
                tile = game.grid.reveal_tile(r, c)
                game.flips_this_round += 1
                if tile.is_disaster():
                    game.lose_wealth_to_disaster()
                    effect = f"force-flipped ({r+1},{c+1}) → 💥 DISASTER"
                else:
                    w = tile.get_wealth()
                    game.current_wealth += w
                    effect = f"force-flipped ({r+1},{c+1}) → {tile.tile_type.name} (+{w} wealth)"

            self.data.save_game_state(uid, game)
            await interaction.response.send_message(
                f"✅ Contract **{matched.value}** applied to {member.mention}: {effect}",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🛠️ [ADMIN] dragon_add — contract",
                description=f"{interaction.user} injected **{matched.value}** → {member}",
                color=discord.Color.teal(),
                fields=[{"name": "Effect", "value": effect, "inline": False}],
            ))

    @dragon_add.autocomplete("value")
    async def dragon_add_value_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Return item or contract names as autocomplete options based on selected category."""
        category = interaction.namespace.category
        if category == "item":
            names = [item.value for item in HoardItem]
        elif category == "contract":
            names = [c.value for c in Contract]
        else:
            return []
        return [
            app_commands.Choice(name=n, value=n)
            for n in names
            if current.lower() in n.lower()
        ][:25]

    # ── Admin: Session Reset ──────────────────────────────────────────────

    @app_commands.command(
        name="admin_reset_sessions",
        description="[ADMIN] Reset Dragon's Awakening sessions so players can play again"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Reset a specific member (leave blank to reset everyone)")
    async def admin_reset_sessions(
        self,
        interaction: discord.Interaction,
        member: Optional[discord.Member] = None,
    ):
        if member:
            uid = member.id
            # Clear in-memory game state and prince profile
            self.active_games.pop(uid, None)
            self.princes.pop(uid, None)
            # Clear persisted game state and unlock session
            self.data.delete_game_state(uid)
            self.data.reset_player_session(uid)
            await interaction.response.send_message(
                f"✅ Session reset for {member.mention}. They can now play again.",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🔄 Session Reset",
                description=f"{interaction.user} reset session for {member}",
                color=discord.Color.dark_blue(),
            ))
        else:
            # Clear every in-memory game state and prince profile
            self.active_games.clear()
            self.princes.clear()
            # Clear all persisted game states and unlock all sessions
            self.data.reset_all_sessions()
            self.data.reset_all_game_states()
            await interaction.response.send_message(
                "✅ All player sessions reset. Everyone can start a new game.",
                ephemeral=True,
            )
            asyncio.create_task(log_event(self.bot,
                title="🔄 All Sessions Reset",
                description=f"{interaction.user} reset all Dragon's Awakening sessions",
                color=discord.Color.dark_blue(),
            ))

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        Initializes Dragon's Awakening game system
        """
        print("🐉 Dragon's Awakening cog loaded successfully!")


# ── Views ──────────────────────────────────────────────────────────────────────

class GameStartView(discord.ui.View):
    def __init__(self, cog: DragonAwakening, user_id: int):
        super().__init__()
        self.cog = cog
        self.user_id = user_id

    @discord.ui.button(label="View Board", style=discord.ButtonStyle.primary)
    async def view_board_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return
        game_state = self.cog.active_games[self.user_id]
        embed = self.cog.ui.create_board_embed(game_state)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Flip Tile", style=discord.ButtonStyle.success)
    async def flip_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return
        modal = FlipTileModal(self.cog, self.user_id)
        await interaction.response.send_modal(modal)


class GameContinueView(discord.ui.View):
    def __init__(self, cog: DragonAwakening, user_id: int):
        super().__init__()
        self.cog = cog
        self.user_id = user_id

    @discord.ui.button(label="Flip Another", style=discord.ButtonStyle.success)
    async def flip_another(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return
        modal = FlipTileModal(self.cog, self.user_id)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Cash Out", style=discord.ButtonStyle.danger)
    async def cashout_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return
        await self.cog._cashout_logic(interaction)


class FlipTileModal(discord.ui.Modal):
    def __init__(self, cog: DragonAwakening, user_id: int):
        super().__init__(title="Flip a Tile")
        self.cog = cog
        self.user_id = user_id

    coordinates = discord.ui.TextInput(
        label="Coordinates (row,col)",
        placeholder="e.g. 1,3 or 4,5",
        required=True,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog._flip_tile_logic(interaction, self.coordinates.value)


async def setup(bot: commands.Bot):
    """
    Load the DragonAwakening cog into the bot

    Args:
        bot: The bot instance
    """
    await bot.add_cog(DragonAwakening(bot))
