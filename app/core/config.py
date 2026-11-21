from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env")


def _csv(value: str) -> set[str]:
    return {part.strip().lower() for part in value.split(",") if part.strip()}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} должен быть целым числом, получено {raw!r}") from None


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} должен быть числом, получено {raw!r}") from None


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "true" if default else "false").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} должен быть true/false")


def _path(value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (ROOT_DIR / p).resolve()


def clean_token(value: str) -> str:
    """Strip spaces and the optional ``oauth:``/``Bearer`` prefix that token tools often add."""
    text = value.strip()
    for prefix in ("oauth:", "Bearer "):
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix):].strip()
    return text


@dataclass(frozen=True)
class Settings:
    game_origin: str = os.getenv("GAME_ORIGIN", "https://legiongame.gg").rstrip("/")
    game_channel: str = os.getenv("GAME_CHANNEL", "").strip().lower()
    game_lsid: str = field(default_factory=lambda: os.getenv("GAME_LSID", "").strip(), repr=False)
    enabled_modules: set[str] | None = None
    request_gap_seconds: float = _env_float("REQUEST_GAP_SECONDS", 1.25)
    http_timeout_seconds: float = _env_float("HTTP_TIMEOUT_SECONDS", 20)
    max_concurrent_requests: int = _env_int("MAX_CONCURRENT_REQUESTS", 1)
    web_host: str = os.getenv("WEB_HOST", "0.0.0.0")
    web_port: int = _env_int("WEB_PORT", 80)
    data_dir: Path = _path(os.getenv("DATA_DIR", "./data"))
    log_dir: Path = _path(os.getenv("LOG_DIR", "./logs"))
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    auction_interval_seconds: int = _env_int("AUCTION_INTERVAL_SECONDS", 120)
    city_interval_seconds: int = _env_int("CITY_INTERVAL_SECONDS", 300)
    mine_interval_seconds: int = _env_int("MINE_INTERVAL_SECONDS", 180)
    arena_interval_seconds: int = _env_int("ARENA_INTERVAL_SECONDS", 60)
    arena_start_fight_id: int = _env_int("ARENA_START_FIGHT_ID", 3250)
    chat_interval_seconds: int = _env_int("CHAT_INTERVAL_SECONDS", 30)
    guilds_interval_seconds: int = _env_int("GUILDS_INTERVAL_SECONDS", 900)
    guilds_detail_batch_size: int = _env_int("GUILDS_DETAIL_BATCH_SIZE", 8)
    guilds_hero_batch_size: int = _env_int("GUILDS_HERO_BATCH_SIZE", 100)
    chat_word_index_interval_seconds: int = _env_int("CHAT_WORD_INDEX_INTERVAL_SECONDS", 900)
    chat_db_max_bytes: int = _env_int("CHAT_DB_MAX_BYTES", 134217728)
    # Twitch Helix (внешний публичный API, не игровой). Пара client_id/secret регистрируется
    # на dev.twitch.tv; без неё модуль twitch остаётся неактивным и ничего не запрашивает.
    twitch_client_id: str = field(default_factory=lambda: os.getenv("TWITCH_CLIENT_ID", "").strip(), repr=False)
    twitch_client_secret: str = field(default_factory=lambda: os.getenv("TWITCH_CLIENT_SECRET", "").strip(), repr=False)
    # Временная замена секрету: готовый app-токен (например, из стороннего генератора), выданный
    # под тем же Client ID. Не обновляется автоматически; используется, только если секрет пуст.
    twitch_app_token: str = field(default_factory=lambda: clean_token(os.getenv("TWITCH_APP_TOKEN", "")), repr=False)
    twitch_interval_seconds: int = _env_int("TWITCH_INTERVAL_SECONDS", 300)
    twitch_followers_batch_size: int = _env_int("TWITCH_FOLLOWERS_BATCH_SIZE", 40)
    twitch_followers_ttl_seconds: int = _env_int("TWITCH_FOLLOWERS_TTL_SECONDS", 21600)
    twitch_request_gap_seconds: float = _env_float("TWITCH_REQUEST_GAP_SECONDS", 0.3)
    mine_context: str = os.getenv("MINE_CONTEXT", "home").strip() or "home"
    # Главный выключатель записи «сырых» проекций в таблицу snapshots. false — снимки не
    # создаются ни одним модулем; нормализованные таблицы, события и реестр игроков не затрагиваются.
    snapshots_enabled: bool = _env_bool("SNAPSHOTS_ENABLED", True)
    # Сколько дней хранить «сырые» проекции в таблице snapshots (0 — не удалять).
    snapshot_retention_days: int = _env_int("SNAPSHOT_RETENTION_DAYS", 30)
    # Если поток SSE молчит дольше этого времени (включая keep-alive), он переподключается.
    sse_idle_timeout_seconds: float = _env_float("SSE_IDLE_TIMEOUT_SECONDS", 300)
    # Debug panel is hidden entirely unless DEBUG_PASSWORD is configured.
    debug_password: str = field(default_factory=lambda: os.getenv("DEBUG_PASSWORD", "").strip(), repr=False)
    debug_session_ttl_seconds: int = _env_int("DEBUG_SESSION_TTL_SECONDS", 28800)
    debug_cookie_secure: bool = _env_bool("DEBUG_COOKIE_SECURE", False)

    def __post_init__(self) -> None:
        if self.enabled_modules is None:
            object.__setattr__(self, "enabled_modules", _csv(os.getenv("ENABLED_MODULES", "auction,city,mine,quest,chat,guilds,twitch,arena")))
        else:
            object.__setattr__(self, "enabled_modules", {name.strip().lower() for name in self.enabled_modules if name.strip()})
        if not self.game_origin.startswith("https://"):
            raise ValueError("GAME_ORIGIN должен использовать HTTPS")
        if self.game_channel and not all(c.isalnum() or c in "_-" for c in self.game_channel):
            raise ValueError("GAME_CHANNEL содержит недопустимые символы")
        if self.request_gap_seconds < 0.2:
            raise ValueError("REQUEST_GAP_SECONDS не должен быть меньше 0.2")
        if self.max_concurrent_requests < 1:
            raise ValueError("MAX_CONCURRENT_REQUESTS должен быть >= 1")
        if self.snapshot_retention_days < 0:
            raise ValueError("SNAPSHOT_RETENTION_DAYS не должен быть отрицательным")
        if self.arena_interval_seconds < 10 or self.arena_interval_seconds > 86400:
            raise ValueError("ARENA_INTERVAL_SECONDS должен быть от 10 до 86400")
        if self.arena_start_fight_id < 1:
            raise ValueError("ARENA_START_FIGHT_ID должен быть >= 1")
        if self.chat_interval_seconds < 5:
            raise ValueError("CHAT_INTERVAL_SECONDS должен быть >= 5")
        if self.guilds_interval_seconds < 60 or self.guilds_interval_seconds > 86400:
            raise ValueError("GUILDS_INTERVAL_SECONDS должен быть от 60 до 86400")
        if self.guilds_detail_batch_size < 1 or self.guilds_detail_batch_size > 20:
            raise ValueError("GUILDS_DETAIL_BATCH_SIZE должен быть от 1 до 20")
        if self.guilds_hero_batch_size < 1 or self.guilds_hero_batch_size > 200:
            raise ValueError("GUILDS_HERO_BATCH_SIZE должен быть от 1 до 200")
        if self.chat_word_index_interval_seconds < 60 or self.chat_word_index_interval_seconds > 604800:
            raise ValueError("CHAT_WORD_INDEX_INTERVAL_SECONDS должен быть от 60 до 604800")
        if self.chat_db_max_bytes < 1024 * 1024 or self.chat_db_max_bytes > 1024 * 1024 * 1024:
            raise ValueError("CHAT_DB_MAX_BYTES должен быть от 1 MiB до 1 GiB")
        if self.twitch_interval_seconds < 60 or self.twitch_interval_seconds > 86400:
            raise ValueError("TWITCH_INTERVAL_SECONDS должен быть от 60 до 86400")
        if self.twitch_followers_batch_size < 1 or self.twitch_followers_batch_size > 200:
            raise ValueError("TWITCH_FOLLOWERS_BATCH_SIZE должен быть от 1 до 200")
        if self.twitch_followers_ttl_seconds < 300 or self.twitch_followers_ttl_seconds > 604800:
            raise ValueError("TWITCH_FOLLOWERS_TTL_SECONDS должен быть от 300 до 604800")
        if self.twitch_request_gap_seconds < 0.1:
            raise ValueError("TWITCH_REQUEST_GAP_SECONDS не должен быть меньше 0.1")
        if self.sse_idle_timeout_seconds < 30:
            raise ValueError("SSE_IDLE_TIMEOUT_SECONDS не должен быть меньше 30")
        if self.debug_session_ttl_seconds < 60 or self.debug_session_ttl_seconds > 86400:
            raise ValueError("DEBUG_SESSION_TTL_SECONDS должен быть от 60 до 86400")

    @property
    def twitch_configured(self) -> bool:
        return bool(self.twitch_client_id and (self.twitch_client_secret or self.twitch_app_token))

    @property
    def core_db_path(self) -> Path:
        return self.data_dir / "core.sqlite3"

    @property
    def modules_dir(self) -> Path:
        return self.data_dir / "modules"


settings = Settings()
