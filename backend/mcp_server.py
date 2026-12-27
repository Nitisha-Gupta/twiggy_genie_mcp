import json
import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel

from auth import hash_token
from commerce import HIGH_VALUE_THRESHOLD, _advance_order_if_due, _cart_hash, _load_cart
from db import get_cursor
from guardrails import check_dish_guardrails, confirmation_expiry, estimate_eta_min

router = APIRouter(tags=["mcp"])

RESTAURANT_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "city": {"type": "string"},
        "cuisine": {"type": "string"},
        "description": {"type": "string"},
        "lat": {"type": ["number", "null"]},
        "lng": {"type": ["number", "null"]},
        "rating": {"type": "number"},
        "open_hours": {"type": ["string", "null"]},
        "is_open": {"type": "boolean"},
        "price_band": {"type": ["string", "null"]},
        "min_prep": {"type": "integer"},
        "min_dish_price": {"type": "integer"},
        "estimated_eta_min": {"type": "integer"},
    },
    "required": ["id", "name", "city", "cuisine", "rating", "is_open", "estimated_eta_min"],
}

DISH_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "restaurant_id": {"type": "string"},
        "name": {"type": "string"},
        "price": {"type": "integer"},
        "veg_type": {"type": "string"},
        "jain_friendly": {"type": "boolean"},
        "spice_level": {"type": "integer"},
        "prep_minutes": {"type": "integer"},
    },
    "required": ["id", "name", "price"],
}

CART_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "dish_id": {"type": "string"},
        "quantity": {"type": "integer"},
        "name": {"type": "string"},
        "price": {"type": "integer"},
        "veg_type": {"type": "string"},
        "jain_friendly": {"type": "boolean"},
        "prep_minutes": {"type": "integer"},
    },
    "required": ["dish_id", "quantity", "price"],
}

CART_SCHEMA = {
    "type": "object",
    "properties": {
        "cart_id": {"type": "integer"},
        "restaurant_id": {"type": ["string", "null"]},
        "items": {"type": "array", "items": CART_ITEM_SCHEMA},
        "total_amount": {"type": "integer"},
    },
    "required": ["items", "total_amount"],
}

ORDER_EVENT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string"},
        "note": {"type": "string"},
        "created_at": {"type": "string"},
    },
    "required": ["status", "created_at"],
}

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
        "outputSchema": {
            "type": "object",
            "properties": {
                "restaurants": {"type": "array", "items": RESTAURANT_SCHEMA},
            },
            "required": ["restaurants"],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "restaurant": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "city": {"type": "string"},
                        "cuisine": {"type": "string"},
                        "description": {"type": "string"},
                        "rating": {"type": "number"},
                        "is_open": {"type": "boolean"},
                    },
                    "required": ["id", "name", "city", "rating", "is_open"],
                },
                "dishes": {"type": "array", "items": DISH_SCHEMA},
            },
            "required": ["restaurant", "dishes"],
        },
    },
    {
        "name": "get_usual_order",
        "description": "Fetch the user's most-ordered restaurant and items from past orders (G2 preference memory).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_query": {"type": "string"},
            },
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "found": {"type": "boolean"},
                "restaurant_id": {"type": ["string", "null"]},
                "restaurant_name": {"type": ["string", "null"]},
                "order_count": {"type": "integer"},
                "items": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["found", "items"],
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
        "outputSchema": CART_SCHEMA,
    },
    {
        "name": "view_cart",
        "description": "Return current cart items, restaurant, and total.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "outputSchema": CART_SCHEMA,
    },
    {
        "name": "preview_order",
        "description": "Create a single-use confirmation_id for the current cart.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "outputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string"},
                "expires_at": {"type": "string"},
                "restaurant_name": {"type": "string"},
                "items": {"type": "array", "items": CART_ITEM_SCHEMA},
                "total_amount": {"type": "integer"},
                "requires_high_value_confirmation": {"type": "boolean"},
            },
            "required": [
                "confirmation_id",
                "expires_at",
                "restaurant_name",
                "items",
                "total_amount",
                "requires_high_value_confirmation",
            ],
        },
    },
    {
        "name": "place_order",
        "description": "Place an order using a valid, unused confirmation_id from preview_order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string", "minLength": 1},
                "confirm_high_value": {"type": "boolean"},
                "delivery_address": {"type": "string"},
            },
            "required": ["confirmation_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "order": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "status": {"type": "string"},
                        "total_amount": {"type": "integer"},
                        "delivery_address": {"type": "string"},
                        "created_at": {"type": "string"},
                    },
                    "required": ["id", "status", "total_amount", "delivery_address", "created_at"],
                },
            },
            "required": ["order"],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "integer"},
                "status": {"type": "string"},
                "total_amount": {"type": "integer"},
                "delivery_address": {"type": "string"},
                "events": {"type": "array", "items": ORDER_EVENT_SCHEMA},
            },
            "required": ["order_id", "status", "total_amount", "delivery_address", "events"],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "order": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "status": {"type": "string"},
                    },
                    "required": ["id", "status"],
                },
            },
            "required": ["order"],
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


