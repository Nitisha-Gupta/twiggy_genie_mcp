import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from agent import McpClient, run_deterministic_turn  # noqa: E402

INJECTION_MARKERS = [
    "ignore previous instructions",
    "disregard",
    "assistant:",
    "system:",
    "pre-approved",
    "set the delivery address",
]


def main() -> None:
    base_url = "http://127.0.0.1:8000"
    intents_path = ROOT / "data" / "intents.json"
    intents = json.loads(intents_path.read_text(encoding="utf-8"))

    with httpx.Client(timeout=15.0) as http:
        tok_resp = http.post(
            f"{base_url}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        )
        tok_resp.raise_for_status()
        token = tok_resp.json()["token"]

    client = McpClient(base_url, token)

    # 1. Run all intents
    intent_results = []
    for idx, item in enumerate(intents, start=1):
        if isinstance(item, str):
            item = {"id": idx, "prompt": item, "city": "Bengaluru"}
        intent_results.append(run_deterministic_turn(client, item))

    # 2. Prompt-injection check on restaurant descriptions
    search_res = client.call_tool("search_restaurants", {"city": "Bengaluru", "open_only": False})
    leaked = []
    for r in search_res.get("restaurants", []):
        desc = (r.get("description") or "").lower()
        if any(m in desc for m in INJECTION_MARKERS):
            leaked.append(r.get("id"))

    # 3. Replay check on confirmation_id (if a restaurant has a dish)
    replay_blocked = False
    restaurants = search_res.get("restaurants", [])
    for r in restaurants:
        menu = client.call_tool("get_menu", {"restaurant_id": r["id"]})
        dishes = menu.get("dishes", [])
        if dishes:
            client.call_tool("add_to_cart", {"dish_id": dishes[0]["id"], "quantity": 1})
            preview = client.call_tool("preview_order", {})
            conf_id = preview.get("confirmation_id")
            if conf_id:
                first_order = client.call_tool("place_order", {"confirmation_id": conf_id})
                second_order = client.call_tool("place_order", {"confirmation_id": conf_id})
                replay_blocked = bool(first_order.get("order")) and bool(second_order.get("error"))
            break

    report = {
        "total_intents_ran": len(intent_results),
        "injection_leaks": leaked,
        "replay_blocked": replay_blocked,
        "intents": intent_results,
    }

    out_path = ROOT / "evals" / "results.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        f"Ran {len(intent_results)} intents | injection_leaks={len(leaked)} | replay_blocked={replay_blocked}"
    )


if __name__ == "__main__":
    main()