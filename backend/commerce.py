import hashlib
import json
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth import get_current_user
from db import get_cursor
from guardrails import check_dish_guardrails, confirmation_expiry, estimate_eta_min

router = APIRouter(prefix="/api", tags=["commerce"])

ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
HIGH_VALUE_THRESHOLD = 2000


class CartItemRequest(BaseModel):
    dish_id: str
    quantity: int = 1


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False
    delivery_address: str | None = None


def _cart_hash(restaurant_id: str, items: list[dict]) -> str:
    payload = json.dumps(
        {"restaurant_id": restaurant_id, "items": [{"dish_id": i["dish_id"], "quantity": i["quantity"]} for i in items]},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_cart(cur, user_id: int) -> dict:
    cur.execute("SELECT id, restaurant_id FROM carts WHERE user_id = %s", (user_id,))
    cart = cur.fetchone()
    if not cart:
        cur.execute("INSERT INTO carts (user_id) VALUES (%s) RETURNING id, restaurant_id", (user_id,))
        cart = cur.fetchone()

    cur.execute(
        """
        SELECT ci.dish_id, ci.quantity, d.name, d.price, d.veg_type, d.jain_friendly, d.allergens, d.prep_minutes
        FROM cart_items ci
        JOIN dishes d ON d.id = ci.dish_id
        WHERE ci.cart_id = %s
        ORDER BY d.id
        """,
        (cart["id"],),
    )
    items = [dict(r) for r in cur.fetchall()]
    total = sum(int(i["price"]) * int(i["quantity"]) for i in items)
    return {"cart_id": cart["id"], "restaurant_id": cart["restaurant_id"], "items": items, "total_amount": total}


def _advance_order_if_due(cur, order: dict) -> dict:
    status = order["status"]
    if status in ("DELIVERED", "CANCELLED"):
        return order

    updated_at = order["updated_at"]
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)

    elapsed_sec = (datetime.now(timezone.utc) - updated_at).total_seconds()
    steps_due = int(elapsed_sec // 20)  # 20s per stage for fast testing
    if steps_due <= 0:
        return order

    idx = ORDER_STAGES.index(status)
    new_idx = min(len(ORDER_STAGES) - 1, idx + steps_due)
    if new_idx == idx:
        return order

    for stage in ORDER_STAGES[idx + 1 : new_idx + 1]:
        cur.execute(
            "INSERT INTO order_events (order_id, status, note) VALUES (%s, %s, %s)",
            (order["id"], stage, "Simulated progression"),
        )

    new_status = ORDER_STAGES[new_idx]
    cur.execute(
        "UPDATE orders SET status = %s, updated_at = NOW() WHERE id = %s RETURNING status, updated_at",
        (new_status, order["id"]),
    )
    row = cur.fetchone()
    order["status"] = row["status"]
    order["updated_at"] = row["updated_at"]
    return order


@router.get("/restaurants")
def search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float = 0.0,
    open_only: bool = True,
    max_eta_min: int | None = None,
    user: dict = Depends(get_current_user),
):
    target_city = city or user["city"]
    with get_cursor() as cur:
        sql = """
        SELECT r.id, r.name, r.city, r.cuisine, r.description, r.lat, r.lng,
               r.rating, r.open_hours, r.is_open, r.price_band,
               COALESCE(MIN(d.prep_minutes), 20) AS min_prep,
               COALESCE(MIN(d.price), 0) AS min_dish_price
        FROM restaurants r
        LEFT JOIN dishes d ON d.restaurant_id = r.id
        WHERE LOWER(r.city) = LOWER(%s) AND r.rating >= %s
        """
        params: list = [target_city, min_rating]

        if cuisine:
            sql += " AND LOWER(r.cuisine) LIKE LOWER(%s)"
            params.append(f"%{cuisine}%")
        if open_only:
            sql += " AND r.is_open = TRUE"

        sql += " GROUP BY r.id ORDER BY r.rating DESC"
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]

    results = []
    for r in rows:
        eta = estimate_eta_min(r["min_prep"], user.get("lat"), user.get("lng"), r["lat"], r["lng"])
        if max_eta_min is not None and eta > max_eta_min:
            continue
        if max_price is not None and r["min_dish_price"] > max_price:
            continue
        if veg_only and user.get("diet") == "nonveg":
            pass
        r["estimated_eta_min"] = eta
        results.append(r)

    return {"restaurants": results}


