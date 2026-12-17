"""Email + password authentication backed by Neon Postgres + Redis session cache.

Falls back to local JSON file storage if DATABASE_URL is not configured.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

from backend.storage import (
    cache_delete,
    cache_get,
    cache_set,
    ensure_pg_schema,
    get_pg_conn,
    has_postgres,
)

_DEFAULT_USERS_FILE = Path(__file__).resolve().parent.parent / ".users.json"
USERS_FILE = (
    Path(tempfile.gettempdir()) / "verilog_copilot_users.json"
    if os.getenv("VERCEL")
    else _DEFAULT_USERS_FILE
)

SESSION_COOKIE = "vp_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _get_secret() -> bytes:
    secret = (
        os.getenv("AUTH_SECRET")
        or os.getenv("GEMINI_API_KEY")
        or "verilog-copilot-local-auth-secret"
    )
    return secret.encode("utf-8")


def _load_local_users() -> dict[str, dict[str, Any]]:
    if not USERS_FILE.exists():
        return {}
    try:
        data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_local_users(users: dict[str, dict[str, Any]]) -> None:
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps(users, indent=2), encoding="utf-8")


def _hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return s, dk.hex()


def _verify_password(password: str, salt: str, expected_hex: str) -> bool:
    _, actual_hex = _hash_password(password, salt)
    return hmac.compare_digest(actual_hex, expected_hex)


def _session_cache_key(token: str) -> str:
    return f"vp:sess:{hashlib.sha256(token.encode('utf-8')).hexdigest()[:32]}"


def create_session_token(email: str, name: str) -> str:
    payload = {
        "email": email,
        "name": name,
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    token = f"{b64}.{sig}"
    cache_set(_session_cache_key(token), {"email": email, "name": name}, ttl_seconds=SESSION_TTL_SECONDS)
    return token


def verify_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    cached = cache_get(_session_cache_key(token))
    if cached and isinstance(cached, dict) and cached.get("email"):
        return cached
    try:
        b64, sig = token.split(".", 1)
        expected_sig = hmac.new(_get_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            return None
        user = {"email": payload["email"], "name": payload.get("name", payload["email"])}
        cache_set(_session_cache_key(token), user, ttl_seconds=SESSION_TTL_SECONDS)
        return user
    except Exception:
        return None


def invalidate_session_token(token: str | None) -> None:
    if token:
        cache_delete(_session_cache_key(token))


def register_user(email: str, password: str, name: str = "") -> dict[str, Any]:
    clean_email = email.strip().lower()
    if not EMAIL_RE.match(clean_email):
        raise ValueError("Please enter a valid email address.")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    clean_name = name.strip() or clean_email.split("@")[0]

    salt, pw_hash = _hash_password(password)
    now = int(time.time())

    if has_postgres():
        ensure_pg_schema()
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM users WHERE email = %s", (clean_email,))
                if cur.fetchone():
                    raise ValueError("An account with this email already exists.")
                cur.execute(
                    "INSERT INTO users (email, name, salt, pw_hash, created_at) VALUES (%s, %s, %s, %s, %s)",
                    (clean_email, clean_name, salt, pw_hash, now),
                )
            conn.commit()
        return {"email": clean_email, "name": clean_name}

    users = _load_local_users()
    if clean_email in users:
        raise ValueError("An account with this email already exists.")
    users[clean_email] = {
        "email": clean_email,
        "name": clean_name,
        "salt": salt,
        "pw_hash": pw_hash,
        "created_at": now,
    }
    _save_local_users(users)
    return {"email": clean_email, "name": clean_name}


def authenticate_user(email: str, password: str) -> dict[str, Any]:
    clean_email = email.strip().lower()
    if not EMAIL_RE.match(clean_email):
        raise ValueError("Please enter a valid email address.")

    if has_postgres():
        ensure_pg_schema()
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT email, name, salt, pw_hash FROM users WHERE email = %s", (clean_email,))
                row = cur.fetchone()
        if not row or not _verify_password(password, row[2], row[3]):
            raise ValueError("Invalid email or password.")
        return {"email": row[0], "name": row[1]}

    users = _load_local_users()
    user = users.get(clean_email)
    if not user or not _verify_password(password, user["salt"], user["pw_hash"]):
        raise ValueError("Invalid email or password.")
    return {"email": user["email"], "name": user.get("name", clean_email)}
