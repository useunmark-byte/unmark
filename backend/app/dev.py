"""Local testing helpers. Only mounted when UNMARK_DEV=1. NEVER enable in production."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from . import credits
from .auth import release_guest_try, require_user
from .db import connect

router = APIRouter(prefix="/dev")


class PlanBody(BaseModel):
    plan: str


@router.post("/plan")
def set_plan(body: PlanBody, user: dict = Depends(require_user)) -> dict:
    if body.plan not in credits.PLANS:
        raise HTTPException(422, "Unknown plan.")
    credits.set_plan(user["id"], body.plan)
    return credits.status(user["id"])


@router.post("/reset")
def reset(request: Request) -> dict:
    """Clear this visitor's guest try, scan counts and (if logged in) usage, packs and credits."""
    from .apikeys import resolve_user
    release_guest_try(request)
    user = resolve_user(request)
    with connect() as con:
        con.execute("DELETE FROM scan_log WHERE who LIKE 'g:%'")
        if user:
            con.execute("DELETE FROM scan_log WHERE who = ?", (f"u:{user['id']}",))
    if user:
        credits.status(user["id"])
        with connect() as con:
            plan = con.execute("SELECT plan FROM balances WHERE user_id = ?", (user["id"],)).fetchone()[0]
            con.execute("UPDATE balances SET free_img = 0, free_vid = 0, pack_credits = 0 WHERE user_id = ?",
                        (user["id"],))
        credits.set_plan(user["id"], plan)
    return {"ok": True}
