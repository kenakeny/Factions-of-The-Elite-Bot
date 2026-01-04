# thi is ONLY RAN ONCE to initialize the database
from database import initialize_database, seed_factions, seed_shop_items
initialize_database()

seed_factions([
    ("Ayanokoji", 1453307346733371442, 1456360740108636313),
    ("Ryuuen",    1453307416673390652, 1456361015536123914),
    ("Suzune",    1453307379591413791, 1456360805996957953),
    ("Honami",    1453307447698526353, 1456361050797768928),
])

seed_shop_items()
