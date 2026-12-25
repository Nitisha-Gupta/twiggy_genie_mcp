import json
import os
import sys
import urllib.error
import urllib.request

API_BASE = os.environ.get("TWIGGY_API_BASE", "http://127.0.0.1:8000").rstrip("/")
BEARER_TOKEN = os.environ.get("TWIGGY_BEARER_TOKEN", "").strip()


def _post_mcp(payload: dict) -> tuple[int, str]:
    headers = {"Content-Type": "application/json"}
    if BEARER_TOKEN:
        headers["Authorization"] = f"Bearer {BEARER_TOKEN}"
    req = urllib.request.Request(
        f"{API_BASE}/mcp",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue

        msg_id = msg.get("id")
        method = msg.get("method", "")

        # Notifications have no id and expect no stdout frame.
        if msg_id is None or method.startswith("notifications/"):
            _post_mcp(msg)
            continue

        status, body = _post_mcp(msg)
        if status >= 400:
            err_resp = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": f"HTTP {status}: {body}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue

        if body:
            sys.stdout.write(body.strip() + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()