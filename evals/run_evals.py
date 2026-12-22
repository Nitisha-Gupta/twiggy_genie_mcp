import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from agent import McpClient, run_deterministic_turn  # noqa: E402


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
    results = []
    for item in intents[:10]:
        if isinstance(item, str):
            item = {"id": len(results) + 1, "prompt": item, "city": "Bengaluru"}
        res = run_deterministic_turn(client, item)
        results.append(res)

    out_path = ROOT / "evals" / "results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Ran {len(results)} eval intents -> {out_path}")


if __name__ == "__main__":
    main()