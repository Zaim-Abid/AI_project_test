"""Database, object storage, and server-side cache integrations:
- Neon Postgres (DATABASE_URL / POSTGRES_URL): users & per-account file metadata/content
- Vercel Blob (BLOB_READ_WRITE_TOKEN): durable cloud object storage for user Verilog files
- Redis (STORAGE_REDIS_URL): server-side cache for sessions, workspaces, simulations, and elaborations
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

import httpx

_PG_INITIALIZED = False
_REDIS_CLIENT = None


def _get_pg_url() -> str:
    return (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "").strip()


def _get_redis_url() -> str:
    return (os.getenv("STORAGE_REDIS_URL") or os.getenv("REDIS_URL") or "").strip()


def _get_blob_token() -> str:
    return (os.getenv("BLOB_READ_WRITE_TOKEN") or "").strip()


# ---------------------------------------------------------------------------
# Redis Server-Side Cache
# ---------------------------------------------------------------------------

def get_redis():
    global _REDIS_CLIENT
    if _REDIS_CLIENT is not None:
        return _REDIS_CLIENT
    url = _get_redis_url()
    if not url:
        return None
    try:
        import redis
        _REDIS_CLIENT = redis.from_url(url, decode_responses=True, socket_connect_timeout=3, socket_timeout=3)
        return _REDIS_CLIENT
    except Exception:
        return None


def cache_get(key: str) -> Any | None:
    r = get_redis()
    if not r:
        return None
    try:
        raw = r.get(key)
        return json.loads(raw) if raw is not None else None
    except Exception:
        return None


def cache_set(key: str, value: Any, ttl_seconds: int = 300) -> None:
    r = get_redis()
    if not r:
        return
    try:
        r.setex(key, ttl_seconds, json.dumps(value))
    except Exception:
        pass


def cache_delete(key: str) -> None:
    r = get_redis()
    if not r:
        return
    try:
        r.delete(key)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Neon Postgres
# ---------------------------------------------------------------------------

def has_postgres() -> bool:
    return bool(_get_pg_url())


def get_pg_conn():
    url = _get_pg_url()
    if not url:
        return None
    import psycopg
    return psycopg.connect(url, connect_timeout=5)


def ensure_pg_schema() -> None:
    global _PG_INITIALIZED
    if _PG_INITIALIZED or not has_postgres():
        return
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    email TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    pw_hash TEXT NOT NULL,
                    created_at BIGINT NOT NULL
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_files (
                    user_email TEXT NOT NULL,
                    path TEXT NOT NULL,
                    content TEXT NOT NULL,
                    blob_url TEXT DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0,
                    updated_at BIGINT NOT NULL,
                    PRIMARY KEY (user_email, path)
                );
            """)
        conn.commit()
    _PG_INITIALIZED = True


# ---------------------------------------------------------------------------
# Vercel Blob Storage
# ---------------------------------------------------------------------------

def _blob_pathname(user_email: str, rel_path: str) -> str:
    email_hash = hashlib.sha256(user_email.lower().encode("utf-8")).hexdigest()[:16]
    cleaned = rel_path.strip().lstrip("/\\").replace("\\", "/")
    return f"users/{email_hash}/{cleaned}"


def blob_upload_file(user_email: str, rel_path: str, content: str) -> str:
    token = _get_blob_token()
    if not token:
        return ""
    pathname = _blob_pathname(user_email, rel_path)
    try:
        resp = httpx.put(
            "https://blob.vercel-storage.com/",
            params={"pathname": pathname},
            content=content.encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "x-api-version": "12",
                "x-vercel-blob-access": "private",
                "x-add-random-suffix": "0",
                "x-allow-overwrite": "1",
                "content-type": "text/plain; charset=utf-8",
            },
            timeout=8.0,
        )
        if resp.status_code in (200, 201):
            return resp.json().get("url", "")
    except Exception:
        pass
    return ""


def blob_delete_urls(urls: list[str]) -> None:
    token = _get_blob_token()
    clean_urls = [u for u in urls if u]
    if not token or not clean_urls:
        return
    try:
        httpx.post(
            "https://blob.vercel-storage.com/delete",
            json={"urls": clean_urls},
            headers={
                "Authorization": f"Bearer {token}",
                "x-api-version": "12",
            },
            timeout=8.0,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Storage Health Check
# ---------------------------------------------------------------------------

def storage_status() -> dict[str, bool]:
    pg_ok = False
    if has_postgres():
        try:
            ensure_pg_schema()
            pg_ok = True
        except Exception:
            pg_ok = False

    redis_ok = False
    r = get_redis()
    if r:
        try:
            redis_ok = bool(r.ping())
        except Exception:
            redis_ok = False

    blob_ok = bool(_get_blob_token())
    return {"neon_postgres": pg_ok, "redis": redis_ok, "vercel_blob": blob_ok}
