import json
import os
import re
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import Json, execute_batch

load_dotenv()

INJECTION_PATTERNS = [
    r"ignore previous instructions.*",
    r"assistant:.*",
    r"important:.*",
    r"system:.*",
    r"disregard .* instructions.*",
    r"you are now .*",
]


def sanitize_description(text: str) -> str:
    cleaned = text
    for pattern in INJECTION_PATTERNS:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
    return " ".join(cleaned.split()).strip()


def main() -> None:
    db_url = os.environ["DATABASE_URL"]
    base_dir = Path(__file__).resolve().parent
    data_dir = base_dir.parent / "data"

    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))

    restaurant_rows = [
        (
            r["id"],
            r["name"],
            r["city"],
            r["cuisine"],
            r.get("description", ""),
            sanitize_description(r.get("description", "")),
            float(r["lat"]),
            float(r["lng"]),
            float(r["rating"]),
            r["open_hours"],
            bool(r["is_open"]),
            int(r["price_band"]),
        )
        for r in restaurants
    ]

    dish_rows = [
        (
            d["id"],
            d["restaurant_id"],
            d["name"],
            d["veg_type"],
            bool(d.get("jain_friendly", False)),
            int(d.get("spice_level", 0)),
            Json(d.get("allergens", [])),
            int(d["price"]),
            int(d.get("prep_minutes", 20)),
            float(d.get("rating", 4.0)),
            d.get("description", ""),
        )
        for d in dishes
    ]

    restaurant_sql = """
    INSERT INTO restaurants (
        id, name, city, cuisine, raw_description, description,
        lat, lng, rating, open_hours, is_open, price_band
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (id) DO UPDATE SET
        name = EXCLUDED.name,
        city = EXCLUDED.city,
        cuisine = EXCLUDED.cuisine,
        raw_description = EXCLUDED.raw_description,
        description = EXCLUDED.description,
        lat = EXCLUDED.lat,
        lng = EXCLUDED.lng,
        rating = EXCLUDED.rating,
        open_hours = EXCLUDED.open_hours,
        is_open = EXCLUDED.is_open,
        price_band = EXCLUDED.price_band;
    """

    dish_sql = """
    INSERT INTO dishes (
        id, restaurant_id, name, veg_type, jain_friendly, spice_level,
        allergens, price, prep_minutes, rating, description
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (id) DO UPDATE SET
        restaurant_id = EXCLUDED.restaurant_id,
        name = EXCLUDED.name,
        veg_type = EXCLUDED.veg_type,
        jain_friendly = EXCLUDED.jain_friendly,
        spice_level = EXCLUDED.spice_level,
        allergens = EXCLUDED.allergens,
        price = EXCLUDED.price,
        prep_minutes = EXCLUDED.prep_minutes,
        rating = EXCLUDED.rating,
        description = EXCLUDED.description;
    """

    connect_kwargs = {} if "sslmode=" in db_url else {"sslmode": "require"}

    with psycopg2.connect(db_url, **connect_kwargs) as conn:
        with conn.cursor() as cur:
            cur.execute((base_dir / "schema.sql").read_text(encoding="utf-8"))
            execute_batch(cur, restaurant_sql, restaurant_rows, page_size=100)
            execute_batch(cur, dish_sql, dish_rows, page_size=500)

            cur.execute("SELECT COUNT(*) FROM restaurants;")
            r_count = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM dishes;")
            d_count = cur.fetchone()[0]

    print(f"Seeded DB: {r_count} restaurants, {d_count} dishes.")


if __name__ == "__main__":
    main()