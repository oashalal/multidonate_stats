from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import sqlite3
import time

from .performance import CollectorPerformanceMetrics

from .utils import json_dumps, like_escape, payload_hash, utc_now, valid_login


def _ulower(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else value


def _player_sort_key(value: Any) -> str:
    """Return a stable case-insensitive alphabetical key (including Russian Ё)."""
    normalized = str(value or "").strip().casefold()
    result: list[str] = []
    for char in normalized:
        if char == "ё":
            result.append("ж")
        elif "ж" <= char <= "я":
            # Insert Ё between Е and Ж by shifting the remaining Russian letters.
            result.append(chr(ord(char) + 1))
        else:
            result.append(char)
    return "".join(result)


class TimedCursor(sqlite3.Cursor):
    """Cursor that attributes execute/fetch time to the active collector cycle."""

    def _measure(self, operation, *args, **kwargs):
        started = time.perf_counter()
        try:
            return operation(*args, **kwargs)
        finally:
            metrics = getattr(self.connection, "performance_metrics", None)
            if metrics is not None:
                metrics.record("db_ms", (time.perf_counter() - started) * 1000)

    def execute(self, sql, parameters=()):
        return self._measure(super().execute, sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self._measure(super().executemany, sql, seq_of_parameters)

    def executescript(self, sql_script):
        return self._measure(super().executescript, sql_script)

    def fetchone(self):
        return self._measure(super().fetchone)

    def fetchmany(self, size=None):
        return self._measure(super().fetchmany) if size is None else self._measure(super().fetchmany, size)

    def fetchall(self):
        return self._measure(super().fetchall)


class TimedConnection(sqlite3.Connection):
    """SQLite connection with timings for blocking database work."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.performance_metrics: CollectorPerformanceMetrics | None = None

    def cursor(self, factory=TimedCursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script):
        return self.cursor().executescript(sql_script)

    def commit(self):
        started = time.perf_counter()
        try:
            return super().commit()
        finally:
            if self.performance_metrics is not None:
                self.performance_metrics.record("db_ms", (time.perf_counter() - started) * 1000)


class ModuleDatabase:
    """One SQLite file per module, with a common raw-observation schema."""

    def __init__(self, module_id: str, directory: Path, performance_metrics: CollectorPerformanceMetrics | None = None):
        self.module_id = module_id
        self.path = directory / f"{module_id}.sqlite3"
        self.performance_metrics = performance_metrics
        self._db: sqlite3.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30, factory=TimedConnection)
        self._db.performance_metrics = self.performance_metrics
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                endpoint TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(endpoint, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_snapshots_last_seen ON snapshots(last_seen_at DESC);
            CREATE INDEX IF NOT EXISTS idx_snapshots_endpoint ON snapshots(endpoint, last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                event_key TEXT NOT NULL,
                occurred_at TEXT,
                received_at TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(event_type, event_key)
            );
            CREATE INDEX IF NOT EXISTS idx_events_received ON events(received_at DESC);
            """
        )
        self._db.commit()

    async def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError(f"База модуля {self.module_id} ещё не открыта")
        return self._db

    async def save_snapshot(self, endpoint: str, payload: Any) -> dict[str, Any]:
        now = utc_now()
        digest = payload_hash(payload)
        encoded = json_dumps(payload)
        self.db.execute(
            """INSERT INTO snapshots(endpoint, first_seen_at, last_seen_at, seen_count, payload_hash, payload_json)
               VALUES(?, ?, ?, 1, ?, ?)
               ON CONFLICT(endpoint, payload_hash) DO UPDATE SET
                 last_seen_at=excluded.last_seen_at,
                 seen_count=snapshots.seen_count + 1""",
            (endpoint, now, now, digest, encoded),
        )
        self.db.commit()
        row = (self.db.execute(
            "SELECT id, first_seen_at, last_seen_at, seen_count, payload_hash FROM snapshots WHERE endpoint=? AND payload_hash=?",
            (endpoint, digest),
        )).fetchone()
        return dict(row) if row else {"payload_hash": digest, "last_seen_at": now}

    async def save_event(self, event_type: str, event_key: str, payload: Any, occurred_at: str | None = None) -> bool:
        now = utc_now()
        digest = payload_hash(payload)
        cur = self.db.execute(
            """INSERT OR IGNORE INTO events(event_type, event_key, occurred_at, received_at, payload_hash, payload_json)
               VALUES(?, ?, ?, ?, ?, ?)""",
            (event_type, str(event_key), occurred_at, now, digest, json_dumps(payload)),
        )
        self.db.commit()
        return cur.rowcount > 0

    async def recent_events(self, limit: int = 30) -> list[dict[str, Any]]:
        cur = self.db.execute(
            "SELECT id, event_type, event_key, occurred_at, received_at, payload_hash, payload_json FROM events ORDER BY received_at DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        )
        return [self._decode_row(row) for row in cur.fetchall()]

    async def counts(self) -> dict[str, int]:
        snapshots = (self.db.execute("SELECT COUNT(*) AS n FROM snapshots")).fetchone()
        events = (self.db.execute("SELECT COUNT(*) AS n FROM events")).fetchone()
        return {"snapshots": int(snapshots["n"]), "events": int(events["n"])}

    async def recent_snapshots(self, limit: int = 30) -> list[dict[str, Any]]:
        cur = self.db.execute(
            "SELECT id, endpoint, first_seen_at, last_seen_at, seen_count, payload_hash, payload_json FROM snapshots ORDER BY last_seen_at DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        )
        rows = cur.fetchall()
        return [self._decode_row(r) for r in rows]

    async def prune_snapshots(self, retention_days: int) -> int:
        """Delete raw snapshots not seen for ``retention_days`` days. 0 disables pruning."""
        if retention_days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat(timespec="milliseconds")
        cur = self.db.execute("DELETE FROM snapshots WHERE last_seen_at < ?", (cutoff,))
        self.db.commit()
        return max(cur.rowcount, 0)

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        raw = item.pop("payload_json", None)
        try:
            item["payload"] = json.loads(raw)
        except (ValueError, TypeError):
            item["payload"] = raw
        return item


class CoreDatabase:
    def __init__(self, path: Path, performance_metrics: CollectorPerformanceMetrics | None = None):
        self.path = path
        self.performance_metrics = performance_metrics
        self._db: sqlite3.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30, factory=TimedConnection)
        self._db.performance_metrics = self.performance_metrics
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.create_function("ulower", 1, _ulower, deterministic=True)
        self._db.create_function("player_sort_key", 1, _player_sort_key, deterministic=True)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS players (
                login TEXT PRIMARY KEY COLLATE NOCASE,
                display_name TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS player_sources (
                login TEXT NOT NULL COLLATE NOCASE,
                source TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                PRIMARY KEY(login, source),
                FOREIGN KEY(login) REFERENCES players(login) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_players_last_seen ON players(last_seen_at DESC);
            CREATE INDEX IF NOT EXISTS idx_sources_source ON player_sources(source, last_seen_at DESC);
            CREATE TABLE IF NOT EXISTS collection_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                message TEXT
            );
            """
        )
        # Remove data from the previous account-specific prototype. A single
        # collector session must never become a player's profile in shared stats.
        self._db.execute("DROP TABLE IF EXISTS identity_snapshots")
        self._db.execute("DELETE FROM player_sources WHERE source='account'")
        self._db.execute("DELETE FROM collection_runs WHERE module='account'")
        # Older diagnostics stored raw exception messages. Keep run status but
        # remove messages that could have echoed query parameters or response text.
        self._db.execute("UPDATE collection_runs SET message=NULL WHERE message IS NOT NULL")
        self._db.execute("DELETE FROM players WHERE NOT EXISTS (SELECT 1 FROM player_sources s WHERE s.login=players.login)")
        self._db.commit()
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("Core database ещё не открыта")
        return self._db

    async def close(self) -> None:
        if self._db:
            self._db.close()
            self._db = None

    async def upsert_player(self, login: str, source: str, display_name: str | None = None, observed_at: str | None = None) -> None:
        at = observed_at or utc_now()
        self.db.execute(
            """INSERT INTO players(login, display_name, first_seen_at, last_seen_at) VALUES(?, ?, ?, ?)
               ON CONFLICT(login) DO UPDATE SET
                 display_name=COALESCE(excluded.display_name, players.display_name),
                 last_seen_at=excluded.last_seen_at""",
            (login.lower(), display_name, at, at),
        )
        self.db.execute(
            """INSERT INTO player_sources(login, source, first_seen_at, last_seen_at) VALUES(?, ?, ?, ?)
               ON CONFLICT(login, source) DO UPDATE SET last_seen_at=excluded.last_seen_at""",
            (login.lower(), source, at, at),
        )
        self.db.commit()

    async def purge_player_source(self, source: str) -> None:
        """Remove legacy player links created from a source before its public schema was reviewed."""
        self.db.execute("DELETE FROM player_sources WHERE source=?", (source,))
        self.db.execute(
            "DELETE FROM players WHERE NOT EXISTS (SELECT 1 FROM player_sources s WHERE s.login=players.login)"
        )
        self.db.commit()

    async def add_players(self, logins: Iterable[str] | Mapping[str, str | None], source: str) -> None:
        """Register players in one transaction.

        ``logins`` is either an iterable of logins or a mapping login -> display name.
        """
        if not logins:
            return
        names: Mapping[str, str | None] = logins if isinstance(logins, Mapping) else {login: None for login in logins}
        at = utc_now()
        for login, display_name in names.items():
            normalized = valid_login(login)
            if not normalized:
                continue
            self.db.execute(
                """INSERT INTO players(login, display_name, first_seen_at, last_seen_at) VALUES(?, ?, ?, ?)
                   ON CONFLICT(login) DO UPDATE SET
                     display_name=COALESCE(excluded.display_name, players.display_name),
                     last_seen_at=excluded.last_seen_at""",
                (normalized, display_name, at, at),
            )
            self.db.execute(
                """INSERT INTO player_sources(login, source, first_seen_at, last_seen_at) VALUES(?, ?, ?, ?)
                   ON CONFLICT(login, source) DO UPDATE SET last_seen_at=excluded.last_seen_at""",
                (normalized, source, at, at),
            )
        self.db.commit()

    async def list_players(self, search: str = "", limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        # SQLite's LIKE/lower() fold only ASCII, so Cyrillic display names need
        # a Unicode-aware lowercase function. Wildcards typed by the user are escaped.
        query = "%" + like_escape(search.strip().lower()) + "%"
        where = "(ulower(p.login) LIKE ? ESCAPE '\\' OR ulower(COALESCE(p.display_name,'')) LIKE ? ESCAPE '\\')"
        total = self.db.execute(f"SELECT COUNT(*) AS n FROM players p WHERE {where}", (query, query)).fetchone()
        cur = self.db.execute(
            f"""SELECT p.login, p.display_name, p.first_seen_at, p.last_seen_at,
                      (SELECT COUNT(*) FROM player_sources s WHERE s.login=p.login) AS source_count,
                      (SELECT GROUP_CONCAT(source, ',') FROM player_sources s WHERE s.login=p.login) AS sources
               FROM players p WHERE {where}
               ORDER BY player_sort_key(COALESCE(NULLIF(TRIM(p.display_name), ''), p.login)),
                        player_sort_key(p.login), p.login COLLATE BINARY
               LIMIT ? OFFSET ?""",
            (query, query, max(1, min(limit, 250)), max(0, offset)),
        )
        rows = [dict(r) for r in cur.fetchall()]
        for row in rows:
            row["sources"] = row["sources"].split(",") if row.get("sources") else []
        return rows, int(total["n"])

    async def get_player(self, login: str) -> dict[str, Any] | None:
        row = (self.db.execute("SELECT * FROM players WHERE login=? COLLATE NOCASE", (login,))).fetchone()
        if not row:
            return None
        result = dict(row)
        cur = self.db.execute("SELECT source, first_seen_at, last_seen_at FROM player_sources WHERE login=? COLLATE NOCASE ORDER BY source", (login,))
        result["sources"] = [dict(x) for x in cur.fetchall()]
        return result


    async def add_run(self, module: str, started_at: str, status: str, message: str | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO collection_runs(module, started_at, status, message) VALUES(?, ?, ?, ?)",
            (module, started_at, status, message),
        )
        self.db.commit()
        return int(cur.lastrowid)

    async def finish_run(self, run_id: int, status: str, message: str | None = None) -> None:
        self.db.execute("UPDATE collection_runs SET finished_at=?, status=?, message=? WHERE id=?", (utc_now(), status, message, run_id))
        self.db.commit()
