"""Accounts: email + password sign-up, login, logout, session cookies, guest tracking."""
from __future__ import annotations

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field

from . import ratelimit
from .db import connect

router = APIRouter()
ph = PasswordHasher()

SESSION_COOKIE = "unmark_session"
GUEST_COOKIE = "unmark_guest"
SESSION_DAYS = 30
SECURE_COOKIES = False  # set True when served over HTTPS (production)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class SignupBody(Credentials):
    name: str = Field(default="", max_length=80)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _set_session(response: Response, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    with connect() as con:
        con.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, datetime('now', ?))",
            (_hash_token(token), user_id, f"+{SESSION_DAYS} days"),
        )
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400,
        httponly=True, samesite="lax", secure=SECURE_COOKIES, path="/",
    )


def current_user(request: Request) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    with connect() as con:
        row = con.execute(
            "SELECT u.id, u.email, u.name FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > datetime('now')",
            (_hash_token(token),),
        ).fetchone()
    return dict(row) if row else None


def require_user(user: dict | None = Depends(current_user)) -> dict:
    if user is None:
        raise HTTPException(401, "Please log in.")
    return user


@router.post("/auth/signup", status_code=201)
def signup(body: SignupBody, request: Request, response: Response) -> dict:
    ratelimit.check(f"signup:{ratelimit.client_ip(request)}", 10, 3600)
    email = body.email.lower()
    with connect() as con:
        if con.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(409, "An account with this email already exists.")
        cur = con.execute(
            "INSERT INTO users (email, password_hash, name) VALUES (?, ?, ?)",
            (email, ph.hash(body.password), body.name.strip()),
        )
        user_id = cur.lastrowid
    _set_session(response, user_id)
    return {"id": user_id, "email": email, "name": body.name.strip()}


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response) -> dict:
    email = body.email.lower()
    ratelimit.check(f"login-ip:{ratelimit.client_ip(request)}", 30, 600)
    ratelimit.check(f"login-email:{email}", 8, 600)
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    # same message for unknown email and wrong password
    bad = HTTPException(401, "Wrong email or password.")
    if row is None:
        ph.hash(body.password)  # keep timing similar
        raise bad
    try:
        ph.verify(row["password_hash"], body.password)
    except VerifyMismatchError:
        raise bad from None
    _set_session(response, row["id"])
    return {"id": row["id"], "email": row["email"], "name": row["name"]}


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with connect() as con:
            con.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(require_user)) -> dict:
    return user


# --- Guests: one free try without an account -------------------------------

def _guest_hash(request: Request) -> str:
    """Stable id from the guest cookie plus client IP, so clearing cookies alone isn't enough."""
    gid = request.cookies.get(GUEST_COOKIE, "")
    ip = ratelimit.client_ip(request)
    return hashlib.sha256(f"{gid}|{ip}".encode()).hexdigest()


@router.get("/guest/status")
def guest_status(request: Request, response: Response) -> dict:
    if GUEST_COOKIE not in request.cookies:
        gid = secrets.token_urlsafe(16)
        response.set_cookie(GUEST_COOKIE, gid, max_age=365 * 86400, httponly=True,
                            samesite="lax", secure=SECURE_COOKIES, path="/")
        request.cookies[GUEST_COOKIE] = gid  # visible to _guest_hash in this request
    with connect() as con:
        used = con.execute("SELECT 1 FROM guests WHERE guest_hash = ?", (_guest_hash(request),)).fetchone()
    return {"free_try_available": used is None}


def consume_guest_try(request: Request) -> bool:
    """Mark the guest's one free try as used. Returns False if it was already used."""
    with connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO guests (guest_hash) VALUES (?)", (_guest_hash(request),))
        return cur.rowcount == 1


def release_guest_try(request: Request) -> None:
    """Give the guest their free try back (used when processing failed)."""
    with connect() as con:
        con.execute("DELETE FROM guests WHERE guest_hash = ?", (_guest_hash(request),))
