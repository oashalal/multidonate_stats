from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any


class RequestMetrics:
    """In-memory request timing; route templates only, never query strings or bodies."""

    def __init__(
        self,
        recent_limit: int = 100,
        sample_limit: int = 2000,
        timeline_minutes: int = 60,
    ):
        self.started_monotonic = time.monotonic()
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.sample_limit = max(1, int(sample_limit))
        self.timeline_minutes = max(1, int(timeline_minutes))
        self._lock = threading.Lock()
        self._total = 0
        self._total_duration_ms = 0.0
        self._max_duration_ms = 0.0
        self._by_status: dict[str, int] = defaultdict(int)
        self._by_route: dict[str, dict[str, Any]] = {}
        self._duration_samples: deque[float] = deque(maxlen=self.sample_limit)
        self._timeline: dict[int, dict[str, float | int]] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=max(1, recent_limit))

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float | None:
        """Nearest-rank percentile (P95 is the ceil(0.95 * N)-th ordered value)."""
        if not values:
            return None
        ordered = sorted(values)
        rank = max(1, math.ceil(float(percentile) * len(ordered)))
        return round(ordered[min(len(ordered) - 1, rank - 1)], 2)

    @staticmethod
    def _average(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 2) if values else None

    def record(self, method: str, route: str, status_code: int, duration_ms: float) -> None:
        key = f"{method.upper()} {route or '/unknown'}"
        status_group = f"{int(status_code) // 100}xx"
        now = datetime.now(timezone.utc)
        timestamp = now.isoformat(timespec="milliseconds")
        minute = int(now.timestamp() // 60)
        duration = max(0.0, float(duration_ms))
        with self._lock:
            self._total += 1
            self._total_duration_ms += duration
            self._max_duration_ms = max(self._max_duration_ms, duration)
            self._by_status[status_group] += 1
            stats = self._by_route.setdefault(key, {
                "requests": 0,
                "errors": 0,
                "total_duration_ms": 0.0,
                "max_duration_ms": 0.0,
                "samples": deque(maxlen=self.sample_limit),
            })
            stats["requests"] += 1
            if status_code >= 400:
                stats["errors"] += 1
            stats["total_duration_ms"] += duration
            stats["max_duration_ms"] = max(float(stats["max_duration_ms"]), duration)
            stats["samples"].append(duration)
            self._duration_samples.append(duration)

            bucket = self._timeline.setdefault(minute, {"requests": 0, "total_duration_ms": 0.0})
            bucket["requests"] = int(bucket["requests"]) + 1
            bucket["total_duration_ms"] = float(bucket["total_duration_ms"]) + duration
            oldest_minute = minute - self.timeline_minutes + 1
            for old_minute in tuple(self._timeline):
                if old_minute < oldest_minute:
                    self._timeline.pop(old_minute, None)

            self._recent.append({
                "at": timestamp,
                "method": method.upper(),
                "route": route or "/unknown",
                "status": int(status_code),
                "duration_ms": round(duration, 2),
            })

    def snapshot(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        current_minute = int(now.timestamp() // 60)
        with self._lock:
            duration_samples = list(self._duration_samples)
            latency = {
                "sample_count": len(duration_samples),
                "sample_limit": self.sample_limit,
                "window_average_duration_ms": self._average(duration_samples),
                "p50_duration_ms": self._percentile(duration_samples, 0.50),
                "p95_duration_ms": self._percentile(duration_samples, 0.95),
                "window_max_duration_ms": round(max(duration_samples), 2) if duration_samples else None,
                "average_since_start_ms": round(self._total_duration_ms / self._total, 2) if self._total else None,
                "max_since_start_duration_ms": round(self._max_duration_ms, 2) if self._total else None,
            }

            routes = []
            for route, values in self._by_route.items():
                requests = int(values["requests"])
                samples = list(values["samples"])
                routes.append({
                    "route": route,
                    "requests": requests,
                    "errors": int(values["errors"]),
                    # Preserve the original lifetime average and max for compatibility.
                    "average_duration_ms": round(float(values["total_duration_ms"]) / max(1, requests), 2),
                    "max_duration_ms": round(float(values["max_duration_ms"]), 2),
                    # Percentiles and window averages use the last sample_limit requests per route.
                    "window_sample_count": len(samples),
                    "window_average_duration_ms": self._average(samples),
                    "p50_duration_ms": self._percentile(samples, 0.50),
                    "p95_duration_ms": self._percentile(samples, 0.95),
                    "window_max_duration_ms": round(max(samples), 2) if samples else None,
                })
            routes.sort(key=lambda item: (-item["requests"], item["route"]))

            timeline = []
            first_minute = current_minute - self.timeline_minutes + 1
            for minute in range(first_minute, current_minute + 1):
                bucket = self._timeline.get(minute)
                count = int(bucket["requests"]) if bucket else 0
                total = float(bucket["total_duration_ms"]) if bucket else 0.0
                timestamp = datetime.fromtimestamp(minute * 60, timezone.utc)
                timeline.append({
                    "at": timestamp.isoformat(timespec="minutes"),
                    "requests": count,
                    "average_duration_ms": round(total / count, 2) if count else None,
                })

            recent = list(reversed(self._recent))
            total = self._total
            by_status = dict(sorted(self._by_status.items()))
            total_duration = self._total_duration_ms

        return {
            "total_requests": total,
            "by_status": by_status,
            "latency": latency,
            "routes": routes,
            "latency_timeline": timeline,
            "recent": recent,
            "uptime_seconds": round(max(0.0, time.monotonic() - self.started_monotonic), 1),
            "started_at": self.started_at,
            "average_since_start_ms": round(total_duration / total, 2) if total else None,
        }


def route_metric_template(route: Any) -> str:
    """Return a router template; never fall back to an arbitrary request URL path."""
    value = getattr(route, "path", None)
    return value if isinstance(value, str) and value.startswith("/") else "<unmatched>"
