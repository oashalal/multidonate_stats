from __future__ import annotations

import asyncio
import functools
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import settings
from .database import CoreDatabase, ModuleDatabase
from .http_client import GameApiClient, GameApiError
from .twitch_client import TwitchApiError
from .utils import extract_logins, utc_now
from .performance import CollectorPerformanceMetrics


PRUNE_EVERY_SECONDS = 24 * 3600
# Минимальная пауза между циклами сбора, даже если интервал модуля задан меньше.
MIN_INTERVAL_SECONDS = 10


@dataclass
class ModuleContext:
    api: GameApiClient
    core_db: CoreDatabase
    data_dir: Path
    performance_metrics: CollectorPerformanceMetrics | None = None
    # Внешний read-only клиент Twitch (None, если TWITCH_CLIENT_ID/SECRET не заданы).
    twitch: Any = None


def measured_view(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Time an async read method of a module as ``<module_id>:<name>`` in the debug metrics.

    Without metrics (tests, tools) the method runs unchanged. The measured methods must
    not ``await`` anything that yields to other requests, otherwise their counters could
    mix; overlapping measurements of the same method are skipped instead of mixed.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        async def wrapper(self: "BaseModule", *args: Any, **kwargs: Any) -> Any:
            with self.measure_view(name):
                return await func(self, *args, **kwargs)

        return wrapper

    return decorator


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
        self.db = ModuleDatabase(
            self.module_id,
            ctx.data_dir,
            performance_metrics=ctx.performance_metrics,
            snapshots_enabled=settings.snapshots_enabled,
        )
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

    # --- диагностика производительности ---------------------------------------------
    # Шаги видны только во вкладке «Производительность» закрытой debug-панели и не
    # меняют поведение модуля: без метрик это пустые контекстные менеджеры.

    def step(self, name: str) -> AbstractContextManager[None]:
        """Measure a named step of the current cycle (wall time and its SQLite share)."""
        metrics = self.ctx.performance_metrics
        return metrics.step(name) if metrics is not None else nullcontext()

    def measure_view(self, name: str) -> AbstractContextManager[None]:
        """Measure one site read (for example ``normalized_view``) as ``<module_id>:<name>``."""
        metrics = self.ctx.performance_metrics
        if metrics is None:
            return nullcontext()
        return metrics.measure(f"{self.module_id}:{name}")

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
        metrics = self.ctx.performance_metrics
        while not self._stopping.is_set():
            if time.monotonic() - last_prune > PRUNE_EVERY_SECONDS:
                last_prune = time.monotonic()
                try:
                    await self.prune()
                except Exception as exc:  # noqa: BLE001 - обслуживание не должно останавливать сбор
                    self.log.warning("Очистка старых снимков не удалась: %s", type(exc).__name__)
            started = utc_now()
            run_id: int | None = None
            try:
                run_id = await self.ctx.core_db.add_run(self.module_id, started, "running")
            except Exception as exc:  # noqa: BLE001 - журнал циклов вторичен по отношению к сбору
                # Сбой общей базы (например, блокировка) не должен навсегда остановить сборщик.
                self.log.warning("Не удалось записать начало цикла: %s", type(exc).__name__)
            cycle_started = time.perf_counter()
            token = metrics.begin_cycle(self.module_id, kind="poll") if metrics else None
            status = "ok"
            message = None
            cancelled = False
            try:
                await self.collect_once()
                self.last_success_at = utc_now()
                self.last_error = None
            except asyncio.CancelledError:
                status = "stopped"
                message = "shutdown"
                cancelled = True
            except Exception as exc:  # noqa: BLE001 - module boundary
                status = "error"
                message = type(exc).__name__
                self.last_error = type(exc).__name__
                # GameApiError/TwitchApiError text is built by the client from the endpoint
                # path and status code only (no query, body, cookie or token), so it is safe to log.
                detail = str(exc) if isinstance(exc, (GameApiError, TwitchApiError)) else type(exc).__name__
                self.log.error("Ошибка цикла сбора: %s", detail)
            finally:
                duration_ms = (time.perf_counter() - cycle_started) * 1000
                self.last_run_duration_ms = round(duration_ms, 2)
                if metrics is not None:
                    metrics.finish_cycle(self.module_id, duration_ms, status=status, kind="poll")
                    if token is not None:
                        metrics.end_context(token)
            if run_id is not None:
                try:
                    await self.ctx.core_db.finish_run(run_id, status, message)
                except Exception as exc:  # noqa: BLE001 - см. комментарий к add_run выше
                    self.log.warning("Не удалось записать итог цикла: %s", type(exc).__name__)
            if cancelled:
                raise asyncio.CancelledError
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=max(MIN_INTERVAL_SECONDS, self.interval_seconds)
                )
            except asyncio.TimeoutError:
                pass

    def player_logins(self, payload: Any) -> set[str]:
        return extract_logins(payload)

    async def save_snapshot(self, endpoint: str, payload: Any) -> None:
        with self.step("snapshot_db"):
            result = await self.db.save_snapshot(endpoint, payload)
        with self.step("snapshot_players"):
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
            "has_issue": bool(self.last_error),
        }

    async def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return await self.db.recent_snapshots(limit)

    async def player_profile(self, login: str) -> dict[str, Any]:
        # Profiles must be built from an explicit, reviewed public schema.
        # Never scan arbitrary raw snapshots for a login: a response can contain
        # fields scoped to the authenticated transport session.
        return {"available": False, "stats": {}, "observations": [], "events": []}

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int | None]]:
        """Return per-login counters used by the cross-module guild ranking.

        Implementations must aggregate only their own database and return a
        compact mapping keyed by normalized player login. None means that a
        metric is not yet known; zero is reserved for a confirmed absence.
        """
        return {}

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
