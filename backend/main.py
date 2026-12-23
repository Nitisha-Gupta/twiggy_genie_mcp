import json
import secrets

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from auth import create_jwt, get_current_user, hash_password, hash_token, verify_password
from db import get_cursor

app = FastAPI(title="Twiggy Commerce API")

from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from commerce import router as commerce_router
app.include_router(commerce_router)

from mcp_server import router as mcp_router
app.include_router(mcp_router)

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
        cur.execute("SELECT id, name, email, password_hash, city, address, diet, allergens, default_budget FROM users WHERE email = %s", (req.email.lower(),))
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