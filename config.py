"""
Centralized Configuration File
Contains all bot settings, IDs, images, and game parameters
"""

# ===== DATABASE DIRECTORY =====
DB_DIRECTORY = "/data"

# ===== DISCORD IDS =====
FACTION_JOIN_CHANNEL_ID = 1453308831831560395
FACTION_CHAT_CHANNEL_ID = 1456360082156687482
LEADERBOARD_CHANNEL_ID = 1456360198774980762
FACTION_CATEGORY_ID = 1313405866980151306
FACTION_LOG_CHANNEL_ID = 1456360145176232151
GACHA_LOG_CHANNEL_ID = 1491808307248238772

# ===== CATEGORY ERROR MESSAGE =====
CATEGORY_ERROR_MESSAGE = "This command can only be used inside faction channels."

# ===== BANNER IMAGE =====
BANNER_IMAGE = "https://res.cloudinary.com/fote-v3/image/upload/v1769130479/FOTE_Banner_r8f8kp.jpg"

# ===== FACTION ROLES =====
FACTION_ROLES = {
    "Ayanokoji": 1453307346733371442,
    "Suzune": 1453307379591413791,
    "Honami": 1453307447698526353,
    "Ryuuen": 1453307416673390652,
}

# ===== FACTION ICONS =====
FACTION_ICONS = {
    "Honami": "https://res.cloudinary.com/fote-v3/image/upload/v1769130202/ichinose_mugrlh.jpg",
    "Ayanokoji": "https://res.cloudinary.com/fote-v3/image/upload/v1769130203/ayanokoji_njq5mw.jpg",
    "Ryuuen": "https://res.cloudinary.com/fote-v3/image/upload/v1769130203/ryuuen_dhjsli.jpg",
    "Suzune": "https://res.cloudinary.com/fote-v3/image/upload/v1769130203/horikita_vqoyct.jpg"
}

# ===== FACE CARD CONFIGURATION =====
FACE_CARD_IMAGES = {
    "Queen of Spades": "https://res.cloudinary.com/fote-v3/image/upload/v1769130515/queen_of_spades_ho2qgm.png",
    "Queen of Diamonds": "https://res.cloudinary.com/fote-v3/image/upload/v1769130513/queen_of_diamonds_cxvgia.png",
    "Queen of Hearts": "https://res.cloudinary.com/fote-v3/image/upload/v1769130512/queen_of_hearts_j3xzir.png",
    "Queen of Clubs": "https://res.cloudinary.com/fote-v3/image/upload/v1769130511/queen_of_clubs_tnvvrc.png",
    "King of Hearts": "https://res.cloudinary.com/fote-v3/image/upload/v1769130510/king_of_hearts_rtehdo.png",
    "King of Spades": "https://res.cloudinary.com/fote-v3/image/upload/v1769130508/king_of_spades_yaymq3.png",
    "King of Clubs": "https://res.cloudinary.com/fote-v3/image/upload/v1769130507/king_of_clubs_qtm9mm.png",
    "King of Diamonds": "https://res.cloudinary.com/fote-v3/image/upload/v1769130560/king_of_diamonds_afhrc2.png",
    "Jack of Hearts": "https://res.cloudinary.com/fote-v3/image/upload/v1769130507/jack_of_hearts_uih9al.png",
    "Jack of Diamonds": "https://res.cloudinary.com/fote-v3/image/upload/v1769130505/jack_of_diamonds_rck9ly.png",
    "Jack of Clubs": "https://res.cloudinary.com/fote-v3/image/upload/v1769130505/jack_of_clubs_skfptr.png",
    "Jack of Spades": "https://res.cloudinary.com/fote-v3/image/upload/v1769130504/jack_of_spades_roq1sh.png",
}

ACE_IMAGE = "https://res.cloudinary.com/fote-v3/image/upload/v1769130503/Ace_xugwxp.png"

FACE_CARDS = [
    "King of Diamonds", "Queen of Diamonds", "Jack of Diamonds",
    "King of Clubs", "Queen of Clubs", "Jack of Clubs",
    "King of Hearts", "Queen of Hearts", "Jack of Hearts",
    "King of Spades", "Queen of Spades", "Jack of Spades",
]