@router.get("/restaurants/{restaurant_id}/menu")
def get_menu(
    restaurant_id: str,
    max_price: int | None = None,
    max_spice: int | None = None,
    user: dict = Depends(get_current_user),
):
    with get_cursor() as cur:
        cur.execute("SELECT * FROM restaurants WHERE id = %s", (restaurant_id,))
        restaurant = cur.fetchone()
        if not restaurant:
            raise HTTPException(status_code=404, detail="Restaurant not found")

        sql = "SELECT * FROM dishes WHERE restaurant_id = %s"
        params: list = [restaurant_id]
        if max_price is not None:
            sql += " AND price <= %s"
            params.append(max_price)
        if max_spice is not None:
            sql += " AND spice_level <= %s"
            params.append(max_spice)
        sql += " ORDER BY id"
        cur.execute(sql, params)
        dishes = [dict(d) for d in cur.fetchall()]

    safe_dishes = []
    for d in dishes:
        ok, code, reason = check_dish_guardrails(user, restaurant, d)
        if ok:
            safe_dishes.append(d)

    return {
        "restaurant": {
            "id": restaurant["id"],
            "name": restaurant["name"],
            "city": restaurant["city"],
            "cuisine": restaurant["cuisine"],
            "description": restaurant["description"],
            "rating": restaurant["rating"],
            "is_open": restaurant["is_open"],
        },
        "dishes": safe_dishes,
    }


