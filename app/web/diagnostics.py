from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any


class RequestMetrics:
    """Small in-memory HTTP metrics collector; stores route templates, never query strings."""

    def __init__(self, recent_limit: int = 100):
        self.started_monotonic = time.monotonic()
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._lock = threading.Lock()
        self._total = 0
        self._by_status: dict[str, int] = defaultdict(int)
        self._by_route: dict[str, dict[str, float | int]] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=max(1, recent_limit))

    def record(self, method: str, route: str, status_code: int, duration_ms: float) -> None:
        key = f"{method.upper()} {route or '/unknown'}"
        status_group = f"{int(status_code) // 100}xx"
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._total += 1
            self._by_status[status_group] += 1
            stats = self._by_route.setdefault(key, {"requests": 0, "errors": 0, "total_duration_ms": 0.0, "max_duration_ms": 0.0})
            stats["requests"] += 1
            if status_code >= 400:
                stats["errors"] += 1
            stats["total_duration_ms"] += max(0.0, float(duration_ms))
            stats["max_duration_ms"] = max(float(stats["max_duration_ms"]), max(0.0, float(duration_ms)))
            self._recent.append({"at": at, "method": method.upper(), "route": route or "/unknown", "status": int(status_code), "duration_ms": round(max(0.0, float(duration_ms)), 2)})

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            routes = []
            for route, values in self._by_route.items():
                requests = int(values["requests"])
                routes.append({"route": route, "requests": requests, "errors": int(values["errors"]), "average_duration_ms": round(float(values["total_duration_ms"]) / max(1, requests), 2), "max_duration_ms": round(float(values["max_duration_ms"]), 2)})
            routes.sort(key=lambda item: (-item["requests"], item["route"]))
            return {"total_requests": self._total, "by_status": dict(sorted(self._by_status.items())), "routes": routes, "recent": list(reversed(self._recent)), "uptime_seconds": round(max(0.0, time.monotonic() - self.started_monotonic), 1), "started_at": self.started_at}


def route_metric_template(route: Any) -> str:
    """Return a router template; never fall back to an arbitrary request URL path."""
    value = getattr(route, "path", None)
    return value if isinstance(value, str) and value.startswith("/") else "<unmatched>"
