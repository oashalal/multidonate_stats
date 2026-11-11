from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any

from app.core.module import BaseModule
from app.core.utils import is_number, json_dumps, payload_hash, utc_now


INITIAL_BACKOFF_SECONDS = 3
MAX_BACKOFF_SECONDS = 60
STABLE_CONNECTION_SECONDS = 60
BUSY_PAUSE_SECONDS = 300

# Common fields from /site/quest.js. Keep the rest of the active quest payload
# in row_json so that the web UI can add event-specific parsers without a DB
# migration for every new event mechanic.
COMMON_FIELDS = {
    "on", "k", "t", "ter", "n", "at", "dl", "now",
    # Session-specific fields are deliberately not part of the shared state.
    "party", "cm", "late", "test", "roll",
    "login", "user_login", "player_login", "session", "token", "cookie",
    "auth", "secret", "password",
}

# These fields describe the current viewer/player rather than the shared event.
# Remove them recursively from event-specific objects too (vote.my, ev.me, ...).
PRIVATE_ROW_FIELDS = {
    "my", "me", "party", "cm", "late", "test", "roll", "said",
    "login", "user_login", "player_login", "session", "token", "cookie",
    "auth", "secret", "password",
}


class QuestModule(BaseModule):
    module_id = "quest"
    display_name = "Поход"
    description = "Общее состояние похода и его изменения."
    interval_seconds = 0

    async def on_initialize(self) -> None:
        db = self.db.db
        if self.meta_migrate("player_source_schema", "1"):
            await self.ctx.core_db.purge_player_source(self.module_id)
        if self.meta_migrate("privacy_schema", "2"):
            # Earlier versions stored the unfiltered SSE payload. Remove those
            # records once before beginning to collect the shared projection.
            db.execute("DELETE FROM events WHERE event_type='q'")

        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS quest_current (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active INTEGER NOT NULL,
                state_hash TEXT,
                event_type TEXT,
                title TEXT,
                territory TEXT,
                participant_count INTEGER,
                event_at_ms REAL,
                event_at TEXT,
                delay_seconds REAL,
                received_at TEXT NOT NULL,
                row_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS quest_state_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                state_hash TEXT NOT NULL,
                event_type TEXT,
                title TEXT,
                territory TEXT,
                participant_count INTEGER,
                event_at_ms REAL,
                event_at TEXT,
                delay_seconds REAL,
                received_at TEXT NOT NULL,
                row_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quest_changes_recent
                ON quest_state_changes(id DESC);
            CREATE INDEX IF NOT EXISTS idx_quest_changes_type_recent
                ON quest_state_changes(event_type, id DESC);
            """
        )
        # Drop the previous shared-only event stream: the new tables below
        # contain normalized active states and compact state changes instead.
        if self.meta_migrate("normalized_state_schema", "1"):
            db.execute("DELETE FROM events WHERE event_type='q'")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def collect_once(self) -> None:
        # Event-driven module; see run_forever().
        return

    @staticmethod
    def _safe_row_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                str(key): QuestModule._safe_row_value(item)
                for key, item in value.items()
                if str(key).lower() not in PRIVATE_ROW_FIELDS
            }
        if isinstance(value, list):
            return [QuestModule._safe_row_value(item) for item in value]
        return value

    @staticmethod
    def _timestamp(value: Any) -> str | None:
        if not is_number(value):
            return None
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
        except (OverflowError, OSError, ValueError):
            return None

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        return text[:255] or None

    @staticmethod
    def _participant_count(value: Any) -> int | None:
        if not is_number(value) or value < 0:
            return None
        return int(value)

    @staticmethod
    def _strip_exact_value(value: Any, secret_value: str) -> Any:
        """Remove an exact viewer identifier if it appears in a nested row value."""
        if isinstance(value, str):
            return None if value.casefold() == secret_value.casefold() else value
        if isinstance(value, dict):
            return {
                str(key): QuestModule._strip_exact_value(item, secret_value)
                for key, item in value.items()
                if str(key).casefold() != secret_value.casefold()
            }
        if isinstance(value, list):
            return [QuestModule._strip_exact_value(item, secret_value) for item in value]
        return value

    @classmethod
    def _event_row(cls, payload: dict[str, Any]) -> dict[str, Any]:
        viewer_login = None
        battle = payload.get("b")
        if isinstance(battle, dict):
            form = battle.get("form")
            me_index = battle.get("me")
            if (
                isinstance(form, list)
                and isinstance(me_index, int)
                and not isinstance(me_index, bool)
                and 0 <= me_index < len(form)
                and isinstance(form[me_index], list)
                and form[me_index]
                and isinstance(form[me_index][0], str)
            ):
                # quest.js uses b.me as an index into b.form for the current
                # viewer. Retain the formation but remove that viewer's login.
                viewer_login = form[me_index][0]

        row = {
            str(key): cls._safe_row_value(value)
            for key, value in payload.items()
            if str(key).lower() not in COMMON_FIELDS
        }
        sanitized_battle = row.get("b")
        if isinstance(sanitized_battle, dict):
            # These fields describe only the current client's hero/battle slot.
            for key in ("mine", "hp", "turn", "tg", "sk", "mf"):
                sanitized_battle.pop(key, None)
        if viewer_login:
            row = cls._strip_exact_value(row, viewer_login)
        return row

    @classmethod
    def _normalize_active_payload(cls, payload: dict[str, Any]) -> dict[str, Any]:
        # `at` is the timestamp used by quest.js to order/delay incoming states.
        # `now` is accepted only as a backwards-compatible fallback.
        event_at_ms = payload.get("at") if is_number(payload.get("at")) else payload.get("now")
        event_at = cls._timestamp(event_at_ms)
        row = cls._event_row(payload)
        return {
            "active": True,
            "event_type": cls._optional_text(payload.get("k")),
            "title": cls._optional_text(payload.get("t")),
            "territory": cls._optional_text(payload.get("ter")),
            "participant_count": cls._participant_count(payload.get("n")),
            "event_at_ms": event_at_ms if is_number(event_at_ms) else None,
            "event_at": event_at,
            "delay_seconds": payload.get("dl") if is_number(payload.get("dl")) else None,
            "row": row,
        }

    @staticmethod
    def _state_signature(state: dict[str, Any]) -> str:
        # Do not create a history row merely because the clock/delay changed.
        # A row is appended only when the shared event state meaningfully changes.
        signature = {
            "event_type": state["event_type"],
            "title": state["title"],
            "territory": state["territory"],
            "participant_count": state["participant_count"],
            "row": state["row"],
        }
        return payload_hash(signature)

    def _deactivate(self, received_at: str) -> None:
        db = self.db.db
        current = db.execute("SELECT active FROM quest_current WHERE id=1").fetchone()
        if not current or not current["active"]:
            # Idle q messages are common; do not persist them or update a row.
            return
        db.execute(
            """UPDATE quest_current SET active=0, state_hash=NULL, event_type=NULL,
               title=NULL, territory=NULL, participant_count=NULL, event_at_ms=NULL,
               event_at=NULL, delay_seconds=NULL, received_at=?, row_json='{}'
               WHERE id=1""",
            (received_at,),
        )
        db.commit()

    def _store_active(self, state: dict[str, Any], received_at: str) -> None:
        db = self.db.db
        state_hash = self._state_signature(state)
        row_json = json_dumps(state["row"])
        current = db.execute(
            "SELECT active, state_hash FROM quest_current WHERE id=1"
        ).fetchone()

        # Append to history only when the normalized state or event-specific
        # row changes, not for repeated SSE heartbeats/timestamp refreshes.
        if not current or not current["active"] or current["state_hash"] != state_hash:
            db.execute(
                """INSERT INTO quest_state_changes(
                    state_hash, event_type, title, territory, participant_count,
                    event_at_ms, event_at, delay_seconds, received_at, row_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    state_hash, state["event_type"], state["title"], state["territory"],
                    state["participant_count"], state["event_at_ms"], state["event_at"],
                    state["delay_seconds"], received_at, row_json,
                ),
            )

        db.execute(
            """INSERT INTO quest_current(
                id, active, state_hash, event_type, title, territory, participant_count,
                event_at_ms, event_at, delay_seconds, received_at, row_json
            ) VALUES(1, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                active=1, state_hash=excluded.state_hash, event_type=excluded.event_type,
                title=excluded.title, territory=excluded.territory,
                participant_count=excluded.participant_count,
                event_at_ms=excluded.event_at_ms, event_at=excluded.event_at,
                delay_seconds=excluded.delay_seconds,
                received_at=excluded.received_at, row_json=excluded.row_json""",
            (
                state_hash, state["event_type"], state["title"], state["territory"],
                state["participant_count"], state["event_at_ms"], state["event_at"],
                state["delay_seconds"], received_at, row_json,
            ),
        )
        db.commit()

    async def _handle_event(self, event: dict[str, str]) -> None:
        metrics = self.ctx.performance_metrics
        cycle_started = time.perf_counter()
        token = metrics.begin_cycle(self.module_id, kind="sse_event") if metrics else None
        status = "error"
        try:
            parse_started = time.perf_counter()
            try:
                original = json.loads(event.get("data", ""))
            except json.JSONDecodeError:
                self.log.warning("Получено некорректное обновление похода")
                status = "invalid"
                return
            finally:
                if metrics is not None:
                    metrics.record("parse_ms", (time.perf_counter() - parse_started) * 1000)

            if not isinstance(original, dict) or not isinstance(original.get("on"), bool):
                status = "ignored"
                return

            received_at = utc_now()
            if original["on"] is False:
                self._deactivate(received_at)
            else:
                parse_started = time.perf_counter()
                state = self._normalize_active_payload(original)
                if metrics is not None:
                    metrics.record("parse_ms", (time.perf_counter() - parse_started) * 1000)
                self._store_active(state, received_at)

            self.last_success_at = received_at
            self.last_error = None
            status = "ok"
        finally:
            if metrics is not None:
                metrics.finish_cycle(
                    self.module_id,
                    (time.perf_counter() - cycle_started) * 1000,
                    status=status,
                    kind="sse_event",
                )
                if token is not None:
                    metrics.end_context(token)

    async def _sleep(self, seconds: float) -> None:
        """Interruptible pause: returns early when the module is stopping."""
        try:
            await asyncio.wait_for(self._stopping.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def run_forever(self) -> None:
        backoff = INITIAL_BACKOFF_SECONDS
        while not self._stopping.is_set():
            attempt_started = time.monotonic()
            busy = False
            try:
                self.log.info("Подключение к общим событиям похода")
                async for event in self.ctx.api.stream_sse("/api/live"):
                    if self._stopping.is_set():
                        break
                    name = event.get("event")
                    if name == "busy":
                        busy = True
                        break
                    if name == "q":
                        await self._handle_event(event)
                if not self._stopping.is_set() and not busy:
                    self.log.warning("Поток общих событий похода закрыт сервером")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = type(exc).__name__
                self.log.warning("Не удалось получить обновления похода: %s", type(exc).__name__)
            if self._stopping.is_set():
                break
            if busy:
                self.last_error = "busy"
                self.log.warning("Сервер сообщил, что поток занят; повтор через %s с", BUSY_PAUSE_SECONDS)
                delay = BUSY_PAUSE_SECONDS
            else:
                if time.monotonic() - attempt_started >= STABLE_CONNECTION_SECONDS:
                    backoff = INITIAL_BACKOFF_SECONDS
                delay = backoff
                backoff = min(MAX_BACKOFF_SECONDS, backoff * 2)
            await self._sleep(delay)

    @staticmethod
    def _decode_row(row: Any, *, include_id: bool = False) -> dict[str, Any]:
        item = dict(row)
        raw = item.pop("row_json", "{}")
        item.pop("state_hash", None)
        if not include_id:
            item.pop("id", None)
        try:
            item["row"] = json.loads(raw)
        except (TypeError, ValueError):
            item["row"] = {}
        return item

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        db = self.db.db
        current = db.execute("SELECT * FROM quest_current WHERE id=1").fetchone()
        state: dict[str, Any] = {"active": False, "updated_at": None}
        if current:
            state["updated_at"] = current["received_at"]
            if current["active"]:
                state.update(self._decode_row(current))
                state["active"] = True
                state["updated_at"] = current["received_at"]

        safe_limit = max(1, min(int(limit), 200))
        rows = db.execute(
            "SELECT * FROM quest_state_changes ORDER BY id DESC LIMIT ?", (safe_limit,)
        ).fetchall()
        history = [self._decode_row(row, include_id=True) for row in rows]
        count = db.execute("SELECT COUNT(*) FROM quest_state_changes").fetchone()[0]
        return {
            "kind": "quest",
            "state": state,
            "history": history,
            "counts": {"state_changes": int(count)},
        }

    async def player_profile(self, login: str) -> dict[str, Any]:
        # The captured q event is a shared state notification, not a per-player
        # feed. It must not create profiles or imply that one player acted.
        return {"available": False, "stats": {}, "observations": [], "events": []}


MODULE_CLASS = QuestModule
