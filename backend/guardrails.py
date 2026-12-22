import math
from datetime import datetime, timedelta, timezone


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def estimate_eta_min(prep_minutes: int, user_lat: float | None, user_lng: float | None, r_lat: float, r_lng: float) -> int:
    if user_lat is None or user_lng is None:
        travel_min = 15
    else:
        dist_km = haversine_km(user_lat, user_lng, r_lat, r_lng)
        travel_min = max(5, math.ceil((dist_km / 22.0) * 60) + 5)
    return int(prep_minutes) + int(travel_min)


def check_dish_guardrails(user: dict, restaurant: dict, dish: dict) -> tuple[bool, str | None, str | None]:
    if not restaurant["is_open"]:
        return False, "RESTAURANT_CLOSED", f"{restaurant['name']} is currently closed."

    diet = (user.get("diet") or "veg").lower()
    veg_type = (dish.get("veg_type") or "").lower()
    is_jain = bool(dish.get("jain_friendly", False))

    if diet == "jain" and (veg_type != "veg" or not is_jain):
        return False, "BLOCKED_DIET", f"{dish['name']} is not Jain-friendly."
    if diet == "veg" and veg_type != "veg":
        return False, "BLOCKED_DIET", f"{dish['name']} is {veg_type}, which breaks your veg diet."
    if diet == "eggetarian" and veg_type == "nonveg":
        return False, "BLOCKED_DIET", f"{dish['name']} is non-veg, which breaks your eggetarian diet."

    user_allergens = {a.lower().strip() for a in (user.get("allergens") or [])}
    dish_allergens = {a.lower().strip() for a in (dish.get("allergens") or [])}
    hits = sorted(user_allergens & dish_allergens)
    if hits:
        return False, "BLOCKED_ALLERGEN", f"{dish['name']} contains allergen(s): {', '.join(hits)}."

    return True, None, None


def confirmation_expiry(minutes: int = 10) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)