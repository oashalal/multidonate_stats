from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import deque
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any


_CURRENT_MODULE: ContextVar[str | None] = ContextVar("collector_performance_module", default=None)
PHASES = ("http_ms", "parse_ms", "db_ms", "processing_ms", "total_ms")


class CollectorPerformanceMetrics:
    """Bounded, in-memory timing metrics for collectors and event-loop scheduling."""

    def __init__(self, *, cycle_history: int = 100, lag_history: int = 600, lag_interval: float = 0.1):
        self.cycle_history = max(1, int(cycle_history))
        self.lag_history = max(1, int(lag_history))
        self.lag_interval = max(0.05, float(lag_interval))
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, float | str]] = {}
        self._cycles: dict[str, deque[dict[str, Any]]] = {}
        self._cycle_totals: dict[str, int] = {}
        self._recent_cycles: deque[dict[str, Any]] = deque(maxlen=self.cycle_history)
        self._lag_samples: deque[dict[str, Any]] = deque(maxlen=self.lag_history)
        self._lag_total_samples = 0

    def begin_cycle(self, module_id: str, *, kind: str = "poll") -> Token:
        token = _CURRENT_MODULE.set(module_id)
        with self._lock:
            self._active[module_id] = {
                "kind": kind,
                "http_ms": 0.0,
                "parse_ms": 0.0,
                "db_ms": 0.0,
            }
        return token

    @staticmethod
    def end_context(token: Token) -> None:
        _CURRENT_MODULE.reset(token)

    def record(self, phase: str, duration_ms: float) -> None:
        """Add a synchronous or awaited phase to the active module cycle."""
        if phase not in {"http_ms", "parse_ms", "db_ms"}:
            return
        module_id = _CURRENT_MODULE.get()
        if not module_id:
            return
        try:
            duration = max(0.0, float(duration_ms))
        except (TypeError, ValueError):
            return
        with self._lock:
            active = self._active.get(module_id)
            if active is not None:
                active[phase] = float(active.get(phase, 0.0)) + duration

    def finish_cycle(
        self,
        module_id: str,
        total_ms: float,
        *,
        status: str = "ok",
        kind: str = "poll",
    ) -> dict[str, Any]:
        total = max(0.0, float(total_ms))
        with self._lock:
            phases = self._active.pop(module_id, {})
            http_ms = float(phases.get("http_ms", 0.0))
            parse_ms = float(phases.get("parse_ms", 0.0))
            db_ms = float(phases.get("db_ms", 0.0))
            processing_ms = max(0.0, total - http_ms - parse_ms - db_ms)
            sample = {
                "module": module_id,
                "kind": str(phases.get("kind", kind)),
                "status": status,
                "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "http_ms": round(http_ms, 2),
                "parse_ms": round(parse_ms, 2),
                "db_ms": round(db_ms, 2),
                "processing_ms": round(processing_ms, 2),
                "total_ms": round(total, 2),
            }
            history = self._cycles.setdefault(module_id, deque(maxlen=self.cycle_history))
            history.append(sample)
            self._cycle_totals[module_id] = self._cycle_totals.get(module_id, 0) + 1
            self._recent_cycles.append(sample)
            return dict(sample)

    def record_event_loop_lag(self, lag_ms: float) -> None:
        lag = max(0.0, float(lag_ms))
        sample = {
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "lag_ms": round(lag, 2),
        }
        with self._lock:
            self._lag_samples.append(sample)
            self._lag_total_samples += 1

    async def monitor_event_loop(self) -> None:
        """Sample scheduler delay 10 times/sec; a late wake-up indicates loop blocking."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.lag_interval
        while True:
            await asyncio.sleep(max(0.0, deadline - loop.time()))
            now = loop.time()
            self.record_event_loop_lag(max(0.0, now - deadline) * 1000)
            deadline += self.lag_interval
            if deadline <= now:
                deadline = now + self.lag_interval

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        index = min(len(ordered) - 1, max(0, math.ceil(percentile * len(ordered)) - 1))
        return round(ordered[index], 2)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            modules: dict[str, Any] = {}
            for module_id, history in self._cycles.items():
                samples = list(history)
                phases: dict[str, Any] = {}
                for phase in PHASES:
                    values = [float(item[phase]) for item in samples]
                    phases[phase] = {
                        "avg_ms": round(sum(values) / len(values), 2) if values else None,
                        "p95_ms": self._percentile(values, 0.95),
                        "max_ms": round(max(values), 2) if values else None,
                    }
                modules[module_id] = {
                    "cycles_total": self._cycle_totals.get(module_id, len(samples)),
                    "window_samples": len(samples),
                    "last": dict(samples[-1]) if samples else None,
                    "phases": phases,
                    "recent": [dict(item) for item in samples[-20:]],
                }

            lag_samples = list(self._lag_samples)
            lag_values = [float(item["lag_ms"]) for item in lag_samples]
            lag = {
                "sample_interval_ms": round(self.lag_interval * 1000, 1),
                "window_seconds": round(len(lag_samples) * self.lag_interval, 1),
                "samples_total": self._lag_total_samples,
                "samples": lag_samples,
                "avg_ms": round(sum(lag_values) / len(lag_values), 2) if lag_values else None,
                "p50_ms": self._percentile(lag_values, 0.50),
                "p95_ms": self._percentile(lag_values, 0.95),
                "max_ms": round(max(lag_values), 2) if lag_values else None,
                "over_50_ms": sum(1 for value in lag_values if value >= 50),
                "over_100_ms": sum(1 for value in lag_values if value >= 100),
            }
            recent = [dict(item) for item in reversed(self._recent_cycles)]
        return {"modules": modules, "event_loop": lag, "recent_cycles": recent}
