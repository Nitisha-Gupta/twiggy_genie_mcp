import json
import re
import secrets
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from auth import create_jwt, get_current_user, hash_password, hash_token, verify_password
from db import get_cursor

app = FastAPI(title="Twiggy Commerce API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from commerce import router as commerce_router
app.include_router(commerce_router)

from mcp_server import router as mcp_router
app.include_router(mcp_router)

import mcp_server as _mcp_mod


class SignupRequest(BaseModel):
    name: str
    email: str
    password: str
    city: str = "Bengaluru"
    address: str = ""
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    city: str | None = None
    address: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget: int | None = None


class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    address: str = "MG Road, Bengaluru"


class ChatRequest(BaseModel):
    message: str
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None
    max_eta_min: int | None = None
    min_spice: int | None = None


def _parse_constraints(req: ChatRequest) -> dict:
    msg = req.message.lower()

    # Diet (chat message overrides stale UI filter if explicitly mentioned)
    diet = req.diet
    if "jain" in msg:
        diet = "jain"
    elif "non-veg" in msg or "non veg" in msg or "nonveg" in msg:
        diet = "nonveg"
    elif "eggetarian" in msg or "egg" in msg:
        diet = "eggetarian"
    elif "vegetarian" in msg or re.search(r"\bveg\b", msg):
        diet = "veg"

    # City (optional override from chat text)
    city = req.city
    city_match = re.search(
        r"\b(?:in|at|from)\s+(bengaluru|bangalore|mumbai|delhi|hyderabad|chennai|pune|kolkata|lucknow)\b",
        msg,
    )
    if city_match:
        raw_city = city_match.group(1).title()
        city = "Bengaluru" if raw_city in ("Bengaluru", "Bangalore") else raw_city

    # Allergens
    allergens = list(req.allergens or [])
    allergen_phrases = {
        "peanut": ["no peanut", "peanut-free", "peanut free"],
        "dairy": ["dairy-free", "dairy free", "no dairy"],
        "gluten": ["gluten-free", "gluten free", "no gluten"],
        "soy": ["soy-free", "soy free", "no soy"],
    }
    for allergen, phrases in allergen_phrases.items():
        if any(p in msg for p in phrases) and allergen not in allergens:
            allergens.append(allergen)

    # Budget + strictness
    strict_budget = bool(re.search(r"\b(?:strictly|only|exact(?:ly)?)\s+(?:under|below|max)\b", msg))
    budget = req.budget
    budget_match = re.search(r"(?:under|below|max|budget|<=|at most)\s*(?:₹|rs\.?|inr)?\s*(\d+)", msg)
    if budget_match:
        budget = int(budget_match.group(1))

    # ETA
    max_eta_min = req.max_eta_min
    eta_match = re.search(r"(?:in|under|within)\s*(\d+)\s*(?:min|mins|minutes)", msg)
    if eta_match:
        max_eta_min = int(eta_match.group(1))

    # Spice
    min_spice = req.min_spice
    if "very spicy" in msg or "extra spicy" in msg:
        min_spice = 3
    elif "spicy" in msg:
        min_spice = 2
    elif "mild" in msg or "not spicy" in msg or "less spicy" in msg:
        min_spice = 0
    elif min_spice is None:
        min_spice = 1

    return {
        "city": city,
        "diet": diet,
        "allergens": allergens,
        "budget": budget,
        "strict_budget": strict_budget,
        "max_eta_min": max_eta_min,
        "min_spice": min_spice,
    }


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _resolve_user_from_token(token: str) -> dict:
    token_hash = hash_token(token)
    with get_cursor() as cur:
        cur.execute(
            "SELECT id, name, email, city, address, lat, lng, diet, allergens, default_budget FROM users WHERE token_hash = %s",
            (token_hash,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="Invalid bearer token")
    return dict(row)


async def _call_tool_internal(name: str, args: dict, user: dict) -> dict:
    result = _mcp_mod._call_tool(name, args, user)
    if hasattr(result, "__await__"):
        result = await result
    if isinstance(result, str):
        return json.loads(result)
    return result


def _parse_allergens(raw: Any) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [raw]
    return {str(a).strip().lower() for a in raw if str(a).strip()}


def _norm_veg(dish: dict) -> str:
    return (dish.get("veg_type") or "").strip().lower().replace("-", "_").replace(" ", "_")


def _matches_diet(norm_veg: str, diet: str) -> bool:
    if not diet:
        return True
    if diet == "veg":
        return norm_veg in ("veg", "vegetarian", "jain")
    if diet == "jain":
        return norm_veg == "jain"
    if diet == "eggetarian":
        return norm_veg in ("eggetarian", "egg", "veg", "vegetarian", "jain")
    if diet == "nonveg":
        return norm_veg in ("non_veg", "nonveg", "meat")
    return True


def _dish_score(
    dish: dict,
    restaurant_id: str,
    budget: int | None,
    min_spice: int,
    existing_rid: str | None,
    existing_dish_ids: set[str],
) -> tuple:
    price = int(dish.get("price") or 0)
    spice = int(dish.get("spice_level") or 0)
    over_budget = 0 if (budget is None or price <= budget) else (price - budget)
    spice_penalty = 0 if spice >= min_spice else (min_spice - spice)
    different_restaurant = 1 if (existing_rid and restaurant_id != existing_rid) else 0
    already_in_cart = 1 if (dish.get("id") in existing_dish_ids) else 0
    return (
        different_restaurant,
        1 if over_budget > 0 else 0,
        over_budget,
        already_in_cart,
        spice_penalty,
        price,
    )


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/auth/signup")
def signup(req: SignupRequest):
    raw_token = f"twg_{secrets.token_urlsafe(24)}"
    with get_cursor() as cur:
        cur.execute("SELECT id FROM users WHERE email = %s", (req.email.lower(),))
        if cur.fetchone():
            raise HTTPException(status_code=409, detail="Email already registered")

        cur.execute(
            """
            INSERT INTO users (name, email, password_hash, token_hash, city, address, diet, allergens, default_budget)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            RETURNING id, name, email, city, address, diet, allergens, default_budget
            """,
            (
                req.name,
                req.email.lower(),
                hash_password(req.password),
                hash_token(raw_token),
                req.city,
                req.address,
                req.diet,
                json.dumps(req.allergens),
                req.default_budget,
            ),
        )
        user = dict(cur.fetchone())
        cur.execute("INSERT INTO carts (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (user["id"],))

    return {"token": raw_token, "jwt": create_jwt(user["id"]), "user": user}


@app.post("/api/auth/login")
def login(req: LoginRequest):
    with get_cursor() as cur:
        cur.execute(
            "SELECT id, name, email, password_hash, city, address, diet, allergens, default_budget FROM users WHERE email = %s",
            (req.email.lower(),),
        )
        row = cur.fetchone()
        if not row or not verify_password(req.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        new_token = f"twg_{secrets.token_urlsafe(24)}"
        cur.execute("UPDATE users SET token_hash = %s WHERE id = %s", (hash_token(new_token), row["id"]))
        user = {k: v for k, v in dict(row).items() if k != "password_hash"}

    return {"token": new_token, "jwt": create_jwt(user["id"]), "user": user}


@app.get("/api/profile")
def get_profile(user: dict = Depends(get_current_user)):
    return user


@app.patch("/api/profile")
def update_profile(req: ProfileUpdateRequest, user: dict = Depends(get_current_user)):
    updates = []
    params = []
    if req.city is not None:
        updates.append("city = %s")
        params.append(req.city)
    if req.address is not None:
        updates.append("address = %s")
        params.append(req.address)
    if req.diet is not None:
        updates.append("diet = %s")
        params.append(req.diet)
    if req.allergens is not None:
        updates.append("allergens = %s::jsonb")
        params.append(json.dumps(req.allergens))
    if req.default_budget is not None:
        updates.append("default_budget = %s")
        params.append(req.default_budget)

    if not updates:
        return user

    params.append(user["id"])
    with get_cursor() as cur:
        cur.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE id = %s RETURNING id, name, email, city, address, diet, allergens, default_budget",
            params,
        )
        updated = dict(cur.fetchone())
    return updated


@app.delete("/api/cart")
def clear_cart(user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user["id"],))
        cart = cur.fetchone()
        if not cart:
            return {"cleared": True, "items": [], "total_amount": 0}
        cart_id = cart["id"]
        cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart_id,))
        cur.execute(
            "UPDATE carts SET restaurant_id = NULL, updated_at = NOW() WHERE id = %s",
            (cart_id,),
        )
    return {"cleared": True, "items": [], "total_amount": 0}


