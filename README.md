# FOTE — Factions of the Elite

[![CI](https://github.com/kenakeny/Factions-of-The-Elite-Bot/actions/workflows/ci.yml/badge.svg)](https://github.com/kenakeny/Factions-of-The-Elite-Bot/actions/workflows/ci.yml)

a discord bot for a faction-based competitive RPG inspired by *Classroom of the Elite*. pick your faction, collect characters, build parties, and battle your way to the top.

ran in production on Fly.io for a live community server — **170+ active users** and **~1,000 commands/day**.

---

## features

- **factions** — join one of four factions (Ayanokoji, Suzune, Honami, Ryuuen) and earn points for your class
- **gacha** — roll for characters across five rarity tiers (N → SP), with a pity system and star dupe upgrades up to 25 stars
- **parties & battles** — build a party of characters and fight in five formats: 1v1, 3v3, 4v4-double, 6v6-single, 6v6-double
- **gauntlet** — tournament events with faction point multipliers and end-of-event rewards
- **shop & upgrades** — spend Private Points on items or invest in a 5-tier faction upgrade tree
- **exams** — Dragon Awakening, a grid-based mini-game with traps, shops, guardians, and face card abilities

---

## stack

- **Python** + `discord.py >=2.6.4` — slash commands, views, modals
- **aiosqlite** — async SQLite for all game data (`fote.db`, `gacha.db`)
- **Pillow** — party card image generation
- **Fly.io** — deployment with a built-in health check server on port 8080

---

## setup

1. **install deps**
   ```bash
   pip install -r requirements.txt
   ```

2. **create `.env`**
   ```
   DISCORD_TOKEN=your-bot-token
   APPLICATION_ID=your-app-id
   GUILD_ID=your-guild-id
   ```

3. **init the databases**
   ```bash
   python -m setup.setup_fote_db
   python -m setup.setup_gacha_db
   ```

4. **run**
   ```bash
   python bot.py
   ```

---

## project layout

- `bot.py` — bot entrypoint, cog loader, and Fly.io health check server
- `cogs/` — slash command modules (factions, gacha, battles, gauntlet, shop, exams)
- `effects/` — turn-based combat skills, status effects, and battle resolution
- `data_utils/` — async SQLite persistence helpers (`fote.db`, `gacha.db`)
- `setup/` — database schema initialization scripts
- `utils/` — party card image rendering (Pillow) and shared helpers
- `config.py` — channel/role IDs, pull rates, damage constants, rarity colors, gauntlet multipliers, and upgrade costs

---

## license

MIT — see [LICENSE](LICENSE).
