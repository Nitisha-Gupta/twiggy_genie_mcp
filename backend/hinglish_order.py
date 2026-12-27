import re
from typing import Any

from db import get_cursor

HINGLISH_MARKERS = {
    "manga",
    "mangao",
    "bhej",
    "bhejo",
    "chahiye",
    "karo",
    "kardo",
    "kar do",
    "yaar",
    "bhai",
    "khaana",
    "khana",
    "teekha",
    "andar",
    "mera",
    "meri",
    "mere",
    "usual",
    "aur",
    "nahi",
    "sasta",
    "jaldi",
}

_STRIP_WORDS_RE = re.compile(
    r"\b(?:please|order|add|get|buy|show|find|want|need|kar\s*do|kardo|karo|"
    r"mangao|manga|bhej\s*do|bhejo|chahiye|mera|meri|mere|bhai|yaar|for\s+me|"
    r"in\s+[a-z]+|under\s*[₹rs.\s]*\d+|ke\s+andar)\b",
    re.IGNORECASE,
)

DISH_ALIASES: dict[str, list[str]] = {
    "pani puri": ["pani puri", "golgappa", "puchka", "dahi puri", "chaat"],
    "golgappa": ["golgappa", "pani puri", "puchka", "chaat"],
    "puchka": ["puchka", "pani puri", "golgappa", "chaat"],
    "chai": ["chai", "masala chai", "adrak chai", "tea"],
    "samosa": ["samosa", "pattice", "kachori"],
    "biryani": ["biryani", "dum biryani", "pulao"],
    "dosa": ["dosa", "masala dosa", "rava dosa"],
}


def is_hinglish_order(message: str) -> bool:
    msg = (message or "").lower()
    if "kar do" in msg or "bhej do" in msg:
        return True
    tokens = set(re.findall(r"[a-z]+", msg))
    return bool(tokens & HINGLISH_MARKERS)


def extract_hinglish_dish_query(message: str) -> str:
    cleaned = _STRIP_WORDS_RE.sub(" ", message or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.!?\"'")
    return cleaned or (message or "").strip()


def _diet_ok(veg_type: str, jain_friendly: bool, diet: str | None) -> bool:
    d = (diet or "").lower()
    vt = (veg_type or "").lower()
    if d == "jain":
        return bool(jain_friendly)
    if d == "veg":
        return "non" not in vt and "egg" not in vt
    if d == "eggetarian":
        return "non" not in vt
    return True


def handle_hinglish_order(
    message: str,
    user: dict[str, Any],
    city: str | None = None,
    diet: str | None = None,
    budget: int | None = None,
) -> dict[str, Any]:
    """
    Standalone Hinglish order resolver:
    - Extracts dish name from Hinglish phrasing (e.g. 'pani puri order kar do' -> 'pani puri')
    - Checks aliases (golgappa/puchka/chaat) in the user's city first
    - Adds the first matching dish to the user's cart if found, else returns city suggestions
    """
    active_city = city or user.get("city") or "Bengaluru"
    active_diet = diet or user.get("diet") or "veg"
    query = extract_hinglish_dish_query(message)
    q_lower = query.lower()

    terms = [q_lower] if q_lower else []
    for k, aliases in DISH_ALIASES.items():
        if k in q_lower:
            for a in aliases:
                if a not in terms:
                    terms.append(a)

    with get_cursor() as cur:
        cur.execute(
            """
            SELECT d.id, d.restaurant_id, d.name, d.price, d.veg_type, d.jain_friendly, r.name AS restaurant_name
            FROM dishes d
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE LOWER(r.city) = LOWER(%s) AND r.is_open = TRUE
            ORDER BY r.rating DESC, d.id ASC
            """,
            (active_city,),
        )
        rows = [dict(r) for r in (cur.fetchall() or [])]

        match = None
        for r in rows:
            if not _diet_ok(r.get("veg_type", ""), bool(r.get("jain_friendly")), active_diet):
                continue
            if budget is not None and budget > 0 and int(r["price"]) > budget:
                continue
            name_l = str(r["name"]).lower()
            if any(t in name_l for t in terms):
                match = r
                break

        if not match:
            suggestions = [
                f"{r['name']} (₹{r['price']} - {r['restaurant_name']})"
                for r in rows[:3]
                if _diet_ok(r.get("veg_type", ""), bool(r.get("jain_friendly")), active_diet)
            ]
            hint = f" Ye try kar sakte ho: {', '.join(suggestions)}." if suggestions else ""
            return {
                "matched": False,
                "query": query,
                "city": active_city,
                "reply": f"{active_city} mein '{query}' ke liye koi matching dish nahi mili.{hint}",
            }

        user_id = int(user["id"])
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user_id,))
        cart = cur.fetchone()
        if cart:
            cart_id = cart["id"]
            cur.execute(
                "UPDATE carts SET restaurant_id = %s, updated_at = NOW() WHERE id = %s",
                (match["restaurant_id"], cart_id),
            )
        else:
            cur.execute(
                "INSERT INTO carts (user_id, restaurant_id) VALUES (%s, %s) RETURNING id",
                (user_id, match["restaurant_id"]),
            )
            cart_id = cur.fetchone()["id"]

        cur.execute(
            """
            INSERT INTO cart_items (cart_id, dish_id, quantity)
            VALUES (%s, %s, 1)
            ON CONFLICT (cart_id, dish_id)
            DO UPDATE SET quantity = cart_items.quantity + 1
            """,
            (cart_id, match["id"]),
        )

    return {
        "matched": True,
        "query": query,
        "city": active_city,
        "dish": match,
        "reply": f"{match['restaurant_name']} se {match['name']} (₹{match['price']}) cart mein add kar diya hai. Preview check karke Place Order daba do.",
    }