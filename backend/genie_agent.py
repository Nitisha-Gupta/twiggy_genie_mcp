import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

from google import genai
from google.genai import types

from db import get_cursor
from guardrails import check_dish_guardrails
from mcp_server import TOOLS, _call_tool

_CONFIRM_RE = re.compile(
    r"^\s*(yes|y|yeah|yep|yup|confirm|confirmed|place\s*(?:it|order)|go\s*ahead|do\s*it|ok|okay)\s*[!.?]*\s*$",
    re.IGNORECASE,
)
_REJECT_RE = re.compile(
    r"^\s*(no|n|nope|cancel|abort|never\s*mind|stop)\s*[!.?]*\s*$",
    re.IGNORECASE,
)
_TRANSIENT_MARKERS = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "RESOURCE_EXHAUSTED",
    "UNAVAILABLE",
    "quota",
    "overloaded",
    "temporarily",
)
_STOPWORDS = {
    "i", "want", "to", "have", "order", "get", "me", "please", "a", "an", "the",
    "some", "something", "for", "with", "not", "no", "without", "instead", "of",
    "swap", "replace", "veg", "vegetarian", "jain", "egg", "eggetarian", "nonveg",
    "non", "spicy", "mild", "food", "dish", "in", "at", "under", "below",
}


@dataclass
class GenieSession:
    session_id: str
    user_id: int
    city: str | None = None
    diet: str | None = None
    allergens: list[str] = field(default_factory=list)
    budget: int | None = None
    max_eta_min: int | None = None
    min_spice: int | None = None
    pending_confirmation_id: str | None = None
    pending_preview: dict[str, Any] | None = None
    history: list[types.Content] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)


class GenieSessionStore:
    def __init__(self, ttl_seconds: int = 3600) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._sessions: dict[tuple[int, str], GenieSession] = {}

    def get_or_create(self, user_id: int, session_id: str | None, default_city: str | None) -> GenieSession:
        sid = (session_id or "default").strip() or "default"
        key = (user_id, sid)
        now = time.time()
        with self._lock:
            expired = [k for k, v in self._sessions.items() if now - v.updated_at > self._ttl]
            for k in expired:
                del self._sessions[k]
            sess = self._sessions.get(key)
            if sess is None:
                sess = GenieSession(session_id=sid, user_id=user_id, city=default_city)
                self._sessions[key] = sess
            sess.updated_at = now
            return sess


SESSION_STORE = GenieSessionStore()


