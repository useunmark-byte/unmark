"""Developer API keys: create (shown once), list, revoke, and Bearer authentication."""
from __future__ import annotations

import hashlib
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import credits, ratelimit
from .auth import current_user, require_user
from .db import connect

router = APIRouter()

KEY_PREFIX = "um_live_"
MAX_ACTIVE_KEYS = 5
API_PLANS = {"studio"}          # plans that include API access (matches the pricing page)
KEY_LIMIT = (60, 60)            # 60 requests per minute per key


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class NewKey(BaseModel):
    name: str = Field(default="My key", min_length=1, max_length=60)


@router.post("/v1/keys", status_code=201)
def create_key(body: NewKey, user: dict = Depends(require_user)) -> dict:
    if credits.status(user["id"])["plan"] not in API_PLANS:
        raise HTTPException(403, "API access is included in the Studio plan.")
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    with connect() as con:
        active = con.execute("SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND revoked_at IS NULL",
                             (user["id"],)).fetchone()[0]
        if active >= MAX_ACTIVE_KEYS:
            raise HTTPException(409, f"You can have at most {MAX_ACTIVE_KEYS} active keys. Revoke one first.")
        cur = con.execute(
            "INSERT INTO api_keys (user_id, name, prefix, key_hash) VALUES (?, ?, ?, ?)",
            (user["id"], body.name.strip(), key[:12], _hash(key)))
    # The full key is returned this once and never stored.
    return {"id": cur.lastrowid, "name": body.name.strip(), "key": key,
            "note": "Copy this key now. It will not be shown again."}


@router.get("/v1/keys")
def list_keys(user: dict = Depends(require_user)) -> list[dict]:
    with connect() as con:
        rows = con.execute(
            "SELECT id, name, prefix, created_at, last_used_at, revoked_at FROM api_keys "
            "WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
    return [dict(r) for r in rows]


@router.delete("/v1/keys/{key_id}")
def revoke_key(key_id: int, user: dict = Depends(require_user)) -> dict:
    with connect() as con:
        cur = con.execute(
            "UPDATE api_keys SET revoked_at = datetime('now') WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (key_id, user["id"]))
    if cur.rowcount != 1:
        raise HTTPException(404, "Key not found.")
    return {"ok": True}


def resolve_user(request: Request) -> dict | None:
    """Who is calling? A Bearer API key wins; otherwise the login cookie; otherwise a guest (None).

    A bad or revoked key is a hard 401, never a silent fall-back to guest.
    """
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        key = header[7:].strip()
        with connect() as con:
            row = con.execute(
                "SELECT k.id AS key_id, u.id, u.email, u.name FROM api_keys k JOIN users u ON u.id = k.user_id "
                "WHERE k.key_hash = ? AND k.revoked_at IS NULL", (_hash(key),)).fetchone()
            if row is None:
                raise HTTPException(401, "Invalid or revoked API key.", headers={"WWW-Authenticate": "Bearer"})
            ratelimit.check(f"key:{row['key_id']}", *KEY_LIMIT)
            con.execute("UPDATE api_keys SET last_used_at = datetime('now') WHERE id = ?", (row["key_id"],))
        return {"id": row["id"], "email": row["email"], "name": row["name"], "via_key": True}
    return current_user(request)
