# FOTE Bot – Development Log (v1.1)

---

## Core Files

### main.py
- Initializes the Discord bot
- Loads environment variables (`DISCORD_TOKEN`, `APPLICATION_ID`)
- Initializes and seeds the database
- Loads all cogs:
  - `commands.py`
  - `shop.py`
  - `upgrades.py`
- Syncs slash commands to the configured guild on startup
- Uses `discord.py` with `app_commands`

---

### init_db.py
- Initalizes the database
- Only ran once
- 
---

### database.py
- Initializes SQLite database at `data/fote.db`
- Creates and manages three tables:
  - `players`
  - `factions`
  - `shop`
- Provides shared `get_connection()` helper
- Safe to reset by deleting `fote.db`

---

### logger.py
- Centralized logging utility
- Sends embeds to a dedicated log channel
- Used by economy, item, admin, and faction-altering commands
- Logging failures never interrupt gameplay logic

---

### commands.py
- Contains all core gameplay commands
- Uses slash commands (`app_commands`)
- Enforces:
  - Faction category restrictions
  - Role-based access
  - Admin-only permissions
- Handles:
  - Profiles
  - Items
  - Economy
  - Cards
  - Moderation
  - Leaderboard
  - Monthly payouts

---

### shop.py
- Implements the shop system
- Displays shop UI with select menus
- Handles purchases and stock updates
- Supports infinite and limited stock items
- Inventory-safe JSON handling
- Includes admin `/restock` command

---

### upgrades.py
- Implements faction upgrade trees
- Each faction has a 5-level composite upgrade tree
- Upgrade visibility is locked behind progression
- Costs are paid in **PPts**
- Applies some automated effects only
- Other effects are handled manually by admins
- Command restrictions:
  - Must be used in the faction’s own channel
  - User must have the faction role (admins bypass role check)
  - Responses are ephemeral

---

## Database Structure

### players table
Stores all player-specific data.

- `player_id` (INTEGER, PK)
- `username` (TEXT)
- `faction` (TEXT)
- `private_points` (INTEGER, PPts)
- `items` (TEXT, JSON `{item_name: quantity}`)
- `face_card` (TEXT, nullable)
- `has_face_card` (INTEGER: 0/1)
- `ace_cards` (INTEGER)
- `joined_at` (TIMESTAMP)

Notes:
- Inventory supports multiple quantities per item
- JSON corruption protections are in place
- Ace cards are not stored as items

---

### factions table
Stores faction-wide data.

- `faction_name` (TEXT, PK)
- `role_id` (INTEGER)
- `channel_id` (INTEGER)
- `member_count` (INTEGER)
- `member_cap` (INTEGER)
- `faction_points` (INTEGER, FPts)
- `income_multiplier` (REAL, nullable)
- `face_card_count` (INTEGER)
- `upgrade_level` (INTEGER, default 0)

---

### shop table
Stores shop inventory.

- `item_name` (TEXT, PK)
- `price` (INTEGER, PPts)
- `stock` (INTEGER or NULL)

Notes:
- `NULL` stock = infinite
- Limited stock decreases on purchase
- Restockable via admin command

---

## Factions Implemented

- Ayanokoji
- Suzune
- Honami
- Ryuuen

Each faction has:
- A unique role
- A unique channel
- Shared faction category
- Independent FPts, caps, upgrades, and members

---

## Card System

### Ace Cards
- Players may hold multiple
- Stored as `ace_cards`
- Consumed when issuing challenges
- Purchasable from shop (limited stock)

---

### Face Cards
- 12 total (King, Queen, Jack of all suits)
- One per player maximum
- Stored as text in `face_card`
- `has_face_card` tracks ownership
- Grants **1.5× monthly PPts**
- Face card holders **cannot change factions**
- Faction ownership tracked via `face_card_count`

---

## Shop System

### Items

**Faction Transfer Ticket**
- Change faction if target is under cap
- Cannot be used by face card holders

**Faction Swap Ticket**
- Swap factions with another player
- Both players must own a ticket
- Both must accept
- Tickets consumed only on success

**Money Steal**
- Steals 50% of another player’s PPts
- Target receives anonymous DM
- Limited stock

**Contract**
- Write and send a binding contract
- Target can accept or reject
- Item is consumed **only if accepted**
- Logged with full contract text

**Forced Participation**
- Passive item
- Display-only

**Game Reveal**
- Passive item
- Display-only

**Game Manipulate**
- Passive item
- Display-only

**Ace Card**
- Adds +1 Ace card
- Limited stock
- Restocked manually by admins

---

## Player Commands

### /inrole
- Lists out members in a role

### /join
- Join a faction
- Enforces faction cap
- Assigns role
- Inserts into database

---

### /profile
- Ephemeral
- Multi-page UI:
  - Page 1: Profile info
  - Page 2: Ace cards (image + count)
  - Page 3: Face card (image)
- Displays:
  - Faction
  - PPts
  - Inventory with quantities
  - Card status

---

### /transfer
- Transfer PPts to another player
- 10% tax applied
- Fully logged

---

### /challenge
- Requires 1 Ace card
- Creates private thread
- Only challenger and target added

---

### /item
Unified item command:
- Dynamically routes logic per item
- Transfer → faction dropdown
- Swap → player dropdown + confirmation
- Contract → modal + accept/reject
- Money Steal → target selection
- No item loss on rejection or timeout
- Passive items do nothing on use

---

## Admin Commands

### /inject
- Add or remove PPts from a player

### /allocate
- Add or remove FPts from a faction

### /cap
- Modify faction member cap

### /debug
- Add/remove:
  - Ace cards
  - Face cards
  - Items
- Updates faction face-card count

### /kick
- Removes player from faction
- Cleans database and roles

### /monthly
- Distributes PPts monthly
- Formula:
