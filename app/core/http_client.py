from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .config import Settings
from .performance import CollectorPerformanceMetrics


class GameApiError(RuntimeError):
    pass


class GameApiNotFound(GameApiError):
    """The requested public game record does not exist (HTTP 404)."""



# Пауза после ответов «слишком часто / сервис недоступен», если сервер не прислал Retry-After.
DEFAULT_COOLDOWN_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 900.0
USER_AGENT = "MultidonateStatsCollector/0.3 (read-only)"


class GameApiClient:
    """Read-only client: intentionally exposes GET and SSE only, never POST."""

    def __init__(self, settings: Settings, performance_metrics: CollectorPerformanceMetrics | None = None):
        if not settings.game_lsid:
            raise ValueError("GAME_LSID не задан: заполните .env")
        if not settings.game_channel:
            raise ValueError("GAME_CHANNEL не задан: заполните .env")
        self.settings = settings
        self.performance_metrics = performance_metrics
        self.log = logging.getLogger("game_api")
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_requests)
        self._pace_lock = asyncio.Lock()
        self._last_request_at = 0.0
        self._cooldown_until = 0.0
        # Base URL is the origin only; _check_path adds /c/{channel} exactly once.
        self._client = httpx.AsyncClient(
            base_url=settings.game_origin,
            headers={
                "Cookie": f"lsid={settings.game_lsid}",
                "Accept": "application/json, text/event-stream;q=0.9, */*;q=0.1",
                "User-Agent": USER_AGENT,
            },
            timeout=httpx.Timeout(settings.http_timeout_seconds, connect=10.0),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=max(4, settings.max_concurrent_requests + 2), max_keepalive_connections=4),
        )

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _safe_path(path: str) -> str:
        """Strip query parameters so session tokens and player lookup lists never reach logs."""
        return path.split("?", 1)[0]

    def _check_path(self, path: str) -> str:
        if not path.startswith("/api/"):
            raise ValueError("Разрешены только API paths вида /api/...")
        if ".." in path or "\\" in path:
            raise ValueError("Недопустимый API path")
        return f"/c/{self.settings.game_channel}{path}"

    async def _pace(self) -> None:
        async with self._pace_lock:
            now = time.monotonic()
            delay = max(
                self.settings.request_gap_seconds - (now - self._last_request_at),
                self._cooldown_until - now,
            )
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request_at = time.monotonic()

    def _start_cooldown(self, response: httpx.Response) -> None:
        """Respect 429/503: pause *all* requests, not only the failing endpoint."""
        try:
            seconds = float(response.headers.get("retry-after", ""))
        except ValueError:
            seconds = DEFAULT_COOLDOWN_SECONDS
        seconds = min(max(seconds, self.settings.request_gap_seconds), MAX_COOLDOWN_SECONDS)
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)

    def _raise_for_status(self, response: httpx.Response, safe_path: str, prefix: str = "") -> None:
        """Convert unexpected statuses into GameApiError without leaking bodies or URLs."""
        code = response.status_code
        if code == 404:
            raise GameApiNotFound(f"{safe_path}: HTTP 404")
        if code in (401, 403):
            raise GameApiError(f"{prefix}{safe_path}: HTTP {code}; проверьте права доступа и настройки сессии")
        if 300 <= code < 400:
            # Redirects are disabled on purpose; the usual cause is an expired session.
            raise GameApiError(f"{prefix}{safe_path}: HTTP {code} (redirect); возможно, сессия устарела")
        if code in (429, 503):
            self._start_cooldown(response)
            raise GameApiError(f"{prefix}{safe_path}: HTTP {code}; запросы приостановлены")
        if code >= 400:
            # Response bodies can contain session-specific diagnostics.
            # Keep only the public endpoint and status code in logs.
            raise GameApiError(f"{prefix}{safe_path}: HTTP {code}")

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        path = self._check_path(path)
        safe_path = self._safe_path(path)
        cycle_started = time.perf_counter()
        parse_ms = 0.0
        try:
            async with self._semaphore:
                await self._pace()
                try:
                    response = await self._client.get(path, params=params)
                    self._raise_for_status(response, safe_path)
                    parse_started = time.perf_counter()
                    try:
                        data = response.json()
                    except ValueError:  # json.JSONDecodeError is a subclass
                        raise GameApiError(f"{safe_path}: ответ не является JSON") from None
                    finally:
                        parse_elapsed = (time.perf_counter() - parse_started) * 1000
                        parse_ms += parse_elapsed
                        if self.performance_metrics is not None:
                            self.performance_metrics.record("parse_ms", parse_elapsed)
                    elapsed = (time.perf_counter() - cycle_started) * 1000
                    self.log.debug("GET %s -> %s (%.0f ms)", safe_path, response.status_code, elapsed)
                    return data
                except httpx.HTTPError as exc:
                    # Never echo the exception string: httpx may include a full URL
                    # with query parameters such as requested player logins.
                    raise GameApiError(f"{safe_path}: {type(exc).__name__}") from None
        finally:
            if self.performance_metrics is not None:
                http_ms = max(0.0, (time.perf_counter() - cycle_started) * 1000 - parse_ms)
                self.performance_metrics.record("http_ms", http_ms)

    async def stream_sse(self, path: str) -> AsyncIterator[dict[str, str]]:
        """Yield SSE event objects: {event, data, id, retry}. Reconnect is caller's job."""
        path = self._check_path(path)
        safe_path = self._safe_path(path)
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
        # Долгоживущий поток: ограничиваем только паузу между порциями данных, чтобы
        # «зависшее» соединение было замечено и пересоздано вызывающим кодом.
        timeout = httpx.Timeout(
            connect=10.0, write=10.0, pool=10.0, read=self.settings.sse_idle_timeout_seconds,
        )
        await self._pace()  # соблюдаем общий интервал и паузу после 429/503
        try:
            async with self._client.stream("GET", path, headers=headers, timeout=timeout) as response:
                self._raise_for_status(response, safe_path, prefix="SSE ")
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" not in content_type:
                    raise GameApiError(f"SSE {safe_path}: ожидался text/event-stream, получен {content_type or 'unknown content-type'}")
                event: dict[str, str] = {"event": "message", "data": "", "id": "", "retry": ""}
                async for line in response.aiter_lines():
                    if line == "":
                        if event["data"] or event["event"] != "message":
                            yield event
                        event = {"event": "message", "data": "", "id": "", "retry": ""}
                        continue
                    if line.startswith(":"):
                        continue
                    field, sep, value = line.partition(":")
                    if sep and value.startswith(" "):
                        value = value[1:]
                    if field == "data":
                        event["data"] = event["data"] + ("\n" if event["data"] else "") + value
                    elif field in {"event", "id", "retry"}:
                        event[field] = value
                if event["data"]:
                    yield event
        except httpx.HTTPError as exc:
            # httpx exceptions retain Request/URL objects. Do not chain or log them.
            raise GameApiError(f"SSE {safe_path}: {type(exc).__name__}") from None
