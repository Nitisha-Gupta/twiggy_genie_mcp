import json
import math
from datetime import datetime, timedelta, timezone


def _normalize_allergens(raw) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(a).strip().lower() for a in raw if a and str(a).strip()}


def _normalize_veg_type(raw: str | None) -> str:
    v = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if v in ("vegetarian", "veg"):
        return "veg"
    if v in ("nonveg", "non_veg", "meat"):
        return "nonveg"
    if v in ("egg", "eggetarian"):
        return "egg"
    return v


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def estimate_eta_min(
    prep_minutes: int,
    user_lat: float | None,
    user_lng: float | None,
    r_lat: float | None,
    r_lng: float | None,
) -> int:
    if None in (user_lat, user_lng, r_lat, r_lng):
        travel_min = 15
    else:
        dist_km = haversine_km(user_lat, user_lng, r_lat, r_lng)
        travel_min = max(5, math.ceil((dist_km / 22.0) * 60) + 5)
    return int(prep_minutes or 0) + int(travel_min)


def check_dish_guardrails(user: dict, restaurant: dict, dish: dict) -> tuple[bool, str | None, str | None]:
    if not restaurant.get("is_open", False):
        return False, "RESTAURANT_CLOSED", f"{restaurant['name']} is currently closed."

    diet = (user.get("diet") or "veg").strip().lower().replace("-", "").replace("_", "")
    veg_type = _normalize_veg_type(dish.get("veg_type"))
    is_jain = bool(dish.get("jain_friendly", False))

    if diet == "jain" and (veg_type != "veg" or not is_jain):
        return False, "BLOCKED_DIET", f"{dish['name']} is not Jain-friendly."
    if diet == "veg" and veg_type != "veg":
        return False, "BLOCKED_DIET", f"{dish['name']} is {dish.get('veg_type')}, which breaks your veg diet."
    if diet == "eggetarian" and veg_type == "nonveg":
        return False, "BLOCKED_DIET", f"{dish['name']} is non-veg, which breaks your eggetarian diet."

    hits = sorted(_normalize_allergens(user.get("allergens")) & _normalize_allergens(dish.get("allergens")))
    if hits:
        return False, "BLOCKED_ALLERGEN", f"{dish['name']} contains allergen(s): {', '.join(hits)}."

    return True, None, None


def confirmation_expiry(minutes: int = 10) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)