from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any


_CURRENT_MODULE: ContextVar[str | None] = ContextVar("collector_performance_module", default=None)
PHASES = ("http_ms", "parse_ms", "db_ms", "processing_ms", "total_ms")
# Измерения чтения (запросы сайта) не должны вытеснять циклы сбора из общего списка последних циклов.
VIEW_KIND = "view"
# Шаги задаются константами в коде модулей; предел защищает память от ошибочных динамических имён.
MAX_STEPS_PER_CYCLE = 40
MAX_STEP_NAME_LENGTH = 48


class CollectorPerformanceMetrics:
    """Bounded, in-memory timing metrics for collectors and event-loop scheduling."""

    def __init__(self, *, cycle_history: int = 100, lag_history: int = 600, lag_interval: float = 0.1):
        self.cycle_history = max(1, int(cycle_history))
        self.lag_history = max(1, int(lag_history))
        self.lag_interval = max(0.05, float(lag_interval))
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}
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
                "steps": {},
            }
        return token

    @staticmethod
    def end_context(token: Token) -> None:
        _CURRENT_MODULE.reset(token)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Measure a named step of the active cycle: wall time and its SQLite share.

        Outside a cycle this does nothing. A step entered several times in one cycle
        accumulates. Steps are independent counters: nesting one step inside another
        counts the inner time in both.
        """
        module_id = _CURRENT_MODULE.get()
        if not module_id:
            yield
            return
        started = time.perf_counter()
        db_before = self._active_phase(module_id, "db_ms")
        try:
            yield
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            db_spent = max(0.0, self._active_phase(module_id, "db_ms") - db_before)
            self._add_step(module_id, name, elapsed, db_spent)

    @contextmanager
    def measure(self, module_id: str, *, kind: str = VIEW_KIND) -> Iterator[None]:
        """Measure one synchronous unit of work (for example a site request) as a cycle.

        If a measurement with the same id is already running, the nested call is not
        measured, so overlapping requests never overwrite each other's counters.
        """
        with self._lock:
            busy = module_id in self._active
        if busy:
            yield
            return
        token = self.begin_cycle(module_id, kind=kind)
        started = time.perf_counter()
        status = "ok"
        try:
            yield
        except BaseException:
            status = "error"
            raise
        finally:
            self.finish_cycle(module_id, (time.perf_counter() - started) * 1000, status=status, kind=kind)
            self.end_context(token)

    def _active_phase(self, module_id: str, phase: str) -> float:
        with self._lock:
            active = self._active.get(module_id)
            return float(active.get(phase, 0.0)) if active is not None else 0.0

    def _add_step(self, module_id: str, name: str, total_ms: float, db_ms: float) -> None:
        label = str(name)[:MAX_STEP_NAME_LENGTH]
        with self._lock:
            active = self._active.get(module_id)
            if active is None:
                return
            steps = active["steps"]
            if label not in steps and len(steps) >= MAX_STEPS_PER_CYCLE:
                return
            entry = steps.setdefault(label, {"total_ms": 0.0, "db_ms": 0.0, "calls": 0})
            entry["total_ms"] += max(0.0, total_ms)
            entry["db_ms"] += max(0.0, db_ms)
            entry["calls"] += 1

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
            steps = {
                name: {
                    "total_ms": round(float(entry["total_ms"]), 2),
                    "db_ms": round(float(entry["db_ms"]), 2),
                    "calls": int(entry["calls"]),
                }
                for name, entry in dict(phases.get("steps", {})).items()
            }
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
                "steps": steps,
            }
            history = self._cycles.setdefault(module_id, deque(maxlen=self.cycle_history))
            history.append(sample)
            self._cycle_totals[module_id] = self._cycle_totals.get(module_id, 0) + 1
            if sample["kind"] != VIEW_KIND:
                self._recent_cycles.append(sample)
            return self._copy_sample(sample)

    @staticmethod
    def _copy_sample(sample: dict[str, Any]) -> dict[str, Any]:
        copied = dict(sample)
        copied["steps"] = {name: dict(entry) for name, entry in sample.get("steps", {}).items()}
        return copied

    def _summarize_steps(self, samples: list[dict[str, Any]]) -> dict[str, Any]:
        """Aggregate per-step timings over the cycles in which each step ran."""
        names = {name for sample in samples for name in sample.get("steps", {})}
        last_steps = samples[-1].get("steps", {}) if samples else {}
        summary: dict[str, Any] = {}
        for name in names:
            present = [sample["steps"][name] for sample in samples if name in sample.get("steps", {})]
            totals = [float(entry["total_ms"]) for entry in present]
            db_values = [float(entry["db_ms"]) for entry in present]
            summary[name] = {
                "cycles": len(present),
                "calls_avg": round(sum(int(entry["calls"]) for entry in present) / len(present), 2),
                "last": dict(last_steps[name]) if name in last_steps else None,
                "total_ms": {
                    "avg_ms": round(sum(totals) / len(totals), 2),
                    "p95_ms": self._percentile(totals, 0.95),
                    "max_ms": round(max(totals), 2),
                },
                "db_ms": {
                    "avg_ms": round(sum(db_values) / len(db_values), 2),
                    "p95_ms": self._percentile(db_values, 0.95),
                    "max_ms": round(max(db_values), 2),
                },
            }
        return summary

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
                    "last": self._copy_sample(samples[-1]) if samples else None,
                    "phases": phases,
                    "steps": self._summarize_steps(samples),
                    "recent": [self._copy_sample(item) for item in samples[-20:]],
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
            recent = [self._copy_sample(item) for item in reversed(self._recent_cycles)]
        return {"modules": modules, "event_loop": lag, "recent_cycles": recent}