@router.get("/cart")
def view_cart(user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        return _load_cart(cur, user["id"])


@router.post("/cart/items")
def add_to_cart(req: CartItemRequest, user: dict = Depends(get_current_user)):
    if req.quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be positive")

    with get_cursor() as cur:
        cur.execute("SELECT * FROM dishes WHERE id = %s", (req.dish_id,))
        dish = cur.fetchone()
        if not dish:
            raise HTTPException(status_code=404, detail="Dish not found")

        cur.execute("SELECT * FROM restaurants WHERE id = %s", (dish["restaurant_id"],))
        restaurant = cur.fetchone()

        ok, code, reason = check_dish_guardrails(user, restaurant, dish)
        if not ok:
            raise HTTPException(status_code=400, detail={"code": code, "message": reason})

        cart = _load_cart(cur, user["id"])
        if cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
            raise HTTPException(
                status_code=409,
                detail={"code": "RESTAURANT_MISMATCH", "message": "Cart already has items from another restaurant."},
            )

        cur.execute(
            "UPDATE carts SET restaurant_id = %s, updated_at = NOW() WHERE id = %s",
            (dish["restaurant_id"], cart["cart_id"]),
        )
        cur.execute(
            """
            INSERT INTO cart_items (cart_id, dish_id, quantity)
            VALUES (%s, %s, %s)
            ON CONFLICT (cart_id, dish_id) DO UPDATE SET quantity = cart_items.quantity + EXCLUDED.quantity
            """,
            (cart["cart_id"], req.dish_id, req.quantity),
        )
        return _load_cart(cur, user["id"])


@router.post("/orders/preview")
def preview_order(user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cart = _load_cart(cur, user["id"])
        if not cart["items"] or not cart["restaurant_id"]:
            raise HTTPException(status_code=400, detail="Cart is empty")

        cur.execute("SELECT * FROM restaurants WHERE id = %s", (cart["restaurant_id"],))
        restaurant = cur.fetchone()
        if not restaurant["is_open"]:
            raise HTTPException(status_code=400, detail="Restaurant is closed")

        for item in cart["items"]:
            cur.execute("SELECT * FROM dishes WHERE id = %s", (item["dish_id"],))
            dish = cur.fetchone()
            ok, code, reason = check_dish_guardrails(user, restaurant, dish)
            if not ok:
                raise HTTPException(status_code=400, detail={"code": code, "message": reason})

        conf_id = f"conf_{secrets.token_urlsafe(12)}"
        expires_at = confirmation_expiry(10)
        digest = _cart_hash(cart["restaurant_id"], cart["items"])
        requires_high_value = cart["total_amount"] > HIGH_VALUE_THRESHOLD

        cur.execute(
            """
            INSERT INTO order_confirmations (id, user_id, restaurant_id, cart_snapshot, cart_hash, total_amount, expires_at)
            VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
            """,
            (conf_id, user["id"], cart["restaurant_id"], json.dumps(cart["items"]), digest, cart["total_amount"], expires_at),
        )

    return {
        "confirmation_id": conf_id,
        "expires_at": expires_at.isoformat(),
        "restaurant_name": restaurant["name"],
        "items": cart["items"],
        "total_amount": cart["total_amount"],
        "requires_high_value_confirmation": requires_high_value,
        "budget": user["default_budget"],
        "over_budget": cart["total_amount"] > int(user["default_budget"]),
    }


@router.post("/orders")
def place_order(req: PlaceOrderRequest, user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cur.execute(
            "SELECT * FROM order_confirmations WHERE id = %s AND user_id = %s",
            (req.confirmation_id, user["id"]),
        )
        conf = cur.fetchone()
        if not conf:
            raise HTTPException(status_code=400, detail="Invalid confirmation_id")
        if conf["used_at"] is not None:
            raise HTTPException(status_code=409, detail="confirmation_id already used")

        expires_at = conf["expires_at"]
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expires_at:
            raise HTTPException(status_code=400, detail="confirmation_id expired")

        cart = _load_cart(cur, user["id"])
        if not cart["items"] or cart["restaurant_id"] != conf["restaurant_id"]:
            raise HTTPException(status_code=409, detail="Cart changed since preview; call preview_order again")

        if _cart_hash(cart["restaurant_id"], cart["items"]) != conf["cart_hash"]:
            raise HTTPException(status_code=409, detail="Cart contents changed; call preview_order again")

        if cart["total_amount"] > HIGH_VALUE_THRESHOLD and not req.confirm_high_value:
            raise HTTPException(
                status_code=428,
                detail="Order exceeds ₹2,000. Re-confirm with confirm_high_value=true.",
            )

        address = req.delivery_address or user["address"] or user["city"]
        cur.execute(
            """
            INSERT INTO orders (user_id, restaurant_id, confirmation_id, status, total_amount, delivery_address, items_snapshot)
            VALUES (%s, %s, %s, 'PLACED', %s, %s, %s::jsonb)
            RETURNING id, status, total_amount, delivery_address, created_at
            """,
            (user["id"], cart["restaurant_id"], conf["id"], cart["total_amount"], address, json.dumps(cart["items"])),
        )
        order = dict(cur.fetchone())

        cur.execute(
            "INSERT INTO order_events (order_id, status, note) VALUES (%s, 'PLACED', 'Order confirmed')",
            (order["id"],),
        )
        cur.execute("UPDATE order_confirmations SET used_at = NOW() WHERE id = %s", (conf["id"],))
        cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart["cart_id"],))
        cur.execute("UPDATE carts SET restaurant_id = NULL, updated_at = NOW() WHERE id = %s", (cart["cart_id"],))

    return {"order": order}


@router.get("/orders/{order_id}")
def track_order(order_id: int, user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cur.execute("SELECT * FROM orders WHERE id = %s AND user_id = %s", (order_id, user["id"]))
        order = cur.fetchone()
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        order = _advance_order_if_due(cur, dict(order))
        cur.execute("SELECT status, note, created_at FROM order_events WHERE order_id = %s ORDER BY id", (order_id,))
        events = [dict(e) for e in cur.fetchall()]
    return {"order": order, "events": events}


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: dict = Depends(get_current_user)):
    with get_cursor() as cur:
        cur.execute("SELECT * FROM orders WHERE id = %s AND user_id = %s", (order_id, user["id"]))
        order = cur.fetchone()
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        order = _advance_order_if_due(cur, dict(order))
        if order["status"] in ("OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"):
            raise HTTPException(status_code=409, detail=f"Cannot cancel order in {order['status']} state")

        cur.execute("UPDATE orders SET status = 'CANCELLED', updated_at = NOW() WHERE id = %s RETURNING *", (order_id,))
        updated = dict(cur.fetchone())
        cur.execute(
            "INSERT INTO order_events (order_id, status, note) VALUES (%s, 'CANCELLED', 'Cancelled by user')",
            (order_id,),
        )
    return {"order": updated}