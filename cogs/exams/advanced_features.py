"""
Advanced Features Cog for The Dragon's Awakening
Handles Hoard items (pre-game) and Contracts (in-game), plus /use_item.
"""

import discord
from discord.ext import commands
from discord import app_commands
import random
import asyncio
from typing import List
from cogs.exams.game_logic import HoardItem, Contract, GameState, TileType
from utils.dragon_logger import log_event, log_to_thread, create_session_thread, log_game_event


# ── Cost tables ───────────────────────────────────────────────────────────────

ITEM_INFLUENCE_COST: dict[HoardItem, int] = {
    HoardItem.IMPERIAL_COMMISSIONER_LENS: 3,
    HoardItem.EMPERORS_SURVEY:            1,
    HoardItem.EMPERORS_GOWN:              3,
    HoardItem.DRAGON_QI_SHIELD:           2,
    HoardItem.DRAGONS_GREED_SEAL:         2,
    HoardItem.FORBIDDEN_HOARD_TOKEN:      1,
}

# Starting charges per item
ITEM_CHARGES: dict[HoardItem, int] = {
    HoardItem.IMPERIAL_COMMISSIONER_LENS: 1,
    HoardItem.EMPERORS_SURVEY:            1,
    HoardItem.EMPERORS_GOWN:              1,
    HoardItem.DRAGON_QI_SHIELD:           2,
    HoardItem.DRAGONS_GREED_SEAL:         2,
    HoardItem.FORBIDDEN_HOARD_TOKEN:      1,
}

CONTRACT_COST: dict[Contract, tuple[str, int]] = {
    Contract.IMPERIAL_DEBT_INJECTION:    ("wealth",    2),
    Contract.IMPERIAL_FAVOR_FORGERY:     ("influence", 3),
    Contract.DIVINE_INSPECTION_OVERRIDE: ("influence", 5),
}

MANUAL_ITEMS: set[HoardItem] = {
    HoardItem.IMPERIAL_COMMISSIONER_LENS,
    HoardItem.EMPERORS_SURVEY,
    HoardItem.EMPERORS_GOWN,
    HoardItem.DRAGON_QI_SHIELD,
    HoardItem.FORBIDDEN_HOARD_TOKEN,
}


# ─────────────────────────────────────────────────────────────────────────────

