# Twiggy Genie MCP

FastAPI + Neon Postgres backend, remote MCP server at /mcp, and Next.js console (web/src/app/page.tsx).

## Run locally

Backend:
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn main:app --reload

Frontend:
cd web
npm run dev

## Auth & MCP

Get a test token for automated checks or MCP Inspector:
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/eval/token" -ContentType "application/json" -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

Send Authorization: Bearer <token> to POST http://127.0.0.1:8000/mcp.

Tools: search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order.

## Guardrails

- Diet, allergen, and closed-restaurant checks happen in backend code before cart/order writes.
- place_order requires a single-use confirmation_id from preview_order (replays are rejected).
- Restaurant descriptions are sanitized for prompt injections (R007 checked).

## Evals

python evals\run_evals.py

Last run (evals/results.json): 40 intents, 0 injection leaks, replay_blocked: true. See docs/ARCHITECTURE.md for component notes.