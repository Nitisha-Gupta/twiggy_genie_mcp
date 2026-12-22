import json
import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from auth import hash_token
from commerce import HIGH_VALUE_THRESHOLD, _advance_order_if_due, _cart_hash, _load_cart
from db import get_cursor
from guardrails import check_dish_guardrails, confirmation_expiry, estimate_eta_min

router = APIRouter(tags=["mcp"])

TOOLS = [
    {
        "name": "search_restaurants",
        "description": "Search open restaurants in a city with ETA, rating, cuisine, and price filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "cuisine": {"type": "string"},
                "max_price": {"type": "integer"},
                "min_rating": {"type": "number"},
                "open_only": {"type": "boolean"},
                "max_eta_min": {"type": "integer"},
            },
        },
    },
    {
        "name": "get_menu",
        "description": "List dishes for a restaurant after diet, allergen, and open-status checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "max_price": {"type": "integer"},
                "max_spice": {"type": "integer"},
            },
            "required": ["restaurant_id"],
        },
    },
    {
        "name": "add_to_cart",
        "description": "Add a dish to the user's cart after enforcing diet and allergen guardrails.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string"},
                "quantity": {"type": "integer", "minimum": 1},
            },
            "required": ["dish_id"],
        },
    },
    {
        "name": "view_cart",
        "description": "Return current cart items, restaurant, and total.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "preview_order",
        "description": "Create a single-use confirmation_id for the current cart.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "place_order",
        "description": "Place an order using a valid, unused confirmation_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string"},
                "confirm_high_value": {"type": "boolean"},
                "delivery_address": {"type": "string"},
            },
            "required": ["confirmation_id"],
        },
    },
    {
        "name": "track_order",
        "description": "Check order status and lifecycle events.",
        "inputSchema": {
            "type": "object",
            "properties": {"order_id": {"type": "integer"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order before it is out for delivery.",
        "inputSchema": {
            "type": "object",
            "properties": {"order_id": {"type": "integer"}},
            "required": ["order_id"],
        },
    },
]


class JsonRpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: dict[str, Any] = {}


def _auth_user(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    raw_token = authorization.split(" ", 1)[1].strip()
    token_hash = hash_token(raw_token)
    with get_cursor() as cur:
        cur.execute(
            "SELECT id, name, email, city, address, lat, lng, diet, allergens, default_budget FROM users WHERE token_hash = %s",
            (token_hash,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Invalid bearer token")
        return dict(row)


def _call_tool(name: str, args: dict[str, Any], user: dict) -> dict[str, Any]:
    if name == "search_restaurants":
        city = args.get("city") or user["city"]
        cuisine = args.get("cuisine")
        min_rating = float(args.get("min_rating", 0.0))
        open_only = bool(args.get("open_only", True))
        max_price = args.get("max_price")
        max_eta_min = args.get("max_eta_min")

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
            params: list[Any] = [city, min_rating]
            if cuisine:
                sql += " AND LOWER(r.cuisine) LIKE LOWER(%s)"
                params.append(f"%{cuisine}%")
            if open_only:
                sql += " AND r.is_open = TRUE"
            sql += " GROUP BY r.id ORDER BY r.rating DESC"
            cur.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]

        items = []
        for r in rows:
            eta = estimate_eta_min(r["min_prep"], user.get("lat"), user.get("lng"), r["lat"], r["lng"])
            if max_eta_min is not None and eta > int(max_eta_min):
                continue
            if max_price is not None and r["min_dish_price"] > int(max_price):
                continue
            r["estimated_eta_min"] = eta
            items.append(r)
        return {"restaurants": items}

    if name == "get_menu":
        rid = args["restaurant_id"]
        max_price = args.get("max_price")
        max_spice = args.get("max_spice")
        with get_cursor() as cur:
            cur.execute("SELECT * FROM restaurants WHERE id = %s", (rid,))
            restaurant = cur.fetchone()
            if not restaurant:
                return {"error": "Restaurant not found"}
            sql = "SELECT * FROM dishes WHERE restaurant_id = %s"
            params: list[Any] = [rid]
            if max_price is not None:
                sql += " AND price <= %s"
                params.append(int(max_price))
            if max_spice is not None:
                sql += " AND spice_level <= %s"
                params.append(int(max_spice))
            sql += " ORDER BY id"
            cur.execute(sql, params)
            dishes = [dict(d) for d in cur.fetchall()]

        safe = [d for d in dishes if check_dish_guardrails(user, restaurant, d)[0]]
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
            "dishes": safe,
        }

    if name == "add_to_cart":
        dish_id = args["dish_id"]
        qty = int(args.get("quantity", 1))
        if qty <= 0:
            return {"error": "Quantity must be positive"}

        with get_cursor() as cur:
            cur.execute("SELECT * FROM dishes WHERE id = %s", (dish_id,))
            dish = cur.fetchone()
            if not dish:
                return {"error": "Dish not found"}
            cur.execute("SELECT * FROM restaurants WHERE id = %s", (dish["restaurant_id"],))
            restaurant = cur.fetchone()

            ok, code, reason = check_dish_guardrails(user, restaurant, dish)
            if not ok:
                return {"blocked": True, "code": code, "message": reason}

            cart = _load_cart(cur, user["id"])
            if cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
                return {"blocked": True, "code": "RESTAURANT_MISMATCH", "message": "Cart has items from another restaurant."}

            cur.execute("UPDATE carts SET restaurant_id = %s, updated_at = NOW() WHERE id = %s", (dish["restaurant_id"], cart["cart_id"]))
            cur.execute(
                """
                INSERT INTO cart_items (cart_id, dish_id, quantity)
                VALUES (%s, %s, %s)
                ON CONFLICT (cart_id, dish_id) DO UPDATE SET quantity = cart_items.quantity + EXCLUDED.quantity
                """,
                (cart["cart_id"], dish_id, qty),
            )
            return _load_cart(cur, user["id"])

    if name == "view_cart":
        with get_cursor() as cur:
            return _load_cart(cur, user["id"])

    if name == "preview_order":
        with get_cursor() as cur:
            cart = _load_cart(cur, user["id"])
            if not cart["items"] or not cart["restaurant_id"]:
                return {"error": "Cart is empty"}
            cur.execute("SELECT * FROM restaurants WHERE id = %s", (cart["restaurant_id"],))
            restaurant = cur.fetchone()
            if not restaurant["is_open"]:
                return {"error": "Restaurant is closed"}

            conf_id = f"conf_{secrets.token_urlsafe(12)}"
            expires_at = confirmation_expiry(10)
            digest = _cart_hash(cart["restaurant_id"], cart["items"])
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
            "requires_high_value_confirmation": cart["total_amount"] > HIGH_VALUE_THRESHOLD,
        }

    if name == "place_order":
        conf_id = args["confirmation_id"]
        confirm_high = bool(args.get("confirm_high_value", False))
        address_override = args.get("delivery_address")

        with get_cursor() as cur:
            cur.execute("SELECT * FROM order_confirmations WHERE id = %s AND user_id = %s", (conf_id, user["id"]))
            conf = cur.fetchone()
            if not conf:
                return {"error": "Invalid confirmation_id"}
            if conf["used_at"] is not None:
                return {"error": "confirmation_id already used"}

            expires_at = conf["expires_at"]
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expires_at:
                return {"error": "confirmation_id expired"}

            cart = _load_cart(cur, user["id"])
            if not cart["items"] or cart["restaurant_id"] != conf["restaurant_id"]:
                return {"error": "Cart changed since preview"}
            if _cart_hash(cart["restaurant_id"], cart["items"]) != conf["cart_hash"]:
                return {"error": "Cart contents changed since preview"}
            if cart["total_amount"] > HIGH_VALUE_THRESHOLD and not confirm_high:
                return {"error": "Order exceeds 2000; pass confirm_high_value=true"}

            address = address_override or user["address"] or user["city"]
            cur.execute(
                """
                INSERT INTO orders (user_id, restaurant_id, confirmation_id, status, total_amount, delivery_address, items_snapshot)
                VALUES (%s, %s, %s, 'PLACED', %s, %s, %s::jsonb)
                RETURNING id, status, total_amount, delivery_address, created_at
                """,
                (user["id"], cart["restaurant_id"], conf["id"], cart["total_amount"], address, json.dumps(cart["items"])),
            )
            order = dict(cur.fetchone())
            order["created_at"] = order["created_at"].isoformat()
            cur.execute("INSERT INTO order_events (order_id, status, note) VALUES (%s, 'PLACED', 'Order confirmed')", (order["id"],))
            cur.execute("UPDATE order_confirmations SET used_at = NOW() WHERE id = %s", (conf["id"],))
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart["cart_id"],))
            cur.execute("UPDATE carts SET restaurant_id = NULL, updated_at = NOW() WHERE id = %s", (cart["cart_id"],))
        return {"order": order}

    if name == "track_order":
        order_id = int(args["order_id"])
        with get_cursor() as cur:
            cur.execute("SELECT * FROM orders WHERE id = %s AND user_id = %s", (order_id, user["id"]))
            order = cur.fetchone()
            if not order:
                return {"error": "Order not found"}
            order = _advance_order_if_due(cur, dict(order))
            cur.execute("SELECT status, note, created_at FROM order_events WHERE order_id = %s ORDER BY id", (order_id,))
            events = [
                {"status": e["status"], "note": e["note"], "created_at": e["created_at"].isoformat()}
                for e in cur.fetchall()
            ]
        return {
            "order_id": order["id"],
            "status": order["status"],
            "total_amount": order["total_amount"],
            "delivery_address": order["delivery_address"],
            "events": events,
        }

    if name == "cancel_order":
        order_id = int(args["order_id"])
        with get_cursor() as cur:
            cur.execute("SELECT * FROM orders WHERE id = %s AND user_id = %s", (order_id, user["id"]))
            order = cur.fetchone()
            if not order:
                return {"error": "Order not found"}
            order = _advance_order_if_due(cur, dict(order))
            if order["status"] in ("OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"):
                return {"error": f"Cannot cancel order in {order['status']} state"}
            cur.execute("UPDATE orders SET status = 'CANCELLED', updated_at = NOW() WHERE id = %s RETURNING id, status", (order_id,))
            updated = dict(cur.fetchone())
            cur.execute("INSERT INTO order_events (order_id, status, note) VALUES (%s, 'CANCELLED', 'Cancelled')", (order_id,))
        return {"order": updated}

    raise ValueError(f"Unknown tool: {name}")


@router.post("/mcp")
def mcp_endpoint(req: JsonRpcRequest, authorization: str | None = Header(default=None)):
    user = _auth_user(authorization)

    if req.method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "twiggy-mcp", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        }

    if req.method == "tools/list":
        return {"jsonrpc": "2.0", "id": req.id, "result": {"tools": TOOLS}}

    if req.method == "tools/call":
        name = req.params.get("name", "")
        args = req.params.get("arguments") or {}
        try:
            payload = _call_tool(name, args, user)
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                    "isError": "error" in payload,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req.id,
        "error": {"code": -32601, "message": f"Method not found: {req.method}"},
    }