@app.post("/api/eval/token")
def create_eval_token(req: EvalTokenRequest):
    raw_token = f"eval_{secrets.token_urlsafe(24)}"
    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (name, token_hash, city, address, diet, allergens, default_budget)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
            RETURNING id
            """,
            (
                f"eval-{req.diet}",
                hash_token(raw_token),
                req.city,
                req.address,
                req.diet,
                json.dumps(req.allergens),
                req.budget,
            ),
        )
        user_id = cur.fetchone()["id"]
        cur.execute("INSERT INTO carts (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (user_id,))
    return {"token": raw_token}


@app.post("/api/chat")
async def stream_chat(
    req: ChatRequest,
    authorization: str | None = Header(default=None),
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    user = _resolve_user_from_token(token)

    async def event_generator():
        import traceback

        try:
            constraints = _parse_constraints(req)
            yield _sse({"type": "status", "text": "Parsing constraints..."})
            yield _sse({"type": "constraints", "data": constraints})

            city = constraints["city"] or user.get("city") or "Bengaluru"
            budget = (
                constraints["budget"]
                if constraints["budget"] is not None
                else user.get("default_budget")
            )
            strict_budget = bool(constraints.get("strict_budget"))
            max_eta = constraints["max_eta_min"]
            min_spice = constraints["min_spice"]

            user_allergens = _parse_allergens(user.get("allergens"))
            req_allergens = {str(a).strip().lower() for a in (constraints["allergens"] or []) if str(a).strip()}
            allergens = req_allergens or user_allergens
            diet = (constraints["diet"] or user.get("diet") or "").lower()

            effective_user = {**user, "diet": diet} if diet else user

            # Inspect existing cart so we accumulate items instead of wiping previous chat orders
            existing_rid: str | None = None
            existing_dish_ids: set[str] = set()
            with get_cursor() as cur:
                cur.execute("SELECT id, restaurant_id FROM carts WHERE user_id = %s", (user["id"],))
                cart_row = cur.fetchone()
                if cart_row:
                    existing_rid = cart_row["restaurant_id"]
                    cur.execute(
                        "SELECT dish_id FROM cart_items WHERE cart_id = %s",
                        (cart_row["id"],),
                    )
                    existing_dish_ids = {r["dish_id"] for r in cur.fetchall()}

            search_args = {"city": city, "open_only": True}
            if max_eta is not None:
                search_args["max_eta_min"] = max_eta

            yield _sse({"type": "tool_call", "tool": "search_restaurants", "args": search_args})
            restaurants_res = await _call_tool_internal("search_restaurants", search_args, effective_user)
            restaurants = restaurants_res.get("restaurants", [])
            yield _sse({
                "type": "tool_result",
                "tool": "search_restaurants",
                "summary": f"{len(restaurants)} matching restaurants",
            })

            best_strict: tuple[tuple, dict, dict] | None = None
            best_fallback: tuple[tuple, dict, dict] | None = None
            menus_by_rid: dict[str, list[dict]] = {}
            seen_veg_types: set[str] = set()

            # Prioritize the active cart's restaurant first when accumulating multiple items
            ordered_restaurants = list(restaurants)
            if existing_rid:
                ordered_restaurants.sort(key=lambda r: 0 if r.get("id") == existing_rid else 1)

            scan_list = ordered_restaurants[:25]
            yield _sse({"type": "status", "text": f"Checking {len(scan_list)} menus..."})

            for r in scan_list:
                rid = r["id"]
                menu_args = {"restaurant_id": rid}
                yield _sse({"type": "tool_call", "tool": "get_menu", "args": menu_args})
                menu_res = await _call_tool_internal("get_menu", menu_args, effective_user)
                dishes = menu_res.get("dishes", [])
                menus_by_rid[rid] = dishes
                yield _sse({
                    "type": "tool_result",
                    "tool": "get_menu",
                    "summary": f"{rid} · {len(dishes)} dishes",
                })

                for d in dishes:
                    price = int(d.get("price") or 0)
                    spice = int(d.get("spice_level") or 0)
                    norm_veg = _norm_veg(d)
                    if norm_veg:
                        seen_veg_types.add(norm_veg)
                    dish_allergens = _parse_allergens(d.get("allergens"))

                    # Hard guards: allergens and explicit diet
                    if allergens and (dish_allergens & allergens):
                        continue
                    if not _matches_diet(norm_veg, diet):
                        continue

                    within_budget = (budget is None) or (price <= budget)
                    meets_spice = spice >= min_spice

                    if within_budget and meets_spice:
                        score = _dish_score(d, rid, budget, min_spice, existing_rid, existing_dish_ids)
                        if best_strict is None or score < best_strict[0]:
                            best_strict = (score, d, r)
                    elif diet == "nonveg" and not strict_budget:
                        score = _dish_score(d, rid, budget, min_spice, existing_rid, existing_dish_ids)
                        if best_fallback is None or score < best_fallback[0]:
                            best_fallback = (score, d, r)

            # Secondary non-veg fallback across remaining restaurants (still respects allergens & strict_budget)
            if best_strict is None and best_fallback is None and diet == "nonveg" and not strict_budget:
                for r in ordered_restaurants[25:]:
                    rid = r["id"]
                    dishes = menus_by_rid.get(rid)
                    if dishes is None:
                        menu_args = {"restaurant_id": rid}
                        yield _sse({"type": "tool_call", "tool": "get_menu", "args": menu_args})
                        menu_res = await _call_tool_internal("get_menu", menu_args, effective_user)
                        dishes = menu_res.get("dishes", [])
                        menus_by_rid[rid] = dishes
                        yield _sse({
                            "type": "tool_result",
                            "tool": "get_menu",
                            "summary": f"{rid} · {len(dishes)} dishes (nonveg fallback)",
                        })

                    for d in dishes:
                        norm_veg = _norm_veg(d)
                        dish_allergens = _parse_allergens(d.get("allergens"))
                        if allergens and (dish_allergens & allergens):
                            continue
                        if norm_veg in ("veg", "vegetarian", "jain", "egg", "eggetarian"):
                            continue
                        score = _dish_score(d, rid, budget, min_spice, existing_rid, existing_dish_ids)
                        if best_fallback is None or score < best_fallback[0]:
                            best_fallback = (score, d, r)

            relaxed_note = ""
            if best_strict is not None:
                _, chosen_dish, chosen_restaurant = best_strict
            elif best_fallback is not None:
                _, chosen_dish, chosen_restaurant = best_fallback
                reasons = []
                if budget is not None and int(chosen_dish.get("price") or 0) > budget:
                    reasons.append(f"price ₹{chosen_dish.get('price')} > ₹{budget} cap")
                if int(chosen_dish.get("spice_level") or 0) < min_spice:
                    reasons.append(f"spice {chosen_dish.get('spice_level')} < {min_spice}")
                if reasons:
                    relaxed_note = f" *(relaxed: {', '.join(reasons)})*"
            else:
                chosen_dish = None
                chosen_restaurant = None

            if not chosen_dish:
                veg_hint = f" (seen veg_types: {', '.join(sorted(seen_veg_types))})" if seen_veg_types else ""
                reply = (
                    f"I couldn't find a dish in {city} matching all constraints "
                    f"(diet={diet or 'any'}, budget={f'₹{budget}' if budget else 'any'}, "
                    f"ETA={f'{max_eta}m' if max_eta else 'any'}, spice>={min_spice}). "
                    f"Try raising the budget or ETA.{veg_hint}"
                )
                yield _sse({"type": "token", "text": reply})
                yield _sse({"type": "done"})
                return

            if existing_rid and chosen_restaurant and existing_rid != chosen_restaurant["id"]:
                msg = (
                    f"Your cart already has items from **{existing_rid}**, and **{chosen_dish['name']}** "
                    f"is from **{chosen_restaurant['name']} ({chosen_restaurant['id']})**. "
                    f"Click **Clear** to start a new restaurant order, or ask for a dish from {existing_rid}."
                )
                yield _sse({"type": "error", "text": msg})
                yield _sse({"type": "done"})
                return

            add_args = {"dish_id": chosen_dish["id"], "quantity": 1}
            yield _sse({"type": "tool_call", "tool": "add_to_cart", "args": add_args})
            cart_res = await _call_tool_internal("add_to_cart", add_args, effective_user)
            if cart_res.get("blocked") or cart_res.get("error"):
                msg = cart_res.get("message") or cart_res.get("error")
                yield _sse({"type": "error", "text": str(msg)})
                yield _sse({"type": "done"})
                return
            yield _sse({
                "type": "tool_result",
                "tool": "add_to_cart",
                "summary": f"{chosen_dish['id']} · ₹{cart_res.get('total_amount', 0)}",
            })

            yield _sse({"type": "tool_call", "tool": "preview_order", "args": {}})
            preview_res = await _call_tool_internal("preview_order", {}, effective_user)
            if preview_res.get("error"):
                yield _sse({"type": "error", "text": str(preview_res["error"])})
                yield _sse({"type": "done"})
                return
            yield _sse({
                "type": "tool_result",
                "tool": "preview_order",
                "summary": f"id {preview_res.get('confirmation_id', 'none')}",
            })

            yield _sse({"type": "cart_update", "data": preview_res})

            item_count = len(preview_res.get("items") or [])
            reply = (
                f"Found **{chosen_dish['name']}** (₹{chosen_dish['price']}, spice {chosen_dish['spice_level']}/5) "
                f"at **{chosen_restaurant['name']}** (~{chosen_restaurant.get('estimated_eta_min', '?')} min){relaxed_note}. "
                f"Added to your cart ({item_count} item{'s' if item_count != 1 else ''} total) and refreshed the preview—click **Place Order** to confirm."
            )
            for chunk in reply.split(" "):
                yield _sse({"type": "token", "text": chunk + " "})
            yield _sse({"type": "done"})

        except HTTPException as e:
            yield _sse({"type": "error", "text": f"HTTP {e.status_code}: {e.detail}"})
            yield _sse({"type": "done"})
        except Exception as e:
            print("STREAM_CHAT_ERROR:", repr(e))
            traceback.print_exc()
            yield _sse({"type": "error", "text": f"{type(e).__name__}: {e}"})
            yield _sse({"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )