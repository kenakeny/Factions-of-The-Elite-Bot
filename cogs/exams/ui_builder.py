"""
UI Builder for The Dragon's Awakening Discord Bot
Creates beautiful embeds and displays
"""

import discord
from typing import Optional
from cogs.exams.game_logic import GameState, Tile, TileType, FaceCardAbilities, PrinceProfile


class UIBuilder:
    """Handles all UI creation for embeds and displays"""
    
    DRAGON_COLOR = discord.Color.from_rgb(255, 100, 0)  # Orange
    SUCCESS_COLOR = discord.Color.from_rgb(0, 200, 100)  # Green
    DISASTER_COLOR = discord.Color.from_rgb(200, 0, 0)  # Red
    NEUTRAL_COLOR = discord.Color.from_rgb(100, 150, 255)  # Blue
    
    def create_game_start_embed(
        self, 
        user: discord.User,
        face_card_ability: Optional[FaceCardAbilities] = None
    ) -> discord.Embed:
        """Create the initial game start embed"""
        embed = discord.Embed(
            title="🐉 The Dragon's Awakening",
            description="Your fate awaits, Prince. Can you weather the Dragon's Fever?",
            color=self.DRAGON_COLOR
        )
        
        embed.set_author(name=user.display_name, icon_url=user.avatar.url if user.avatar else None)
        
        embed.add_field(
            name="📜 Your Quest",
            value=(
                "Maximize your influence by wisely cultivating your territory.\n"
                "Flip tiles to gain wealth, but beware as disaster lurks.\n"
                "Cash out to convert wealth into influence and survive another round."
            ),
            inline=False
        )
        
        if face_card_ability:
            embed.add_field(
                name="⚜️ Your Ability",
                value=self._get_ability_description(face_card_ability),
                inline=False
            )
        
        embed.add_field(
            name="⚡ Quick Start",
            value=(
                "1. `/board` - View your 5×5 grid\n"
                "2. `/flip <coords>` - Flip a tile (e.g. 1,3 or 4,5)\n"
                "3. `/cashout` - End round & convert wealth to influence\n"
                "4. `/stats` - Check your progress"
            ),
            inline=False
        )
        
        embed.set_footer(text="Use the buttons below to continue!")
        
        return embed
    
    def create_board_embed(self, game_state: GameState) -> discord.Embed:
        """Create a detailed board view embed"""
        embed = discord.Embed(
            title="📊 Your Territory",
            description="Your 5×5 grid with row and column totals",
            color=self.NEUTRAL_COLOR
        )
        
        # Create board visualization
        board_str = self._create_board_visualization(game_state.grid)
        embed.add_field(
            name="Grid Overview",
            value=board_str,
            inline=False
        )
        
        self.add_totals_to_embed(embed, game_state)
        
        # Current stats
        stats = (
            f"💰 Round Wealth: **{game_state.current_wealth}**\n"
            f"👑 Total Influence: **{game_state.total_influence}**\n"
            f"📍 Round: **{game_state.round_number}**\n"
            f"🎲 Flips This Round: **{game_state.flips_this_round}**"
        )
        embed.add_field(name="📈 Status", value=stats, inline=False)
        
        embed.set_footer(text="Use /flip <coordinates> to flip a tile")
        
        return embed
    
    def create_flip_result_embed(
        self,
        user: discord.User,
        tile: Tile,
        wealth_gained: int
    ) -> discord.Embed:
        """Create embed for a successful tile flip"""
        embed = discord.Embed(
            title="✨ Tile Revealed!",
            description=f"You've uncovered a treasure!",
            color=self.SUCCESS_COLOR
        )
        
        embed.set_author(name=user.display_name, icon_url=user.avatar.url if user.avatar else None)
        
        # Tile info
        tile_emoji = self._get_tile_emoji(tile)
        tile_name = self._get_tile_name(tile)
        
        embed.add_field(
            name="📍 Tile Type",
            value=f"{tile_emoji} **{tile_name}**",
            inline=False
        )
        
        embed.add_field(
            name="💰 Wealth Gained",
            value=f"+{wealth_gained} wealth",
            inline=False
        )
        
        return embed
    
    def create_disaster_embed(self, user: discord.User) -> discord.Embed:
        """Create embed for hitting a disaster"""
        embed = discord.Embed(
            title="💥 DISASTER STRUCK!",
            description="All your wealth for this round is lost!",
            color=self.DISASTER_COLOR
        )
        
        embed.set_author(name=user.display_name, icon_url=user.avatar.url if user.avatar else None)
        
        embed.add_field(
            name="⚠️ Consequence",
            value="Your round wealth has been reset to 0.",
            inline=False
        )
        
        return embed
    
    def create_cashout_embed(
        self,
        user: discord.User,
        influence_gained: int,
        game_state: GameState
    ) -> discord.Embed:
        """Create embed for cashing out"""
        embed = discord.Embed(
            title="💎 Wealth Converted",
            description="Your wealth has been converted to influence!",
            color=self.SUCCESS_COLOR
        )
        
        embed.set_author(name=user.display_name, icon_url=user.avatar.url if user.avatar else None)
        
        embed.add_field(
            name="✨ Influence Gained",
            value=f"+{influence_gained} influence",
            inline=False
        )
        
        embed.add_field(
            name="👑 Total Influence",
            value=f"**{game_state.total_influence}**",
            inline=True
        )
        
        embed.add_field(
            name="🗺️ Progress",
            value=f"Board **{game_state.round_number}** complete",
            inline=True
        )

        embed.add_field(
            name="🔄 What's Next",
            value="Use `/hoard` to spend influence on items, then `/start_game` to advance to the next board.",
            inline=False
        )
        
        return embed
    
    def create_stats_embed(
        self,
        game_state: GameState,
        prince: PrinceProfile
    ) -> discord.Embed:
        """Create a stats summary embed"""
        embed = discord.Embed(
            title="📊 Game Statistics",
            color=self.NEUTRAL_COLOR
        )
        
        # Main stats
        stats = (
            f"👑 **Total Influence:** {game_state.total_influence}\n"
            f"💰 **Round Wealth:** {game_state.current_wealth}\n"
            f"📍 **Current Round:** {game_state.round_number}\n"
            f"🎲 **Flips This Round:** {game_state.flips_this_round}"
        )
        embed.add_field(name="Core Stats", value=stats, inline=False)
        
        # Face card info
        if prince.face_card:
            ability_desc = self._get_ability_description(prince.face_card)
            ability_status = "✅ Available" if not prince.ability_used else "❌ Used"
            embed.add_field(
                name=f"⚜️ {prince.face_card.value}",
                value=f"{ability_desc}\n\n**Status:** {ability_status}",
                inline=False
            )
        
        # Grid status
        unrevealed = len(game_state.grid.get_unrevealed_tiles())
        embed.add_field(
            name="📍 Territory Status",
            value=f"Unrevealed tiles: {unrevealed}/25",
            inline=False
        )
        
        # Active items
        if game_state.active_items:
            items_str = "\n".join(
                f"• {name} ({charges} charge(s))"
                for name, charges in game_state.active_items.items()
            )
            embed.add_field(name="🛡️ Active Items", value=items_str, inline=False)
        
        return embed
    
    def get_board_mini_display(
        self, game_state: GameState, highlight: set = None, mark: set = None
    ) -> str:
        """Get a compact board display.
        highlight={(r,c),...} — unrevealed scouted tiles shown as 🟡.
        mark={(r,c),...}     — just-flipped tiles shown as 🌟 regardless of state."""
        return self._create_board_visualization(game_state.grid, highlight=highlight, mark=mark)

    def add_totals_to_embed(self, embed: discord.Embed, game_state: GameState):
        """Append row and column wealth/disaster totals as two inline fields."""
        num_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
        row_lines = ""
        for i in range(5):
            wealth, disasters = game_state.grid.get_row_total(i)
            row_lines += f"{num_emojis[i]} {wealth}💰 {disasters}💥\n"
        col_lines = ""
        for j in range(5):
            wealth, disasters = game_state.grid.get_col_total(j)
            col_lines += f"{num_emojis[j]} {wealth}💰 {disasters}💥\n"
        embed.add_field(name="📊 Rows", value=row_lines, inline=True)
        embed.add_field(name="📊 Cols", value=col_lines, inline=True)
    
    # Helper methods
    
    def _create_board_visualization(self, grid, highlight: set = None, mark: set = None) -> str:
        """Table-style board. Each emoji cell is 4 chars wide (space+emoji+space), so
        column separators use `----` (4 dashes) and the row-label column uses `---` (3 dashes).
        highlight: set of (row, col) — unrevealed scouted tiles render as 🟡.
        mark:      set of (row, col) — just-flipped tiles render as 🌟 (overrides highlight)."""
        num_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
        sep = "---+" + "+".join(["----"] * 5) + "+"
        header = "   | " + " | ".join(num_emojis) + " |"

        lines = [header, sep]
        for i in range(5):
            cells = []
            for j in range(5):
                tile = grid.grid[i][j]
                if mark and (i, j) in mark:
                    cells.append("🌟")
                elif highlight and (i, j) in highlight and not tile.revealed:
                    cells.append("🟡")
                else:
                    cells.append(self._get_tile_emoji(tile))
            lines.append(num_emojis[i] + " | " + " | ".join(cells) + " |")
            if i < 4:
                lines.append(sep)

        return "```\n" + "\n".join(lines) + "\n```"
    
    @staticmethod
    def _get_tile_emoji(tile: Tile) -> str:
        """Get emoji for a tile"""
        if not tile.revealed:
            return "❓"
        elif tile.is_disaster():
            return "💥"
        elif tile.tile_type == TileType.FARMLAND:
            return "🌾"
        elif tile.tile_type == TileType.BORDER_CITY:
            return "🏛️"
        else:  # MAJOR_CITY
            return "🏰"
    
    @staticmethod
    def _get_tile_name(tile: Tile) -> str:
        """Get name for a tile type"""
        if tile.tile_type == TileType.FARMLAND:
            return "Farmland"
        elif tile.tile_type == TileType.BORDER_CITY:
            return "Border City"
        elif tile.tile_type == TileType.MAJOR_CITY:
            return "Major City"
        else:
            return "Disaster"
    
    @staticmethod
    def _get_ability_description(ability: FaceCardAbilities) -> str:
        """Get description of a face card ability"""
        descriptions = {
            FaceCardAbilities.KING_OF_DIAMONDS: (
                "⚜️ **Crown Prince's Insight**\n"
                "Instantly reveal every safe tile on ONE board — skip all disasters and collect maximum wealth."
            ),
            FaceCardAbilities.QUEEN_OF_SPADES: (
                "🎲 **Fortune Favours the Bold**\n"
                "For ONE board: all wealth gains are **doubled** and all disaster penalties are **halved**."
            ),
            FaceCardAbilities.JACK_OF_CLUBS: (
                "🤝 **Pack Leader**\n"
                "For ONE board, link with a partner. The Jack plays the shared board solo — "
                "both players receive the **same influence** at cashout, and each loses one board slot."
            ),
        }
        return descriptions.get(ability, "Unknown ability")

    def create_king_solve_embed(
        self, tiles_flipped: int, wealth_gained: int, game_state
    ) -> discord.Embed:
        embed = discord.Embed(
            title="👑 Emperor's Eye — Board Solved!",
            description=(
                f"The Crown Prince's mastery has revealed all safe territories.\n\n"
                f"**{tiles_flipped}** tiles revealed  ·  **+{wealth_gained}** wealth gained"
            ),
            color=discord.Color.gold(),
        )
        embed.add_field(name="💰 Current Wealth", value=str(game_state.current_wealth), inline=True)
        embed.add_field(name="👑 Total Influence", value=str(game_state.total_influence), inline=True)
        embed.add_field(name="📊 Board", value=self._create_board_visualization(game_state.grid), inline=False)
        self.add_totals_to_embed(embed, game_state)
        embed.set_footer(text="Use /cashout or Cash Out below to bank your wealth.")
        return embed

    def create_queen_activate_embed(self, game_state) -> discord.Embed:
        embed = discord.Embed(
            title="🎲 Queen's Gamble — Activated!",
            description=(
                "Fortune favours the bold!\n\n"
                "For the rest of this board:\n"
                "• 💰 All wealth gains are **doubled**\n"
                "• 💥 All disaster penalties are **halved**\n\n"
                "Go forth and claim your destiny!"
            ),
            color=discord.Color.purple(),
        )
        embed.add_field(name="💰 Current Wealth", value=str(game_state.current_wealth), inline=True)
        embed.add_field(name="👑 Total Influence", value=str(game_state.total_influence), inline=True)
        return embed

    def create_jack_link_request_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🤝 Board Link Invitation",
            description=(
                "A fellow Prince (Jack of Clubs) has invited you to share a board.\n\n"
                "If you accept:\n"
                "• The Jack will play the shared board **solo** on your behalf\n"
                "• You'll both receive the **same influence** when they cash out\n"
                "• Disasters hit **both players** — shared risk\n"
                "• One board slot is consumed from each of you\n\n"
                "Use `/accept_link` to accept."
            ),
            color=discord.Color.blurple(),
        )
        return embed

    def create_jack_link_accepted_embed(self, partner_name: str) -> discord.Embed:
        embed = discord.Embed(
            title="🤝 Link Established!",
            description=(
                f"**{partner_name}** has accepted the board link.\n\n"
                "You will play the shared board solo — your partner waits.\n"
                "Start the linked board with `/start_game ability:True` when ready."
            ),
            color=discord.Color.green(),
        )
        return embed

    # ── Exam Embeds ────────────────────────────────────────────────────────

    def create_exam_standings_embed(
        self,
        standings: list,
        exam_active: bool = True,
    ) -> discord.Embed:
        """
        standings: list of (username, influence, faction) sorted desc by influence.
        """
        title = "🏆 Dragon Leaderboard — Live Rankings"
        embed = discord.Embed(title=title, color=discord.Color.from_rgb(255, 215, 0))

        if not standings:
            embed.description = "No results yet — no players have completed their sessions."
            return embed

        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]
        lines = []
        for i, (name, influence, faction) in enumerate(standings):
            prefix = medals[i] if i < len(medals) else f"{i+1}."
            lines.append(f"{prefix} **{name}** [{faction}] — {influence} influence")
        embed.description = "\n".join(lines)
        return embed

    def create_exam_results_embed(
        self,
        standings: list,
        karma_leader: Optional[tuple],
    ) -> discord.Embed:
        """Full end-of-exam results embed with accolades."""
        embed = discord.Embed(
            title="🐉 Dragon's Awakening — Exam Complete!",
            description="The Dragon has chosen his heir. The results are final.",
            color=discord.Color.from_rgb(255, 100, 0),
        )

        if standings:
            medals = ["🥇", "🥈", "🥉", "4️⃣"]
            lines = []
            for i, (name, influence, faction) in enumerate(standings):
                prefix = medals[i] if i < len(medals) else f"{i+1}."
                lines.append(f"{prefix} **{name}** [{faction}] — {influence} influence")
            embed.add_field(name="📊 Final Rankings", value="\n".join(lines), inline=False)

            # Accolade: Most Influential
            winner_name, winner_inf, winner_faction = standings[0]
            embed.add_field(
                name="👑 Most Influential — Heir to the Dragon Throne",
                value=(
                    f"**{winner_name}** [{winner_faction}]\n"
                    f"*+100 FPts · +Ace Card · +250,000 PPts*"
                ),
                inline=False,
            )

        # Accolade: Hated by Karma
        if karma_leader:
            karma_name, karma_penalty = karma_leader
            embed.add_field(
                name="💀 Hated by Karma — Lady Karma's Favourite",
                value=(
                    f"**{karma_name}** — {karma_penalty} total disaster penalty\n"
                    f"*+Ace Card · +100,000 PPts*"
                ),
                inline=False,
            )

        # FPt rewards — dynamic faction ranking
        faction_scores: dict[str, list[int]] = {}
        for _name, influence, faction in standings:
            faction_scores.setdefault(faction, []).append(influence)
        faction_ranked = sorted(
            faction_scores.items(),
            key=lambda kv: sum(sorted(kv[1], reverse=True)[:8]) / max(len(kv[1]), 1),
            reverse=True,
        )
        fpt_medals = ["🥇", "🥈", "🥉", "4️⃣"]
        fpt_values = ["+150 FPts", "+75 FPts", "−75 FPts", "−150 FPts"]
        fpt_lines = [
            f"{fpt_medals[i]} **{faction}** — {fpt_values[i]}"
            for i, (faction, _) in enumerate(faction_ranked[:4])
        ]
        embed.add_field(
            name="🏅 Faction FPt Rewards",
            value="\n".join(fpt_lines) if fpt_lines else "No factions ranked.",
            inline=False,
        )
        embed.set_footer(text="Rewards must be distributed manually by an admin.")
        return embed