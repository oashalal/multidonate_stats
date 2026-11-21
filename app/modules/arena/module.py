from __future__ import annotations

import asyncio
import bisect
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.core.http_client import GameApiNotFound
from app.core.module import BaseModule, ModuleContext, measured_view
from app.core.utils import json_dumps, utc_now, valid_login


SIDES = ("atk", "def")
ROLE_CODES = {
    "recruit", "legionary", "archer", "mage", "priest",
    "necromancer", "paladin", "rogue",
}
EVENT_TYPES = {
    "round", "hit", "heal", "act", "dot", "phoenix",
    "ab", "st", "revive", "skel", "skeld", "end",
}
UNIT_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
ACTION_CODE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
LOOK_FIELDS = {"shape", "eyes", "mouth", "hat", "aura", "color"}
GEAR_FIELDS = {"w", "wr", "wg", "s", "sr", "a", "ar", "am", "h", "hr", "t", "tr", "tc"}
EVENT_STRING_FIELDS = {"a", "d", "s", "sk", "id", "name", "ab", "why", "st", "kind", "au", "slot", "sg", "cl"}
EVENT_NUMBER_FIELDS = {"r", "dmg", "amt", "hp", "shp", "last"}
EVENT_FLAG_FIELDS = {"on", "burn", "crit", "kill", "dodged", "blk", "ward"}
MAX_PROFILE_FIGHTS = 50

