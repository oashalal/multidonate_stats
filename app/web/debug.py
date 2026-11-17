from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.core.config import ROOT_DIR, settings

log = logging.getLogger("web.debug")
router = APIRouter()
SESSION_COOKIE = "md_debug_session"
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 15 * 60


class LoginPayload(BaseModel):
    password: str = Field(min_length=1, max_length=512)


class ArenaScanCursorPayload(BaseModel):
    fight_id: int = Field(ge=1, le=2_147_483_647)


class DebugSessionStore:
    """Ephemeral server-side sessions; only a SHA-256 token digest is retained."""

    def __init__(self, ttl_seconds: int = 8 * 60 * 60):
        self.ttl_seconds = max(60, int(ttl_seconds))
        self._sessions: dict[str, float] = {}
        self._lock = Lock()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create(self, now: float | None = None) -> str:
        now = time.time() if now is None else float(now)
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_locked(now)
            self._sessions[self._digest(token)] = now + self.ttl_seconds
        return token

    def is_valid(self, token: str | None, now: float | None = None) -> bool:
        if not token:
            return False
        now = time.time() if now is None else float(now)
        digest = self._digest(token)
        with self._lock:
            expires_at = self._sessions.get(digest)
            if expires_at is None:
                return False
            if expires_at <= now:
                self._sessions.pop(digest, None)
                return False
            return True

    def revoke(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(self._digest(token), None)

    def _purge_locked(self, now: float) -> None:
        for key in [key for key, expires_at in self._sessions.items() if expires_at <= now]:
            self._sessions.pop(key, None)


class LoginRateLimiter:
    """Per-process failed-login limiter keyed by the remote address."""

    def __init__(self, max_attempts: int = LOGIN_MAX_ATTEMPTS, window_seconds: int = LOGIN_WINDOW_SECONDS):
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(60, int(window_seconds))
        self._failures: dict[str, deque[float]] = {}
        self._lock = Lock()

    def _active(self, key: str, now: float) -> deque[float]:
        entries = self._failures.setdefault(key or "unknown", deque())
        while entries and entries[0] <= now - self.window_seconds:
            entries.popleft()
        return entries

    def is_blocked(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            entries = self._active(key, now)
            if not entries:
                self._failures.pop(key or "unknown", None)
            return len(entries) >= self.max_attempts

    def failed(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            self._active(key, now).append(now)

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key or "unknown", None)


_sessions = DebugSessionStore(settings.debug_session_ttl_seconds)
_login_limiter = LoginRateLimiter()
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(lsid\s*[=:]\s*)[^\s&;,]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(debug_password\s*[=:]\s*)[^\s&;,]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(authorization\s*:\s*(?:bearer|basic)\s+)[^\s]+"), r"\1[REDACTED]"),
)


def _is_enabled() -> bool:
    return bool(settings.debug_password)


def _session_is_valid(request: Request) -> bool:
    return _sessions.is_valid(request.cookies.get(SESSION_COOKIE))


def _require_session(request: Request) -> None:
    if not _is_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    if not _session_is_valid(request):
        raise HTTPException(status_code=401, detail="Требуется пароль debug-панели")


def _arena_module(request: Request):
    module = request.app.state.module_registry.get("arena")
    if module is None or not callable(getattr(module, "debug_scan_state", None)) or not callable(getattr(module, "set_scan_cursor", None)):
        raise HTTPException(status_code=404, detail="Модуль арены недоступен")
    return module


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _database_info(path: Path, connection: sqlite3.Connection | None = None) -> dict[str, Any]:
    files = []
    total_bytes = 0
    for file_path in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        try:
            size = file_path.stat().st_size
        except OSError:
            continue
        total_bytes += size
        files.append({"name": file_path.name, "size_bytes": size})
    tables: list[str] = []
    page_count = page_size = 0
    error = None
    if connection is not None:
        try:
            tables = [str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()]
            page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
            page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        except sqlite3.Error as exc:
            error = type(exc).__name__
    return {"name": path.name, "exists": path.exists(), "size_bytes": total_bytes,
            "size_mb": round(total_bytes / (1024 * 1024), 3), "logical_size_bytes": page_count * page_size,
            "table_count": len(tables), "tables": tables, "files": files, "error": error}


def _current_commit() -> str:
    configured = os.getenv("GIT_COMMIT", "").strip()
    if configured:
        return configured[:40]
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT_DIR, check=True,
                                capture_output=True, text=True, timeout=2)
        return result.stdout.strip()[:40] or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _redact_log_line(line: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        line = pattern.sub(replacement, line)
    return line


def _read_log_files(log_dir: Path, limit: int) -> dict[str, Any]:
    try:
        candidates = sorted(log_dir.glob("collector.log*"), key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        candidates = []
    files = []
    for path in candidates[:6]:
        try:
            stat = path.stat()
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                lines = [_redact_log_line(line.rstrip("\r\n")) for line in deque(stream, maxlen=limit)]
            files.append({"name": path.name, "size_bytes": stat.st_size,
                          "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
                          "lines": lines})
        except OSError as exc:
            log.warning("Не удалось прочитать диагностический лог: %s", type(exc).__name__)
    return {"files": files, "limit_per_file": limit}


@router.get("/debug", include_in_schema=False)
async def debug_page():
    if not _is_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    response = FileResponse(ROOT_DIR / "app" / "web" / "static" / "debug.html", media_type="text/html")
    _no_store(response)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


@router.get("/api/debug/session")
async def debug_session_status(request: Request):
    if not _is_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    return _no_store(JSONResponse({"enabled": True, "authenticated": _session_is_valid(request)}))


@router.post("/api/debug/login")
async def debug_login(payload: LoginPayload, request: Request):
    if not _is_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    remote = request.client.host if request.client else "unknown"
    if _login_limiter.is_blocked(remote):
        raise HTTPException(status_code=429, detail="Слишком много попыток. Попробуйте позже.")
    if not hmac.compare_digest(payload.password.encode("utf-8"), settings.debug_password.encode("utf-8")):
        _login_limiter.failed(remote)
        raise HTTPException(status_code=401, detail="Неверный пароль")
    _login_limiter.succeeded(remote)
    token = _sessions.create()
    response = JSONResponse({"ok": True})
    response.set_cookie(key=SESSION_COOKIE, value=token, max_age=settings.debug_session_ttl_seconds,
                        httponly=True, secure=settings.debug_cookie_secure, samesite="strict", path="/")
    return _no_store(response)


@router.post("/api/debug/logout")
async def debug_logout(request: Request):
    _sessions.revoke(request.cookies.get(SESSION_COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(key=SESSION_COOKIE, path="/", httponly=True, samesite="strict")
    return _no_store(response)


@router.get("/api/debug/arena")
async def debug_arena_scan_state(request: Request):
    _require_session(request)
    return _no_store(JSONResponse(_arena_module(request).debug_scan_state()))


@router.post("/api/debug/arena/cursor")
async def debug_set_arena_scan_cursor(payload: ArenaScanCursorPayload, request: Request):
    _require_session(request)
    module = _arena_module(request)
    state = await module.set_scan_cursor(payload.fight_id)
    return _no_store(JSONResponse(state))


@router.get("/api/debug/overview")
async def debug_overview(request: Request):
    _require_session(request)
    registry = request.app.state.module_registry
    core_db = request.app.state.core_db
    modules = []
    for module in registry.all():
        summary = await module.summary()
        db = getattr(module, "db", None)
        database = _database_info(db.path, db.db) if db and getattr(db, "_db", None) is not None else None
        last_run = None
        try:
            row = core_db.db.execute(
                "SELECT started_at, finished_at, status FROM collection_runs WHERE module=? ORDER BY id DESC LIMIT 1",
                (module.module_id,),
            ).fetchone()
            last_run = dict(row) if row else None
        except sqlite3.Error:
            pass
        modules.append({**summary, "last_error": getattr(module, "last_error", None),
                        "last_run_duration_ms": getattr(module, "last_run_duration_ms", None),
                        "interval_seconds": getattr(module, "interval_seconds", None),
                        "last_run": last_run, "database": database})
    started_at = getattr(request.app.state, "started_at", None)
    uptime_seconds = None
    if started_at:
        try:
            uptime_seconds = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(started_at)).total_seconds()))
        except (TypeError, ValueError):
            pass
    metrics = getattr(request.app.state, "request_metrics", None)
    response = JSONResponse({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "server": {"version": request.app.version, "commit": _current_commit(), "started_at": started_at,
                   "uptime_seconds": uptime_seconds, "python": __import__("platform").python_version(), "pid": os.getpid()},
        "modules": modules,
        "databases": {"core": _database_info(core_db.path, core_db.db),
                      "modules": [item for item in modules if item.get("database") is not None]},
        "requests": metrics.snapshot() if metrics else {"total_requests": 0, "by_status": {}, "routes": [], "recent": []},
        "performance": (
            request.app.state.performance_metrics.snapshot()
            if getattr(request.app.state, "performance_metrics", None)
            else {"modules": {}, "event_loop": {}, "recent_cycles": []}
        ),
    })
    return _no_store(response)


@router.get("/api/debug/logs")
async def debug_logs(request: Request, limit: int = Query(120, ge=1, le=300)):
    _require_session(request)
    return _no_store(JSONResponse(_read_log_files(settings.log_dir, limit)))
