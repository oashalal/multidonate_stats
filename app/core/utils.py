from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

LOGIN_RE = re.compile(r"^[a-z0-9_.-]{1,64}$", re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)


def payload_hash(value: Any) -> str:
    return hashlib.sha256(json_dumps(value).encode("utf-8")).hexdigest()


def is_number(value: Any) -> bool:
    """True for int/float, excluding bool (which is an int subclass in Python)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def bool_to_int(value: Any) -> int | None:
    """Map True/False to 1/0 and anything else (including None) to NULL."""
    if value is True:
        return 1
    if value is False:
        return 0
    return None


def like_escape(value: str) -> str:
    """Escape LIKE wildcards; use together with ``ESCAPE '\\'`` in SQL."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def valid_login(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    login = value.strip().lower()
    if not LOGIN_RE.fullmatch(login):
        return None
    return login


def extract_logins(value: Any) -> set[str]:
    """Extract only explicit login-like fields; never interpret display names as logins."""
    found: set[str] = set()
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, item in current.items():
                if str(key).lower() in {"login", "user_login", "player_login"}:
                    login = valid_login(item)
                    if login:
                        found.add(login)
                if isinstance(item, (dict, list, tuple)):
                    stack.append(item)
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
    return found


def activity_windows(
    now_local: datetime,
) -> tuple[list[tuple[str, datetime, datetime]], list[tuple[str, datetime, datetime]]]:
    """Build 30 local calendar days and 24 elapsed local hours ending at ``now_local``.

    Day buckets use the caller's civil dates. The current day is closed at
    ``now_local`` rather than the next midnight. Hour buckets are aligned to
    the current local hour and labeled with an explicit UTC offset.
    """
    if now_local.tzinfo is None:
        raise ValueError("now_local must be timezone-aware")
    zone = now_local.tzinfo
    today = now_local.date()
    start_day = today - timedelta(days=29)
    daily: list[tuple[str, datetime, datetime]] = []
    for offset in range(30):
        day = start_day + timedelta(days=offset)
        local_start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
        local_end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
        if day == today:
            local_end = now_local
        daily.append((day.isoformat(), local_start, local_end))

    now_utc = now_local.astimezone(timezone.utc)
    current_hour_utc = now_local.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    first_hour_utc = current_hour_utc - timedelta(hours=23)
    hourly: list[tuple[str, datetime, datetime]] = []
    for offset in range(24):
        hour_start_utc = first_hour_utc + timedelta(hours=offset)
        hour_end_utc = min(hour_start_utc + timedelta(hours=1), now_utc)
        local_label = hour_start_utc.astimezone(zone).isoformat(timespec="minutes")
        hourly.append((local_label, hour_start_utc, hour_end_utc))
    return daily, hourly
