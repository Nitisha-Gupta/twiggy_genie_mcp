import json
import os
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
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


def _openai_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": _clean_schema(t.get("inputSchema") or {"type": "object", "properties": {}}),
            },
        }
        for t in TOOLS
    ]


def _parse_tool_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except Exception:
            return {"raw": raw}
    return {}


def _clear_cart_db(user_id: int) -> None:
    with get_cursor() as cur:
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if not row:
            return
        cart_id = row["id"] if isinstance(row, dict) else row[0]
        cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart_id,))
        cur.execute("UPDATE carts SET restaurant_id = NULL, updated_at = NOW() WHERE id = %s", (cart_id,))


def _set_cart_item_quantity_db(user_id: int, dish_id: str, quantity: int) -> None:
    with get_cursor() as cur:
        cur.execute("SELECT id FROM carts WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if not row:
            return
        cart_id = row["id"] if isinstance(row, dict) else row[0]
        cur.execute(
            "UPDATE cart_items SET quantity = %s WHERE cart_id = %s AND dish_id = %s",
            (quantity, cart_id, dish_id),
        )


def _extract_dish_intents(msg: str) -> tuple[list[str], list[str]]:
    low = msg.lower()
    excluded: list[str] = []
    for m in re.finditer(r"\b(?:not|no|without|skip|remove|drop)\s+([a-z][a-z\s]{1,28})", low):
        phrase = re.split(r"\b(?:but|and|instead|only|under|in)\b", m.group(1))[0].strip()
        if phrase:
            excluded.append(phrase)
    cleaned = re.sub(r"\b(?:not|no|without|skip|remove|drop)\s+[a-z\s]+", " ", low)
    tokens = [t for t in re.findall(r"[a-z]{3,}", cleaned) if t not in _STOPWORDS]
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
        "1. Use tools for ordering, menus, carts, and orders; answer general questions directly.\n"
        "2. Never call place_order unless the user explicitly confirms ('yes', 'confirm', 'place order').\n"
        "3. Always end cart/order edits with preview_order."
    )


def _openai_compat_chat(
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body = json.dumps({
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": 0.3,
    }).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        **(extra_headers or {}),
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"{exc.code} {exc.reason}: {detail}") from exc


def _run_openai_compat_loop(
    url: str,
    api_key: str,
    model: str,
    msg: str,
    user: dict[str, Any],
    session: GenieSession,
    user_confirmed: bool,
    extra_headers: dict[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_instruction(user, session)},
        {"role": "user", "content": msg},
    ]
    tools = _openai_tools()
    final_text = ""

    for _ in range(8):
        data = _openai_compat_chat(url, api_key, model, messages, tools, extra_headers)
        choice = (data.get("choices") or [{}])[0]
        assistant_msg = choice.get("message") or {}
        tool_calls = assistant_msg.get("tool_calls") or []

        if not tool_calls:
            final_text = (assistant_msg.get("content") or "").strip()
            break

        messages.append({
            "role": "assistant",
            "content": assistant_msg.get("content"),
            "tool_calls": tool_calls,
        })

        for tc in tool_calls:
            fn = tc.get("function") or {}
            tool_name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            try:
                tool_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                tool_args = {}

            if tool_name == "place_order":
                if not user_confirmed or not session.pending_confirmation_id:
                    payload = {"blocked": True, "error": "Explicit confirmation required before place_order."}
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": json.dumps(payload)})
                    continue
                tool_args["confirmation_id"] = session.pending_confirmation_id

            yield {"type": "tool_call", "tool": tool_name, "args": tool_args}
            payload = _parse_tool_payload(_call_tool(tool_name, tool_args, user))

            summary = "ok"
            if tool_name == "search_restaurants":
                summary = f"{len(payload.get('restaurants') or [])} restaurants"
            elif tool_name == "get_menu":
                summary = f"{tool_args.get('restaurant_id')} · {len(payload.get('dishes') or [])} dishes"
            elif tool_name == "add_to_cart":
                summary = f"{tool_args.get('dish_id')} · ₹{payload.get('total_amount', 0)}"
            elif tool_name == "view_cart" and not payload.get("error"):
                yield {"type": "cart_update", "data": payload}
            elif tool_name == "preview_order":
                summary = f"id {payload.get('confirmation_id', 'none')}"
                if payload.get("error"):
                    yield {"type": "error", "text": payload["error"]}
                else:
                    session.pending_confirmation_id = payload.get("confirmation_id")
                    session.pending_preview = payload
                    yield {"type": "cart_update", "data": payload}
            elif tool_name == "place_order" and not payload.get("error") and not payload.get("blocked"):
                session.pending_confirmation_id = None
                session.pending_preview = None
                user_confirmed = False
                order_obj = payload.get("order") if isinstance(payload.get("order"), dict) else payload
                yield {"type": "order_placed", "data": {"order": order_obj, **payload}}

            yield {"type": "tool_result", "tool": tool_name, "summary": summary}
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": json.dumps(payload)})

    if not final_text and session.pending_preview:
        final_text = _format_preview_summary(session.pending_preview)
    elif not final_text:
        final_text = "Done."

    yield {"type": "token", "text": final_text}
    yield {"type": "done"}


