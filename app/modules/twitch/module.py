from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.config import settings
from app.core.module import BaseModule, measured_view
from app.core.twitch_client import TwitchApiError
from app.core.utils import is_number, utc_now

# Логин Twitch — латиница, цифры и «_», до 25 символов. Игровой логин может содержать также
# «.» и «-»: такого аккаунта на Twitch быть не может, а один некорректный логин роняет весь
# запрос Get Users (HTTP 400), поэтому такие логины на Twitch не отправляются.
TWITCH_LOGIN_RE = re.compile(r"^[a-z0-9_]{1,25}$")
# Helix принимает не более 100 логинов в Get Users и Get Streams.
HELIX_LOGIN_BATCH = 100
# Верхняя граница запросов Get Users за цикл (до 500 логинов): первичный разбор реестра
# растягивается на несколько циклов и не создаёт всплеск запросов. Очередь распределяется
# стабильным hash-порядком, чтобы первые циклы не сканировали только начало алфавита.
USERS_BATCHES_PER_CYCLE = 5
# Игроки без аккаунта на Twitch перепроверяются редко: ник может появиться позже.
MISSING_RECHECK_SECONDS = 7 * 24 * 3600
# Список «в эфире» старше этого числа интервалов считается устаревшим и не показывается.
STALE_LIVE_INTERVALS = 3
MIN_LIVE_FRESH_SECONDS = 900
MAX_TITLE_LENGTH = 200
MAX_GAME_LENGTH = 100
BROADCASTER_TYPES = frozenset({"affiliate", "partner"})
# После этих ответов Twitch нет смысла продолжать цикл: проблема общая (ключи, лимит, сервис).
CYCLE_ABORT_STATUSES = frozenset({401, 403, 429, 503})
# Для отдельного канала 400/404 — «отравленная запись»: пропускаем её до следующего TTL,
# чтобы она не блокировала очередь обновления остальных.
SKIP_CHANNEL_STATUSES = frozenset({400, 404})


def _ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _scan_order_key(login: str) -> bytes:
    """Stable pseudo-random order keeps early scan batches from favoring alphabetic prefixes."""
    return hashlib.blake2s(login.casefold().encode("utf-8"), digest_size=8).digest()