class AdvancedFeatures(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ── /hoard ────────────────────────────────────────────────────────────────

    @app_commands.command(
        name="hoard",
        description="Buy a hoard item before/after a board, or take a contract mid-board."
    )
    async def access_hoard(self, interaction: discord.Interaction):
        user_id = interaction.user.id
        dragon_cog = self.bot.get_cog("DragonAwakening")
        if not dragon_cog:
            await interaction.response.send_message("❌ Game cog not loaded.", ephemeral=True)
            return

        exam_active = (
            interaction.guild is not None
            and dragon_cog.data.is_exam_active(interaction.guild_id)
        )

        game_state = dragon_cog.active_games.get(user_id)
        actively_playing = game_state is not None and not game_state.board_cashed_out

        if actively_playing:
            if "hoard_used" in game_state.active_items:
                await interaction.response.send_message(
                    "❌ You've already accessed the Hoard this round!", ephemeral=True
                )
                return

            # Reuse locked contracts for this board, or generate + lock new ones
            if game_state.offered_contracts:
                contracts = [Contract(v) for v in game_state.offered_contracts]
            else:
                contracts = random.sample(list(Contract), 2)
                game_state.offered_contracts = [c.value for c in contracts]
                dragon_cog.data.save_game_state(user_id, game_state)

            embed = _create_ingame_embed(contracts, game_state)
            view = InGameContractView(dragon_cog, user_id, contracts)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

        else:
            stats = dragon_cog.data.get_player_stats(user_id)
            stored_influence = stats.total_influence if stats else 0

            # Subtract any unsynced session losses so the hoard can't be exploited
            # when disasters reduced game_state.total_influence below what's in the DB.
            # Formula: effective = DB_influence + (session_total - session_synced)
            # When negative (losses exceed synced gains), this lowers stored_influence.
            _gs_check = game_state or dragon_cog.data.load_game_state(user_id)
            if _gs_check is not None:
                _unsynced = _gs_check.total_influence - _gs_check.influence_synced
                if _unsynced < 0:
                    stored_influence = max(0, stored_influence + _unsynced)

            # Reuse locked hoard items for this inter-board window, or generate + lock new ones
            # game_state exists for boards 2-5 (cashed out); may be None for brand-new players
            gs = game_state or dragon_cog.data.load_game_state(user_id)
            if gs and gs.offered_hoard_items:
                offered_items = [HoardItem(v) for v in gs.offered_hoard_items]
            else:
                offered_items = random.sample(list(HoardItem), 3)
                if gs:
                    gs.offered_hoard_items = [item.value for item in offered_items]
                    dragon_cog.active_games[user_id] = gs
                    dragon_cog.data.save_game_state(user_id, gs)

            embed = _create_pregame_embed(offered_items, stored_influence, exam_mode=exam_active)
            view = PreGameHoardView(dragon_cog, user_id, offered_items, stored_influence)

            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # ── /use_item ─────────────────────────────────────────────────────────────

    @app_commands.command(
        name="use_item",
        description="Activate a manually-triggered item from your hoard"
    )
    async def use_item(self, interaction: discord.Interaction):
        user_id = interaction.user.id
        dragon_cog = self.bot.get_cog("DragonAwakening")
        if not dragon_cog:
            await interaction.response.send_message("❌ Game cog not loaded.", ephemeral=True)
            return

        if user_id not in dragon_cog.active_games:
            game_state = dragon_cog.data.load_game_state(user_id)
            if game_state:
                dragon_cog.active_games[user_id] = game_state
            else:
                await interaction.response.send_message(
                    "❌ No active game. Use `/start_game` first.", ephemeral=True
                )
                return

        game_state = dragon_cog.active_games[user_id]

        held = [
            item for item in MANUAL_ITEMS
            if item.value in game_state.active_items
        ]

        if not held:
            await interaction.response.send_message(
                "🎒 You have no usable items right now.\n"
                "*(Passive items like Dragon's Qi Shield and Dragon's Greed Seal "
                "activate automatically on relevant flips.)*",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="🎒 Use an Item",
            description=(
                f"💰 Wealth: {game_state.current_wealth}  ·  "
                f"👑 Influence: {game_state.total_influence}\n\n"
                "Select an item to activate:"
            ),
            color=discord.Color.blurple(),
        )
        for item in held:
            embed.add_field(name=item.value, value=_get_item_description(item), inline=False)

        view = UseItemView(dragon_cog, user_id, held)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # ── Shared contract application ───────────────────────────────────────────

    @staticmethod
    def apply_contract(
        game_state: GameState,
        contract: Contract,
        forced_coord: tuple = None,
    ) -> dict:
        """
        Apply a contract to game_state and return a result dict.
        forced_coord: (r, c) — only used by Divine Inspection Override to skip
                      the random pick. If None, a random tile is chosen.
        """
        currency, amount = CONTRACT_COST[contract]

        if currency == "wealth" and game_state.current_wealth < amount:
            raise ValueError(f"Not enough wealth (need {amount}, have {game_state.current_wealth}).")
        if currency == "influence" and game_state.total_influence < amount:
            raise ValueError(f"Not enough influence (need {amount}, have {game_state.total_influence}).")

        if currency == "wealth":
            game_state.current_wealth -= amount
        else:
            game_state.total_influence -= amount

        result: dict = {"contract": contract, "cost": (currency, amount), "effects": []}

        if contract == Contract.IMPERIAL_DEBT_INJECTION:
            game_state.add_wealth(6)
            result["effects"].append("+6 wealth gained")
            result["effects"].append("Next disaster penalty doubled")
            game_state.active_items["debt_penalty"] = 1

        elif contract == Contract.IMPERIAL_FAVOR_FORGERY:
            game_state.active_items["karma_tainted"] = 1
            result["effects"].append("Next disaster negated (karma block armed)")
            result["effects"].append("Future disasters more likely (karma)")

        elif contract == Contract.DIVINE_INSPECTION_OVERRIDE:
            # Fully handled by DivinePickModal — intercept in _contract_selected
            # sends the modal before apply_contract is ever called.
            # Mechanic: player peeks a row/col, then one random tile is auto-flipped.
            result["effects"].append("Row/column inspection + auto-flip — handled interactively.")

        return result

    @commands.Cog.listener()
    async def on_ready(self):
        """
        This runs when the cog is loaded
        Initializes Dragon's Awakening advanced features system
        """
        print("👑 Advanced Features cog loaded successfully!")


# ── Embed helpers ─────────────────────────────────────────────────────────────

def _create_pregame_embed(
    items: List[HoardItem], stored_influence: int, exam_mode: bool = False
) -> discord.Embed:
    title = "🐲 The Flood Dragon's Hoard — Pre-Game"
    desc_extra = ""
    if exam_mode:
        title += " (Exam)"
        desc_extra = "\n⚔️ *Exam Mode: You have been allocated 3 items to choose from.*"
    embed = discord.Embed(
        title=title,
        description=(
            f"👑 Your stored influence: **{stored_influence}**\n\n"
            "Spend influence to carry a starting item into your next board. "
            f"Items you cannot afford are locked.{desc_extra}"
        ),
        color=discord.Color.from_rgb(180, 120, 0),
    )
    for item in items:
        cost = ITEM_INFLUENCE_COST[item]
        lock = "" if stored_influence >= cost else " 🔒"
        embed.add_field(
            name=f"{item.value}{lock}  ·  🏛️ {cost} influence",
            value=_get_item_description(item),
            inline=False,
        )
    return embed


def _create_ingame_embed(contracts: List[Contract], game_state: GameState) -> discord.Embed:
    embed = discord.Embed(
        title="📜 Imperial Contracts",
        description=(
            f"**Board {game_state.round_number}**  ·  "
            f"💰 Wealth: {game_state.current_wealth}  ·  "
            f"👑 Influence: {game_state.total_influence}\n\n"
            "Two contracts are on the table. Choose one — or walk away.\n"
            "Contracts you cannot afford are locked."
        ),
        color=discord.Color.from_rgb(200, 80, 0),
    )
    for contract in contracts:
        currency, amount = CONTRACT_COST[contract]
        icon = "💰" if currency == "wealth" else "👑"
        have = game_state.current_wealth if currency == "wealth" else game_state.total_influence
        lock = "" if have >= amount else " 🔒"
        embed.add_field(
            name=f"{contract.value}{lock}  ·  {icon} {amount} {currency}",
            value=_get_contract_description(contract),
            inline=False,
        )
    return embed


def _get_item_description(item: HoardItem) -> str:
    return {
        HoardItem.IMPERIAL_COMMISSIONER_LENS: "🔍 **Intel** — Directly reveals the type of 2 random unrevealed tiles (tiles stay unflipped, no wealth/disaster effects)",
        HoardItem.EMPERORS_SURVEY:            "📏 **Scouting** — Reveals disaster count in a random unrevealed 2×2 area",
        HoardItem.EMPERORS_GOWN:              "👗 **Safety** — Auto-blocks your next disaster (consumed on trigger)",
        HoardItem.DRAGON_QI_SHIELD:           "🛡️ **Deploy** — Activate to arm the shield. Once deployed, absorbs your next 2 disasters automatically.",
        HoardItem.DRAGONS_GREED_SEAL:         "💎 **Passive** — Next 2 wealth tiles ×1.5; disasters deal double penalty",
        HoardItem.FORBIDDEN_HOARD_TOKEN:      "❓ **Gamble** — Next flip becomes flat +3 wealth OR a disaster (50/50)",
    }.get(item, "Unknown item")


def _get_contract_description(contract: Contract) -> str:
    return {
        Contract.IMPERIAL_DEBT_INJECTION:    "Pay 2 wealth → gain +6 wealth. Next disaster penalty doubled.",
        Contract.IMPERIAL_FAVOR_FORGERY:     "Pay 3 influence → negate next disaster. Future disasters more likely (karma).",
        Contract.DIVINE_INSPECTION_OVERRIDE: "Pay 5 influence → peek at all tiles in a row or column, then one random unrevealed tile is auto-flipped (wealth or disaster applies).",
    }.get(contract, "Unknown contract")


# ── Views ─────────────────────────────────────────────────────────────────────

class PreGameHoardView(discord.ui.View):
    """
    Pre-game item picker.
    Discord limit: 5 rows × 5 buttons = 25 max.
    We have 6 items — 2 per row across rows 0–2.
    """

    def __init__(self, cog, user_id: int, items: List[HoardItem], stored_influence: int):
        super().__init__()
        self.cog = cog
        self.user_id = user_id
        self.items = items
        self.stored_influence = stored_influence

        for idx, item in enumerate(items):
            cost = ITEM_INFLUENCE_COST[item]
            button = discord.ui.Button(
                label=f"{item.value[:28]} ({cost} inf)",
                custom_id=f"pregame_{idx}",
                style=discord.ButtonStyle.primary,
                disabled=stored_influence < cost,
                row=idx // 2,   # 2 buttons per row → rows 0,0,1,1,2,2
            )
            button.callback = self._item_selected
            self.add_item(button)

    async def _item_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return

        idx = int(interaction.data["custom_id"].split("_")[-1])
        selected = self.items[idx]
        cost = ITEM_INFLUENCE_COST[selected]

        # Re-validate effective influence at click time (guards against unsynced losses)
        _stats = self.cog.data.get_player_stats(self.user_id)
        _effective = _stats.total_influence if _stats else 0
        _gs = self.cog.active_games.get(self.user_id) or self.cog.data.load_game_state(self.user_id)
        if _gs is not None:
            _unsynced = _gs.total_influence - _gs.influence_synced
            if _unsynced < 0:
                _effective = max(0, _effective + _unsynced)
        if _effective < cost:
            await interaction.response.send_message(
                f"❌ Not enough influence (need {cost}, have {_effective}).", ephemeral=True
            )
            return

        success = self.cog.data.spend_influence(self.user_id, cost)
        if not success:
            await interaction.response.send_message(
                f"❌ Not enough influence (need {cost}).", ephemeral=True
            )
            return

        # Store in-memory and persist to disk (survives bot restarts)
        prince = self.cog.princes.get(self.user_id)
        if prince is None:
            from game_logic import PrinceProfile
            prince = PrinceProfile(user_id=self.user_id)
            self.cog.princes[self.user_id] = prince
        prince.pending_hoard_item = selected
        self.cog.data.save_pending_hoard_item(self.user_id, selected.value)

        for child in self.children:
            child.disabled = True

        embed = discord.Embed(
            title="✨ Item Purchased!",
            description=(
                f"**{selected.value}** will be in your hoard when you start the next board.\n"
                f"🏛️ **{cost} influence** deducted.\n\n"
                + _get_item_description(selected)
            ),
            color=discord.Color.green(),
        )
        await interaction.response.edit_message(embed=embed, view=self)
        _gs = self.cog.active_games.get(self.user_id) or self.cog.data.load_game_state(self.user_id)
        asyncio.create_task(log_game_event(self.cog.bot, _gs,
            title="🛒 Hoard Item Purchased",
            description=f"<@{self.user_id}> bought **{selected.value}** for {cost} influence",
            color=discord.Color.from_rgb(180, 120, 0),
            fields=[
                {"name": "Item", "value": selected.value, "inline": True},
                {"name": "Cost", "value": f"{cost} influence", "inline": True},
                {"name": "Balance After", "value": str(self.stored_influence - cost), "inline": True},
            ],
        ))


class InGameContractView(discord.ui.View):
    """
    In-game contract picker — 2 contracts on row 0.
    """

    def __init__(self, cog, user_id: int, contracts: List[Contract]):
        super().__init__()
        self.cog = cog
        self.user_id = user_id
        self.contracts = contracts

        game_state = cog.active_games.get(user_id) or cog.data.load_game_state(user_id)
        if game_state and user_id not in cog.active_games:
            cog.active_games[user_id] = game_state
        for idx, contract in enumerate(contracts):
            currency, amount = CONTRACT_COST[contract]
            icon = "💰" if currency == "wealth" else "👑"
            have = game_state.current_wealth if currency == "wealth" else game_state.total_influence
            button = discord.ui.Button(
                label=f"{contract.value[:26]} ({icon}{amount})",
                custom_id=f"contract_{idx}",
                style=discord.ButtonStyle.danger,
                disabled=have < amount,
                row=0,
            )
            button.callback = self._contract_selected
            self.add_item(button)

    async def _contract_selected(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return

        idx = int(interaction.data["custom_id"].split("_")[-1])
        selected = self.contracts[idx]
        game_state = self.cog.active_games.get(self.user_id) or self.cog.data.load_game_state(self.user_id)
        if game_state is None:
            await interaction.response.send_message("❌ Game state not found.", ephemeral=True)
            return
        if self.user_id not in self.cog.active_games:
            self.cog.active_games[self.user_id] = game_state

        # Divine Inspection Override: let the player pick a row or column to inspect
        if selected == Contract.DIVINE_INSPECTION_OVERRIDE:
            currency, amount = CONTRACT_COST[selected]
            if game_state.total_influence < amount:
                await interaction.response.send_message(
                    f"❌ Not enough influence (need {amount}).", ephemeral=True
                )
                return
            if not game_state.grid.get_unrevealed_tiles():
                await interaction.response.send_message("❌ No unrevealed tiles left.", ephemeral=True)
                return
            modal = DivinePickModal(
                cog=self.cog, user_id=self.user_id, game_state=game_state,
                original_view=self, original_message=interaction.message,
            )
            await interaction.response.send_modal(modal)
            return

        try:
            result = AdvancedFeatures.apply_contract(game_state, selected)
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        game_state.active_items["hoard_used"] = 1

        # Imperial Favor Forgery may negate a disaster; check for disaster result
        if result.get("disaster"):
            nominal, actual = game_state.lose_wealth_to_disaster()
            if actual > 0 and game_state.influence_synced > 0:
                synced = min(actual, game_state.influence_synced)
                if synced > 0:
                    self.cog.data.apply_disaster_penalty(self.user_id, synced)
                    game_state.influence_synced -= synced
            if game_state.jack_partner_id:
                self.cog._sync_partner_disaster(game_state.jack_partner_id, nominal)
            result["effects"][-1] += f"  (−{actual} influence)"

        # Apply influence costs to linked partner (wealth costs are Jack-only)
        partner_charged = False
        if game_state.jack_partner_id:
            currency, amount = CONTRACT_COST[selected]
            if currency == "influence":
                partner_id = game_state.jack_partner_id
                partner_game = (
                    self.cog.active_games.get(partner_id)
                    or self.cog.data.load_game_state(partner_id)
                )
                if partner_game:
                    partner_game.total_influence -= amount  # can go negative
                    # Sync to persistent store (no floor — this mirrors disaster logic)
                    self.cog.data.apply_disaster_penalty(partner_id, amount)
                    self.cog.active_games[partner_id] = partner_game
                    self.cog.data.save_game_state(partner_id, partner_game)
                    partner_charged = True

        for child in self.children:
            child.disabled = True

        currency, amount = result["cost"]
        icon = "💰" if currency == "wealth" else "👑"
        effects_str = "\n".join(f"• {e}" for e in result["effects"])
        partner_line = f"\n\n🤝 *Linked partner also charged {amount} influence.*" if partner_charged else ""

        embed = discord.Embed(
            title=f"📜 Contract Accepted: {selected.value}",
            description=f"{icon} **{amount} {currency} deducted**\n\n{effects_str}{partner_line}",
            color=discord.Color.orange(),
        )
        flipped = result.get("flipped_coord")
        contract_mark = {flipped} if flipped else None

        embed.add_field(
            name="📊 Board",
            value=self.cog.ui.get_board_mini_display(game_state, mark=contract_mark),
            inline=False,
        )
        self.cog.ui.add_totals_to_embed(embed, game_state)
        embed.set_footer(
            text=f"Wealth: {game_state.current_wealth}  ·  Influence: {game_state.total_influence}"
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.cog.data.save_game_state(self.user_id, game_state)
        asyncio.create_task(log_game_event(self.cog.bot, game_state,
            title="📜 Contract Signed",
            description=f"<@{self.user_id}> took **{selected.value}**",
            color=discord.Color.orange(),
            fields=[
                {"name": "Contract", "value": selected.value, "inline": True},
                {"name": "Cost", "value": f"{result['cost'][1]} {result['cost'][0]}", "inline": True},
                {"name": "Effects", "value": "\n".join(result["effects"]), "inline": False},
            ],
        ))


class UseItemView(discord.ui.View):
    """Item usage view — up to 4 manual-trigger items, one button each on row 0."""

    def __init__(self, cog, user_id: int, held: List[HoardItem]):
        super().__init__()
        self.cog = cog
        self.user_id = user_id
        self.held = held

        for idx, item in enumerate(held):
            button = discord.ui.Button(
                label=item.value[:40],
                custom_id=f"useitem_{idx}",   # distinct prefix avoids any collision
                style=discord.ButtonStyle.primary,
                row=0,
            )
            button.callback = self._item_used
            self.add_item(button)

    async def _item_used(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.defer(ephemeral=True)
            return

        custom_id = interaction.data["custom_id"]
        if not custom_id.startswith("useitem_"):
            await interaction.response.defer(ephemeral=True)
            return

        idx = int(custom_id.split("_")[-1])
        item = self.held[idx]

        # Safe lookup — reloads from disk if active_games lost state (e.g. bot restart)
        game_state = self.cog.active_games.get(self.user_id)
        if game_state is None:
            game_state = self.cog.data.load_game_state(self.user_id)
            if game_state is None:
                await interaction.response.send_message(
                    "❌ Game state not found. Use `/start_game` first.", ephemeral=True
                )
                return
            self.cog.active_games[self.user_id] = game_state

        effect_lines = []
        scout_highlight: set[tuple[int, int]] = set()

        if item == HoardItem.IMPERIAL_COMMISSIONER_LENS:
            unrevealed = game_state.grid.get_unrevealed_tiles()
            if not unrevealed:
                await interaction.response.send_message("❌ No unrevealed tiles left!", ephemeral=True)
                return
            icon_map = {"DISASTER": "💥", "FARMLAND": "🌾", "BORDER_CITY": "🏛️", "MAJOR_CITY": "🏰"}
            name_map = {"DISASTER": "Disaster", "FARMLAND": "Farmland",
                        "BORDER_CITY": "Border City", "MAJOR_CITY": "Major City"}
            picks = random.sample(unrevealed, min(2, len(unrevealed)))
            for r, c in picks:
                tile = game_state.grid.grid[r][c]
                icon = icon_map.get(tile.tile_type.name, "❓")
                name = name_map.get(tile.tile_type.name, "?")
                effect_lines.append(f"🔍 ({r+1},{c+1}) → {icon} {name}")
                scout_highlight.add((r, c))
            game_state.consume_item(HoardItem.IMPERIAL_COMMISSIONER_LENS)

        elif item == HoardItem.EMPERORS_SURVEY:
            all_anchors = [(r, c) for r in range(4) for c in range(4)]
            preferred = [
                (r, c) for r, c in all_anchors
                if any(
                    not game_state.grid.grid[r + dr][c + dc].revealed
                    for dr in range(2) for dc in range(2)
                )
            ]
            r0, c0 = random.choice(preferred if preferred else all_anchors)
            count = sum(
                1 for dr in range(2) for dc in range(2)
                if game_state.grid.grid[r0 + dr][c0 + dc].is_disaster()
            )
            scout_highlight = {(r0 + dr, c0 + dc) for dr in range(2) for dc in range(2)}
            effect_lines.append(
                f"📏 Rows {r0+1}–{r0+2}, Cols {c0+1}–{c0+2} — **{count}** disaster(s) hidden\n"
                f"*(🟡 = scouted area)*"
            )
            game_state.consume_item(HoardItem.EMPERORS_SURVEY)

        elif item == HoardItem.EMPERORS_GOWN:
            effect_lines.append(
                "👗 **Emperor's Gown is armed** — your next disaster will be negated automatically."
            )

        elif item == HoardItem.DRAGON_QI_SHIELD:
            charges = game_state.active_items.pop(item.value, 0)
            game_state.active_items["qi_shield_active"] = charges
            effect_lines.append(
                f"🛡️ **Dragon's Qi Shield deployed!** — The next **{charges}** disaster(s) will be absorbed automatically."
            )

        elif item == HoardItem.FORBIDDEN_HOARD_TOKEN:
            effect_lines.append(
                "❓ **Forbidden Token is armed** — your next flip will become "
                "flat +3 wealth or a disaster (50/50). Fires automatically."
            )

        for child in self.children:
            child.disabled = True

        embed = discord.Embed(
            title=f"✨ {item.value}",
            description="\n".join(effect_lines),
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="📊 Board",
            value=self.cog.ui.get_board_mini_display(game_state, highlight=scout_highlight or None),
            inline=False,
        )
        self.cog.ui.add_totals_to_embed(embed, game_state)
        embed.set_footer(
            text=f"💰 Wealth: {game_state.current_wealth}  ·  👑 Influence: {game_state.total_influence}"
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.cog.data.save_game_state(self.user_id, game_state)
        asyncio.create_task(log_game_event(self.cog.bot, game_state,
            title="🎒 Item Used",
            description=f"<@{self.user_id}> activated **{item.value}**",
            color=discord.Color.blurple(),
            fields=[
                {"name": "Item", "value": item.value, "inline": True},
                {"name": "Effect", "value": "\n".join(effect_lines) if effect_lines else "—", "inline": False},
            ],
        ))


class DivinePickModal(discord.ui.Modal, title="📜 Divine Inspection Override"):
    """Player picks a row or column to peek at, then one random tile is auto-flipped."""

    row_or_col = discord.ui.TextInput(
        label="Row or Column to inspect",
        placeholder="R1–R5 for a row, C1–C5 for a column  (e.g. R3 or C2)",
        required=True,
        max_length=2,
    )

    def __init__(self, cog, user_id: int, game_state, original_view, original_message):
        super().__init__()
        self.cog = cog
        self.user_id = user_id
        self.game_state = game_state
        self.original_view = original_view
        self.original_message = original_message

    async def on_submit(self, interaction: discord.Interaction):
        game_state = self.game_state
        raw = self.row_or_col.value.strip().upper()

        # ── Parse R/C + digit ─────────────────────────────────────────────────
        if len(raw) == 2 and raw[0] in ("R", "C") and raw[1].isdigit():
            axis = raw[0]
            idx = int(raw[1]) - 1
        else:
            await interaction.response.send_message(
                "❌ Invalid input. Use **R1–R5** for a row or **C1–C5** for a column (e.g. `R3` or `C2`).",
                ephemeral=True,
            )
            return

        if not (0 <= idx < 5):
            await interaction.response.send_message(
                "❌ Number must be between 1 and 5.", ephemeral=True
            )
            return

        # ── Deduct influence cost ──────────────────────────────────────────────
        _, amount = CONTRACT_COST[Contract.DIVINE_INSPECTION_OVERRIDE]
        game_state.total_influence -= amount

        # ── Part 1: Peek at every tile in the chosen row / column ─────────────
        icon_map  = {"DISASTER": "💥", "FARMLAND": "🌾", "BORDER_CITY": "🏛️", "MAJOR_CITY": "🏰"}
        name_map  = {"DISASTER": "Disaster", "FARMLAND": "Farmland",
                     "BORDER_CITY": "Border City", "MAJOR_CITY": "Major City"}
        peek_lines = []

        if axis == "R":
            label     = f"Row {idx + 1}"
            highlight = {(idx, c) for c in range(5)}
            for c in range(5):
                tile   = game_state.grid.grid[idx][c]
                icon   = icon_map.get(tile.tile_type.name, "❓")
                suffix = " *(revealed)*" if tile.revealed else ""
                peek_lines.append(f"({idx+1},{c+1}) {icon} {name_map.get(tile.tile_type.name, '?')}{suffix}")
        else:
            label     = f"Column {idx + 1}"
            highlight = {(r, idx) for r in range(5)}
            for r in range(5):
                tile   = game_state.grid.grid[r][idx]
                icon   = icon_map.get(tile.tile_type.name, "❓")
                suffix = " *(revealed)*" if tile.revealed else ""
                peek_lines.append(f"({r+1},{idx+1}) {icon} {name_map.get(tile.tile_type.name, '?')}{suffix}")

        # ── Part 2: Auto-flip one tile — biased toward disasters ─────────────
        unrevealed = game_state.grid.get_unrevealed_tiles()
        flip_lines = []
        flip_coord = None
        disaster_occurred = False

        if unrevealed:
            # Disasters are 3× more likely to be picked than safe tiles.
            flip_weights = [
                3.0 if game_state.grid.grid[r][c].is_disaster() else 1.0
                for r, c in unrevealed
            ]
            (fr, fc), = random.choices(unrevealed, weights=flip_weights, k=1)
            flip_coord = (fr, fc)
            tile = game_state.grid.reveal_tile(fr, fc)
            game_state.flips_this_round += 1
            tile_icon = icon_map.get(tile.tile_type.name, "❓")

            if not tile.is_disaster():
                wealth = tile.get_wealth()
                game_state.add_wealth(wealth)
                flip_lines.append(f"🎲 Auto-flipped ({fr+1},{fc+1}) → {tile_icon}  **+{wealth} wealth**")
            else:
                flip_lines.append(f"🎲 Auto-flipped ({fr+1},{fc+1}) → 💥  **DISASTER!**")
                nominal, actual = game_state.lose_wealth_to_disaster()
                if actual > 0 and game_state.influence_synced > 0:
                    synced = min(actual, game_state.influence_synced)
                    if synced > 0:
                        self.cog.data.apply_disaster_penalty(self.user_id, synced)
                        game_state.influence_synced -= synced
                if game_state.jack_partner_id:
                    self.cog._sync_partner_disaster(game_state.jack_partner_id, nominal)
                flip_lines[-1] += f"  (−{actual} influence)"
                disaster_occurred = True
        else:
            flip_lines.append("*(No unrevealed tiles remaining — nothing to flip.)*")

        # ── Jack partner: charge influence cost ───────────────────────────────
        extra_lines = []
        if game_state.jack_partner_id:
            partner_id   = game_state.jack_partner_id
            partner_game = (
                self.cog.active_games.get(partner_id)
                or self.cog.data.load_game_state(partner_id)
            )
            if partner_game:
                partner_game.total_influence -= amount
                self.cog.data.apply_disaster_penalty(partner_id, amount)
                self.cog.active_games[partner_id] = partner_game
                self.cog.data.save_game_state(partner_id, partner_game)
                extra_lines.append(f"🤝 Linked partner also charged {amount} influence.")

        game_state.active_items["hoard_used"] = 1

        # ── Build result embed (ephemeral reply, same pattern as Lens/Survey) ──
        desc_parts = (
            [f"👑 **{amount} influence deducted**", ""]
            + [f"🔍 **{label} Inspection**"]
            + [f"• {l}" for l in peek_lines]
            + ["", "**Auto-flip**"]
            + [f"• {l}" for l in flip_lines]
        )
        if extra_lines:
            desc_parts += [""] + [f"• {l}" for l in extra_lines]

        # Highlight both the inspected row/col and the auto-flipped cell
        board_mark = {flip_coord} if flip_coord else None
        embed = discord.Embed(
            title=f"📜 {Contract.DIVINE_INSPECTION_OVERRIDE.value}",
            description="\n".join(desc_parts),
            color=discord.Color.orange(),
        )
        embed.add_field(
            name="📊 Board",
            value=self.cog.ui.get_board_mini_display(game_state, highlight=highlight, mark=board_mark),
            inline=False,
        )
        self.cog.ui.add_totals_to_embed(embed, game_state)

        # Disable contract buttons on the original message
        for child in self.original_view.children:
            child.disabled = True
        try:
            await self.original_message.edit(view=self.original_view)
        except Exception:
            pass

        self.cog.data.save_game_state(self.user_id, game_state)
        await interaction.response.send_message(embed=embed, ephemeral=True)

        asyncio.create_task(log_game_event(self.cog.bot, game_state,
            title="📜 Divine Override Used",
            description=f"<@{self.user_id}> inspected {label}, auto-flipped ({fr+1},{fc+1})" if flip_coord else f"<@{self.user_id}> inspected {label}",
            color=discord.Color.orange(),
            fields=[
                {"name": "Inspected", "value": label, "inline": True},
                {"name": "Auto-flip", "value": f"({fr+1},{fc+1}) → {'Disaster' if disaster_occurred else f'+{tile.get_wealth()} wealth'}" if flip_coord else "None", "inline": True},
                {"name": "Cost", "value": f"{amount} influence", "inline": True},
            ],
        ))


async def setup(bot: commands.Bot):
    """
    Load the AdvancedFeatures cog into the bot

    Args:
        bot: The bot instance
    """
    await bot.add_cog(AdvancedFeatures(bot))