def _fallback_turn(
    msg: str,
    user: dict[str, Any],
    session: GenieSession,
    parsed_constraints: dict[str, Any],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    city = session.city or parsed_constraints.get("city") or user.get("city") or "Bengaluru"
    diet = (session.diet or parsed_constraints.get("diet") or user.get("diet") or "veg").lower()
    effective_user = {**user, "diet": diet}

    if session.pending_confirmation_id and _CONFIRM_RE.match(msg):
        args = {"confirmation_id": session.pending_confirmation_id}
        events.append({"type": "tool_call", "tool": "place_order", "args": args})
        res = _parse_tool_payload(_call_tool("place_order", args, effective_user))
        if res.get("error") or res.get("blocked"):
            events.append({"type": "error", "text": res.get("message") or res.get("error") or "Order blocked."})
            events.append({"type": "done"})
            return events
        session.pending_confirmation_id = None
        session.pending_preview = None
        events.append({"type": "order_placed", "data": res})
        order = res.get("order") or res
        events.append({"type": "token", "text": f"Order **#{order.get('id')}** is **PLACED** for **₹{order.get('total_amount')}**."})
        events.append({"type": "done"})
        return events

    qty_match = re.search(r"\bmake\s+it\s+(\d+|one|two|three|four|five)\b", msg, re.I)
    if qty_match:
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
        raw_q = qty_match.group(1).lower()
        qty = int(raw_q) if raw_q.isdigit() else words[raw_q]
        cart = _parse_tool_payload(_call_tool("view_cart", {}, effective_user))
        items = cart.get("items") or []
        if items:
            last_id = items[-1].get("dish_id") or items[-1].get("id")
            if last_id:
                _set_cart_item_quantity_db(int(user["id"]), str(last_id), qty)
            preview = _parse_tool_payload(_call_tool("preview_order", {}, effective_user))
            session.pending_confirmation_id = preview.get("confirmation_id")
            session.pending_preview = preview
            events.append({"type": "cart_update", "data": preview})
            events.append({"type": "token", "text": _format_preview_summary(preview)})
            events.append({"type": "done"})
            return events

    wanted_tokens, excluded_phrases = _extract_dish_intents(msg)
    search_args = {"city": city, "open_only": True}
    events.append({"type": "tool_call", "tool": "search_restaurants", "args": search_args})
    restaurants = (_parse_tool_payload(_call_tool("search_restaurants", search_args, effective_user)).get("restaurants") or [])[:5]
    events.append({"type": "tool_result", "tool": "search_restaurants", "summary": f"{len(restaurants)} restaurants"})

    best_dish = None
    best_score = None
    for r in restaurants:
        rid = r.get("id")
        if not rid:
            continue
        menu_args = {"restaurant_id": rid}
        events.append({"type": "tool_call", "tool": "get_menu", "args": menu_args})
        try:
            dishes = _parse_tool_payload(_call_tool("get_menu", menu_args, effective_user)).get("dishes") or []
        except Exception:
            events.append({"type": "tool_result", "tool": "get_menu", "summary": f"{rid} · err"})
            continue
        events.append({"type": "tool_result", "tool": "get_menu", "summary": f"{rid} · {len(dishes)} dishes"})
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
        events.append({"type": "token", "text": f"Couldn't find a matching dish in {city} for '{msg}'."})
        events.append({"type": "done"})
        return events

    _clear_cart_db(int(user["id"]))
    add_res = _parse_tool_payload(_call_tool("add_to_cart", {"dish_id": best_dish["id"], "quantity": 1}, effective_user))
    if add_res.get("error") or add_res.get("blocked"):
        events.append({"type": "error", "text": add_res.get("error") or "Failed to add item."})
        events.append({"type": "done"})
        return events

    preview = _parse_tool_payload(_call_tool("preview_order", {}, effective_user))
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
    for k in ("city", "diet", "allergens", "budget", "max_eta_min", "min_spice"):
        if parsed_constraints.get(k) is not None:
            setattr(session, k, parsed_constraints[k])

    if session.pending_confirmation_id and _REJECT_RE.match(msg):
        session.pending_confirmation_id = None
        session.pending_preview = None
        yield {"type": "token", "text": "Cancelled the pending preview. Your cart is still intact."}
        yield {"type": "done"}
        return

    user_confirmed = bool(session.pending_confirmation_id and _CONFIRM_RE.match(msg))

    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if openrouter_key:
        model = os.environ.get("LLM_MODEL", "openrouter/free").strip()
        try:
            yield from _run_openai_compat_loop(
                url="https://openrouter.ai/api/v1/chat/completions",
                api_key=openrouter_key,
                model=model,
                msg=msg,
                user=user,
                session=session,
                user_confirmed=user_confirmed,
                extra_headers={"HTTP-Referer": "http://localhost:3000", "X-Title": "Twiggy Genie"},
            )
            return
        except Exception as exc:
            print("OPENROUTER_ERR:", repr(exc), flush=True)
            yield {"type": "status", "text": "OpenRouter busy; trying next provider..."}

    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        model = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
        try:
            yield from _run_openai_compat_loop(
                url="https://api.groq.com/openai/v1/chat/completions",
                api_key=groq_key,
                model=model,
                msg=msg,
                user=user,
                session=session,
                user_confirmed=user_confirmed,
            )
            return
        except Exception as exc:
            print("GROQ_ERR:", repr(exc), flush=True)
            yield {"type": "status", "text": "Groq busy; trying Gemini/fallback..."}

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
        client = genai.Client(api_key=gemini_key)
        turn_contents = list(session.history[-12:])
        turn_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg)]))
        config = types.GenerateContentConfig(
            system_instruction=_build_system_instruction(user, session),
            tools=_gemini_tools(),
            temperature=0.3,
        )
        final_text = ""
        try:
            for _ in range(8):
                resp = client.models.generate_content(model=model_name, contents=turn_contents, config=config)
                cand = resp.candidates[0] if resp.candidates else None
                parts = cand.content.parts if (cand and cand.content and cand.content.parts) else []
                fn_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
                if not fn_calls:
                    final_text = (resp.text or "").strip()
                    if cand and cand.content:
                        turn_contents.append(cand.content)
                    break
                turn_contents.append(types.Content(role="model", parts=parts))
                resp_parts: list[types.Part] = []
                for fc in fn_calls:
                    t_name = fc.name
                    t_args = dict(fc.args or {})
                    if t_name == "place_order":
                        if not user_confirmed or not session.pending_confirmation_id:
                            resp_parts.append(types.Part.from_function_response(name=t_name, response={"blocked": True, "error": "Confirmation required."}))
                            continue
                        t_args["confirmation_id"] = session.pending_confirmation_id
                    yield {"type": "tool_call", "tool": t_name, "args": t_args}
                    payload = _parse_tool_payload(_call_tool(t_name, t_args, user))
                    if t_name == "view_cart" and not payload.get("error"):
                        yield {"type": "cart_update", "data": payload}
                    elif t_name == "preview_order" and not payload.get("error"):
                        session.pending_confirmation_id = payload.get("confirmation_id")
                        session.pending_preview = payload
                        yield {"type": "cart_update", "data": payload}
                    elif t_name == "place_order" and not payload.get("error") and not payload.get("blocked"):
                        session.pending_confirmation_id = None
                        session.pending_preview = None
                        user_confirmed = False
                        order_obj = payload.get("order") if isinstance(payload.get("order"), dict) else payload
                        yield {"type": "order_placed", "data": {"order": order_obj, **payload}}
                    yield {"type": "tool_result", "tool": t_name, "summary": "ok"}
                    resp_parts.append(types.Part.from_function_response(name=t_name, response=payload))
                turn_contents.append(types.Content(role="user", parts=resp_parts))
            session.history = turn_contents[-12:]
            yield {"type": "token", "text": final_text or "Done."}
            yield {"type": "done"}
            return
        except Exception as exc:
            print("GENIE_ERR:", repr(exc), flush=True)
            yield {"type": "status", "text": "Gemini unavailable; using local fallback..."}

    try:
        for evt in _fallback_turn(msg, user, session, parsed_constraints):
            yield evt
    except Exception as fb_exc:
        print("FALLBACK_ERR:", repr(fb_exc), flush=True)
        traceback.print_exc()
        yield {"type": "error", "text": f"Fallback error: {fb_exc}"}
        yield {"type": "done"}