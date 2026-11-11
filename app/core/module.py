from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import settings
from .database import CoreDatabase, ModuleDatabase
from .http_client import GameApiClient, GameApiError
from .utils import extract_logins, utc_now


PRUNE_EVERY_SECONDS = 24 * 3600


@dataclass
class ModuleContext:
    api: GameApiClient
    core_db: CoreDatabase
    data_dir: Path


class BaseModule(ABC):
    module_id = "base"
    display_name = "Базовый модуль"
    description = ""
    interval_seconds = 300
    enabled_by_default = True
    supports_player_profile = True

    def __init__(self, ctx: ModuleContext):
        self.ctx = ctx
        self.log = logging.getLogger(f"module.{self.module_id}")
        self.db = ModuleDatabase(self.module_id, ctx.data_dir)
        self.enabled = False
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.last_run_duration_ms: float | None = None
        self._stopping = asyncio.Event()

    async def initialize(self) -> None:
        await self.db.open()
        await self.on_initialize()

    async def on_initialize(self) -> None:
        """Create module-specific tables here. Generic snapshots/events already exist."""

    # --- служебные метки схемы (<module>_meta) -------------------------------------
    # Имя таблицы совпадает с историческим (auction_meta, mine_meta, ...): уже
    # развёрнутые базы не должны потерять метки и повторно запускать очистку.

    @property
    def _meta_table(self) -> str:
        return f"{self.module_id}_meta"

    def meta_get(self, key: str) -> str | None:
        self.db.db.execute(f"CREATE TABLE IF NOT EXISTS {self._meta_table} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = self.db.db.execute(f"SELECT value FROM {self._meta_table} WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self.db.db.execute(f"CREATE TABLE IF NOT EXISTS {self._meta_table} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.db.execute(
            f"INSERT INTO {self._meta_table}(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def meta_migrate(self, key: str, version: str) -> bool:
        """Return True exactly once per database when marker ``key`` is not yet at ``version``.

        The caller performs the one-time cleanup when this returns True. The
        marker is written immediately, in the same transaction as the cleanup.
        """
        if self.meta_get(key) == version:
            return False
        self.meta_set(key, version)
        return True

    async def prune(self) -> None:
        """Drop expired raw snapshots (retention is configured by SNAPSHOT_RETENTION_DAYS)."""
        removed = await self.db.prune_snapshots(settings.snapshot_retention_days)
        if removed:
            self.log.info("Удалено устаревших сырых снимков: %s", removed)

    async def close(self) -> None:
        self._stopping.set()
        await self.db.close()

    @abstractmethod
    async def collect_once(self) -> None:
        """Collect one cycle. Keep this strictly read-only."""

    async def run_forever(self) -> None:
        last_prune = 0.0
        while not self._stopping.is_set():
            if time.monotonic() - last_prune > PRUNE_EVERY_SECONDS:
                last_prune = time.monotonic()
                try:
                    await self.prune()
                except Exception as exc:  # noqa: BLE001 - обслуживание не должно останавливать сбор
                    self.log.warning("Очистка старых снимков не удалась: %s", type(exc).__name__)
            started = utc_now()
            started_monotonic = time.monotonic()
            run_id = await self.ctx.core_db.add_run(self.module_id, started, "running")
            try:
                await self.collect_once()
                self.last_run_duration_ms = round((time.monotonic() - started_monotonic) * 1000, 2)
                self.last_success_at = utc_now()
                self.last_error = None
                await self.ctx.core_db.finish_run(run_id, "ok")
            except asyncio.CancelledError:
                self.last_run_duration_ms = round((time.monotonic() - started_monotonic) * 1000, 2)
                await self.ctx.core_db.finish_run(run_id, "stopped", "shutdown")
                raise
            except Exception as exc:  # noqa: BLE001 - module boundary
                self.last_run_duration_ms = round((time.monotonic() - started_monotonic) * 1000, 2)
                # Keep only the exception type. Exception text/tracebacks can
                # include URLs, request parameters, or session-specific data.
                self.last_error = type(exc).__name__
                # GameApiError text is built by the client from the endpoint path
                # and status code only (no query, body or cookie), so it is safe to log.
                detail = str(exc) if isinstance(exc, GameApiError) else type(exc).__name__
                self.log.error("Ошибка цикла сбора: %s", detail)
                await self.ctx.core_db.finish_run(run_id, "error", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=max(10, self.interval_seconds))
            except asyncio.TimeoutError:
                pass

    def player_logins(self, payload: Any) -> set[str]:
        return extract_logins(payload)

    async def save_snapshot(self, endpoint: str, payload: Any) -> None:
        result = await self.db.save_snapshot(endpoint, payload)
        await self.ctx.core_db.add_players(self.player_logins(payload), self.module_id)
        self.log.debug("snapshot %s id=%s seen=%s", endpoint, result.get("id"), result.get("seen_count"))

    async def save_event(self, event_type: str, event_key: str, payload: Any, occurred_at: str | None = None) -> None:
        inserted = await self.db.save_event(event_type, event_key, payload, occurred_at)
        await self.ctx.core_db.add_players(self.player_logins(payload), self.module_id)
        if inserted:
            self.log.info("Новое событие %s (%s)", event_type, event_key[:80])

    async def summary(self) -> dict[str, Any]:
        return {
            "id": self.module_id,
            "name": self.display_name,
            "description": self.description,
            "enabled": self.enabled,
            "last_success_at": self.last_success_at,
            "last_run_duration_ms": self.last_run_duration_ms,
            "last_error": self.last_error,
            "has_issue": bool(self.last_error),
        }

    async def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return await self.db.recent_snapshots(limit)

    async def player_profile(self, login: str) -> dict[str, Any]:
        # Profiles must be built from an explicit, reviewed public schema.
        # Never scan arbitrary raw snapshots for a login: a response can contain
        # fields scoped to the authenticated transport session.
        return {"available": False, "stats": {}, "observations": [], "events": []}

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        """Return module-specific relational data for the uniform web view."""
        return {"kind": self.module_id}

    async def view_model(self) -> dict[str, Any]:
        return {
            "id": self.module_id,
            "title": self.display_name,
            "description": self.description,
            "summary": await self.summary(),
        }
