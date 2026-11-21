from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

import sqlite3
import time

from .performance import CollectorPerformanceMetrics

from .utils import activity_windows, json_dumps, like_escape, payload_hash, utc_now, valid_login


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

    def __init__(
        self,
        module_id: str,
        directory: Path,
        performance_metrics: CollectorPerformanceMetrics | None = None,
        snapshots_enabled: bool = True,
    ):
        self.module_id = module_id
        self.path = directory / f"{module_id}.sqlite3"
        self.performance_metrics = performance_metrics
        # False (SNAPSHOTS_ENABLED=false): save_snapshot() ничего не пишет в таблицу snapshots.
        self.snapshots_enabled = snapshots_enabled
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
        if not self.snapshots_enabled:
            # Снимки выключены настройкой: ничего не кодируем и не пишем, возвращаем только метку.
            return {"payload_hash": digest, "last_seen_at": now, "skipped": True}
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
            CREATE TABLE IF NOT EXISTS player_activity (
                login TEXT NOT NULL COLLATE NOCASE,
                source TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('observation', 'interaction')),
                bucket_start TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(login, source, kind, bucket_start),
                FOREIGN KEY(login) REFERENCES players(login) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_player_activity_login_time
                ON player_activity(login, last_seen_at DESC);
            CREATE INDEX IF NOT EXISTS idx_player_activity_first_seen
                ON player_activity(first_seen_at);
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
        self._db.execute("DELETE FROM player_activity WHERE source='account'")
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

    @staticmethod
    def _activity_bucket(observed_at: str) -> str:
        try:
            value = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            value = value.astimezone(timezone.utc)
        except (TypeError, ValueError):
            value = datetime.now(timezone.utc)
        epoch = int(value.timestamp())
        bucket = datetime.fromtimestamp(epoch - epoch % 1800, timezone.utc)
        return bucket.isoformat(timespec="seconds")

    def _record_activity(self, login: str, source: str, kind: str, observed_at: str) -> None:
        bucket = self._activity_bucket(observed_at)
        self.db.execute(
            """INSERT INTO player_activity(login,source,kind,bucket_start,first_seen_at,last_seen_at,seen_count)
               VALUES(?,?,?,?,?,?,1)
               ON CONFLICT(login,source,kind,bucket_start) DO UPDATE SET
                 first_seen_at=MIN(player_activity.first_seen_at,excluded.first_seen_at),
                 last_seen_at=MAX(player_activity.last_seen_at,excluded.last_seen_at),
                 seen_count=player_activity.seen_count+1""",
            (login.lower(), source, kind, bucket, observed_at, observed_at),
        )

    async def record_player_activity(
        self, observations: Iterable[tuple[str, str]], source: str, kind: str = "interaction"
    ) -> None:
        """Store timestamped public activity; repeated observations share a 30-minute bucket."""
        for raw_login, observed_at in observations:
            login = valid_login(raw_login)
            if not login or not isinstance(observed_at, str):
                continue
            self._record_activity(login, source, kind, observed_at)
        self.db.commit()

    async def replace_player_activity(
        self, observations: Iterable[tuple[str, str]], source: str, kind: str = "interaction"
    ) -> None:
        """Replace one source/kind activity projection from its authoritative event store."""
        self.db.execute(
            "DELETE FROM player_activity WHERE source=? AND kind=?",
            (source, kind),
        )
        for raw_login, observed_at in observations:
            login = valid_login(raw_login)
            if not login or not isinstance(observed_at, str):
                continue
            self._record_activity(login, source, kind, observed_at)
        self.db.commit()

    def get_activity_windows_for_logins(
        self,
        logins: Iterable[str],
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, int]:
        """Count distinct 30-minute windows, excluding passive auction-listing sightings.

        ``since`` and ``until`` define a rolling interval using UTC instants. A
        stored bucket is included when its observed range overlaps that interval.
        Historical auction ``observation`` rows remain untouched in storage, but
        cannot make an existing listing look like new player activity.
        """
        for label, value in (("since", since), ("until", until)):
            if value is not None and value.tzinfo is None:
                raise ValueError(f"{label} must be timezone-aware")

        normalized = sorted({
            login for raw in logins if (login := valid_login(raw))
        })
        result: dict[str, int] = {}
        # Stay below SQLite's conservative bind-parameter limit while still
        # reducing a large roster to a small number of indexed grouped queries.
        batch_size = 400
        for offset in range(0, len(normalized), batch_size):
            batch = normalized[offset:offset + batch_size]
            placeholders = ",".join("?" for _ in batch)
            conditions = [
                f"login IN ({placeholders})",
                "NOT (source='auction' AND kind='observation')",
            ]
            params: list[str] = list(batch)
            if since is not None:
                conditions.append("julianday(last_seen_at) >= julianday(?)")
                params.append(since.astimezone(timezone.utc).isoformat(timespec="milliseconds"))
            if until is not None:
                conditions.append("julianday(first_seen_at) < julianday(?)")
                params.append(until.astimezone(timezone.utc).isoformat(timespec="milliseconds"))
            rows = self.db.execute(
                f"""
                SELECT login, COUNT(DISTINCT bucket_start) AS active_windows
                FROM player_activity
                WHERE {" AND ".join(conditions)}
                GROUP BY login
                """,
                params,
            ).fetchall()
            result.update({
                str(row["login"]).casefold(): int(row["active_windows"] or 0)
                for row in rows
            })
        return result

    async def get_player_activity(self, login: str, limit: int = 200) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {"available": False, "events": [], "estimated_playtime_minutes": None}
        rows = self.db.execute(
            """SELECT source,kind,bucket_start,first_seen_at,last_seen_at,seen_count
               FROM player_activity WHERE login=? COLLATE NOCASE
               ORDER BY last_seen_at DESC LIMIT ?""",
            (normalized, max(1, min(int(limit), 500))),
        ).fetchall()
        events = [dict(row) for row in rows]
        signals = [
            dict(row) for row in self.db.execute(
                """SELECT source,first_seen_at,last_seen_at,seen_count FROM player_activity
                   WHERE login=? COLLATE NOCASE AND kind='interaction'
                     AND source IN ('chat', 'mine')
                   ORDER BY first_seen_at LIMIT 5000""",
                (normalized,),
            ).fetchall()
        ]

        # A session is inferred between confirmed signals no more than 30 minutes apart.
        # Chat messages and mine sightings can overlap, so merge their intervals before
        # summing duration; otherwise the same elapsed minutes could be counted twice.
        intervals: list[tuple[datetime, datetime]] = []
        session_start: datetime | None = None
        session_end: datetime | None = None
        for row in signals:
            start = datetime.fromisoformat(row["first_seen_at"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(row["last_seen_at"].replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if session_end is None or (start - session_end).total_seconds() > 1800:
                if session_start is not None and session_end is not None:
                    intervals.append((session_start, session_end))
                session_start, session_end = start, end
            else:
                session_end = max(session_end, end)
        if session_start is not None and session_end is not None:
            intervals.append((session_start, session_end))

        estimated_seconds = sum(
            max(0.0, (end - start).total_seconds()) for start, end in intervals
        )
        chat_count = sum(
            int(row["seen_count"]) for row in signals if row["source"] == "chat"
        )
        mine_presence_count = sum(
            int(row["seen_count"]) for row in signals if row["source"] == "mine"
        )
        return {
            "available": bool(events),
            "events": events,
            "interaction_count": chat_count + mine_presence_count,
            "public_message_count": chat_count,
            "mine_presence_count": mine_presence_count,
            "sessions_count": len(intervals),
            "estimated_playtime_minutes": int(estimated_seconds // 60) if signals else None,
            "estimate_basis": "public_chat_and_mine_presence",
        }

    async def get_activity_overview(
        self,
        limit: int = 20,
        timezone_name: str = "UTC",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Aggregate public player-activity signals without reading module databases."""
        safe_limit = max(1, min(int(limit), 50))
        zone = ZoneInfo(timezone_name)
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        now_local = reference.astimezone(zone)
        now_utc = now_local.astimezone(timezone.utc)
        daily_buckets, hourly_buckets = activity_windows(now_local)

        def timestamp(value: datetime) -> str:
            return value.astimezone(timezone.utc).isoformat(timespec="milliseconds")

        def aggregate(start: datetime, end: datetime) -> dict[str, int]:
            row = self.db.execute(
                """
                SELECT COUNT(DISTINCT login) AS active_players,
                       COUNT(DISTINCT login || '|' || bucket_start) AS active_windows,
                       COALESCE(SUM(CASE WHEN kind='interaction' AND source='chat' THEN seen_count ELSE 0 END), 0)
                           AS public_interactions,
                       COALESCE(SUM(CASE WHEN kind='interaction' AND source='mine' THEN seen_count ELSE 0 END), 0)
                           AS mine_presence_count,
                       COALESCE(SUM(CASE WHEN kind='observation' THEN 1 ELSE 0 END), 0)
                           AS observation_buckets,
                       COUNT(DISTINCT source) AS source_count
                FROM player_activity
                WHERE first_seen_at >= ? AND first_seen_at < ?
                  AND NOT (source='auction' AND kind='observation')
                """,
                (timestamp(start), timestamp(end)),
            ).fetchone()
            return {key: int(row[key] or 0) for key in (
                "active_players", "active_windows", "public_interactions",
                "mine_presence_count", "observation_buckets", "source_count",
            )}

        def timeline(buckets: list[tuple[str, datetime, datetime]]) -> list[dict[str, Any]]:
            if not buckets:
                return []
            query = " UNION ALL ".join(
                """
                SELECT ? AS label,
                       COUNT(DISTINCT login) AS active_players,
                       COUNT(DISTINCT login || '|' || bucket_start) AS active_windows,
                       COALESCE(SUM(CASE WHEN kind='interaction' AND source='chat' THEN seen_count ELSE 0 END), 0)
                           AS public_interactions,
                       COALESCE(SUM(CASE WHEN kind='interaction' AND source='mine' THEN seen_count ELSE 0 END), 0)
                           AS mine_presence_count,
                       COALESCE(SUM(CASE WHEN kind='observation' THEN 1 ELSE 0 END), 0)
                           AS observation_buckets
                FROM player_activity
                WHERE first_seen_at >= ? AND first_seen_at < ?
                  AND NOT (source='auction' AND kind='observation')
                """.strip()
                for _ in buckets
            )
            params: list[str] = []
            for label, start, end in buckets:
                params.extend((label, timestamp(start), timestamp(end)))
            rows = self.db.execute(query, params).fetchall()
            return [
                {
                    ("hour" if len(label) > 10 else "date"): label,
                    "active_players": int(row["active_players"] or 0),
                    "active_windows": int(row["active_windows"] or 0),
                    "public_interactions": int(row["public_interactions"] or 0),
                    "mine_presence_count": int(row["mine_presence_count"] or 0),
                    "observation_buckets": int(row["observation_buckets"] or 0),
                }
                for row in rows
                for label in (str(row["label"]),)
            ]

        def ranking(start: datetime, end: datetime) -> list[dict[str, Any]]:
            rows = self.db.execute(
                """
                SELECT activity.login,
                       COALESCE(NULLIF(MAX(players.display_name), ''), activity.login) AS display_name,
                       COUNT(DISTINCT activity.bucket_start) AS active_windows,
                       COALESCE(SUM(CASE WHEN activity.kind='interaction' AND activity.source='chat'
                                         THEN activity.seen_count ELSE 0 END), 0)
                           AS public_interactions,
                       COALESCE(SUM(CASE WHEN activity.kind='interaction' AND activity.source='mine'
                                         THEN activity.seen_count ELSE 0 END), 0)
                           AS mine_presence_count,
                       COALESCE(SUM(CASE WHEN activity.kind='observation' THEN 1 ELSE 0 END), 0)
                           AS observation_buckets,
                       COUNT(DISTINCT activity.source) AS source_count,
                       MAX(activity.last_seen_at) AS last_seen_at
                FROM player_activity AS activity
                LEFT JOIN players ON players.login=activity.login
                WHERE activity.first_seen_at >= ? AND activity.first_seen_at < ?
                  AND NOT (activity.source='auction' AND activity.kind='observation')
                GROUP BY activity.login
                ORDER BY active_windows DESC, public_interactions DESC,
                         mine_presence_count DESC, observation_buckets DESC,
                         activity.login COLLATE NOCASE
                LIMIT ?
                """,
                (timestamp(start), timestamp(end), safe_limit),
            ).fetchall()
            return [
                {
                    "login": str(row["login"]),
                    "display_name": row["display_name"],
                    "active_windows": int(row["active_windows"] or 0),
                    "public_interactions": int(row["public_interactions"] or 0),
                    "mine_presence_count": int(row["mine_presence_count"] or 0),
                    "observation_buckets": int(row["observation_buckets"] or 0),
                    "source_count": int(row["source_count"] or 0),
                    "last_seen_at": row["last_seen_at"],
                }
                for row in rows
            ]

        start_24h = hourly_buckets[0][1]
        start_30d = daily_buckets[0][1]
        return {
            "generated_at": now_utc.isoformat(timespec="milliseconds"),
            "timezone": timezone_name,
            "periods": {
                "24h": {
                    "start_at": timestamp(start_24h),
                    "end_at": timestamp(now_utc),
                    "totals": aggregate(start_24h, now_utc),
                    "timeline": timeline(hourly_buckets),
                    "top_players": ranking(start_24h, now_utc),
                },
                "30d": {
                    "start_at": timestamp(start_30d),
                    "end_at": timestamp(now_utc),
                    "totals": aggregate(start_30d, now_utc),
                    "timeline": timeline(daily_buckets),
                    "top_players": ranking(start_30d, now_utc),
                },
            },
            "definitions": {
                "active_windows_minutes": 30,
                "ranking": "distinct_player_windows",
                "observations_are_online_proof": False,
            },
        }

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
        self._record_activity(login, source, "observation", at)
        self.db.commit()

    async def purge_player_source(self, source: str) -> None:
        """Remove legacy player links created from a source before its public schema was reviewed."""
        self.db.execute("DELETE FROM player_activity WHERE source=?", (source,))
        self.db.execute("DELETE FROM player_sources WHERE source=?", (source,))
        self.db.execute(
            "DELETE FROM players WHERE NOT EXISTS (SELECT 1 FROM player_sources s WHERE s.login=players.login)"
        )
        self.db.commit()

    async def add_players(self, logins: Iterable[str] | Mapping[str, str | None], source: str, *, record_activity: bool = True) -> None:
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
            if record_activity:
                self._record_activity(normalized, source, "observation", at)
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

    def list_logins(self) -> list[str]:
        """Return every registered player login (lower-case, sorted) for read-only module sync."""
        rows = self.db.execute("SELECT login FROM players ORDER BY login COLLATE BINARY").fetchall()
        return [str(row["login"]) for row in rows]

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