# ===== SHOP CONFIGURATION =====
SHOP_ITEMS = [
    "Faction Transfer Ticket",
    "Faction Swap Ticket",
    "Money Steal",
    "Contract",
    "Forced Participation",
    "Game Reveal",
    "Game Manipulate",
]

ACE_ITEM = "Ace"

ALL_ITEMS = [ACE_ITEM] + FACE_CARDS + SHOP_ITEMS


# ===== GACHA CONFIGURATION =====
BOOSTER_ROLE_ID = 1456382423129391319 

# Characters granted to boosters (list of character IDs)
BOOSTER_CHARACTERS = [44]

SERIES_LIST = {
    1: "Classroom of the Elite"
}

# Pull rates for each rarity (must sum to 100)
# Note: SP cannot be pulled
PULL_RATES = {
    1: 60,  # N: 60% chance
    2: 25,  # R: 25% chance
    3: 10,  # SR: 10% chance
    4: 5,   # SSR: 5% chance
}

# Cost for gacha commands (in currency)
SPIN_COST = 1200
MULTI_SPIN_COST = 10000

# Rarity emoji for display
# This is to represent the rarity of a card
RARITY_EMOJI = {
    1: "<:n_rarity:1488184060328280224>",
    2: "<:r_rarity:1488184064216141866>",
    3: "<:sr_rarity:1488184067420848300>",
    4: "<:ssr_rarity:1488184071321555014>",
    5: "<:sp_rarity:1488184075071000808>"
}

# Rarity emoji images for footer display (Discord footers can't render custom emojis, need image URLs)
RARITY_EMOJI_IMAGE = {
    1: "https://res.cloudinary.com/fote-v3/image/upload/v1770163142/n_rarity_b06ab7.png",
    2: "https://res.cloudinary.com/fote-v3/image/upload/v1770163143/r_rarity_zkc7fz.png",
    3: "https://res.cloudinary.com/fote-v3/image/upload/v1770163143/sr_rarity_vhp8o6.png",
    4: "https://res.cloudinary.com/fote-v3/image/upload/v1770163143/ssr_rarity_w9l5i3.png",
    5: "https://res.cloudinary.com/fote-v3/image/upload/v1770163143/sp_rarity_bkhttq.png"
}

# Rarity colors for embeds and image generation (RGB tuples)
RARITY_COLORS = {
    1: (149, 149, 149),  # N (gray)
    2: (0, 95, 216),     # R (blue)
    3: (240, 36, 4),     # SR (orange)
    4: (164, 53, 223),   # SSR (purple)
    5: (249, 229, 56)    # SP (bright gold)
}

# Star emoji for display
# This is to represent how many dupes you have for a certain card.
STAR_EMOJI = {
    1: "<:yellow_star:1488184032901464064>",
    2: "<:blue_star:1488184052061176080>",
    3: "<:red_star:1488184044452839445>",
    4: "<:purple_star:1488184048000962620>",
    5: "<:rainbow_star:1488184056159010986>"
}

STAR_EMOJI_IMAGE = {
    1: "https://res.cloudinary.com/fote-v3/image/upload/v1769992926/yellow_star_wnfd3r.png",
    2: "https://res.cloudinary.com/fote-v3/image/upload/v1769992748/blue_star_xeshpf.png",
    3: "https://res.cloudinary.com/fote-v3/image/upload/v1769992748/red_star_cnzx4a.png",
    4: "https://res.cloudinary.com/fote-v3/image/upload/v1769992749/purple_star_mhirsj.png",
    5: "https://res.cloudinary.com/fote-v3/image/upload/v1769992748/rainbow_star_jxzwwf.png"
}

# Star power gained per pull for each rarity
# Display shows 5 emojis with color progression: yellow → blue → red → purple → rainbow
# Max star power needed: 62,500 (25 stars total with 2500 power per star)
STAR_POWER_PER_RARITY = {
    1: 2500,   # N: 25 pulls to max
    2: 4167,   # R: 15 pulls to max
    3: 6250,   # SR: 10 pulls to max
    4: 12500,  # SSR: 5 pulls to max
    5: 20833   # SP: 3 pulls to max
}

MAX_STARS = 25
STAR_POWER_PER_STAR = 2500

# Scaling gain per star (1 star = 1 scaling point, max 25)
SCALING_PER_STAR = 1

# Stardust refund when pulling a character already at max star power
STARDUST_REFUND = 100

