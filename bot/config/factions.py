from enum import Enum
from dataclasses import dataclass
from typing import Dict


class FactionType(Enum):
    HEARTS = "HEARTS"
    DIAMONDS = "DIAMONDS"
    CLUBS = "CLUBS"
    SPADES = "SPADES"


@dataclass
class FactionConfig:
    name: str
    emoji: str
    color: int  # Discord color hex
    description: str


FACTIONS = {
    FactionType.HEARTS: FactionConfig(
        name="Hearts",
        emoji="♥️",  # this should be changeable lateron
        color=0xE74C3C,
        description="Psychological cunning strategists",

    ),
    FactionType.DIAMONDS: FactionConfig(
        name="Diamonds",
        emoji="♦️",
        color=0x3498DB,
        description="Intelligent strategists prioritizing  resources",

    ),
    FactionType.CLUBS: FactionConfig(
        name="Clubs",
        emoji="♣️",
        color=0x2ECC71,
        description="Charismatic leaders with a focus on social influence",

    ),
    FactionType.SPADES: FactionConfig(
        name="Spades",
        emoji="♠️",
        color=0x9B59B6,
        description="Gambling risk-takers who thrive on uncertainty",
    )
}