def _clip(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] if text else None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class TwitchModule(BaseModule):
    module_id = "twitch"
    display_name = "Twitch"
    description = "Фолловеры и трансляции игроков на Twitch; ник в игре совпадает с ником на twitch.tv."
    interval_seconds = 300

    def __init__(self, ctx):
        super().__init__(ctx)
        self.interval_seconds = settings.twitch_interval_seconds
        self.followers_batch_size = settings.twitch_followers_batch_size
        self.followers_ttl_seconds = settings.twitch_followers_ttl_seconds

    async def on_initialize(self) -> None:
        db = self.db.db
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS twitch_channels (
                login TEXT PRIMARY KEY COLLATE NOCASE,
                twitch_id TEXT,
                display_name TEXT,
                broadcaster_type TEXT,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'found', 'missing')),
                checked_at TEXT,
                followers INTEGER,
                followers_checked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_twitch_channels_status
                ON twitch_channels(status, checked_at);
            CREATE INDEX IF NOT EXISTS idx_twitch_channels_followers_due
                ON twitch_channels(status, followers_checked_at);
            CREATE INDEX IF NOT EXISTS idx_twitch_channels_followers
                ON twitch_channels(followers DESC);
            CREATE TABLE IF NOT EXISTS twitch_streams (
                login TEXT PRIMARY KEY COLLATE NOCASE,
                stream_id TEXT,
                title TEXT,
                game_name TEXT,
                viewer_count INTEGER NOT NULL,
                started_at TEXT,
                language TEXT,
                observed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_twitch_streams_viewers
                ON twitch_streams(viewer_count DESC);
            """
        )
        db.commit()

    # --- сбор ----------------------------------------------------------------------------

    async def collect_once(self) -> None:
        twitch = self.ctx.twitch
        if twitch is None:
            # Ключи Twitch не заданы: модуль неактивен и не делает запросов.
            self.log.debug("TWITCH_CLIENT_ID/SECRET не заданы: цикл пропущен")
            return
        with self.step("sync_players"):
            self._sync_players()
        failure: TwitchApiError | None = None
        for name, phase in (
            ("resolve_users", self._resolve_users),
            ("followers", self._refresh_followers),
            ("streams", self._refresh_streams),
        ):
            try:
                with self.step(name):
                    await phase(twitch)
            except TwitchApiError as exc:
                # Текст ошибки собран клиентом из пути и статуса, без токена и параметров.
                self.log.warning("Twitch: этап %s не выполнен: %s", name, exc)
                failure = failure or exc
                if exc.status_code in CYCLE_ABORT_STATUSES:
                    break
        if failure is not None:
            raise failure

    def _sync_players(self) -> None:
        """Copy registered game logins that can be Twitch logins; the registry is only read."""
        logins = [login for login in self.ctx.core_db.list_logins() if TWITCH_LOGIN_RE.fullmatch(login)]
        db = self.db.db
        db.executemany("INSERT OR IGNORE INTO twitch_channels(login) VALUES(?)", [(login,) for login in logins])
        db.commit()

    async def _resolve_users(self, twitch) -> None:
        """Get Users: confirm which player logins exist on Twitch and remember their numeric ID."""
        db = self.db.db
        rows = db.execute(
            """SELECT login, status, checked_at FROM twitch_channels
               WHERE status='pending' OR (status='missing' AND checked_at < ?)""",
            (_ago(MISSING_RECHECK_SECONDS),),
        ).fetchall()
        # Pending logins go first. Previously SQLite ordered them by login, so a cycle that
        # could process only 500 entries was strongly biased toward the start of the alphabet.
        # A stable hash spreads the first batches while preserving reproducibility between runs.
        rows = sorted(
            rows,
            key=lambda row: (
                0 if row["status"] == "pending" else 1,
                str(row["checked_at"] or ""),
                _scan_order_key(str(row["login"])),
            ),
        )
        scan_limit = HELIX_LOGIN_BATCH * USERS_BATCHES_PER_CYCLE
        for offset in range(0, min(len(rows), scan_limit), HELIX_LOGIN_BATCH):
            batch = [str(row["login"]) for row in rows[offset:offset + HELIX_LOGIN_BATCH]]
            payload = await twitch.get_json("/users", [("login", login) for login in batch])
            found = self._whitelist_users(payload, set(batch))
            now = utc_now()
            for login in batch:
                info = found.get(login)
                if info:
                    db.execute(
                        """UPDATE twitch_channels
                           SET status='found', twitch_id=?, display_name=?, broadcaster_type=?, checked_at=?
                           WHERE login=?""",
                        (info["twitch_id"], info["display_name"], info["broadcaster_type"], now, login),
                    )
                else:
                    db.execute(
                        """UPDATE twitch_channels
                           SET status='missing', twitch_id=NULL, display_name=NULL, broadcaster_type=NULL,
                               checked_at=?, followers=NULL, followers_checked_at=NULL
                           WHERE login=?""",
                        (now, login),
                    )
                    db.execute("DELETE FROM twitch_streams WHERE login=?", (login,))
            db.commit()

    @staticmethod
    def _whitelist_users(payload: Any, requested: set[str]) -> dict[str, dict[str, Any]]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise TwitchApiError("/users: неожиданная схема ответа")
        found: dict[str, dict[str, Any]] = {}
        for row in data:
            if not isinstance(row, dict):
                continue
            login = row.get("login")
            login = login.strip().lower() if isinstance(login, str) else ""
            twitch_id = row.get("id")
            # Сохраняем только логины, которые мы сами запросили: чужие записи отбрасываются.
            if login not in requested or not (isinstance(twitch_id, str) and twitch_id.isdigit() and len(twitch_id) <= 20):
                continue
            broadcaster_type = row.get("broadcaster_type")
            found[login] = {
                "twitch_id": twitch_id,
                "display_name": _clip(row.get("display_name"), 64),
                "broadcaster_type": broadcaster_type if broadcaster_type in BROADCASTER_TYPES else "",
            }
        return found

    async def _refresh_followers(self, twitch) -> None:
        """Get Channel Followers: only the ``total`` counter is read, oldest checks first."""
        db = self.db.db
        rows = db.execute(
            """SELECT login, twitch_id FROM twitch_channels
               WHERE status='found' AND (followers_checked_at IS NULL OR followers_checked_at < ?)
               ORDER BY followers_checked_at IS NOT NULL, followers_checked_at, login
               LIMIT ?""",
            (_ago(self.followers_ttl_seconds), self.followers_batch_size),
        ).fetchall()
        try:
            for row in rows:
                try:
                    payload = await twitch.get_json(
                        "/channels/followers", [("broadcaster_id", str(row["twitch_id"])), ("first", "1")],
                    )
                except TwitchApiError as exc:
                    if exc.status_code not in SKIP_CHANNEL_STATUSES:
                        raise
                    db.execute(
                        "UPDATE twitch_channels SET followers_checked_at=? WHERE login=?",
                        (utc_now(), row["login"]),
                    )
                    continue
                total = payload.get("total") if isinstance(payload, dict) else None
                if not is_number(total) or total < 0 or int(total) != total:
                    # Неподтверждённая схема не компенсируется выдуманным значением.
                    raise TwitchApiError("/channels/followers: неожиданная схема ответа")
                db.execute(
                    "UPDATE twitch_channels SET followers=?, followers_checked_at=? WHERE login=?",
                    (int(total), utc_now(), row["login"]),
                )
        finally:
            db.commit()

    async def _refresh_streams(self, twitch) -> None:
        """Get Streams: replace the live snapshot only after every chunk was read successfully."""
        db = self.db.db
        logins = [
            str(row["login"])
            for row in db.execute("SELECT login FROM twitch_channels WHERE status='found' ORDER BY login").fetchall()
        ]
        live: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(logins), HELIX_LOGIN_BATCH):
            batch = logins[offset:offset + HELIX_LOGIN_BATCH]
            payload = await twitch.get_json(
                "/streams", [("user_login", login) for login in batch] + [("first", str(HELIX_LOGIN_BATCH))],
            )
            live.update(self._whitelist_streams(payload, set(batch)))
        now = utc_now()
        db.execute("DELETE FROM twitch_streams")
        db.executemany(
            """INSERT INTO twitch_streams(login, stream_id, title, game_name, viewer_count, started_at, language, observed_at)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (login, s["stream_id"], s["title"], s["game_name"], s["viewer_count"], s["started_at"], s["language"], now)
                for login, s in live.items()
            ],
        )
        self.meta_set("streams_updated_at", now)
        db.commit()

    @staticmethod
    def _whitelist_streams(payload: Any, requested: set[str]) -> dict[str, dict[str, Any]]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise TwitchApiError("/streams: неожиданная схема ответа")
        live: dict[str, dict[str, Any]] = {}
        for row in data:
            if not isinstance(row, dict) or row.get("type") != "live":
                continue
            login = row.get("user_login")
            login = login.strip().lower() if isinstance(login, str) else ""
            viewers = row.get("viewer_count")
            if login not in requested or not is_number(viewers) or viewers < 0:
                continue
            stream_id = row.get("id")
            started_at = row.get("started_at")
            language = row.get("language")
            live[login] = {
                "stream_id": stream_id if isinstance(stream_id, str) and stream_id.isdigit() else None,
                "title": _clip(row.get("title"), MAX_TITLE_LENGTH),
                "game_name": _clip(row.get("game_name"), MAX_GAME_LENGTH),
                "viewer_count": int(viewers),
                "started_at": started_at if _parse_time(started_at) else None,
                "language": language if isinstance(language, str) and 0 < len(language) <= 16 else None,
            }
        return live

    # --- чтение ------------------------------------------------------------------------

    def _live_state(self) -> tuple[str | None, bool]:
        """Return (time of the last full live refresh, whether it is fresh enough to show)."""
        updated_at = self.meta_get("streams_updated_at")
        updated = _parse_time(updated_at)
        if updated is None:
            return None, False
        limit = max(self.interval_seconds * STALE_LIVE_INTERVALS, MIN_LIVE_FRESH_SECONDS)
        return updated_at, (datetime.now(timezone.utc) - updated).total_seconds() <= limit

    async def summary(self) -> dict[str, Any]:
        data = await super().summary()
        configured = self.ctx.twitch is not None
        data["configured"] = configured
        if not configured:
            # Без ключей Twitch сбор не идёт: раздел показывается как неактивный.
            data["enabled"] = False
            data["last_success_at"] = None
        return data

    @measured_view("normalized_view")
    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        db = self.db.db
        counts = db.execute(
            """SELECT COUNT(*) AS tracked,
                      COALESCE(SUM(status='found'), 0) AS found,
                      COALESCE(SUM(status='found' AND followers > 0), 0) AS with_followers,
                      COALESCE(SUM(status='pending'), 0) AS pending
               FROM twitch_channels"""
        ).fetchone()
        live_updated_at, live_fresh = self._live_state()
        top = [
            {
                "login": str(row["login"]),
                "display_name": row["display_name"] or str(row["login"]),
                "broadcaster_type": row["broadcaster_type"] or "",
                "followers": int(row["followers"]),
                "live_viewers": int(row["live_viewers"]) if live_fresh and row["live_viewers"] is not None else None,
            }
            for row in db.execute(
                """SELECT c.login, c.display_name, c.broadcaster_type, c.followers, s.viewer_count AS live_viewers
                   FROM twitch_channels c LEFT JOIN twitch_streams s ON s.login=c.login
                   WHERE c.status='found' AND c.followers > 0
                   ORDER BY c.followers DESC, c.login
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        ]
        live: list[dict[str, Any]] = []
        if live_fresh:
            live = [
                {
                    "login": str(row["login"]),
                    "display_name": row["display_name"] or str(row["login"]),
                    "followers": int(row["followers"]) if row["followers"] is not None else None,
                    "title": row["title"],
                    "game_name": row["game_name"],
                    "viewer_count": int(row["viewer_count"]),
                    "started_at": row["started_at"],
                    "language": row["language"],
                }
                for row in db.execute(
                    """SELECT s.login, c.display_name, c.followers, s.title, s.game_name,
                              s.viewer_count, s.started_at, s.language
                       FROM twitch_streams s JOIN twitch_channels c ON c.login=s.login
                       ORDER BY s.viewer_count DESC, s.login
                       LIMIT ?""",
                    (limit,),
                ).fetchall()
            ]
        return {
            "kind": "twitch",
            "configured": self.ctx.twitch is not None,
            "counts": {
                "tracked": int(counts["tracked"]),
                "found": int(counts["found"]),
                "with_followers": int(counts["with_followers"]),
                "pending": int(counts["pending"]),
                "live": len(live),
            },
            "live": live,
            "live_updated_at": live_updated_at,
            "live_stale": live_updated_at is not None and not live_fresh,
            "top": top,
        }

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int | None]]:
        """Return verified follower totals for supplied public guild-member logins.

        A confirmed missing channel contributes zero. A pending, unchecked, or not-yet
        collected channel remains unknown so an incomplete Twitch scan cannot undercount
        a guild's total.
        """
        normalized = sorted({str(login).strip().lower() for login in logins if login})
        result: dict[str, dict[str, int | None]] = {}
        queryable: list[str] = []
        for login in normalized:
            if TWITCH_LOGIN_RE.fullmatch(login):
                queryable.append(login)
            else:
                # Twitch cannot contain an identical login with game-only punctuation.
                result[login] = {"followers": 0}

        db = self.db.db
        for offset in range(0, len(queryable), 500):
            batch = queryable[offset:offset + 500]
            if not batch:
                continue
            placeholders = ",".join("?" for _ in batch)
            rows = db.execute(
                f"SELECT login,status,followers FROM twitch_channels WHERE login IN ({placeholders})",
                batch,
            ).fetchall()
            for row in rows:
                status = str(row["status"])
                followers = row["followers"]
                if status == "missing":
                    value = 0
                elif status == "found" and followers is not None:
                    value = max(0, int(followers))
                else:
                    value = None
                result[str(row["login"]).casefold()] = {"followers": value}

        for login in queryable:
            result.setdefault(login, {"followers": None})
        return result

    async def player_profile(self, login: str) -> dict[str, Any]:
        unavailable: dict[str, Any] = {"available": False, "stats": {}, "observations": [], "events": []}
        normalized = login.strip().lower() if isinstance(login, str) else ""
        if not TWITCH_LOGIN_RE.fullmatch(normalized):
            return unavailable
        db = self.db.db
        row = db.execute(
            """SELECT login, display_name, broadcaster_type, followers, followers_checked_at
               FROM twitch_channels WHERE login=? COLLATE NOCASE AND status='found'""",
            (normalized,),
        ).fetchone()
        if row is None:
            # Канал показывается после подтверждённого совпадения в GET /users; followers — отдельная метрика.
            return unavailable
        followers = int(row["followers"]) if row["followers"] is not None else None
        ranking = db.execute(
            """SELECT COUNT(*) AS ranked, COALESCE(SUM(followers > ?), 0) AS ahead
               FROM twitch_channels WHERE status='found' AND followers > 0""",
            (followers or 0,),
        ).fetchone()
        has_followers = followers is not None and followers > 0
        _, live_fresh = self._live_state()
        stream = db.execute(
            "SELECT title, game_name, viewer_count, started_at FROM twitch_streams WHERE login=? COLLATE NOCASE",
            (normalized,),
        ).fetchone() if live_fresh else None
        return {
            "available": True,
            "channel": {
                "login": str(row["login"]),
                "display_name": row["display_name"] or str(row["login"]),
                "broadcaster_type": row["broadcaster_type"] or "",
            },
            "stats": {
                "followers": followers,
                "rank": int(ranking["ahead"]) + 1 if has_followers else None,
                "ranked_players": int(ranking["ranked"]),
            },
            "followers_checked_at": row["followers_checked_at"],
            "live": (
                {
                    "title": stream["title"],
                    "game_name": stream["game_name"],
                    "viewer_count": int(stream["viewer_count"]),
                    "started_at": stream["started_at"],
                }
                if stream is not None else None
            ),
            "observations": [],
            "events": [],
        }


MODULE_CLASS = TwitchModule