# The base support bonus for a pair of like-tags (this is a percent).
BASE_BONUS = 10 # i.e. 10%

# The growth factor for how high support bonus scales per characters with like-tags.
GROWTH_FACTOR = 2.0

# ===== BATTLE CONFIGURATION =====
# Formula: (2 * x (currently 50) / 5) + 2 = DAMAGE_CONSTANT
# This is used in the damage calculation formula: Damage = (DAMAGE_CONSTANT × Power × A/D) × modifiers
DAMAGE_CONSTANT = 22

# Stat name mapping for proper display (HP vs Hp, etc.)
STAT_NAME_MAP = {
    "hp": "HP",
    "initiative": "Initiative",
    "mental": "Mental",
    "physical": "Physical",
    "social": "Social",
    "manipulation": "Manipulation",
    "adaptability": "Adaptability"
}

# Difficulty name mapping for proper display
DIFFICULTY_NAME_MAP = {
    "easy": "Easy",
    "medium": "Medium",
    "hard": "Hard",
}

# Difficulty-based stat buffs for training battles
TRAINING_DIFFICULTY_BUFFS = {
    "easy": {"other": 0, "trained": 0},
    "medium": {"other": 10, "trained": 20},
    "hard": {"other": 20, "trained": 40}
}

# Base stat gains per training difficulty (multiplied by character's {stat}_scaling)
TRAINING_STAT_GAINS = {
    "easy": 1,      # Easy: +1 base (e.g., 1 × 2 = +2 with 2 scaling)
    "medium": 5,    # Medium: +5 base (e.g., 5 × 2 = +10 with 2 scaling)
    "hard": 10      # Hard: +10 base (e.g., 10 × 2 = +20 with 2 scaling)
}

# DAMAGE CYCLE MAPPING
# Maps a move's attribute to the defensive stat it targets
DAMAGE_CYCLE = {
    "physical": "social",
    "mental": "adaptability",
    "social": "manipulation",
    "manipulation": "mental",
    "adaptability": "physical"
}

# STATUS EFFECT DAMAGE MULTIPLIERS
# Map status effect type to which stat it affects and the damage multiplier
STATUS_MULTIPLIERS = {
    "burn": {"stat": "physical", "multiplier": 0.5},
    "charm": {"stat": "social", "multiplier": 0.8},
    "freeze": {"stat": "manipulation", "multiplier": 0.8},
    "poison": {"stat": "adaptability", "multiplier": 0.5},
    "confused": {"stat": "mental", "multiplier": 0.75}
}

# Status name mapping for proper display
STATUS_NAME_MAP = {
    "burn": "BRN",
    "poison": "PSN",
    "toxic": "TOX",
    "freeze": "FRZ",
    "charm": "CHM",
    "confusion": "CNF",
    "flinch": "FLN",
    "trap": "TRP",
}

# The total amount of buffs a character can have active at once.
MAX_ACTIVE_BUFFS = 6

# Background image for party commands
BACKGROUND_IMAGE = "https://res.cloudinary.com/fote-v3/image/upload/v1769130736/background_qfdpjh.png"

# Overlay image for party commands
OVERLAY_IMAGE = "https://res.cloudinary.com/fote-v3/image/upload/v1769130740/overlay_fyjlj5.png"

# ===== GAUNTLET POINTS CONFIGURATION =====
# Points awarded for battle outcomes
GAUNTLET_POINTS = {
    "ko_dealt": 2,                  # Points for each character KO'd
    "win": 4,                       # Points for winning a battle
    "win_no_ko_taken": 6,           # Bonus points for winning without taking a KO
    "ko_taken": -2,                 # Points lost per character KO'd
    "loss": -4,                     # Points lost for losing a battle
    "loss_no_ko_dealt": -6,         # Additional penalty for losing without dealing a KO
}

# Faction battle multipliers
GAUNTLET_FACTION_MULTIPLIERS = {
    "same_faction_gains": 0.5,       # Point gains halved in same-faction battles
    "same_faction_losses": 2.0       # Point losses doubled in same-faction battles
}

# Gauntlet end-of-event rewards and penalties
GAUNTLET_REWARDS = {
    "stardust_per_point": 100,       # 1 point = 100 stardust
    "faction_loss_per_10_negative": 10  # Every 10 negative points = 10 faction point loss (only in batches of 10)
}