"""Credits and free-tier limits.

Rules (see project notes):
- Free plan: 3 images and 1 video (up to 30 s) per month, counted as allowances, not credits.
- Paid plans: monthly credits that RESET each month; bought packs never reset (12-month expiry later).
- Guests: one free try, no account.
- Charge before work, refund if the work fails.

The monthly reset is a calendar month (UTC) for now. When Paddle is connected, its webhook
will call set_plan() and the reset will follow the subscription renewal date.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request

from .auth import _guest_hash, consume_guest_try, release_guest_try, require_user
from .db import connect

PLANS = {
    "free": {"credits": 0},
    "starter": {"credits": 300},
    "pro": {"credits": 800},
    "studio": {"credits": 2000},
}
FREE_ALLOWANCE = {"img": ("free_img", 3), "vid": ("free_vid", 1)}
FREE_VIDEO_SECONDS = 30

# Credit cost per operation (matches the site's pricing table).
COSTS = {"visible": 1, "metadata": 1, "video_metadata": 2, "audio_metadata": 1, "text_clean": 1}

# Longest clip per plan (seconds), as on the pricing page.
VIDEO_MAX_SECONDS = {"guest": 30, "free": FREE_VIDEO_SECONDS, "starter": 60, "pro": 180, "studio": 600}


def video_visible_cost(seconds: float) -> int:
    """Remove Video Watermark: 1 credit per started 2 seconds, minimum 1."""
    import math
    return max(1, math.ceil(seconds / 2))

router = APIRouter()


def _period() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _ensure(con, user_id: int):
    """Return the user's balance row, creating it or rolling it into the new month."""
    now = _period()
    row = con.execute("SELECT * FROM balances WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        con.execute("INSERT INTO balances (user_id, period) VALUES (?, ?)", (user_id, now))
    elif row["period"] != now:
        con.execute(
            "UPDATE balances SET plan_credits = ?, free_img = 0, free_vid = 0, period = ? WHERE user_id = ?",
            (PLANS[row["plan"]]["credits"], now, user_id),
        )
    return con.execute("SELECT * FROM balances WHERE user_id = ?", (user_id,)).fetchone()


def set_plan(user_id: int, plan: str) -> None:
    """Switch plan and give that plan's monthly credits (called by the payment webhook later)."""
    if plan not in PLANS:
        raise ValueError(plan)
    with connect() as con:
        _ensure(con, user_id)
        con.execute(
            "UPDATE balances SET plan = ?, plan_credits = ?, free_img = 0, free_vid = 0 WHERE user_id = ?",
            (plan, PLANS[plan]["credits"], user_id),
        )
        con.execute("INSERT INTO credit_log (user_id, delta, reason) VALUES (?, ?, ?)",
                    (user_id, PLANS[plan]["credits"], f"plan:{plan}"))


def add_pack(user_id: int, credits: int) -> None:
    with connect() as con:
        _ensure(con, user_id)
        con.execute("UPDATE balances SET pack_credits = pack_credits + ? WHERE user_id = ?", (credits, user_id))
        con.execute("INSERT INTO credit_log (user_id, delta, reason) VALUES (?, ?, 'pack')", (user_id, credits))


def _next_reset() -> str:
    n = datetime.now(timezone.utc)
    y, m = (n.year + 1, 1) if n.month == 12 else (n.year, n.month + 1)
    return f"{y:04d}-{m:02d}-01"


def status(user_id: int) -> dict:
    with connect() as con:
        b = _ensure(con, user_id)
    free = b["plan"] == "free"
    return {
        "plan": b["plan"],
        "plan_credits": b["plan_credits"],
        "pack_credits": b["pack_credits"],
        "credits_total": b["plan_credits"] + b["pack_credits"],
        "free_images_left": max(FREE_ALLOWANCE["img"][1] - b["free_img"], 0) if free else None,
        "free_videos_left": max(FREE_ALLOWANCE["vid"][1] - b["free_vid"], 0) if free else None,
        "free_video_max_seconds": FREE_VIDEO_SECONDS if free else None,
        "resets_on": _next_reset(),
    }


@dataclass
class Charge:
    user_id: int | None = None
    free_col: str | None = None
    from_plan: int = 0
    from_pack: int = 0
    guest_request: Request | None = None
    spent: int = 0

    def refund(self) -> None:
        if self.guest_request is not None:
            release_guest_try(self.guest_request)
            return
        with connect() as con:
            if self.free_col:
                con.execute(f"UPDATE balances SET {self.free_col} = MAX({self.free_col} - 1, 0) WHERE user_id = ?",
                            (self.user_id,))
            else:
                con.execute(
                    "UPDATE balances SET plan_credits = plan_credits + ?, pack_credits = pack_credits + ? "
                    "WHERE user_id = ?", (self.from_plan, self.from_pack, self.user_id))
                con.execute("INSERT INTO credit_log (user_id, delta, reason) VALUES (?, ?, 'refund')",
                            (self.user_id, self.spent))


def _payment_required(msg: str) -> HTTPException:
    return HTTPException(402, msg)


def charge_guest(request: Request) -> Charge:
    if not consume_guest_try(request):
        raise _payment_required("Your free try is used. Create a free account to continue.")
    return Charge(guest_request=request)


def charge_user(user_id: int, kind: str, cost: int) -> Charge:
    """Spend the free allowance first (free plan), then credits. Atomic per statement."""
    with connect() as con:
        b = _ensure(con, user_id)
        if b["plan"] == "free" and kind in FREE_ALLOWANCE:
            col, limit = FREE_ALLOWANCE[kind]
            cur = con.execute(f"UPDATE balances SET {col} = {col} + 1 WHERE user_id = ? AND {col} < ?",
                              (user_id, limit))
            if cur.rowcount == 1:
                return Charge(user_id=user_id, free_col=col)
        from_plan = min(b["plan_credits"], cost)
        from_pack = cost - from_plan
        cur = con.execute(
            "UPDATE balances SET plan_credits = plan_credits - ?, pack_credits = pack_credits - ? "
            "WHERE user_id = ? AND plan_credits >= ? AND pack_credits >= ?",
            (from_plan, from_pack, user_id, from_plan, from_pack))
        if cur.rowcount != 1:
            if b["plan"] != "free":
                msg = "Not enough credits. Buy a pack or upgrade your plan."
            elif kind in FREE_ALLOWANCE:
                msg = "You have used this month's free limit. Upgrade or buy credits to continue."
            else:
                msg = "This tool isn't in the free plan. Upgrade or buy a credit pack to use it."
            raise _payment_required(msg)
        con.execute("INSERT INTO credit_log (user_id, delta, reason) VALUES (?, ?, ?)",
                    (user_id, -cost, f"use:{kind}"))
        return Charge(user_id=user_id, from_plan=from_plan, from_pack=from_pack, spent=cost)


@router.get("/v1/credits")
def credits(user: dict = Depends(require_user)) -> dict:
    return status(user["id"])


SCAN_LIMITS = {"guest": 3, "free": 10}  # scans per UTC day; paid plans and API keys are not limited


def use_scan(request: Request, user: dict | None) -> None:
    """Count one scan against the daily allowance, or raise."""
    if user is None:
        who, limit, plan = f"g:{_guest_hash(request)}", SCAN_LIMITS["guest"], "guest"
    elif user.get("via_key"):
        return
    else:
        plan = status(user["id"])["plan"]
        if plan != "free":
            return
        who, limit = f"u:{user['id']}", SCAN_LIMITS["free"]
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with connect() as con:
        con.execute("INSERT OR IGNORE INTO scan_log (who, day, n) VALUES (?, ?, 0)", (who, day))
        cur = con.execute("UPDATE scan_log SET n = n + 1 WHERE who = ? AND day = ? AND n < ?", (who, day, limit))
    if cur.rowcount != 1:
        if plan == "guest":
            raise HTTPException(402, f"You have used today's {limit} free scans. Create a free account for more.")
        raise HTTPException(429, f"You have used today's {limit} scans. They reset tomorrow.")
