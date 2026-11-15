from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import Any

import httpx

from .config import Settings, clean_token
from .performance import CollectorPerformanceMetrics


class TwitchApiError(RuntimeError):
    """Error text contains only the endpoint path and status/exception type, never URL or body."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


TWITCH_API_BASE = "https://api.twitch.tv/helix"
TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
# Только эти публичные GET-маршруты Helix подтверждены документацией и нужны сборщику.
ALLOWED_PATHS = frozenset({"/users", "/streams", "/channels/followers"})
USER_AGENT = "MultidonateStatsCollector/0.3 (read-only)"
# Токен обновляется заранее, чтобы запрос не ушёл с истекающим токеном.
TOKEN_REFRESH_MARGIN_SECONDS = 120.0
DEFAULT_COOLDOWN_SECONDS = 30.0
MAX_COOLDOWN_SECONDS = 300.0

Params = Sequence[tuple[str, str]]


class TwitchApiClient:
    """Read-only Twitch Helix client with an app access token (client credentials).

    The only non-GET request is the OAuth token exchange against id.twitch.tv; every
    Helix call is a GET to one of ``ALLOWED_PATHS``. It is independent of ``GameApiClient``
    and never receives the game session cookie.
    """

    def __init__(
        self,
        settings: Settings,
        performance_metrics: CollectorPerformanceMetrics | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not settings.twitch_configured:
            raise ValueError("Нужны TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET (или временно TWITCH_APP_TOKEN)")
        self.settings = settings
        self.performance_metrics = performance_metrics
        self.log = logging.getLogger("twitch_api")
        self._client_id = settings.twitch_client_id
        self._client_secret = settings.twitch_client_secret
        # Секрет приоритетнее: токен получается и обновляется сам. Статический токен — запасной
        # режим без обновления; при его истечении Twitch вернёт 401, и нужен новый токен.
        self._static_token = "" if self._client_secret else clean_token(settings.twitch_app_token)
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._pace_lock = asyncio.Lock()
        self._last_request_at = 0.0
        self._cooldown_until = 0.0
        self._client = httpx.AsyncClient(
            base_url=TWITCH_API_BASE,
            headers={
                "Client-Id": self._client_id,
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            timeout=httpx.Timeout(settings.http_timeout_seconds, connect=10.0),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _pace(self) -> None:
        async with self._pace_lock:
            now = time.monotonic()
            delay = max(
                self.settings.twitch_request_gap_seconds - (now - self._last_request_at),
                self._cooldown_until - now,
            )
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request_at = time.monotonic()

    def _start_cooldown(self, response: httpx.Response) -> None:
        """429: pause all Twitch requests until the limit window resets."""
        seconds = DEFAULT_COOLDOWN_SECONDS
        try:
            seconds = float(response.headers.get("retry-after", ""))
        except ValueError:
            try:
                # Twitch documents Ratelimit-Reset as a Unix timestamp (seconds).
                seconds = float(response.headers.get("ratelimit-reset", "")) - time.time()
            except ValueError:
                pass
        seconds = min(max(seconds, self.settings.twitch_request_gap_seconds), MAX_COOLDOWN_SECONDS)
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)

    async def _ensure_token(self) -> str:
        if self._static_token:
            return self._static_token
        async with self._token_lock:
            if self._token and time.monotonic() < self._token_expires_at:
                return self._token
            await self._pace()
            try:
                response = await self._client.post(
                    TWITCH_TOKEN_URL,
                    data={
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                        "grant_type": "client_credentials",
                    },
                )
            except httpx.HTTPError as exc:
                # httpx exceptions retain request objects (URL, body): do not chain or log them.
                raise TwitchApiError(f"token: {type(exc).__name__}") from None
            if response.status_code in (429, 503):
                self._start_cooldown(response)
            if response.status_code != 200:
                raise TwitchApiError(
                    f"token: HTTP {response.status_code}; проверьте TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET",
                    response.status_code,
                )
            try:
                body = response.json()
                token = body["access_token"]
                lifetime = float(body.get("expires_in", 3600))
            except (ValueError, KeyError, TypeError):
                raise TwitchApiError("token: некорректный ответ") from None
            if not isinstance(token, str) or not token:
                raise TwitchApiError("token: некорректный ответ")
            self._token = token
            self._token_expires_at = time.monotonic() + max(lifetime - TOKEN_REFRESH_MARGIN_SECONDS, 30.0)
            return token

    def _raise_for_status(self, response: httpx.Response, path: str) -> None:
        code = response.status_code
        if code in (401, 403):
            hint = "TWITCH_APP_TOKEN истёк или не подходит к TWITCH_CLIENT_ID" if self._static_token else "проверьте TWITCH_CLIENT_ID/TWITCH_CLIENT_SECRET и права токена"
            raise TwitchApiError(f"{path}: HTTP {code}; {hint}", code)
        if code in (429, 503):
            self._start_cooldown(response)
            raise TwitchApiError(f"{path}: HTTP {code}; запросы приостановлены", code)
        if code >= 400 or 300 <= code < 400:
            # The body can echo requested logins; keep only the endpoint and status code.
            raise TwitchApiError(f"{path}: HTTP {code}", code)

    async def get_json(self, path: str, params: Params | None = None) -> Any:
        """GET one allowed Helix endpoint. ``params`` is a list of pairs so keys can repeat."""
        if path not in ALLOWED_PATHS:
            raise ValueError("Разрешены только подтверждённые маршруты Twitch Helix")
        started = time.perf_counter()
        try:
            response: httpx.Response | None = None
            for attempt in range(2):
                token = await self._ensure_token()
                await self._pace()
                try:
                    response = await self._client.get(
                        path, params=list(params or []), headers={"Authorization": f"Bearer {token}"},
                    )
                except httpx.HTTPError as exc:
                    raise TwitchApiError(f"{path}: {type(exc).__name__}") from None
                if response.status_code == 401 and attempt == 0 and not self._static_token:
                    # Token revoked or expired early: drop it and retry once with a fresh one.
                    self._token = None
                    continue
                break
            assert response is not None
            self._raise_for_status(response, path)
            try:
                data = response.json()
            except ValueError:
                raise TwitchApiError(f"{path}: ответ не является JSON") from None
            self.log.debug("GET %s -> %s", path, response.status_code)
            return data
        finally:
            if self.performance_metrics is not None:
                self.performance_metrics.record("http_ms", (time.perf_counter() - started) * 1000)
