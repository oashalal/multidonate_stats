from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any

from app.core.module import BaseModule
from app.core.utils import is_number, payload_hash, utc_now


INITIAL_BACKOFF_SECONDS = 3
MAX_BACKOFF_SECONDS = 60
STABLE_CONNECTION_SECONDS = 60
BUSY_PAUSE_SECONDS = 300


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
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def collect_once(self) -> None:
        # Event-driven module; see run_forever().
        return

    @staticmethod
    def _shared_payload(payload: dict[str, Any]) -> dict[str, Any]:
        late = payload.get("late")
        late_count = len(late) if isinstance(late, list) else 0
        result: dict[str, Any] = {"late_count": late_count}
        if isinstance(payload.get("on"), bool):
            result["on"] = payload["on"]
        if is_number(payload.get("dl")):
            result["delay"] = payload["dl"]
        # Keep only the server timestamp; do not store late-player names or
        # unknown keys that may be scoped to a particular client session.
        if is_number(payload.get("now")):
            result["now"] = payload["now"]
        return result

    @staticmethod
    def _timestamp(value: Any) -> str | None:
        if not is_number(value):
            return None
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
        except (OverflowError, OSError, ValueError):
            return None

    async def _handle_event(self, event: dict[str, str]) -> None:
        try:
            original = json.loads(event.get("data", ""))
        except json.JSONDecodeError:
            self.log.warning("Получено некорректное обновление похода")
            return
        if not isinstance(original, dict):
            return
        payload = self._shared_payload(original)
        occurred = self._timestamp(payload.get("now"))
        key = f"{occurred or 'no-time'}:{payload_hash(payload)}"
        await self.save_event("q", key, payload, occurred)
        self.last_success_at = utc_now()
        self.last_error = None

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
                        # Сайт в этом случае сам прекращает переподключение: сервер
                        # сообщает, что для сессии нет свободных потоков.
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
                # Долгое соединение считается удачным: следующий сбой снова начинает с короткой паузы.
                if time.monotonic() - attempt_started >= STABLE_CONNECTION_SECONDS:
                    backoff = INITIAL_BACKOFF_SECONDS
                delay = backoff
                backoff = min(MAX_BACKOFF_SECONDS, backoff * 2)
            await self._sleep(delay)

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        rows = await self.db.recent_events(1)
        latest = rows[0] if rows else None
        state = None
        if latest:
            payload = latest.get("payload") or {}
            state = {
                "active": payload.get("on"),
                "late_count": payload.get("late_count", 0),
                "updated_at": latest.get("occurred_at") or latest.get("received_at"),
            }
        count = self.db.db.execute("SELECT COUNT(*) FROM events WHERE event_type='q'").fetchone()[0]
        return {"kind": "quest", "state": state, "counts": {"updates": int(count)}}

    async def player_profile(self, login: str) -> dict[str, Any]:
        # The captured q event is a shared state notification, not a per-player
        # feed. It must not create profiles or imply that one player acted.
        return {"available": False, "stats": {}, "observations": [], "events": []}


MODULE_CLASS = QuestModule