def _clean_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip keys Gemini FunctionDeclaration rejects (like additionalProperties)."""
    skip = {"additionalProperties", "outputSchema"}
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in skip:
            continue
        if isinstance(v, dict):
            out[k] = _clean_schema(v)
        elif isinstance(v, list):
            out[k] = [_clean_schema(i) if isinstance(i, dict) else i for i in v]
        else:
            out[k] = v
    return out


def _gemini_tools() -> list[types.Tool]:
    declarations = [
        types.FunctionDeclaration(
            name=t["name"],
            description=t.get("description", ""),
            parameters=_clean_schema(t.get("inputSchema") or {"type": "object", "properties": {}}),
        )
        for t in TOOLS
    ]
    return [types.Tool(function_declarations=declarations)]


def _clear_cart_db(user_id: int) -> None:
    with get_cursor() as cur:
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if not row:
            return
        cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (row["id"],))
        cur.execute("UPDATE carts SET restaurant_id = NULL, updated_at = NOW() WHERE id = %s", (row["id"],))


def _set_cart_item_quantity_db(user_id: int, dish_id: str, quantity: int) -> None:
    with get_cursor() as cur:
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if not row:
            return
        cur.execute(
            "UPDATE cart_items SET quantity = %s WHERE cart_id = %s AND dish_id = %s",
            (quantity, row["id"], dish_id),
        )


def _extract_dish_intents(msg: str) -> tuple[list[str], list[str]]:
    """Returns (wanted_keywords, excluded_phrases)."""
    low = msg.lower()
    excluded: list[str] = []

    for m in re.finditer(r"\b(?:not|no|without|skip|remove|drop)\s+([a-z][a-z\s]{1,28})", low):
        phrase = re.split(r"\b(?:but|and|instead|only|under|in)\b", m.group(1))[0].strip()
        if phrase:
            excluded.append(phrase)

    for m in re.finditer(r"\b(?:swap|replace)\s+([a-z][a-z\s]{1,24}?)\s+(?:for|with)\b", low):
        phrase = m.group(1).strip()
        if phrase:
            excluded.append(phrase)

    cleaned = re.sub(r"\b(?:not|no|without|skip|remove|drop)\s+[a-z\s]+", " ", low)
    tokens = [
        t for t in re.findall(r"[a-z]{3,}", cleaned)
        if t not in _STOPWORDS
    ]
    return tokens, excluded


def _format_preview_summary(preview: dict[str, Any]) -> str:
    items = preview.get("items") or []
    lines = [
        f"Cart preview for **{preview.get('restaurant_name') or 'restaurant'}** (total: **₹{preview.get('total_amount', 0)}**):"
    ]
    for it in items:
        lines.append(f"- {it.get('name') or it.get('dish_id')} × {it.get('quantity', 1)} (₹{it.get('price', 0)} each)")
    lines.append(f"Confirmation ID: `{preview.get('confirmation_id')}`")
    lines.append('Reply **"yes"** to place this order, or tell me any changes (e.g. "make it three").')
    return "\n".join(lines)


def _build_system_instruction(user: dict[str, Any], session: GenieSession) -> str:
    return (
        "You are Genie, a helpful food-ordering assistant for Twiggy.\n"
        f"User profile: city={session.city or user.get('city') or 'Bengaluru'}, "
        f"diet={session.diet or user.get('diet') or 'veg'}, "
        f"allergens={session.allergens or user.get('allergens') or []}, "
        f"budget={session.budget or user.get('default_budget') or 500}.\n"
        f"Pending confirmation_id: {session.pending_confirmation_id or 'none'}.\n"
        "Rules:\n"
        "1. Always use the provided tools for real data and cart/order actions.\n"
        "2. Respect explicit dish requests (e.g. 'veg biryani') and exclusions (e.g. 'not rava upma'). "
        "If no matching dish exists, say so instead of silently adding a different dish.\n"
        "3. When swapping or replacing an item in the cart, clear or remove the unwanted dish before adding the new one.\n"
        "4. Never call place_order unless the user explicitly confirms ('yes', 'confirm', 'place order'). "
        "Always end ordering or cart edits with preview_order.\n"
        "5. For multi-turn edits like 'make it three', inspect view_cart, update quantity, and call preview_order."
    )


def _is_transient_gemini_error(exc: Exception) -> bool:
    err_str = str(exc)
    return any(marker in err_str for marker in _TRANSIENT_MARKERS)


def _generate_with_models(
    client: genai.Client,
    models: list[str],
    contents: list[types.Content],
    config: types.GenerateContentConfig,
) -> tuple[Any, str]:
    last_exc: Exception | None = None
    for model_name in models:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
                return resp, model_name
            except Exception as exc:
                last_exc = exc
                if _is_transient_gemini_error(exc):
                    if attempt == 0:
                        time.sleep(0.6)
                        continue
                    break
                if "404" in str(exc) or "NOT_FOUND" in str(exc):
                    break
                raise
    if last_exc:
        raise last_exc
    raise RuntimeError("No Gemini model available")


def _fallback_turn(
    msg: str,
    user: dict[str, Any],
    session: GenieSession,
    parsed_constraints: dict[str, Any],
) -> list[dict[str, Any]]:
    """Deterministic fallback that respects keywords, exclusions, swaps, and quantities."""
    events: list[dict[str, Any]] = []
    city = session.city or parsed_constraints.get("city") or user.get("city") or "Bengaluru"
    diet = (session.diet or parsed_constraints.get("diet") or user.get("diet") or "veg").lower()
    effective_user = {**user, "diet": diet}

    if session.pending_confirmation_id and _CONFIRM_RE.match(msg):
        args = {"confirmation_id": session.pending_confirmation_id}
        events.append({"type": "tool_call", "tool": "place_order", "args": args})
        res = _call_tool("place_order", args, effective_user)
        if res.get("error"):
            events.append({"type": "error", "text": res["error"]})
            events.append({"type": "done"})
            return events
        session.pending_confirmation_id = None
        session.pending_preview = None
        events.append({"type": "order_placed", "data": res})
        order = res.get("order") or {}
        events.append({"type": "token", "text": f"Order **#{order.get('id')}** is **PLACED** for **₹{order.get('total_amount')}**."})
        events.append({"type": "done"})
        return events

    if re.fullmatch(r"\s*(order|order food|hungry|something)\s*[!.?]*", msg, re.I):
        events.append({"type": "token", "text": f"Which city should I search in ({city}?), and do you prefer veg, Jain, egg, or non-veg?"})
        events.append({"type": "done"})
        return events

    qty_match = re.search(r"\bmake\s+it\s+(\d+|one|two|three|four|five)\b", msg, re.I)
    if qty_match:
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
        raw_q = qty_match.group(1).lower()
        qty = int(raw_q) if raw_q.isdigit() else words[raw_q]
        events.append({"type": "tool_call", "tool": "view_cart", "args": {}})
        cart = _call_tool("view_cart", {}, effective_user)
        events.append({"type": "tool_result", "tool": "view_cart", "summary": "ok"})
        items = cart.get("items") or []
        if items:
            _set_cart_item_quantity_db(int(user["id"]), items[-1]["dish_id"], qty)
            events.append({"type": "tool_call", "tool": "preview_order", "args": {}})
            preview = _call_tool("preview_order", {}, effective_user)
            events.append({"type": "tool_result", "tool": "preview_order", "summary": f"id {preview.get('confirmation_id', 'none')}"})
            if preview.get("error"):
                events.append({"type": "error", "text": preview["error"]})
                events.append({"type": "done"})
                return events
            session.pending_confirmation_id = preview.get("confirmation_id")
            session.pending_preview = preview
            events.append({"type": "cart_update", "data": preview})
            events.append({"type": "token", "text": _format_preview_summary(preview)})
            events.append({"type": "done"})
            return events

    wanted_tokens, excluded_phrases = _extract_dish_intents(msg)
    search_args = {"city": city, "open_only": True}
    events.append({"type": "tool_call", "tool": "search_restaurants", "args": search_args})
    restaurants = (_call_tool("search_restaurants", search_args, effective_user).get("restaurants") or [])[:15]
    events.append({"type": "tool_result", "tool": "search_restaurants", "summary": f"{len(restaurants)} restaurants"})

    best_dish: dict[str, Any] | None = None
    best_score: tuple[int, int] | None = None

    for r in restaurants:
        menu_args = {"restaurant_id": r["id"]}
        events.append({"type": "tool_call", "tool": "get_menu", "args": menu_args})
        dishes = (_call_tool("get_menu", menu_args, effective_user).get("dishes") or [])
        events.append({"type": "tool_result", "tool": "get_menu", "summary": f"{r['id']} · {len(dishes)} dishes"})
        for d in dishes:
            name_low = str(d.get("name") or "").lower()
            if any(ex in name_low for ex in excluded_phrases):
                continue
            ok, _, _ = check_dish_guardrails(effective_user, r, d)
            if not ok:
                continue
            hits = sum(1 for tok in wanted_tokens if tok in name_low)
            if wanted_tokens and hits == 0:
                continue
            score = (-hits, int(d.get("price") or 0))
            if best_score is None or score < best_score:
                best_score = score
                best_dish = d

    if not best_dish:
        wanted_label = " ".join(wanted_tokens) or "matching dish"
        events.append({
            "type": "token",
            "text": f"I couldn't find **{wanted_label}** in {city} (diet={diet}) without excluding {', '.join(excluded_phrases) or 'restrictions'}. Try another dish or city.",
        })
        events.append({"type": "done"})
        return events

    _clear_cart_db(int(user["id"]))
    add_args = {"dish_id": best_dish["id"], "quantity": 1}
    events.append({"type": "tool_call", "tool": "add_to_cart", "args": add_args})
    add_res = _call_tool("add_to_cart", add_args, effective_user)
    events.append({"type": "tool_result", "tool": "add_to_cart", "summary": f"{best_dish['id']} · ₹{add_res.get('total_amount', 0)}"})

    events.append({"type": "tool_call", "tool": "preview_order", "args": {}})
    preview = _call_tool("preview_order", {}, effective_user)
    events.append({"type": "tool_result", "tool": "preview_order", "summary": f"id {preview.get('confirmation_id', 'none')}"})
    if preview.get("error"):
        events.append({"type": "error", "text": preview["error"]})
        events.append({"type": "done"})
        return events

    session.pending_confirmation_id = preview.get("confirmation_id")
    session.pending_preview = preview
    events.append({"type": "cart_update", "data": preview})
    events.append({"type": "token", "text": _format_preview_summary(preview)})
    events.append({"type": "done"})
    return events


def run_genie_turn(
    message: str,
    user: dict[str, Any],
    parsed_constraints: dict[str, Any],
    session_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    msg = (message or "").strip()
    session = SESSION_STORE.get_or_create(
        user_id=int(user["id"]),
        session_id=session_id,
        default_city=user.get("city") or "Bengaluru",
    )

    if parsed_constraints.get("city"):
        session.city = parsed_constraints["city"]
    if parsed_constraints.get("diet"):
        session.diet = parsed_constraints["diet"]
    if parsed_constraints.get("allergens"):
        session.allergens = list(parsed_constraints["allergens"])
    if parsed_constraints.get("budget") is not None:
        session.budget = parsed_constraints["budget"]
    if parsed_constraints.get("max_eta_min") is not None:
        session.max_eta_min = parsed_constraints["max_eta_min"]
    if parsed_constraints.get("min_spice") is not None:
        session.min_spice = parsed_constraints["min_spice"]

    if session.pending_confirmation_id and _REJECT_RE.match(msg):
        session.pending_confirmation_id = None
        session.pending_preview = None
        yield {"type": "token", "text": "Cancelled the pending preview. Your cart is still intact."}
        yield {"type": "done"}
        return

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    primary_model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    models = [m for m in [primary_model, "gemini-2.5-flash-lite", "gemini-2.0-flash"] if m]
    models = list(dict.fromkeys(models))

    if not api_key:
        for evt in _fallback_turn(msg, user, session, parsed_constraints):
            yield evt
        return

    user_confirmed = bool(session.pending_confirmation_id and _CONFIRM_RE.match(msg))
    client = genai.Client(api_key=api_key)

    turn_contents = list(session.history[-12:])
    turn_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg)]))

    config = types.GenerateContentConfig(
        system_instruction=_build_system_instruction(user, session),
        tools=_gemini_tools(),
        temperature=0.3,
    )

    final_text = ""
    menu_calls = 0

    try:
        for _ in range(8):
            resp, used_model = _generate_with_models(
                client=client,
                models=models,
                contents=turn_contents,
                config=config,
            )

            candidate = resp.candidates[0] if resp.candidates else None
            parts = candidate.content.parts if (candidate and candidate.content and candidate.content.parts) else []
            fn_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]

            if not fn_calls:
                final_text = (resp.text or "").strip()
                if candidate and candidate.content:
                    turn_contents.append(candidate.content)
                break

            turn_contents.append(types.Content(role="model", parts=parts))
            response_parts: list[types.Part] = []

            for fc in fn_calls:
                tool_name = fc.name
                tool_args = dict(fc.args or {})

                if tool_name == "get_menu":
                    menu_calls += 1
                    if menu_calls > 12:
                        payload = {"error": "Menu scan cap reached; pick from already-loaded restaurants."}
                        response_parts.append(types.Part.from_function_response(name=tool_name, response=payload))
                        continue

                if tool_name == "place_order":
                    if not user_confirmed or not session.pending_confirmation_id:
                        payload = {
                            "blocked": True,
                            "error": "Explicit user confirmation ('yes') after preview_order is required before place_order.",
                        }
                        response_parts.append(types.Part.from_function_response(name=tool_name, response=payload))
                        continue
                    tool_args["confirmation_id"] = session.pending_confirmation_id

                yield {"type": "tool_call", "tool": tool_name, "args": tool_args}
                payload = _call_tool(tool_name, tool_args, user)
                if isinstance(payload, str):
                    payload = json.loads(payload)

                summary = "ok"
                if tool_name == "search_restaurants":
                    summary = f"{len(payload.get('restaurants') or [])} restaurants"
                elif tool_name == "get_menu":
                    summary = f"{tool_args.get('restaurant_id')} · {len(payload.get('dishes') or [])} dishes"
                elif tool_name == "add_to_cart":
                    summary = f"{tool_args.get('dish_id')} · ₹{payload.get('total_amount', 0)}"
                elif tool_name == "preview_order":
                    summary = f"id {payload.get('confirmation_id', 'none')}"
                    if payload.get("error"):
                        yield {"type": "error", "text": payload["error"]}
                    else:
                        session.pending_confirmation_id = payload.get("confirmation_id")
                        session.pending_preview = payload
                        yield {"type": "cart_update", "data": payload}
                elif tool_name == "place_order" and not payload.get("error"):
                    session.pending_confirmation_id = None
                    session.pending_preview = None
                    user_confirmed = False
                    yield {"type": "order_placed", "data": payload}

                yield {"type": "tool_result", "tool": tool_name, "summary": summary}
                response_parts.append(types.Part.from_function_response(name=tool_name, response=payload))

            turn_contents.append(types.Content(role="user", parts=response_parts))

    except Exception as exc:
        print("GENIE_ERR:", repr(exc), flush=True)
        if _is_transient_gemini_error(exc) or "404" in str(exc) or "NOT_FOUND" in str(exc):
            yield {"type": "status", "text": "Gemini unavailable; using local fallback..."}
            for evt in _fallback_turn(msg, user, session, parsed_constraints):
                yield evt
            return
        yield {"type": "error", "text": f"Genie error: {exc}"}
        yield {"type": "done"}
        return

    if not final_text and session.pending_preview:
        final_text = _format_preview_summary(session.pending_preview)
    elif not final_text:
        final_text = "Done."

    session.history = turn_contents[-12:]
    yield {"type": "token", "text": final_text}
    yield {"type": "done"}