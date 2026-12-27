import asyncio
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from auth import create_jwt, get_current_user, hash_password, hash_token, verify_password
from db import get_cursor
from genie_agent import run_genie_turn

app = FastAPI(title="Twiggy Commerce API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://twiggy-genie-mcp-three.vercel.app",
    ],
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from commerce import router as commerce_router
app.include_router(commerce_router)

from mcp_server import router as mcp_router
app.include_router(mcp_router)

import mcp_server as _mcp_mod


@app.on_event("startup")
def _ensure_group_order_tables():
    with get_cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS group_orders (
                code TEXT PRIMARY KEY,
                owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                city TEXT NOT NULL DEFAULT 'Bengaluru',
                restaurant_id TEXT REFERENCES restaurants(id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS group_order_items (
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL REFERENCES group_orders(code) ON DELETE CASCADE,
                member_name TEXT NOT NULL,
                dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
                quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity > 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )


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
    conversation_id: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None
    max_eta_min: int | None = None
    min_spice: int | None = None


class GroupOrderItemRequest(BaseModel):
    member_name: str
    dish_id: str | None = None
    dish_name: str | None = None
    quantity: int = Field(default=1, ge=1)


def _parse_constraints(req: ChatRequest) -> dict:
    msg = req.message.lower()

    # Diet (chat message overrides stale UI filter if explicitly mentioned)
    diet = req.diet
    if "jain" in msg:
        diet = "jain"
    elif "non-veg" in msg or "non veg" in msg or "nonveg" in msg:
        diet = "nonveg"
    elif "eggetarian" in msg or "egg" in msg or "ande" in msg:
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
        "peanut": ["no peanut", "peanut-free", "peanut free", "moongfali nahi"],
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
    budget_match = re.search(r"(?:under|below|max|budget|<=|at most|ke andar)\s*(?:₹|rs\.?|inr)?\s*(\d+)", msg)
    if budget_match:
        budget = int(budget_match.group(1))

    # ETA
    max_eta_min = req.max_eta_min
    eta_match = re.search(r"(?:in|under|within)\s*(\d+)\s*(?:min|mins|minutes)", msg)
    if eta_match:
        max_eta_min = int(eta_match.group(1))

    # Spice
    min_spice = req.min_spice
    if "very spicy" in msg or "extra spicy" in msg or "bahut teekha" in msg:
        min_spice = 3
    elif "spicy" in msg or "teekha" in msg or "masaledar" in msg:
        min_spice = 2
    elif "mild" in msg or "not spicy" in msg or "less spicy" in msg or "kam teekha" in msg:
        min_spice = 0
    elif min_spice is None:
        min_spice = 1

    # Hinglish detection hint
    hinglish_markers = {
        "manga", "mangao", "bhej", "bhejo", "chahiye", "karo", "kardo",
        "yaar", "bhai", "khaana", "khana", "teekha", "andar", "mera", "usual",
    }
    tokens = set(re.findall(r"[a-z]+", msg))
    hinglish = bool(tokens & hinglish_markers)

    return {
        "city": city,
        "diet": diet,
        "allergens": allergens,
        "budget": budget,
        "strict_budget": strict_budget,
        "max_eta_min": max_eta_min,
        "min_spice": min_spice,
        "hinglish": hinglish,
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


def _extract_bearer_user(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    return _resolve_user_from_token(token)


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


@app.get("/api/suggestions")
def get_suggestions(city: str = "Bengaluru", weather: str | None = None):
    ist = timezone(timedelta(hours=5, minutes=30))
    hour = datetime.now(ist).hour
    w = (weather or "").lower()

    if "rain" in w or "storm" in w:
        bucket = "rainy"
        chips = [
            f"Hot chai & pakoras in {city}",
            f"Spicy soup & momos in {city}",
            f"Comfort biryani in {city}",
        ]
    elif 6 <= hour < 11:
        bucket = "breakfast"
        chips = [
            f"Masala dosa & coffee in {city}",
            f"Idli sambar under ₹200",
            f"Poha & chai in {city}",
        ]
    elif 12 <= hour < 16:
        bucket = "lunch"
        chips = [
            f"Veg thali under ₹300 in {city}",
            f"Paneer biryani in {city}",
            f"Quick lunch bowl under 30 mins",
        ]
    elif 16 <= hour < 19:
        bucket = "snacks"
        chips = [
            f"Evening samosa & chai in {city}",
            f"Crispy rolls under ₹250",
            f"Spicy chaat in {city}",
        ]
    else:
        bucket = "dinner"
        chips = [
            f"Spicy biryani under ₹400 in {city}",
            f"Paneer tikka & naan in {city}",
            f"Comfort dal khichdi in {city}",
        ]

    return {"city": city, "bucket": bucket, "suggestions": chips}


# G3: Live order tracking via SSE
@app.get("/api/orders/{order_id}/stream")
async def stream_order_status(
    order_id: int,
    authorization: str | None = Header(default=None),
):
    user = _extract_bearer_user(authorization)

    async def event_generator():
        last_status = None
        for _ in range(120):
            with get_cursor() as cur:
                cur.execute(
                    """
                    SELECT o.id, o.restaurant_id, r.name AS restaurant_name, o.status, o.total_amount, o.updated_at
                    FROM orders o
                    LEFT JOIN restaurants r ON r.id = o.restaurant_id
                    WHERE o.id = %s AND o.user_id = %s
                    """,
                    (order_id, int(user["id"])),
                )
                row = cur.fetchone()

            if not row:
                yield _sse({"type": "error", "text": "Order not found"})
                yield _sse({"type": "done"})
                return

            order = dict(row)
            status = str(order.get("status") or "PLACED").upper()
            if status != last_status:
                last_status = status
                yield _sse(
                    {
                        "type": "order_status",
                        "order_id": order_id,
                        "status": status,
                        "order": order,
                    }
                )
            if status in {"DELIVERED", "CANCELLED"}:
                yield _sse({"type": "done"})
                return
            await asyncio.sleep(2)

        yield _sse({"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# Bonus: Group orders via shared link
@app.post("/api/group-orders")
def create_group_order(
    restaurant_id: str | None = None,
    user: dict = Depends(get_current_user),
):
    code = secrets.token_urlsafe(5)
    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO group_orders (code, owner_user_id, city, restaurant_id)
            VALUES (%s, %s, %s, %s)
            RETURNING code, city, restaurant_id, created_at
            """,
            (code, int(user["id"]), user.get("city") or "Bengaluru", restaurant_id),
        )
        row = dict(cur.fetchone())
    return {**row, "share_path": f"/group/{code}"}


@app.get("/api/group-orders/{code}")
def get_group_order(code: str):
    with get_cursor() as cur:
        cur.execute(
            "SELECT code, city, restaurant_id, created_at FROM group_orders WHERE code = %s",
            (code,),
        )
        order = cur.fetchone()
        if not order:
            raise HTTPException(status_code=404, detail="Group order not found")
        cur.execute(
            """
            SELECT i.id, i.member_name, i.dish_id, i.quantity, d.name AS dish_name, d.price
            FROM group_order_items i
            LEFT JOIN dishes d ON d.id = i.dish_id
            WHERE i.code = %s
            ORDER BY i.id ASC
            """,
            (code,),
        )
        items = [dict(r) for r in (cur.fetchall() or [])]
    return {"group_order": dict(order), "items": items}


@app.post("/api/group-orders/{code}/items")
def add_group_order_item(code: str, req: GroupOrderItemRequest):
    with get_cursor() as cur:
        cur.execute("SELECT code, restaurant_id FROM group_orders WHERE code = %s", (code,))
        go = cur.fetchone()
        if not go:
            raise HTTPException(status_code=404, detail="Group order not found")

        dish_row = None
        raw_id = (req.dish_id or "").strip()
        raw_name = (req.dish_name or "").strip()

        if raw_id:
            cur.execute("SELECT id, name, price FROM dishes WHERE id = %s", (raw_id,))
            dish_row = cur.fetchone()

        if not dish_row:
            lookup_name = raw_name or raw_id
            if not lookup_name:
                raise HTTPException(status_code=400, detail="Dish name or dish_id is required")

            if go["restaurant_id"]:
                cur.execute(
                    """
                    SELECT id, name, price FROM dishes
                    WHERE restaurant_id = %s AND LOWER(name) = LOWER(%s)
                    LIMIT 1
                    """,
                    (go["restaurant_id"], lookup_name),
                )
                dish_row = cur.fetchone()
                if not dish_row:
                    cur.execute(
                        """
                        SELECT id, name, price FROM dishes
                        WHERE restaurant_id = %s AND LOWER(name) LIKE LOWER(%s)
                        ORDER BY id ASC
                        LIMIT 1
                        """,
                        (go["restaurant_id"], f"%{lookup_name}%"),
                    )
                    dish_row = cur.fetchone()

            if not dish_row:
                cur.execute(
                    """
                    SELECT id, name, price FROM dishes
                    WHERE LOWER(name) = LOWER(%s)
                    LIMIT 1
                    """,
                    (lookup_name,),
                )
                dish_row = cur.fetchone()
            if not dish_row:
                cur.execute(
                    """
                    SELECT id, name, price FROM dishes
                    WHERE LOWER(name) LIKE LOWER(%s)
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (f"%{lookup_name}%",),
                )
                dish_row = cur.fetchone()

        if not dish_row:
            raise HTTPException(status_code=404, detail="Dish not found")

        cur.execute(
            """
            INSERT INTO group_order_items (code, member_name, dish_id, quantity)
            VALUES (%s, %s, %s, %s)
            RETURNING id, member_name, dish_id, quantity
            """,
            (code, req.member_name.strip() or "Guest", dish_row["id"], req.quantity),
        )
        inserted = dict(cur.fetchone())
        inserted["dish_name"] = dish_row["name"]
        inserted["price"] = dish_row["price"]
    return inserted


@app.post("/api/group-orders/{code}/merge-to-cart")
def merge_group_order_to_cart(code: str, user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cur.execute("SELECT restaurant_id FROM group_orders WHERE code = %s", (code,))
        go = cur.fetchone()
        if not go:
            raise HTTPException(status_code=404, detail="Group order not found")
        cur.execute(
            """
            SELECT i.dish_id, SUM(i.quantity)::int AS qty, d.restaurant_id
            FROM group_order_items i
            JOIN dishes d ON d.id = i.dish_id
            WHERE i.code = %s
            GROUP BY i.dish_id, d.restaurant_id
            """,
            (code,),
        )
        rows = cur.fetchall() or []
        if not rows:
            raise HTTPException(status_code=400, detail="Group order has no items")

        restaurant_id = go["restaurant_id"] or rows[0]["restaurant_id"]
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (int(user["id"]),))
        cart = cur.fetchone()
        if cart:
            cart_id = cart["id"]
            cur.execute(
                "UPDATE carts SET restaurant_id = %s, updated_at = NOW() WHERE id = %s",
                (restaurant_id, cart_id),
            )
        else:
            cur.execute(
                "INSERT INTO carts (user_id, restaurant_id) VALUES (%s, %s) RETURNING id",
                (int(user["id"]), restaurant_id),
            )
            cart_id = cur.fetchone()["id"]

        for r in rows:
            cur.execute(
                """
                INSERT INTO cart_items (cart_id, dish_id, quantity)
                VALUES (%s, %s, %s)
                ON CONFLICT (cart_id, dish_id)
                DO UPDATE SET quantity = cart_items.quantity + EXCLUDED.quantity
                """,
                (cart_id, r["dish_id"], int(r["qty"])),
            )

    return {"merged": True, "code": code, "restaurant_id": restaurant_id}


@app.post("/api/chat")
async def stream_chat(
    req: ChatRequest,
    authorization: str | None = Header(default=None),
):
    user = _extract_bearer_user(authorization)

    async def event_generator():
        import traceback

        try:
            constraints = _parse_constraints(req)
            yield _sse({"type": "status", "text": "Running Genie agent..."})
            yield _sse({"type": "constraints", "data": constraints})

            for evt in run_genie_turn(
                message=req.message,
                user=user,
                parsed_constraints=constraints,
                session_id=req.conversation_id,
            ):
                if evt.get("type") == "token" and isinstance(evt.get("text"), str):
                    for chunk in evt["text"].split(" "):
                        yield _sse({"type": "token", "text": chunk + " "})
                else:
                    yield _sse(evt)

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