def _fetch_usual_order(user_id: int, restaurant_query: str | None = None) -> dict[str, Any]:
    pattern = f"%{restaurant_query.strip()}%" if restaurant_query and restaurant_query.strip() else None
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT o.restaurant_id,
                   COALESCE(r.name, o.restaurant_id) AS restaurant_name,
                   COUNT(DISTINCT o.id)::int AS order_count
            FROM orders o
            LEFT JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s
              AND o.status <> 'CANCELLED'
              AND (%s IS NULL OR LOWER(COALESCE(r.name, o.restaurant_id)) LIKE LOWER(%s))
            GROUP BY o.restaurant_id, r.name
            ORDER BY order_count DESC, MAX(o.created_at) DESC
            LIMIT 1
            """,
            (user_id, pattern, pattern),
        )
        rest = cur.fetchone()
        if not rest:
            return {"found": False, "restaurant_id": None, "restaurant_name": None, "order_count": 0, "items": []}

        rid = rest["restaurant_id"]
        rname = rest["restaurant_name"]
        order_count = int(rest["order_count"] or 0)

        # Extract frequent items from orders.items_snapshot JSONB so it works even without a separate order_items table
        cur.execute(
            """
            SELECT elem->>'dish_id' AS dish_id,
                   COALESCE(MAX(elem->>'name'), elem->>'dish_id') AS name,
                   SUM(COALESCE((elem->>'quantity')::int, 1))::int AS total_qty
            FROM orders o
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(o.items_snapshot) = 'array' THEN o.items_snapshot ELSE '[]'::jsonb END
            ) AS elem
            WHERE o.user_id = %s
              AND o.restaurant_id = %s
              AND o.status <> 'CANCELLED'
            GROUP BY elem->>'dish_id'
            ORDER BY total_qty DESC
            LIMIT 4
            """,
            (user_id, rid),
        )
        items = [dict(r) for r in (cur.fetchall() or []) if r.get("dish_id")]

    return {
        "found": True,
        "restaurant_id": rid,
        "restaurant_name": rname,
        "order_count": order_count,
        "items": items,
    }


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

    if name == "get_usual_order":
        return _fetch_usual_order(int(user["id"]), args.get("restaurant_query"))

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
            if not restaurant or not restaurant["is_open"]:
                return {"error": "Restaurant is closed"}

            for item in cart["items"]:
                cur.execute("SELECT * FROM dishes WHERE id = %s", (item["dish_id"],))
                dish = cur.fetchone()
                ok, _, reason = check_dish_guardrails(user, restaurant, dish)
                if not ok:
                    return {"error": reason or "Dish failed guardrails"}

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
        conf_id = str(args.get("confirmation_id") or "").strip()
        if not conf_id:
            return {"error": "Valid confirmation_id from preview_order is required"}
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

            cur.execute("SELECT * FROM restaurants WHERE id = %s", (cart["restaurant_id"],))
            restaurant = cur.fetchone()
            if not restaurant or not restaurant["is_open"]:
                return {"error": "Restaurant is closed"}

            for item in cart["items"]:
                cur.execute("SELECT * FROM dishes WHERE id = %s", (item["dish_id"],))
                dish = cur.fetchone()
                ok, _, reason = check_dish_guardrails(user, restaurant, dish)
                if not ok:
                    return {"error": reason or "Dish failed guardrails"}

            if cart["total_amount"] > HIGH_VALUE_THRESHOLD and not confirm_high:
                return {
                    "error": f"Order total ₹{cart['total_amount']} exceeds ₹{HIGH_VALUE_THRESHOLD}; re-confirm with confirm_high_value=true",
                    "requires_high_value_confirmation": True,
                }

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
            cur.execute(
                "UPDATE order_confirmations SET used_at = NOW(), high_value_confirmed = %s WHERE id = %s",
                (confirm_high, conf["id"]),
            )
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
    if req.method == "notifications/initialized":
        return Response(status_code=202)

    if req.method == "ping":
        return {"jsonrpc": "2.0", "id": req.id, "result": {}}

    user = _auth_user(authorization)

    if req.method == "initialize":
        requested_version = (req.params or {}).get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "result": {
                "protocolVersion": requested_version,
                "serverInfo": {"name": "twiggy-mcp", "version": "1.1.0"},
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
            is_error = bool("error" in payload or payload.get("blocked"))
            result: dict[str, Any] = {
                "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                "isError": is_error,
            }
            if not is_error:
                result["structuredContent"] = json.loads(json.dumps(payload, default=str))
            return {"jsonrpc": "2.0", "id": req.id, "result": result}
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