# The score is cohort-relative: every component becomes a 0–100 percentile
# among players matching the current search and minimum-fights filter.
PLAYER_USEFULNESS_COMPONENTS = (
    ("result_rate", "Результат боёв", 20, "(победы + 0,5 × ничьи) / бои", True),
    ("avg_damage", "Урон за бой", 15, "средний нанесённый урон", True),
    ("damage_received_per_fight", "Полученный урон", 10, "полученный урон / бои", False),
    ("avg_healing", "Лечение за бой", 10, "среднее лечение", True),
    ("kills_per_fight", "Убийства", 10, "убийства / бои", True),
    ("deaths_per_fight", "Выживаемость", 5, "смерти / бои", False),
    ("rating_per_fight", "Изменение рейтинга", 10, "изменение рейтинга / бои", True),
    ("max_damage", "Пиковый урон", 5, "максимальный урон за бой", True),
    ("avg_hp", "Запас HP", 5, "средний максимальный HP", True),
    ("fights", "Опыт", 5, "количество рейтинговых боёв", True),
    ("side_balance", "Универсальность", 5, "1 − |атака − защита| / бои", True),
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _integer(value: Any, minimum: int = 0, maximum: int = 2_147_483_647) -> int | None:
    number = _number(value)
    if number is None or not number.is_integer():
        return None
    result = int(number)
    return result if minimum <= result <= maximum else None


def _text(value: Any, limit: int = 100) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip()
    return result[:limit] if result else None


def _unit_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip()
    return result if UNIT_KEY_RE.fullmatch(result) else None


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    number = _number(value)
    return number is not None and number != 0


def _utc_from_ms(value: int | None) -> str | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        return None


def _sanitize_look(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, Any] = {}
    for key in LOOK_FIELDS:
        item = _text(value.get(key), 40)
        if item is not None:
            result[key] = item
    if isinstance(value.get("blush"), bool):
        result["blush"] = value["blush"]
    accessories = value.get("acc")
    if isinstance(accessories, list):
        result["acc"] = [item for raw in accessories if (item := _text(raw, 40))][:12]
    return result or None


def _sanitize_gear(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result = {}
    for key in GEAR_FIELDS:
        item = _text(value.get(key), 60)
        if item is not None:
            result[key] = item
    return result or None


def _sanitize_hero(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    key = _unit_key(raw.get("k"))
    if not key:
        return None
    login = valid_login(raw.get("login"))
    display_name = _text(raw.get("name"), 80) or login or "Боец"
    role = _text(raw.get("role"), 32)
    if role not in ROLE_CODES:
        role = None
    result: dict[str, Any] = {
        "k": key,
        "login": login,
        "name": display_name,
        "role": role,
    }
    for source, target, minimum, maximum in (
        ("level", "level", 1, 1000),
        ("line", "line", 0, 2),
    ):
        value = _integer(raw.get(source), minimum, maximum)
        if value is not None:
            result[target] = value
    for source, target, minimum, maximum in (
        ("hp", "hp", 0, 1_000_000),
        ("hp0", "hp0", 0, 1_000_000),
        ("luck", "luck", 0, 100_000),
        ("dealt", "source_dealt", 0, 1_000_000_000),
        ("healed", "source_healed", 0, 1_000_000_000),
    ):
        value = _number(raw.get(source))
        if value is not None and minimum <= value <= maximum:
            result[target] = value
    hp = result.get("hp")
    hp0 = result.get("hp0")
    if hp is not None:
        result["starting_hp"] = hp0 if hp0 is not None and 0 < hp0 < hp else hp
    for source, target in (
        ("kills", "source_kills"),
        ("coins", "coins"),
        ("xp", "xp"),
    ):
        value = _integer(raw.get(source), 0, 1_000_000_000)
        if value is not None:
            result[target] = value
    for source, target in (("fell", "fell"), ("shadow", "shadow"), ("capped", "capped")):
        value = raw.get(source)
        if isinstance(value, bool) or _number(value) in (0, 1):
            result[target] = _flag(value)
    guild_name = _text(raw.get("guildName"), 100)
    if guild_name:
        result["guild_name"] = guild_name
    look = _sanitize_look(raw.get("look"))
    gear = _sanitize_gear(raw.get("gear"))
    if look:
        result["look"] = look
    if gear:
        result["gear"] = gear
    return result


def _sanitize_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    event_type = _text(raw.get("t"), 20)
    if event_type not in EVENT_TYPES:
        return None
    result: dict[str, Any] = {"t": event_type}
    for key in EVENT_STRING_FIELDS:
        value = _text(raw.get(key), 100)
        if value is not None:
            result[key] = value
    for key in EVENT_NUMBER_FIELDS:
        value = _number(raw.get(key))
        if value is not None:
            result[key] = value
    for key in EVENT_FLAG_FIELDS:
        value = raw.get(key)
        if isinstance(value, bool):
            result[key] = value
        elif _number(value) is not None:
            result[key] = int(_number(value) or 0)
        elif key == "cl" and isinstance(value, str):
            result[key] = value[:40]
    for key in ("order", "to"):
        value = raw.get(key)
        if isinstance(value, list):
            result[key] = [item for item in (_unit_key(x) for x in value) if item][:50]
        elif key == "to":
            single = _unit_key(value)
            if single:
                result[key] = single
    return result


def _sanitize_acts(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for raw_code, raw_name in list(value.items())[:200]:
        code = _text(raw_code, 80)
        name = _text(raw_name, 100)
        if code and name and ACTION_CODE_RE.fullmatch(code):
            result[code] = name
    return result


def normalize_fight(raw: Any, requested_id: int | None = None) -> dict[str, Any] | None:
    """Normalize only the public fight fields used by the arena client and its replay."""
    if not isinstance(raw, dict) or raw.get("ok") is not True:
        return None
    fight = raw.get("fight")
    if not isinstance(fight, dict):
        return None
    fight_id = _integer(fight.get("id"), 1)
    if fight_id is None or (requested_id is not None and fight_id != requested_id):
        return None
    at_ms = _integer(fight.get("at"), 0, 9_999_999_999_999)
    kind = _text(fight.get("kind"), 32)
    if not kind:
        kind = "unknown"

    teams: dict[str, list[dict[str, Any]]] = {}
    raw_teams = fight.get("teams")
    if isinstance(raw_teams, dict):
        for side in SIDES:
            rows = raw_teams.get(side)
            teams[side] = [
                hero for item in rows[:20] if (hero := _sanitize_hero(item))
            ] if isinstance(rows, list) else []
    else:
        teams = {"atk": [], "def": []}

    events: list[dict[str, Any]] = []
    raw_events = fight.get("log")
    if isinstance(raw_events, list):
        events = [
            event for item in raw_events[:5000] if (event := _sanitize_event(item))
        ]

    winner_raw = _text(fight.get("winner"), 12)
    winner = {
        "atk": "atk", "a": "atk",
        "def": "def", "b": "def",
        "draw": "draw", "tie": "draw",
    }.get((winner_raw or "").lower())
    hp: dict[str, float] = {}
    raw_hp = fight.get("hp")
    if isinstance(raw_hp, dict):
        for side, aliases in (("atk", ("atk", "a")), ("def", ("def", "b"))):
            value = next((_number(raw_hp.get(key)) for key in aliases if _number(raw_hp.get(key)) is not None), None)
            if value is not None and 0 <= value <= 100:
                hp[side] = value

    rating: dict[str, dict[str, int]] = {}
    raw_rating = fight.get("rating")
    if isinstance(raw_rating, dict):
        for side in SIDES:
            value = raw_rating.get(side)
            if not isinstance(value, dict):
                continue
            item: dict[str, int] = {}
            before = _integer(value.get("from"), 0, 1_000_000)
            delta = _integer(value.get("d"), -1_000_000, 1_000_000)
            if before is not None:
                item["from"] = before
            if delta is not None:
                item["d"] = delta
            if item:
                rating[side] = item

    result: dict[str, Any] = {
        "id": fight_id,
        "kind": kind,
        "at": at_ms,
        "at_utc": _utc_from_ms(at_ms),
        "winner": winner,
        "rounds": _integer(fight.get("rounds"), 0, 1000),
        "why": _text(fight.get("why"), 80),
        "atk": _text(fight.get("atk"), 80),
        "def": _text(fight.get("def"), 80),
        "atkName": _text(fight.get("atkName"), 100),
        "defName": _text(fight.get("defName"), 100),
        "hp": hp,
        "rating": rating,
        "teams": teams,
        "log": events,
        "acts": _sanitize_acts(fight.get("acts")),
        "lt": _integer(fight.get("lt"), 0, 1000),
        "ab": _integer(fight.get("ab"), 0, 1000),
        "test": _flag(fight.get("test")) if "test" in fight else False,
        "bot": _flag(fight.get("bot")) if "bot" in fight else False,
    }
    seed = _text(fight.get("seed"), 120)
    if seed:
        result["seed"] = seed
    return result


def _winner_for_side(winner: str | None, side: str) -> int | None:
    if winner == "draw":
        return 2
    if winner not in SIDES:
        return None
    return 1 if winner == side else 0


def _action_for_event(event: dict[str, Any], acts: dict[str, str]) -> tuple[str, str, str] | None:
    event_type = event["t"]
    code = None
    if event_type == "ab":
        code = event.get("id")
    elif event_type in {"act", "hit", "heal", "dot"}:
        code = event.get("sk") or (event.get("au") if event_type == "heal" else None)
        if event_type == "dot" and not code:
            code = event.get("kind") or ("burn" if _flag(event.get("burn")) else "dot")
    if not code and event_type == "hit":
        code = "basic_attack"
    elif not code and event_type == "heal":
        code = "basic_heal"
    elif not code and event_type in {"revive", "phoenix", "skel"}:
        code = {"revive": "revive", "phoenix": "phoenix", "skel": "summon_skeleton"}[event_type]
    if not code:
        return None
    code = _text(code, 80)
    if not code or not ACTION_CODE_RE.fullmatch(code):
        return None
    fallback = {
        "basic_attack": "Обычная атака",
        "basic_heal": "Лечение",
        "regen": "Восстановление",
        "leech": "Вампиризм",
        "drain": "Вытягивание",
        "skel": "Скелет",
        "revive": "Воскрешение",
        "phoenix": "Слеза Феникса",
        "summon_skeleton": "Призыв скелета",
    }
    name = event.get("name") or event.get("ab") or acts.get(code) or fallback.get(code) or code
    if code in {"basic_attack", "basic_heal"}:
        name = fallback[code]
    return event_type, code, str(name)[:100]


class ArenaModule(BaseModule):
    """Persistent normalized archive of public arena fight records."""

    module_id = "arena"
    display_name = "Арена"
    description = "Архив боёв, игроки, классы, способности и составы команд."
    interval_seconds = 60

    def __init__(self, ctx: ModuleContext):
        super().__init__(ctx)
        self.interval_seconds = settings.arena_interval_seconds
        self.start_fight_id = settings.arena_start_fight_id
        self._scan_lock = asyncio.Lock()

    async def on_initialize(self) -> None:
        db = self.db.db
        if self.meta_migrate("privacy_schema", "3"):
            # Old prototypes stored only a session-scoped arena status snapshot.
            db.execute("DELETE FROM snapshots WHERE endpoint LIKE '/api/arena%'")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS arena_fights (
                fight_id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                at_ms INTEGER,
                at_utc TEXT,
                seed TEXT,
                atk_key TEXT,
                def_key TEXT,
                atk_name TEXT,
                def_name TEXT,
                winner TEXT,
                rounds INTEGER,
                why TEXT,
                atk_hp REAL,
                def_hp REAL,
                atk_rating_from INTEGER,
                atk_rating_delta INTEGER,
                def_rating_from INTEGER,
                def_rating_delta INTEGER,
                turn_by_luck INTEGER,
                ability_count INTEGER,
                is_test INTEGER NOT NULL DEFAULT 0,
                is_bot INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                received_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_arena_fights_at
                ON arena_fights(at_ms DESC, fight_id DESC);
            CREATE INDEX IF NOT EXISTS idx_arena_fights_kind
                ON arena_fights(kind, at_ms DESC);

            CREATE TABLE IF NOT EXISTS arena_fight_sides (
                fight_id INTEGER NOT NULL,
                side TEXT NOT NULL,
                leader_login TEXT,
                leader_name TEXT,
                hp_percent REAL,
                rating_from INTEGER,
                rating_delta INTEGER,
                won INTEGER,
                participant_count INTEGER NOT NULL DEFAULT 0,
                roster_key TEXT NOT NULL DEFAULT '',
                composition_key TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(fight_id, side),
                FOREIGN KEY(fight_id) REFERENCES arena_fights(fight_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_arena_sides_composition
                ON arena_fight_sides(composition_key, won);
            CREATE INDEX IF NOT EXISTS idx_arena_sides_roster
                ON arena_fight_sides(roster_key, won);

            CREATE TABLE IF NOT EXISTS arena_participants (
                fight_id INTEGER NOT NULL,
                unit_key TEXT NOT NULL,
                side TEXT NOT NULL,
                login TEXT COLLATE NOCASE,
                display_name TEXT NOT NULL,
                role TEXT,
                level INTEGER,
                line INTEGER,
                max_hp REAL,
                starting_hp REAL,
                luck REAL,
                guild_name TEXT,
                look_json TEXT,
                gear_json TEXT,
                source_dealt REAL,
                source_healed REAL,
                source_kills INTEGER,
                fell_hint INTEGER,
                shadow INTEGER NOT NULL DEFAULT 0,
                capped INTEGER NOT NULL DEFAULT 0,
                coins INTEGER,
                xp INTEGER,
                damage_dealt REAL NOT NULL DEFAULT 0,
                damage_received REAL NOT NULL DEFAULT 0,
                healing_done REAL NOT NULL DEFAULT 0,
                healing_received REAL NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                deaths INTEGER NOT NULL DEFAULT 0,
                final_fell INTEGER,
                hits INTEGER NOT NULL DEFAULT 0,
                hits_landed INTEGER NOT NULL DEFAULT 0,
                critical_hits INTEGER NOT NULL DEFAULT 0,
                dodges INTEGER NOT NULL DEFAULT 0,
                turns INTEGER NOT NULL DEFAULT 0,
                rounds_participated INTEGER NOT NULL DEFAULT 0,
                action_count INTEGER NOT NULL DEFAULT 0,
                ability_count INTEGER NOT NULL DEFAULT 0,
                status_count INTEGER NOT NULL DEFAULT 0,
                revives_given INTEGER NOT NULL DEFAULT 0,
                revives_received INTEGER NOT NULL DEFAULT 0,
                phoenix_count INTEGER NOT NULL DEFAULT 0,
                skeletons_summoned INTEGER NOT NULL DEFAULT 0,
                final_hp REAL,
                PRIMARY KEY(fight_id, unit_key),
                FOREIGN KEY(fight_id) REFERENCES arena_fights(fight_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_arena_participants_login
                ON arena_participants(login COLLATE NOCASE, fight_id DESC);
            CREATE INDEX IF NOT EXISTS idx_arena_participants_role
                ON arena_participants(role, fight_id DESC);
            CREATE INDEX IF NOT EXISTS idx_arena_participants_side
                ON arena_participants(fight_id, side);

            CREATE TABLE IF NOT EXISTS arena_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fight_id INTEGER NOT NULL,
                event_index INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                round_number INTEGER,
                actor_key TEXT,
                target_key TEXT,
                action_code TEXT,
                amount REAL,
                damage REAL,
                remaining_hp REAL,
                payload_json TEXT NOT NULL,
                UNIQUE(fight_id, event_index),
                FOREIGN KEY(fight_id) REFERENCES arena_fights(fight_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_arena_events_fight
                ON arena_events(fight_id, event_index);
            CREATE INDEX IF NOT EXISTS idx_arena_events_type
                ON arena_events(event_type, fight_id DESC);

            CREATE TABLE IF NOT EXISTS arena_participant_actions (
                fight_id INTEGER NOT NULL,
                unit_key TEXT NOT NULL,
                login TEXT COLLATE NOCASE,
                event_type TEXT NOT NULL,
                action_code TEXT NOT NULL,
                action_name TEXT NOT NULL,
                uses INTEGER NOT NULL DEFAULT 0,
                damage REAL NOT NULL DEFAULT 0,
                healing REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(fight_id, unit_key, event_type, action_code),
                FOREIGN KEY(fight_id, unit_key)
                    REFERENCES arena_participants(fight_id, unit_key) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_arena_actions_login
                ON arena_participant_actions(login COLLATE NOCASE, event_type, action_code);
        """)
        participant_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(arena_participants)").fetchall()
        }
        if "starting_hp" not in participant_columns:
            db.execute("ALTER TABLE arena_participants ADD COLUMN starting_hp REAL")
        if self.meta_get("scan_cursor") is None:
            self.meta_set("scan_cursor", str(max(1, self.start_fight_id)))
        db.commit()

    def player_logins(self, payload: Any) -> set[str]:
        # Only the explicit participant login field is an identity source.
        found: set[str] = set()
        fight = payload.get("fight") if isinstance(payload, dict) else None
        teams = fight.get("teams") if isinstance(fight, dict) else None
        if not isinstance(teams, dict):
            return found
        for side in SIDES:
            rows = teams.get(side)
            if not isinstance(rows, list):
                continue
            for row in rows:
                login = valid_login(row.get("login")) if isinstance(row, dict) else None
                if login:
                    found.add(login)
        return found

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int | None]]:
        """Return each login's most recently recorded public post-fight arena rating."""
        normalized = sorted({
            login.casefold()
            for raw in logins
            if (login := valid_login(raw))
        })
        if not normalized:
            return {}

        result: dict[str, dict[str, int | None]] = {}
        db = self.db.db
        # Keep each IN clause below SQLite's usual bound-parameter limit.
        for offset in range(0, len(normalized), 400):
            batch = normalized[offset:offset + 400]
            placeholders = ",".join("?" for _ in batch)
            rows = db.execute(
                f"""
                WITH ranked AS (
                    SELECT p.login, f.at_ms AS rating_at_ms,
                           side.rating_from, side.rating_delta,
                           ROW_NUMBER() OVER (
                               PARTITION BY p.login COLLATE NOCASE
                               ORDER BY COALESCE(f.at_ms, 0) DESC, f.fight_id DESC
                           ) AS rank_pos
                    FROM arena_participants AS p
                    JOIN arena_fights AS f ON f.fight_id = p.fight_id
                    JOIN arena_fight_sides AS side
                      ON side.fight_id = p.fight_id AND side.side = p.side
                    WHERE p.login COLLATE NOCASE IN ({placeholders})
                      AND f.is_test = 0 AND f.is_bot = 0
                )
                SELECT login,
                       CASE WHEN rating_from IS NULL OR rating_delta IS NULL THEN NULL
                            ELSE rating_from + rating_delta
                       END AS arena_rating,
                       rating_at_ms AS arena_rating_at_ms
                FROM ranked
                WHERE rank_pos = 1
                """,
                tuple(batch),
            ).fetchall()
            for row in rows:
                login = str(row["login"] or "").casefold()
                value = row["arena_rating"]
                at_ms = row["arena_rating_at_ms"]
                result[login] = {
                    "arena_rating": int(value) if value is not None else None,
                    "arena_rating_at_ms": int(at_ms) if at_ms is not None else None,
                }
        return result

    def guild_member_latest_squads(self, logins: set[str]) -> list[dict[str, Any]]:
        """Return unique latest public fight-side rosters among the supplied guild members."""
        normalized = sorted({
            login.casefold()
            for raw in logins
            if (login := valid_login(raw))
        })
        if not normalized:
            return []

        db = self.db.db
        squads_by_roster: dict[tuple[str, ...], dict[str, Any]] = {}

        # Keep each IN clause below SQLite's usual bound-parameter limit.
        for offset in range(0, len(normalized), 400):
            batch = normalized[offset:offset + 400]
            placeholders = ",".join("?" for _ in batch)
            rows = db.execute(
                f"""
                WITH ranked_members AS (
                    SELECT p.login, p.display_name AS guild_display_name,
                           p.fight_id, p.side, f.at_ms, side.won,
                           ROW_NUMBER() OVER (
                               PARTITION BY p.login COLLATE NOCASE
                               ORDER BY COALESCE(f.at_ms, 0) DESC, f.fight_id DESC
                           ) AS rank_pos
                    FROM arena_participants AS p
                    JOIN arena_fights AS f ON f.fight_id = p.fight_id
                    JOIN arena_fight_sides AS side
                      ON side.fight_id = p.fight_id AND side.side = p.side
                    WHERE p.login COLLATE NOCASE IN ({placeholders})
                      AND f.is_test = 0 AND f.is_bot = 0
                )
                SELECT latest.login AS guild_login, latest.guild_display_name,
                       latest.fight_id, latest.side, latest.at_ms, latest.won,
                       p.unit_key, p.login AS member_login, p.display_name,
                       p.role, p.level, p.line
                FROM ranked_members AS latest
                JOIN arena_participants AS p
                  ON p.fight_id = latest.fight_id AND p.side = latest.side
                WHERE latest.rank_pos = 1
                ORDER BY COALESCE(latest.at_ms, 0) DESC, latest.fight_id DESC,
                         COALESCE(p.line, 999), p.display_name COLLATE NOCASE, p.unit_key
                """,
                tuple(batch),
            ).fetchall()

            fight_sides: dict[tuple[int, str], dict[str, Any]] = {}
            for row in rows:
                fight_id = int(row["fight_id"])
                side = str(row["side"])
                fight_key = (fight_id, side)
                squad = fight_sides.setdefault(fight_key, {
                    "fight_id": fight_id,
                    "at_ms": int(row["at_ms"]) if row["at_ms"] is not None else None,
                    "side": side,
                    "result": int(row["won"]) if row["won"] is not None else None,
                    "members_by_unit": {},
                    "guild_members": {},
                })

                unit_key = str(row["unit_key"])
                if unit_key not in squad["members_by_unit"]:
                    member_login = valid_login(row["member_login"])
                    member = {
                        "login": member_login.casefold() if member_login else None,
                        "display_name": str(row["display_name"] or member_login or "Неизвестный боец"),
                        "role": row["role"],
                        "level": int(row["level"]) if row["level"] is not None else None,
                        "line": int(row["line"]) if row["line"] is not None else None,
                    }
                    squad["members_by_unit"][unit_key] = member

                guild_login = valid_login(row["guild_login"])
                if guild_login:
                    key = guild_login.casefold()
                    squad["guild_members"][key] = {
                        "login": key,
                        "display_name": str(row["guild_display_name"] or guild_login),
                    }

            for raw_squad in fight_sides.values():
                members = sorted(
                    raw_squad["members_by_unit"].values(),
                    key=lambda member: (
                        member["line"] if member["line"] is not None else 999,
                        member["display_name"].casefold(),
                        member["login"] or "",
                    ),
                )
                guild_members = sorted(
                    raw_squad["guild_members"].values(),
                    key=lambda member: member["login"],
                )
                # The same roster can be the latest team for several guild members.
                # Use its complete participant identities as a stable deduplication key.
                identity = tuple(sorted(
                    "login:" + member["login"]
                    if member["login"]
                    else "other:" + "|".join((
                        member["display_name"].casefold(),
                        str(member["role"] or "").casefold(),
                        str(member["level"] if member["level"] is not None else ""),
                    ))
                    for member in members
                ))
                if not identity:
                    identity = (f"fight:{raw_squad['fight_id']}:{raw_squad['side']}",)

                squad = {
                    "fight_id": raw_squad["fight_id"],
                    "at_ms": raw_squad["at_ms"],
                    "side": raw_squad["side"],
                    "result": raw_squad["result"],
                    "participant_count": len(members),
                    "guild_members": guild_members,
                    "members": members,
                }
                existing = squads_by_roster.get(identity)
                if existing is None:
                    squads_by_roster[identity] = squad
                    continue

                combined_guild_members = {
                    member["login"]: member
                    for member in existing["guild_members"] + guild_members
                }
                existing_order = (existing["at_ms"] or 0, existing["fight_id"])
                squad_order = (squad["at_ms"] or 0, squad["fight_id"])
                if squad_order > existing_order:
                    squad["guild_members"] = sorted(
                        combined_guild_members.values(), key=lambda member: member["login"]
                    )
                    squads_by_roster[identity] = squad
                else:
                    existing["guild_members"] = sorted(
                        combined_guild_members.values(), key=lambda member: member["login"]
                    )

        return sorted(
            squads_by_roster.values(),
            key=lambda squad: (-(squad["at_ms"] or 0), -squad["fight_id"], squad["side"]),
        )

    async def _fetch_fight(self, fight_id: int) -> dict[str, Any] | None:
        try:
            raw = await self.ctx.api.get_json("/api/arena/fight", params={"id": fight_id})
        except GameApiNotFound:
            return None
        return normalize_fight(raw, requested_id=fight_id)

    def debug_scan_state(self) -> dict[str, Any]:
        cursor_raw = self.meta_get("scan_cursor")
        cursor = _integer(int(cursor_raw), 1) if cursor_raw and cursor_raw.isdigit() else None
        return {
            "next_fight_id": cursor or max(1, self.start_fight_id),
            "last_scan_at": self.meta_get("last_scan_at"),
        }

    async def set_scan_cursor(self, fight_id: int) -> dict[str, Any]:
        if isinstance(fight_id, bool) or not isinstance(fight_id, int) or not 1 <= fight_id <= 2_147_483_647:
            raise ValueError("ID боя должен быть целым числом от 1 до 2147483647")
        async with self._scan_lock:
            self.meta_set("scan_cursor", str(fight_id))
            self.db.db.commit()
        return self.debug_scan_state()

    def _insert_fight(self, fight: dict[str, Any]) -> tuple[bool, dict[str, str]]:
        db = self.db.db
        fight_id = fight["id"]
        if db.execute("SELECT 1 FROM arena_fights WHERE fight_id=?", (fight_id,)).fetchone():
            return False, {}

        teams = fight["teams"]
        roster_by_side: dict[str, list[dict[str, Any]]] = {
            side: teams.get(side, []) for side in SIDES
        }
        stats: dict[str, dict[str, Any]] = {}
        alive: dict[str, bool] = {}
        for side in SIDES:
            for hero in roster_by_side[side]:
                key = hero["k"]
                stats[key] = {
                    "side": side,
                    "damage_dealt": 0.0,
                    "damage_received": 0.0,
                    "healing_done": 0.0,
                    "healing_received": 0.0,
                    "kills": 0,
                    "deaths": 0,
                    "hits": 0,
                    "hits_landed": 0,
                    "critical_hits": 0,
                    "dodges": 0,
                    "turns": 0,
                    "rounds": set(),
                    "action_count": 0,
                    "ability_count": 0,
                    "status_count": 0,
                    "revives_given": 0,
                    "revives_received": 0,
                    "phoenix_count": 0,
                    "skeletons_summoned": 0,
                    "final_hp": hero.get("hp"),
                }
                alive[key] = True

        actions: dict[tuple[str, str, str], dict[str, Any]] = {}
        events = fight["log"]
        event_rows: list[tuple[Any, ...]] = []
        for event_index, event in enumerate(events):
            event_type = event["t"]
            round_number = _integer(event.get("r"), 0, 1000)
            actor = _unit_key(event.get("a"))
            target = _unit_key(event.get("d"))
            actor_stat = stats.get(actor or "")
            target_stat = stats.get(target or "") if not (event_type == "hit" and event.get("sg")) else None
            action = _action_for_event(event, fight["acts"])
            action_code = action[1] if action else None

            amount = _number(event.get("amt"))
            damage = _number(event.get("dmg"))
            remaining_hp = _number(event.get("hp"))
            event_rows.append((
                fight_id, event_index, event_type, round_number, actor, target,
                action_code, amount, damage, remaining_hp, json_dumps(event),
            ))

            if event_type == "round":
                order = event.get("order", [])
                for key in order:
                    stat = stats.get(key)
                    if stat is not None:
                        stat["turns"] += 1
                        if round_number is not None:
                            stat["rounds"].add(round_number)
            elif event_type == "hit":
                if actor_stat is not None:
                    actor_stat["hits"] += 1
                    if not _flag(event.get("dodged")) and (damage or 0) > 0:
                        actor_stat["hits_landed"] += 1
                    actor_stat["damage_dealt"] += max(0.0, damage or 0.0)
                    if _flag(event.get("crit")):
                        actor_stat["critical_hits"] += 1
                if target_stat is not None:
                    target_stat["damage_received"] += max(0.0, damage or 0.0)
                    if remaining_hp is not None:
                        target_stat["final_hp"] = remaining_hp
                if _flag(event.get("dodged")) and target_stat is not None:
                    target_stat["dodges"] += 1
                if _flag(event.get("kill")) and not event.get("sg"):
                    if actor_stat is not None:
                        actor_stat["kills"] += 1
                    if target_stat is not None:
                        target_stat["deaths"] += 1
                        alive[target or ""] = False
            elif event_type == "heal":
                healed = max(0.0, amount or 0.0)
                if actor_stat is not None:
                    actor_stat["healing_done"] += healed
                if target_stat is not None:
                    target_stat["healing_received"] += healed
                    if remaining_hp is not None:
                        target_stat["final_hp"] = remaining_hp
            elif event_type == "dot":
                dealt = max(0.0, damage or 0.0)
                if actor_stat is not None:
                    actor_stat["damage_dealt"] += dealt
                if target_stat is not None:
                    target_stat["damage_received"] += dealt
                    if remaining_hp is not None:
                        target_stat["final_hp"] = remaining_hp
                if _flag(event.get("kill")):
                    if actor_stat is not None:
                        actor_stat["kills"] += 1
                    if target_stat is not None:
                        target_stat["deaths"] += 1
                        alive[target or ""] = False
            elif event_type == "act":
                if actor_stat is not None:
                    actor_stat["action_count"] += 1
            elif event_type == "ab":
                if actor_stat is not None:
                    actor_stat["ability_count"] += 1
            elif event_type == "st":
                if target_stat is not None:
                    target_stat["status_count"] += 1
            elif event_type == "revive":
                if actor_stat is not None:
                    actor_stat["revives_given"] += 1
                if target_stat is not None:
                    target_stat["revives_received"] += 1
                    alive[target or ""] = True
                    if remaining_hp is not None:
                        target_stat["final_hp"] = remaining_hp
            elif event_type == "phoenix":
                if target_stat is not None:
                    target_stat["phoenix_count"] += 1
                    alive[target or ""] = True
                    target_stat["final_hp"] = next(
                        (hero.get("hp") for side in SIDES for hero in roster_by_side[side] if hero["k"] == target),
                        target_stat["final_hp"],
                    )
            elif event_type == "skel":
                if actor_stat is not None:
                    actor_stat["skeletons_summoned"] += 1

            action_owner_key = actor if actor_stat is not None else (
                target if event_type == "phoenix" and target_stat is not None else None
            )
            action_owner_stat = stats.get(action_owner_key or "")
            if action and action_owner_stat is not None:
                _, code, name = action
                action_key = (action_owner_key or "", event_type, code)
                entry = actions.setdefault(action_key, {
                    "name": name, "uses": 0, "damage": 0.0, "healing": 0.0,
                })
                entry["uses"] += 1
                if event_type in {"hit", "dot"}:
                    entry["damage"] += max(0.0, damage or 0.0)
                if event_type == "heal":
                    entry["healing"] += max(0.0, amount or 0.0)

        now = utc_now()
        at_ms = fight["at"]
        rating = fight["rating"]
        payload_summary = {
            key: fight.get(key) for key in (
                "id", "kind", "at", "at_utc", "seed", "atk", "def", "atkName",
                "defName", "winner", "rounds", "why", "hp", "rating", "lt", "ab", "acts", "test", "bot",
            ) if key in fight
        }
        hp = fight["hp"]
        atk_rating = rating.get("atk", {})
        def_rating = rating.get("def", {})
        db.execute(
            """INSERT INTO arena_fights(
                fight_id,kind,at_ms,at_utc,seed,atk_key,def_key,atk_name,def_name,
                winner,rounds,why,atk_hp,def_hp,atk_rating_from,atk_rating_delta,
                def_rating_from,def_rating_delta,turn_by_luck,ability_count,is_test,is_bot,
                payload_json,received_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                fight_id, fight["kind"], at_ms, fight["at_utc"], fight.get("seed"),
                fight.get("atk"), fight.get("def"), fight.get("atkName"), fight.get("defName"),
                fight.get("winner"), fight.get("rounds"), fight.get("why"),
                hp.get("atk"), hp.get("def"), atk_rating.get("from"), atk_rating.get("d"),
                def_rating.get("from"), def_rating.get("d"),
                fight.get("lt"), fight.get("ab"), int(fight["test"]), int(fight["bot"]),
                json_dumps(payload_summary), now,
            ),
        )
        if event_rows:
            db.executemany(
                """INSERT INTO arena_events(
                    fight_id,event_index,event_type,round_number,actor_key,target_key,
                    action_code,amount,damage,remaining_hp,payload_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                event_rows,
            )

        display_names: dict[str, str] = {}
        for side in SIDES:
            heroes = roster_by_side[side]
            valid_logins = sorted({hero["login"] for hero in heroes if hero.get("login")})
            composition: dict[str, int] = {}
            for hero in heroes:
                role = hero.get("role")
                if role:
                    composition[role] = composition.get(role, 0) + 1
            composition_key = "|".join(f"{role}x{composition[role]}" for role in sorted(composition))
            roster_key = ",".join(valid_logins)
            side_rating = rating.get(side, {})
            leader_login = valid_login(fight.get(side))
            if leader_login not in valid_logins:
                leader_login = None
            leader_name = fight.get(f"{side}Name")
            won = _winner_for_side(fight["winner"], side)
            db.execute(
                """INSERT INTO arena_fight_sides(
                    fight_id,side,leader_login,leader_name,hp_percent,rating_from,rating_delta,
                    won,participant_count,roster_key,composition_key
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    fight_id, side, leader_login, leader_name, hp.get(side),
                    side_rating.get("from"), side_rating.get("d"), won,
                    len(heroes), roster_key, composition_key,
                ),
            )

            for hero in heroes:
                key = hero["k"]
                stat = stats[key]
                login = hero.get("login")
                if login:
                    display_names[login] = hero.get("name") or login
                source_dealt = hero.get("source_dealt")
                source_healed = hero.get("source_healed")
                source_kills = hero.get("source_kills")
                final_fell = int(bool(hero["fell"])) if "fell" in hero else (
                    int(not alive[key]) if stat["deaths"] else None
                )
                damage_dealt = source_dealt if source_dealt is not None else stat["damage_dealt"]
                healing_done = source_healed if source_healed is not None else stat["healing_done"]
                kills = source_kills if source_kills is not None else stat["kills"]
                db.execute(
                    """INSERT INTO arena_participants(
                        fight_id,unit_key,side,login,display_name,role,level,line,max_hp,starting_hp,luck,
                        guild_name,look_json,gear_json,source_dealt,source_healed,source_kills,
                        fell_hint,shadow,capped,coins,xp,damage_dealt,damage_received,
                        healing_done,healing_received,kills,deaths,final_fell,hits,hits_landed,
                        critical_hits,dodges,turns,rounds_participated,action_count,ability_count,
                        status_count,revives_given,revives_received,phoenix_count,skeletons_summoned,final_hp
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        fight_id, key, side, login, hero["name"], hero.get("role"), hero.get("level"),
                        hero.get("line"), hero.get("hp"), hero.get("starting_hp"), hero.get("luck"), hero.get("guild_name"),
                        json_dumps(hero["look"]) if hero.get("look") else None,
                        json_dumps(hero["gear"]) if hero.get("gear") else None,
                        source_dealt, source_healed, source_kills,
                        int(bool(hero["fell"])) if "fell" in hero else None,
                        int(bool(hero.get("shadow"))), int(bool(hero.get("capped"))),
                        hero.get("coins"), hero.get("xp"),
                        damage_dealt, stat["damage_received"], healing_done, stat["healing_received"],
                        kills, stat["deaths"], final_fell, stat["hits"], stat["hits_landed"],
                        stat["critical_hits"], stat["dodges"], stat["turns"], len(stat["rounds"]),
                        stat["action_count"], stat["ability_count"], stat["status_count"],
                        stat["revives_given"], stat["revives_received"], stat["phoenix_count"],
                        stat["skeletons_summoned"], stat["final_hp"],
                    ),
                )

        for (unit_key, event_type, action_code), action in actions.items():
            login = next(
                (hero.get("login") for side in SIDES for hero in roster_by_side[side] if hero["k"] == unit_key),
                None,
            )
            db.execute(
                """INSERT INTO arena_participant_actions(
                    fight_id,unit_key,login,event_type,action_code,action_name,uses,damage,healing
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    fight_id, unit_key, login, event_type, action_code, action["name"],
                    action["uses"], action["damage"], action["healing"],
                ),
            )
        return True, display_names

    async def collect_once(self) -> None:
        db = self.db.db
        attempts = 0
        inserted = 0

        while True:
            # Keep cursor edits responsive during long sequential scans. The lock covers
            # one requested ID and its persistence, so a manual update cannot be
            # overwritten by the current fight but does not wait for the whole cycle.
            async with self._scan_lock:
                cursor = self.debug_scan_state()["next_fight_id"]
                fight = await self._fetch_fight(cursor)
                attempts += 1
                if fight is None:
                    # Missing/not-yet-created fight: keep this ID for the next cycle.
                    self.log.debug("arena scan waiting at fight_id=%s", cursor)
                    break

                db.execute("BEGIN")
                try:
                    is_new, _ = self._insert_fight(fight)
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

                # Also rebuild names for already stored fights so a failed core-registry
                # update can be retried without inserting or counting the fight twice.
                fight_names = {
                    hero["login"]: hero.get("name") or hero["login"]
                    for side in SIDES
                    for hero in fight["teams"].get(side, [])
                    if isinstance(hero, dict) and hero.get("login")
                }
                if fight_names:
                    await self.ctx.core_db.add_players(fight_names, self.module_id)

                if is_new:
                    inserted += 1
                cursor = fight["id"] + 1
                self.meta_set("scan_cursor", str(cursor))
                db.commit()

        async with self._scan_lock:
            self.meta_set("last_scan_at", utc_now())
            db.commit()
            cursor = self.debug_scan_state()["next_fight_id"]
        self.log.debug("arena scan attempts=%s inserted=%s cursor=%s", attempts, inserted, cursor)

    async def summary(self) -> dict[str, Any]:
        base = await super().summary()
        row = self.db.db.execute(
            """SELECT
                   (SELECT COUNT(*) FROM arena_fights) AS fights,
                   (SELECT COUNT(DISTINCT p.login) FROM arena_participants p
                    JOIN arena_fights f ON f.fight_id=p.fight_id
                    WHERE p.login IS NOT NULL AND f.is_test=0 AND f.is_bot=0) AS players,
                   (SELECT COUNT(*) FROM arena_events e
                    JOIN arena_fights f ON f.fight_id=e.fight_id
                    WHERE f.is_test=0 AND f.is_bot=0) AS events,
                   (SELECT MAX(fight_id) FROM arena_fights) AS latest_fight_id"""
        ).fetchone()
        base["counts"] = {
            "fights": int(row["fights"] or 0),
            "players": int(row["players"] or 0),
            "events": int(row["events"] or 0),
        }
        base["latest_fight_id"] = row["latest_fight_id"]
        return base

    @staticmethod
    def _win_rate(wins: int, losses: int) -> float | None:
        total = wins + losses
        return round(wins * 100 / total, 2) if total else None

    PLAYER_SORT_COLUMNS = {
        "login": "login",
        "display_name": "display_name",
        "primary_role": "primary_role",
        "fights": "fights",
        "wins": "wins",
        "losses": "losses",
        "draws": "draws",
        "win_rate": "win_rate",
        "damage_dealt": "damage_dealt",
        "avg_damage": "avg_damage",
        "damage_received": "damage_received",
        "healing_done": "healing_done",
        "avg_healing": "avg_healing",
        "kills": "kills",
        "deaths": "deaths",
        "avg_hp": "avg_hp",
        "attack_fights": "attack_fights",
        "defense_fights": "defense_fights",
        "rating_delta": "rating_delta",
        "max_damage": "max_damage",
        "usefulness": "usefulness",
    }

    @staticmethod
    def _add_player_usefulness(items: list[dict[str, Any]]) -> None:
        """Attach a cohort-relative 0–100 score using the published weighted formula."""
        component_values: dict[str, list[float | None]] = {}
        for item in items:
            fights = max(1, int(item.get("fights") or 0))

            def ratio(field: str) -> float | None:
                value = _number(item.get(field))
                return value / fights if value is not None else None

            wins = int(item.get("wins") or 0)
            draws = int(item.get("draws") or 0)
            attack_fights = int(item.get("attack_fights") or 0)
            defense_fights = int(item.get("defense_fights") or 0)
            values = {
                "result_rate": (wins + 0.5 * draws) / fights,
                "avg_damage": _number(item.get("avg_damage")),
                "damage_received_per_fight": ratio("damage_received"),
                "avg_healing": _number(item.get("avg_healing")),
                "kills_per_fight": ratio("kills"),
                "deaths_per_fight": ratio("deaths"),
                "rating_per_fight": ratio("rating_delta"),
                "max_damage": _number(item.get("max_damage")),
                "avg_hp": _number(item.get("avg_hp")),
                "fights": float(item.get("fights") or 0),
                "side_balance": max(
                    0.0, 1.0 - abs(attack_fights - defense_fights) / fights
                ),
            }
            for key, value in values.items():
                component_values.setdefault(key, []).append(value)
            item["usefulness"] = 0.0

        for key, _label, weight, _basis, higher_is_better in PLAYER_USEFULNESS_COMPONENTS:
            values = component_values.get(key, [])
            ordered = sorted(value for value in values if value is not None)
            for index, value in enumerate(values):
                if value is None or len(ordered) <= 1:
                    percentile = 50.0
                else:
                    left = bisect.bisect_left(ordered, value)
                    right = bisect.bisect_right(ordered, value) - 1
                    percentile = ((left + right) / 2) / (len(ordered) - 1) * 100
                if not higher_is_better:
                    percentile = 100.0 - percentile
                items[index]["usefulness"] += weight * percentile / 100

        for item in items:
            item["usefulness"] = round(item["usefulness"], 1)

    def _player_aggregate_query(self, search: str = "") -> tuple[str, tuple[str, ...]]:
        """Shared, public-only player aggregate used by ranking and records."""
        conditions = [
            "p.login IS NOT NULL",
            "f.is_test=0",
            "f.is_bot=0",
        ]
        params: list[str] = []
        term = str(search or "").strip()[:64]
        if term:
            conditions.append(
                "(LOWER(p.login) LIKE LOWER(?) OR LOWER(COALESCE(p.display_name,'')) LIKE LOWER(?))"
            )
            pattern = f"%{term}%"
            params.extend((pattern, pattern))
        query = f"""SELECT p.login, MAX(p.display_name) AS display_name,
                   COUNT(*) AS fights,
                   SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                   SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                   SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                   ROUND(100.0 * SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) /
                         NULLIF(SUM(CASE WHEN s.won IN (0,1) THEN 1 ELSE 0 END),0), 2) AS win_rate,
                   SUM(p.damage_dealt) AS damage_dealt,
                   AVG(p.damage_dealt) AS avg_damage,
                   SUM(p.damage_received) AS damage_received,
                   SUM(p.healing_done) AS healing_done,
                   AVG(p.healing_done) AS avg_healing,
                   SUM(p.kills) AS kills, SUM(p.deaths) AS deaths,
                   AVG(p.max_hp) AS avg_hp,
                   SUM(CASE WHEN p.side='atk' THEN 1 ELSE 0 END) AS attack_fights,
                   SUM(CASE WHEN p.side='def' THEN 1 ELSE 0 END) AS defense_fights,
                   SUM(CASE WHEN p.side='atk' THEN COALESCE(f.atk_rating_delta,0)
                            ELSE COALESCE(f.def_rating_delta,0) END) AS rating_delta,
                   MAX(p.damage_dealt) AS max_damage,
                   (SELECT p2.role FROM arena_participants p2
                    JOIN arena_fights f2 ON f2.fight_id=p2.fight_id
                    WHERE p2.login=p.login COLLATE NOCASE AND f2.is_test=0 AND f2.is_bot=0
                    GROUP BY p2.role ORDER BY COUNT(*) DESC LIMIT 1) AS primary_role
            FROM arena_participants p
            JOIN arena_fights f ON f.fight_id=p.fight_id
            JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
            WHERE {' AND '.join(conditions)}
            GROUP BY p.login COLLATE NOCASE"""
        return query, tuple(params)

    def players_page(
        self,
        *,
        page: int = 1,
        page_size: int = 25,
        sort: str = "fights",
        direction: str = "desc",
        search: str = "",
        min_fights: int = 1,
    ) -> dict[str, Any]:
        """Return a filtered page of the global public PvP leaderboard."""
        page = max(1, min(100_000, int(page)))
        page_size = max(1, min(100, int(page_size)))
        min_fights = max(1, min(100_000, int(min_fights)))
        sort_key = sort if sort in self.PLAYER_SORT_COLUMNS else "fights"
        sort_column = self.PLAYER_SORT_COLUMNS[sort_key]
        order = "ASC" if str(direction).lower() == "asc" else "DESC"
        direction_value = order.lower()
        query, params = self._player_aggregate_query(search)
        db = self.db.db
        filtered = f"SELECT * FROM ({query}) AS leaderboard WHERE fights >= ?"
        total = int(db.execute(
            f"SELECT COUNT(*) FROM ({filtered}) AS filtered_leaderboard",
            (*params, min_fights),
        ).fetchone()[0] or 0)
        offset = (page - 1) * page_size

        # The score must be calculated against the entire filtered cohort, not
        # only the current page, so it remains stable while paging/sorting.
        rows = db.execute(
            f"SELECT * FROM ({filtered}) AS leaderboard",
            (*params, min_fights),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            for key in ("fights", "wins", "losses", "draws", "kills", "deaths"):
                item[key] = int(item[key] or 0)
            items.append(item)
        self._add_player_usefulness(items)

        # Stable secondary order: fights descending, then login ascending.
        items.sort(key=lambda item: str(item.get("login") or "").casefold())
        items.sort(key=lambda item: int(item.get("fights") or 0), reverse=True)
        if sort_key in {"login", "display_name", "primary_role"}:
            items.sort(
                key=lambda item: str(item.get(sort_column) or "").casefold(),
                reverse=order == "DESC",
            )
        else:
            items.sort(
                key=lambda item: (
                    float(item[sort_column])
                    if item.get(sort_column) is not None else float("-inf")
                ),
                reverse=order == "DESC",
            )
        page_items = items[offset:offset + page_size]
        pages = max(1, (total + page_size - 1) // page_size)
        return {
            "items": page_items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
            "sort": sort_key,
            "direction": direction_value,
            "search": str(search or "").strip()[:64],
            "min_fights": min_fights,
            "usefulness_formula": [
                {
                    "label": label,
                    "weight": weight,
                    "basis": basis,
                    "higher_is_better": higher_is_better,
                }
                for _key, label, weight, basis, higher_is_better
                in PLAYER_USEFULNESS_COMPONENTS
            ],
        }

    def _player_records(self, limit: int = 5) -> dict[str, list[dict[str, Any]]]:
        """Build the arena record board from one public-player aggregate query."""
        query, params = self._player_aggregate_query()
        rows = [dict(row) for row in self.db.db.execute(query, params).fetchall()]
        records: dict[str, list[dict[str, Any]]] = {}
        for field in (
            "fights", "wins", "win_rate", "damage_dealt", "max_damage",
            "healing_done", "kills", "rating_delta",
        ):
            minimum_fights = 5 if field == "win_rate" else 1
            candidates = [
                row for row in rows
                if int(row.get("fights") or 0) >= minimum_fights and row.get(field) is not None
            ]
            # Stable sorting leaves login ascending as the final tie-breaker.
            candidates.sort(key=lambda row: str(row.get("login") or "").casefold())
            candidates.sort(key=lambda row: int(row.get("fights") or 0), reverse=True)
            candidates.sort(key=lambda row: float(row[field]), reverse=True)
            records[field] = candidates[:max(1, min(10, int(limit)))]
        return records

    def _recent_fights(self, limit: int) -> list[dict[str, Any]]:
        db = self.db.db
        rows = db.execute(
            """SELECT f.*, a.roster_key AS atk_roster, d.roster_key AS def_roster,
                      a.composition_key AS atk_composition, d.composition_key AS def_composition
               FROM arena_fights f
               LEFT JOIN arena_fight_sides a ON a.fight_id=f.fight_id AND a.side='atk'
               LEFT JOIN arena_fight_sides d ON d.fight_id=f.fight_id AND d.side='def'
               ORDER BY f.at_ms DESC, f.fight_id DESC LIMIT ?""",
            (max(1, min(limit, 100)),),
        ).fetchall()
        if not rows:
            return []
        ids = [int(row["fight_id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        participant_rows = db.execute(
            f"""SELECT fight_id,side,login,display_name,role,level,line,max_hp,
                       damage_dealt,healing_done,kills,final_fell
                FROM arena_participants WHERE fight_id IN ({placeholders})
                ORDER BY side,line,login""",
            ids,
        ).fetchall()
        players_by_fight: dict[int, dict[str, list[dict[str, Any]]]] = {
            fight_id: {"atk": [], "def": []} for fight_id in ids
        }
        for row in participant_rows:
            players_by_fight[int(row["fight_id"])][row["side"]].append({
                "login": row["login"],
                "display_name": row["display_name"],
                "role": row["role"],
                "level": row["level"],
                "line": row["line"],
                "hp": row["max_hp"],
                "damage_dealt": row["damage_dealt"],
                "healing_done": row["healing_done"],
                "kills": row["kills"],
                "fell": bool(row["final_fell"]) if row["final_fell"] is not None else None,
            })
        result = []
        for row in rows:
            item = dict(row)
            item["atk_players"] = players_by_fight[item["fight_id"]]["atk"]
            item["def_players"] = players_by_fight[item["fight_id"]]["def"]
            item["at"] = item.pop("at_ms")
            item["received_at"] = item.pop("received_at")
            result.append(item)
        return result

    @measured_view("normalized_view")
    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        db = self.db.db
        count = db.execute(
            """SELECT
                   (SELECT COUNT(*) FROM arena_fights) AS fights,
                   (SELECT COUNT(DISTINCT login) FROM arena_participants WHERE login IS NOT NULL) AS players,
                   (SELECT COUNT(*) FROM arena_events) AS events,
                   (SELECT COUNT(*) FROM arena_fights WHERE is_test=0 AND is_bot=0) AS ranked_fights,
                   (SELECT AVG(rounds) FROM arena_fights WHERE is_test=0 AND is_bot=0) AS avg_rounds,
                   (SELECT MIN(fight_id) FROM arena_fights) AS first_fight_id,
                   (SELECT MAX(fight_id) FROM arena_fights) AS latest_fight_id"""
        ).fetchone()
        cursor_raw = self.meta_get("scan_cursor")
        coverage = {
            "first_fight_id": count["first_fight_id"],
            "latest_fight_id": count["latest_fight_id"],
            "next_fight_id": int(cursor_raw) if cursor_raw and cursor_raw.isdigit() else self.start_fight_id,
            "last_scan_at": self.meta_get("last_scan_at"),
        }
        total_fights = int(count["fights"] or 0)
        player_rows = db.execute(
            """SELECT p.login, MAX(p.display_name) AS display_name,
                      COUNT(*) AS fights,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      SUM(p.damage_dealt) AS damage_dealt,
                      AVG(p.damage_dealt) AS avg_damage,
                      SUM(p.damage_received) AS damage_received,
                      SUM(p.healing_done) AS healing_done,
                      AVG(p.healing_done) AS avg_healing,
                      SUM(p.kills) AS kills, SUM(p.deaths) AS deaths,
                      AVG(p.max_hp) AS avg_hp,
                      SUM(CASE WHEN p.side='atk' THEN 1 ELSE 0 END) AS attack_fights,
                      SUM(CASE WHEN p.side='def' THEN 1 ELSE 0 END) AS defense_fights,
                      SUM(CASE WHEN p.side='atk' THEN COALESCE(f.atk_rating_delta,0)
                               ELSE COALESCE(f.def_rating_delta,0) END) AS rating_delta,
                      MAX(p.damage_dealt) AS max_damage,
                      (SELECT p2.role FROM arena_participants p2
                       JOIN arena_fights f2 ON f2.fight_id=p2.fight_id
                       WHERE p2.login=p.login COLLATE NOCASE AND f2.is_test=0 AND f2.is_bot=0
                       GROUP BY p2.role ORDER BY COUNT(*) DESC LIMIT 1) AS primary_role
               FROM arena_participants p
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
               WHERE p.login IS NOT NULL AND f.is_test=0 AND f.is_bot=0
               GROUP BY p.login COLLATE NOCASE
               ORDER BY fights DESC, wins DESC, p.login COLLATE NOCASE LIMIT ?""",
            (max(1, min(limit, 100)),),
        ).fetchall()
        players = []
        for row in player_rows:
            item = dict(row)
            for key in ("wins", "losses", "draws", "fights", "kills", "deaths"):
                item[key] = int(item[key] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            players.append(item)

        class_rows = db.execute(
            """SELECT p.role, COUNT(*) AS appearances, COUNT(DISTINCT p.login) AS players,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      AVG(p.damage_dealt) AS avg_damage,
                      AVG(p.damage_received) AS avg_damage_received,
                      AVG(p.healing_done) AS avg_healing,
                      AVG(p.max_hp) AS avg_hp,
                      AVG(p.level) AS avg_level,
                      SUM(CASE WHEN p.side='atk' THEN 1 ELSE 0 END) AS attack_appearances,
                      SUM(CASE WHEN p.side='def' THEN 1 ELSE 0 END) AS defense_appearances,
                      SUM(CASE WHEN p.side='atk' THEN COALESCE(f.atk_rating_delta,0)
                               ELSE COALESCE(f.def_rating_delta,0) END) AS rating_delta
               FROM arena_participants p
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
               WHERE p.role IS NOT NULL AND f.is_test=0 AND f.is_bot=0
               GROUP BY p.role ORDER BY appearances DESC,p.role""",
        ).fetchall()
        classes = []
        for row in class_rows:
            item = dict(row)
            item["appearances"] = int(item["appearances"] or 0)
            item["players"] = int(item["players"] or 0)
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["draws"] = int(item["draws"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            classes.append(item)
        classes.sort(
            key=lambda item: (
                -(item["win_rate"] if item["win_rate"] is not None else -1),
                -item["appearances"],
                str(item["role"] or ""),
            )
        )

        matchup_rows = db.execute(
            """SELECT p.role AS role, opponent.role AS opponent_role,
                      COUNT(*) AS matchups,
                      SUM(CASE WHEN side.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN side.won=0 THEN 1 ELSE 0 END) AS losses,
                      AVG(p.damage_dealt) AS avg_damage,
                      AVG(p.healing_done) AS avg_healing
               FROM arena_participants p
               JOIN arena_participants opponent
                 ON opponent.fight_id=p.fight_id AND opponent.side<>p.side
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides side
                 ON side.fight_id=p.fight_id AND side.side=p.side
               WHERE p.role IS NOT NULL AND opponent.role IS NOT NULL
                 AND f.is_test=0 AND f.is_bot=0
               GROUP BY p.role,opponent.role
               ORDER BY matchups DESC,p.role,opponent.role"""
        ).fetchall()
        matchups = []
        for row in matchup_rows:
            item = dict(row)
            item["matchups"] = int(item["matchups"] or 0)
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            matchups.append(item)

        composition_rows = db.execute(
            """SELECT s.composition_key, COUNT(*) AS fights,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      AVG(f.rounds) AS avg_rounds
               FROM arena_fight_sides s JOIN arena_fights f ON f.fight_id=s.fight_id
               WHERE s.composition_key<>'' AND f.is_test=0 AND f.is_bot=0
               GROUP BY s.composition_key ORDER BY fights DESC,wins DESC LIMIT 20"""
        ).fetchall()
        compositions = []
        for row in composition_rows:
            item = dict(row)
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["draws"] = int(item["draws"] or 0)
            item["fights"] = int(item["fights"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            compositions.append(item)

        squad_rows = db.execute(
            """SELECT s.roster_key, COUNT(*) AS fights,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      AVG(f.rounds) AS avg_rounds
               FROM arena_fight_sides s JOIN arena_fights f ON f.fight_id=s.fight_id
               WHERE s.roster_key<>'' AND f.is_test=0 AND f.is_bot=0
               GROUP BY s.roster_key ORDER BY fights DESC,wins DESC LIMIT 20"""
        ).fetchall()
        squads = []
        for row in squad_rows:
            item = dict(row)
            item["players"] = item.pop("roster_key").split(",")
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["draws"] = int(item["draws"] or 0)
            item["fights"] = int(item["fights"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            squads.append(item)

        recent_fights = self._recent_fights(max(10, min(limit, 50)))
        return {
            "kind": "arena",
            "available": total_fights > 0,
            "counts": {
                "fights": total_fights,
                "ranked_fights": int(count["ranked_fights"] or 0),
                "players": int(count["players"] or 0),
                "events": int(count["events"] or 0),
                "avg_rounds": round(float(count["avg_rounds"]), 2) if count["avg_rounds"] is not None else None,
            },
            "coverage": coverage,
            "players": players,
            "classes": classes,
            "class_matchups": matchups,
            "compositions": compositions,
            "squads": squads,
            "records": self._player_records(),
            "recent_fights": recent_fights,
        }

    @measured_view("player_profile")
    async def player_profile(self, login: str) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {
                "available": False, "stats": {}, "fights": [],
                "actions": [], "opponents": [], "latest_team": None,
            }
        db = self.db.db
        aggregate = db.execute(
            """SELECT COUNT(*) AS fights,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      SUM(p.damage_dealt) AS damage_dealt,
                      SUM(p.damage_received) AS damage_received,
                      SUM(p.healing_done) AS healing_done,
                      SUM(p.healing_received) AS healing_received,
                      SUM(p.kills) AS kills, SUM(p.deaths) AS deaths,
                      SUM(p.hits) AS hits, SUM(p.hits_landed) AS hits_landed,
                      SUM(p.critical_hits) AS critical_hits, SUM(p.dodges) AS dodges,
                      SUM(p.turns) AS turns, SUM(p.action_count) AS actions,
                      SUM(p.ability_count) AS abilities, SUM(p.revives_given) AS revives,
                      SUM(p.phoenix_count) AS phoenix, SUM(p.skeletons_summoned) AS skeletons,
                      AVG(p.max_hp) AS avg_hp,
                      AVG(f.rounds) AS avg_rounds,
                      SUM(CASE WHEN p.side='atk' THEN 1 ELSE 0 END) AS attack_fights,
                      SUM(CASE WHEN p.side='def' THEN 1 ELSE 0 END) AS defense_fights,
                      (SELECT p2.level FROM arena_participants p2
                       JOIN arena_fights f2 ON f2.fight_id=p2.fight_id
                       WHERE p2.login=p.login COLLATE NOCASE AND p2.level IS NOT NULL
                         AND f2.is_test=0 AND f2.is_bot=0
                       ORDER BY COALESCE(f2.at_ms,0) DESC,f2.fight_id DESC LIMIT 1) AS level,
                      SUM(CASE WHEN p.side='atk' THEN COALESCE(f.atk_rating_delta,0)
                               ELSE COALESCE(f.def_rating_delta,0) END) AS rating_delta,
                      MAX(p.damage_dealt) AS max_damage,
                      MAX(p.display_name) AS display_name
               FROM arena_participants p
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
               WHERE p.login=? COLLATE NOCASE AND f.is_test=0 AND f.is_bot=0""",
            (normalized,),
        ).fetchone()
        total = int(aggregate["fights"] or 0)
        if not total:
            return {
                "available": False, "stats": {}, "fights": [],
                "actions": [], "opponents": [], "latest_team": None,
            }

        stats = dict(aggregate)
        for key in (
            "fights", "wins", "losses", "draws", "kills", "deaths", "hits", "hits_landed",
            "critical_hits", "dodges", "turns", "actions", "abilities", "revives", "phoenix", "skeletons",
        ):
            stats[key] = int(stats[key] or 0)
        stats["win_rate"] = self._win_rate(stats["wins"], stats["losses"])

        role_rows = db.execute(
            """SELECT p.role,COUNT(*) AS fights,
                      SUM(CASE WHEN s.won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN s.won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN s.won=2 THEN 1 ELSE 0 END) AS draws,
                      AVG(p.damage_dealt) AS avg_damage,AVG(p.healing_done) AS avg_healing,
                      AVG(p.max_hp) AS avg_hp,
                      AVG(p.level) AS avg_level,
                      SUM(CASE WHEN p.side='atk' THEN 1 ELSE 0 END) AS attack_fights,
                      SUM(CASE WHEN p.side='def' THEN 1 ELSE 0 END) AS defense_fights,
                      SUM(CASE WHEN p.side='atk' THEN COALESCE(f.atk_rating_delta,0)
                               ELSE COALESCE(f.def_rating_delta,0) END) AS rating_delta
               FROM arena_participants p
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
               WHERE p.login=? COLLATE NOCASE AND p.role IS NOT NULL AND f.is_test=0 AND f.is_bot=0
               GROUP BY p.role ORDER BY fights DESC""",
            (normalized,),
        ).fetchall()
        roles = []
        for row in role_rows:
            item = dict(row)
            item["fights"] = int(item["fights"] or 0)
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["draws"] = int(item["draws"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            roles.append(item)
        roles.sort(
            key=lambda item: (
                -(item["win_rate"] if item["win_rate"] is not None else -1),
                -item["fights"],
                str(item["role"] or ""),
            )
        )

        action_rows = db.execute(
            """SELECT a.action_code,a.action_name,a.event_type,SUM(a.uses) AS uses,
                      SUM(a.damage) AS damage,SUM(a.healing) AS healing
               FROM arena_participant_actions a
               JOIN arena_fights f ON f.fight_id=a.fight_id
               WHERE a.login=? COLLATE NOCASE AND f.is_test=0 AND f.is_bot=0
               GROUP BY a.action_code,a.action_name,a.event_type
               ORDER BY uses DESC,damage DESC LIMIT 30""",
            (normalized,),
        ).fetchall()
        actions = [dict(row) for row in action_rows]

        opponent_rows = db.execute(
            """WITH pairs AS (
                   SELECT DISTINCT mine.fight_id,opponent.login,opponent.display_name,mine_side.won
                   FROM arena_participants mine
                   JOIN arena_fight_sides mine_side
                     ON mine_side.fight_id=mine.fight_id AND mine_side.side=mine.side
                   JOIN arena_participants opponent
                     ON opponent.fight_id=mine.fight_id AND opponent.side<>mine.side
                   JOIN arena_fights f ON f.fight_id=mine.fight_id
                   WHERE mine.login=? COLLATE NOCASE AND opponent.login IS NOT NULL
                     AND f.is_test=0 AND f.is_bot=0
               )
               SELECT login,MAX(display_name) AS display_name,COUNT(*) AS fights,
                      SUM(CASE WHEN won=1 THEN 1 ELSE 0 END) AS wins,
                      SUM(CASE WHEN won=0 THEN 1 ELSE 0 END) AS losses,
                      SUM(CASE WHEN won=2 THEN 1 ELSE 0 END) AS draws
               FROM pairs GROUP BY login COLLATE NOCASE
               ORDER BY fights DESC,wins DESC,login LIMIT 30""",
            (normalized,),
        ).fetchall()
        opponents = []
        for row in opponent_rows:
            item = dict(row)
            item["fights"] = int(item["fights"] or 0)
            item["wins"] = int(item["wins"] or 0)
            item["losses"] = int(item["losses"] or 0)
            item["draws"] = int(item["draws"] or 0)
            item["win_rate"] = self._win_rate(item["wins"], item["losses"])
            opponents.append(item)

        history_rows = db.execute(
            """SELECT f.fight_id,f.kind,f.at_ms,f.at_utc,f.atk_name,f.def_name,f.winner,
                      f.rounds,f.why,f.atk_hp,f.def_hp,f.atk_rating_delta,f.def_rating_delta,
                      p.side AS my_side,p.role,p.level,p.line,p.max_hp,p.starting_hp,p.damage_dealt,
                      CASE WHEN p.side='atk' THEN f.atk_rating_delta ELSE f.def_rating_delta END AS my_rating_delta,
                      p.damage_received,p.healing_done,p.healing_received,p.kills,p.deaths,
                      p.final_fell,p.gear_json,p.look_json,s.won AS result,
                      (SELECT GROUP_CONCAT(op.login, ',') FROM arena_participants op
                       WHERE op.fight_id=f.fight_id AND op.side<>p.side AND op.login IS NOT NULL) AS opponent_logins
               FROM arena_participants p
               JOIN arena_fights f ON f.fight_id=p.fight_id
               JOIN arena_fight_sides s ON s.fight_id=p.fight_id AND s.side=p.side
               WHERE p.login=? COLLATE NOCASE AND f.is_test=0 AND f.is_bot=0
               ORDER BY f.at_ms DESC,f.fight_id DESC LIMIT ?""",
            (normalized, MAX_PROFILE_FIGHTS),
        ).fetchall()
        fights = []
        for row in history_rows:
            item = dict(row)
            item["opponents"] = [value for value in (item.pop("opponent_logins") or "").split(",") if value]
            item["result"] = "win" if item["result"] == 1 else "loss" if item["result"] == 0 else "draw" if item["result"] == 2 else "unknown"
            for key in ("gear_json", "look_json"):
                raw = item.pop(key)
                try:
                    item[key.removesuffix("_json")] = json.loads(raw) if raw else None
                except (ValueError, TypeError):
                    item[key.removesuffix("_json")] = None
            item["at"] = item.pop("at_ms")
            fights.append(item)

        # The first history row is the player's latest public ranked fight.
        # Reuse its fight ID and side so the displayed lineup cannot drift from
        # the battle date/result shown in the profile history.
        latest_team = None
        if history_rows:
            latest_fight = history_rows[0]
            team_rows = db.execute(
                """SELECT login,display_name,role,level,line,max_hp,
                          damage_dealt,healing_done,kills,deaths,final_fell
                   FROM arena_participants
                   WHERE fight_id=? AND side=?
                   ORDER BY COALESCE(line,999),login COLLATE NOCASE""",
                (latest_fight["fight_id"], latest_fight["my_side"]),
            ).fetchall()
            latest_team = {
                "fight_id": latest_fight["fight_id"],
                "at": latest_fight["at_ms"],
                "side": latest_fight["my_side"],
                "result": (
                    "win" if latest_fight["result"] == 1
                    else "loss" if latest_fight["result"] == 0
                    else "draw" if latest_fight["result"] == 2
                    else "unknown"
                ),
                "members": [
                    {
                        **dict(row),
                        "is_current": bool(
                            row["login"] and row["login"].casefold() == normalized.casefold()
                        ),
                    }
                    for row in team_rows
                ],
            }

        return {
            "available": True,
            "stats": stats,
            "roles": roles,
            "actions": actions,
            "opponents": opponents,
            "fights": fights,
            "latest_team": latest_team,
        }


MODULE_CLASS = ArenaModule
