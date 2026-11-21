from __future__ import annotations

import json
import math
import re
from typing import Any

from app.core.config import settings
from app.core.http_client import GameApiError, GameApiNotFound
from app.core.module import BaseModule
from app.core.utils import is_number, json_dumps, payload_hash, utc_now, valid_login


MEMBER_ROLES = {"leader", "lead", "officer", "trusted", "novice", "member"}
CONTRACT_KINDS = {"hunt", "caravan", "fort", "rival"}


def _text(value: Any, limit: int = 500) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def _id(value: Any) -> str | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value).strip()
    return value[:80] if value else None


def _int(value: Any, minimum: int = 0) -> int | None:
    if not is_number(value):
        return None
    try:
        number = float(value)
        if not math.isfinite(number):
            return None
        result = int(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if result >= minimum else None


def _bool(value: Any) -> int | None:
    return 1 if value is True else 0 if value is False else None


class GuildsModule(BaseModule):
    """Shared guild directory, public membership snapshots and global contracts."""

    module_id = "guilds"
    display_name = "Гильдии"
    description = (
        "Общий каталог гильдий, публичные составы и доска контрактов. "
        "Сборы и бои citymon пока недоступны через разрешённый GET/SSE API."
    )
    interval_seconds = 900

    def __init__(self, ctx):
        super().__init__(ctx)
        self.interval_seconds = settings.guilds_interval_seconds
        self.detail_batch_size = settings.guilds_detail_batch_size
        self.hero_batch_size = settings.guilds_hero_batch_size

    async def on_initialize(self) -> None:
        db = self.db.db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS guilds (
                guild_id TEXT PRIMARY KEY, name TEXT NOT NULL, tag TEXT, emblem TEXT,
                level INTEGER, xp INTEGER, member_count INTEGER, member_limit INTEGER,
                is_open INTEGER, description TEXT, is_listed INTEGER NOT NULL DEFAULT 1,
                roster_complete INTEGER, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                last_detail_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_guilds_listed_name ON guilds(is_listed,name COLLATE NOCASE);

            CREATE TABLE IF NOT EXISTS guild_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL,
                observed_at TEXT NOT NULL, payload_hash TEXT NOT NULL, payload_json TEXT NOT NULL,
                UNIQUE(guild_id,payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_guild_observations_time
                ON guild_observations(guild_id,observed_at DESC);

            CREATE TABLE IF NOT EXISTS guild_memberships (
                guild_id TEXT NOT NULL, login TEXT NOT NULL COLLATE NOCASE, display_name TEXT,
                role TEXT NOT NULL, joined_at_ms INTEGER, first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL, last_observed_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(guild_id,login)
            );
            CREATE INDEX IF NOT EXISTS idx_guild_memberships_login
                ON guild_memberships(login COLLATE NOCASE,active);
            CREATE INDEX IF NOT EXISTS idx_guild_memberships_guild
                ON guild_memberships(guild_id,active,role);

            CREATE TABLE IF NOT EXISTS guild_hero_states (
                guild_id TEXT NOT NULL, login TEXT NOT NULL COLLATE NOCASE,
                display_name TEXT, role TEXT, level INTEGER, power INTEGER,
                payload_json TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(guild_id,login)
            );
            CREATE INDEX IF NOT EXISTS idx_guild_hero_states_login
                ON guild_hero_states(login COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_guild_hero_states_updated
                ON guild_hero_states(updated_at DESC);

            CREATE TABLE IF NOT EXISTS guild_hero_items (
                guild_id TEXT NOT NULL, login TEXT NOT NULL COLLATE NOCASE,
                item_index INTEGER NOT NULL, item_id TEXT, item_name TEXT NOT NULL,
                base_name TEXT, slot TEXT, rarity TEXT, enhancement INTEGER,
                stats_json TEXT NOT NULL,
                PRIMARY KEY(guild_id,login,item_index)
            );
            CREATE INDEX IF NOT EXISTS idx_guild_hero_items_variant
                ON guild_hero_items(item_id,enhancement,rarity);
            CREATE INDEX IF NOT EXISTS idx_guild_hero_items_player
                ON guild_hero_items(guild_id,login COLLATE NOCASE);

            CREATE TABLE IF NOT EXISTS guild_member_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL UNIQUE,
                guild_id TEXT NOT NULL, login TEXT NOT NULL COLLATE NOCASE,
                event_type TEXT NOT NULL, old_role TEXT, new_role TEXT, observed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_guild_member_events_login
                ON guild_member_events(login COLLATE NOCASE,observed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_guild_member_events_guild
                ON guild_member_events(guild_id,observed_at DESC);

            CREATE TABLE IF NOT EXISTS guild_war_boards (
                id INTEGER PRIMARY KEY AUTOINCREMENT, battle_at_ms INTEGER, close_at_ms INTEGER,
                is_closed INTEGER, rules_json TEXT NOT NULL, observed_at TEXT NOT NULL,
                payload_hash TEXT NOT NULL UNIQUE
            );
            CREATE INDEX IF NOT EXISTS idx_guild_war_boards_time
                ON guild_war_boards(observed_at DESC);

            CREATE TABLE IF NOT EXISTS guild_contracts (
                contract_key TEXT PRIMARY KEY, contract_id TEXT NOT NULL, battle_at_ms INTEGER,
                kind TEXT NOT NULL, title TEXT, name TEXT, place TEXT, description TEXT, enemy TEXT,
                win_xp INTEGER, win_coins INTEGER, win_gxp INTEGER, lose_xp INTEGER, lose_coins INTEGER,
                taken INTEGER, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_guild_contracts_battle
                ON guild_contracts(battle_at_ms DESC,last_seen_at DESC);
            CREATE TABLE IF NOT EXISTS guild_contract_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, contract_key TEXT NOT NULL,
                observed_at TEXT NOT NULL, payload_hash TEXT NOT NULL, payload_json TEXT NOT NULL,
                UNIQUE(contract_key,payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_guild_contract_observations_time
                ON guild_contract_observations(contract_key,observed_at DESC);
        """)
        # A stable migration marker is reserved for future privacy/schema migrations.
        self.meta_migrate("privacy_schema", "1")
        db.commit()

    def player_logins(self, payload: Any) -> set[str]:
        # Roster observations must not become online/activity signals. Confirmed
        # members are registered separately via add_players(record_activity=False).
        return set()

    @staticmethod
    def _summary(row: Any, member_limit: int | None) -> dict[str, Any] | None:
        if not isinstance(row, dict):
            return None
        gid, name = _id(row.get("id")), _text(row.get("name"), 120)
        if not gid or not name:
            return None
        item: dict[str, Any] = {"id": gid, "name": name}
        for key, size in (("tag", 8), ("emblem", 48)):
            value = _text(row.get(key), size)
            if value is not None:
                item[key] = value
        for key in ("level", "count", "free"):
            value = _int(row.get(key))
            if value is not None:
                item[key] = value
        opened = _bool(row.get("open"))
        if opened is not None:
            item["open"] = bool(opened)
        if member_limit is not None:
            item["limit"] = member_limit
        return item

    @staticmethod
    def _detail(raw: Any, requested_id: str) -> dict[str, Any] | None:
        if not isinstance(raw, dict) or raw.get("ok") is not True or not isinstance(raw.get("guild"), dict):
            return None
        src = raw["guild"]
        gid = _id(src.get("id")) or requested_id
        name = _text(src.get("name"), 120)
        if gid != requested_id or not name:
            return None
        guild: dict[str, Any] = {"id": gid, "name": name}
        for key, size in (("tag", 8), ("emblem", 48), ("descr", 500)):
            value = _text(src.get(key), size)
            if value is not None:
                guild[key] = value
        for key in ("level", "xp", "count", "limit"):
            value = _int(src.get(key))
            if value is not None:
                guild[key] = value
        opened = _bool(src.get("open"))
        if opened is not None:
            guild["open"] = bool(opened)

        members = None
        complete = False
        if isinstance(raw.get("members"), list):
            raw_members = raw["members"]
            members = []
            for member in raw_members:
                if not isinstance(member, dict):
                    continue
                login = valid_login(member.get("login"))
                role = _text(member.get("role"), 24)
                if not login or role not in MEMBER_ROLES:
                    continue
                entry: dict[str, Any] = {"login": login, "role": role}
                display = _text(member.get("name"), 80)
                joined = _int(member.get("joinedAt"))
                if display:
                    entry["name"] = display
                if joined is not None:
                    entry["joinedAt"] = joined
                members.append(entry)
            count = _int(guild.get("count"))
            complete = (
                len(members) == len(raw_members)
                and len({m["login"] for m in members}) == len(members)
                and count is not None and count == len(raw_members)
            )
        return {"guild": guild, "members": members, "roster_complete": complete}

    @staticmethod
    def _contract(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        cid, kind = _id(raw.get("cid")), _text(raw.get("kind"), 24)
        if not cid or kind not in CONTRACT_KINDS:
            return None
        item: dict[str, Any] = {"cid": cid, "kind": kind}
        for key, size in (("title", 120), ("name", 120), ("place", 120),
                          ("desc", 500), ("enemy", 24)):
            value = _text(raw.get(key), size)
            if value is not None:
                item[key] = value
        for key in ("battleAt", "taken"):
            value = _int(raw.get(key))
            if value is not None:
                item[key] = value
        for group, keys in (("win", ("xp", "coins", "gxp")), ("lose", ("xp", "coins"))):
            src = raw.get(group)
            if isinstance(src, dict):
                values = {key: n for key in keys if (n := _int(src.get(key))) is not None}
                if values:
                    item[group] = values
        return item

    async def _save_index(self, raw: dict[str, Any]) -> list[str]:
        member_limit = _int(raw.get("limit"))
        rows = raw.get("guilds")
        if not isinstance(rows, list):
            return []
        guilds = [item for row in rows if (item := self._summary(row, member_limit))]
        safe: dict[str, Any] = {"guilds": guilds}
        if member_limit is not None:
            safe["limit"] = member_limit
        await self.db.save_snapshot("/api/guilds", safe)
        now, db = utc_now(), self.db.db
        if guilds or not rows:
            db.execute("UPDATE guilds SET is_listed=0")
        for item in guilds:
            db.execute("""
                INSERT INTO guilds(guild_id,name,tag,emblem,level,member_count,member_limit,
                    is_open,is_listed,first_seen_at,last_seen_at)
                VALUES(?,?,?,?,?,?,?,?,1,?,?)
                ON CONFLICT(guild_id) DO UPDATE SET name=excluded.name,
                    tag=COALESCE(excluded.tag,guilds.tag),emblem=COALESCE(excluded.emblem,guilds.emblem),
                    level=COALESCE(excluded.level,guilds.level),
                    member_count=COALESCE(excluded.member_count,guilds.member_count),
                    member_limit=COALESCE(excluded.member_limit,guilds.member_limit),
                    is_open=COALESCE(excluded.is_open,guilds.is_open),
                    is_listed=1,last_seen_at=excluded.last_seen_at
            """, (item["id"], item["name"], item.get("tag"), item.get("emblem"),
                  item.get("level"), item.get("count"), member_limit,
                  int(item["open"]) if "open" in item else None, now, now))
        if guilds or not rows:
            db.execute("""
                DELETE FROM guild_hero_items
                WHERE guild_id IN (SELECT guild_id FROM guilds WHERE is_listed=0)
            """)
            db.execute("""
                DELETE FROM guild_hero_states
                WHERE guild_id IN (SELECT guild_id FROM guilds WHERE is_listed=0)
            """)
        db.commit()
        return [item["id"] for item in guilds]

    def _member_event(self, gid: str, login: str, kind: str,
                      old_role: str | None, new_role: str | None, observed: str) -> None:
        key = payload_hash([gid, login, kind, old_role, new_role, observed])
        self.db.db.execute("""
            INSERT OR IGNORE INTO guild_member_events(
                event_key,guild_id,login,event_type,old_role,new_role,observed_at
            ) VALUES(?,?,?,?,?,?,?)
        """, (key, gid, login, kind, old_role, new_role, observed))

    async def _ingest_detail(self, gid: str, raw: Any) -> dict[str, str | None]:
        detail = self._detail(raw, gid)
        if detail is None:
            return {}
        guild, members = detail["guild"], detail["members"]
        now = utc_now()
        safe: dict[str, Any] = {"guild": guild, "roster_complete": detail["roster_complete"]}
        if members is not None:
            safe["members"] = members
        digest = payload_hash(safe)
        await self.db.save_snapshot("/api/guilds/guild", safe)
        db = self.db.db
        db.execute("""
            INSERT INTO guild_observations(guild_id,observed_at,payload_hash,payload_json)
            VALUES(?,?,?,?) ON CONFLICT(guild_id,payload_hash)
            DO UPDATE SET observed_at=excluded.observed_at
        """, (gid, now, digest, json_dumps(safe)))
        db.execute("""
            INSERT INTO guilds(guild_id,name,tag,emblem,level,xp,member_count,member_limit,
                is_open,description,roster_complete,first_seen_at,last_seen_at,last_detail_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(guild_id) DO UPDATE SET name=excluded.name,
                tag=COALESCE(excluded.tag,guilds.tag),emblem=COALESCE(excluded.emblem,guilds.emblem),
                level=COALESCE(excluded.level,guilds.level),xp=COALESCE(excluded.xp,guilds.xp),
                member_count=COALESCE(excluded.member_count,guilds.member_count),
                member_limit=COALESCE(excluded.member_limit,guilds.member_limit),
                is_open=COALESCE(excluded.is_open,guilds.is_open),
                description=COALESCE(excluded.description,guilds.description),
                roster_complete=excluded.roster_complete,last_seen_at=excluded.last_seen_at,
                last_detail_at=excluded.last_detail_at
        """, (gid, guild["name"], guild.get("tag"), guild.get("emblem"), guild.get("level"),
              guild.get("xp"), guild.get("count"), guild.get("limit"),
              int(guild["open"]) if "open" in guild else None, guild.get("descr"),
              int(detail["roster_complete"]), now, now, now))

        discovered: dict[str, str | None] = {}
        if members is not None:
            seen: set[str] = set()
            for member in members:
                login, role = member["login"], member["role"]
                seen.add(login)
                discovered[login] = member.get("name")
                previous = db.execute(
                    "SELECT role,active FROM guild_memberships WHERE guild_id=? AND login=? COLLATE NOCASE",
                    (gid, login),
                ).fetchone()
                if previous is None:
                    self._member_event(gid, login, "first_seen", None, role, now)
                else:
                    if not previous["active"]:
                        self._member_event(gid, login, "reappeared", previous["role"], role, now)
                    if previous["role"] != role:
                        self._member_event(gid, login, "role_changed", previous["role"], role, now)
                db.execute("""
                    INSERT INTO guild_memberships(guild_id,login,display_name,role,joined_at_ms,
                        first_seen_at,last_seen_at,last_observed_at,active)
                    VALUES(?,?,?,?,?,?,?,?,1)
                    ON CONFLICT(guild_id,login) DO UPDATE SET
                        display_name=COALESCE(excluded.display_name,guild_memberships.display_name),
                        role=excluded.role,
                        joined_at_ms=COALESCE(excluded.joined_at_ms,guild_memberships.joined_at_ms),
                        last_seen_at=excluded.last_seen_at,last_observed_at=excluded.last_observed_at,
                        active=1
                """, (gid, login, member.get("name"), role, member.get("joinedAt"), now, now, now))

            # Absence is an inference, and only complete rosters can support it.
            if detail["roster_complete"]:
                old_rows = db.execute(
                    "SELECT login,role FROM guild_memberships WHERE guild_id=? AND active=1", (gid,)
                ).fetchall()
                for old in old_rows:
                    if old["login"].lower() not in seen:
                        db.execute(
                            "UPDATE guild_memberships SET active=0,last_observed_at=? WHERE guild_id=? AND login=? COLLATE NOCASE",
                            (now, gid, old["login"]),
                        )
                        self._member_event(gid, old["login"], "missing_from_roster", old["role"], None, now)
                db.execute("""
                    DELETE FROM guild_hero_items
                    WHERE guild_id=? AND login NOT IN (
                        SELECT login FROM guild_memberships WHERE guild_id=? AND active=1
                    )
                """, (gid, gid))
                db.execute("""
                    DELETE FROM guild_hero_states
                    WHERE guild_id=? AND login NOT IN (
                        SELECT login FROM guild_memberships WHERE guild_id=? AND active=1
                    )
                """, (gid, gid))
        db.commit()
        return discovered

    async def _collect_board(self) -> bool:
        try:
            raw = await self.ctx.api.get_json("/api/guilds/war/board")
        except GameApiError as exc:
            self.log.info("Общая доска контрактов недоступна: %s", type(exc).__name__)
            return not ("HTTP 429" in str(exc) or "HTTP 503" in str(exc))
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            return True
        safe: dict[str, Any] = {}
        battle, close, closed = _int(raw.get("battleAt")), _int(raw.get("closeAt")), _bool(raw.get("closed"))
        if battle is not None:
            safe["battleAt"] = battle
        if close is not None:
            safe["closeAt"] = close
        if closed is not None:
            safe["closed"] = bool(closed)
        rules: dict[str, int] = {}
        if isinstance(raw.get("rules"), dict):
            for key in ("min", "minLevel", "joinHours"):
                if (value := _int(raw["rules"].get(key))) is not None:
                    rules[key] = value
        safe["rules"] = rules
        source = raw.get("contracts")
        contracts = [item for row in source if (item := self._contract(row))] if isinstance(source, list) else []
        safe["contracts"] = contracts
        await self.db.save_snapshot("/api/guilds/war/board", safe)
        now, digest, db = utc_now(), payload_hash(safe), self.db.db
        db.execute("""
            INSERT INTO guild_war_boards(battle_at_ms,close_at_ms,is_closed,rules_json,observed_at,payload_hash)
            VALUES(?,?,?,?,?,?) ON CONFLICT(payload_hash) DO UPDATE SET observed_at=excluded.observed_at
        """, (battle, close, closed, json_dumps(rules), now, digest))
        for item in contracts:
            key = f"{item['cid']}:{item.get('battleAt','')}"
            chash = payload_hash(item)
            win, lose = item.get("win", {}), item.get("lose", {})
            db.execute("""
                INSERT INTO guild_contracts(contract_key,contract_id,battle_at_ms,kind,title,name,
                    place,description,enemy,win_xp,win_coins,win_gxp,lose_xp,lose_coins,taken,
                    first_seen_at,last_seen_at,payload_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(contract_key) DO UPDATE SET kind=excluded.kind,title=excluded.title,
                    name=excluded.name,place=excluded.place,description=excluded.description,
                    enemy=excluded.enemy,win_xp=excluded.win_xp,win_coins=excluded.win_coins,
                    win_gxp=excluded.win_gxp,lose_xp=excluded.lose_xp,lose_coins=excluded.lose_coins,
                    taken=excluded.taken,last_seen_at=excluded.last_seen_at,payload_json=excluded.payload_json
            """, (key, item["cid"], item.get("battleAt"), item["kind"], item.get("title"),
                  item.get("name"), item.get("place"), item.get("desc"), item.get("enemy"),
                  win.get("xp"), win.get("coins"), win.get("gxp"), lose.get("xp"),
                  lose.get("coins"), item.get("taken"), now, now, json_dumps(item)))
            db.execute("""
                INSERT OR IGNORE INTO guild_contract_observations(
                    contract_key,observed_at,payload_hash,payload_json
                ) VALUES(?,?,?,?)
            """, (key, now, chash, json_dumps(item)))
        db.commit()
        return True

    async def collect_once(self) -> None:
        index = await self.ctx.api.get_json("/api/guilds")
        if not isinstance(index, dict) or index.get("ok") is not True or not isinstance(index.get("guilds"), list):
            return
        guild_ids = await self._save_index(index)
        if not await self._collect_board():
            return
        if not guild_ids:
            return

        # meta_get() reads SQLite TEXT, while _int() deliberately accepts only
        # numeric API values. Parse the persisted cursor explicitly or every
        # cycle falls back to zero and repeatedly fetches the first batch.
        cursor_value = self.meta_get("detail_cursor")
        try:
            cursor_number = int(cursor_value) if cursor_value is not None else 0
        except (TypeError, ValueError):
            cursor_number = 0
        cursor = max(0, cursor_number) % len(guild_ids)
        batch_size = min(self.detail_batch_size, len(guild_ids))
        players: dict[str, str | None] = {}
        consumed = 0
        for offset in range(batch_size):
            gid = guild_ids[(cursor + offset) % len(guild_ids)]
            try:
                raw = await self.ctx.api.get_json("/api/guilds/guild", params={"id": gid})
            except GameApiError as exc:
                if "HTTP 429" in str(exc) or "HTTP 503" in str(exc):
                    break
                self.log.info("Карточка гильдии пропущена (%s)", type(exc).__name__)
                consumed += 1
                continue
            except Exception as exc:  # noqa: BLE001 - isolate an individual guild
                self.log.info("Карточка гильдии пропущена (%s)", type(exc).__name__)
                consumed += 1
                continue
            try:
                players.update(await self._ingest_detail(gid, raw))
            except Exception as exc:  # noqa: BLE001 - isolate an individual guild
                self.log.warning("Не удалось сохранить карточку гильдии (%s)", type(exc).__name__)
            consumed += 1
        self.meta_set("detail_cursor", str((cursor + consumed) % len(guild_ids)))
        self.db.db.commit()
        if players:
            await self.ctx.core_db.add_players(players, self.module_id, record_activity=False)
        try:
            refreshed = await self.refresh_member_heroes()
            if refreshed["total"]:
                self.log.debug(
                    "Снимки героев: обновлено %s из %s участников",
                    refreshed["updated"], refreshed["total"],
                )
        except GameApiError as exc:
            self.log.info("Обновление героев прервано (%s)", type(exc).__name__)

    def ranking_memberships(self) -> list[dict[str, Any]]:
        """Return every known guild with its last-known active public member logins."""
        rows = self.db.db.execute(
            """
            SELECT g.guild_id,g.name,g.tag,g.level,g.xp,g.member_count,g.member_limit,
                g.emblem,g.description,g.is_open,g.is_listed,g.roster_complete,
                g.first_seen_at,g.last_seen_at,g.last_detail_at,m.login
            FROM guilds AS g
            LEFT JOIN guild_memberships AS m
              ON m.guild_id=g.guild_id AND m.active=1
            ORDER BY g.is_listed DESC,g.name COLLATE NOCASE,g.guild_id,m.login COLLATE NOCASE
            """
        ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            guild_id = str(row["guild_id"])
            guild = grouped.get(guild_id)
            if guild is None:
                guild = {
                    "guild_id": guild_id,
                    "name": row["name"],
                    "tag": row["tag"],
                    "guild_level": row["level"],
                    "guild_xp": row["xp"],
                    "member_count": row["member_count"],
                    "member_limit": row["member_limit"],
                    "emblem": row["emblem"],
                    "description": row["description"],
                    "is_open": None if row["is_open"] is None else bool(row["is_open"]),
                    "is_listed": bool(row["is_listed"]),
                    "roster_complete": None if row["roster_complete"] is None else bool(row["roster_complete"]),
                    "first_seen_at": row["first_seen_at"],
                    "last_seen_at": row["last_seen_at"],
                    "last_detail_at": row["last_detail_at"],
                    "members": [],
                }
                grouped[guild_id] = guild
            login = row["login"]
            if isinstance(login, str) and login:
                guild["members"].append(login.casefold())
        power_rows = self.db.db.execute("""
            SELECT s.guild_id,SUM(s.power) AS total_power,COUNT(*) AS players
            FROM guild_hero_states AS s
            JOIN guilds AS g ON g.guild_id=s.guild_id AND g.is_listed=1
            JOIN guild_memberships AS m
              ON m.guild_id=s.guild_id AND m.login=s.login COLLATE NOCASE AND m.active=1
            WHERE s.power IS NOT NULL
            GROUP BY s.guild_id
        """).fetchall()
        hero_power_by_guild = {
            str(row["guild_id"]): (int(row["total_power"]), int(row["players"]))
            for row in power_rows
        }
        for guild in grouped.values():
            total = hero_power_by_guild.get(guild["guild_id"])
            guild["hero_power_total"] = total[0] if total else None
            guild["players_with_hero_power"] = total[1] if total else 0
        return list(grouped.values())


    @staticmethod
    def _hero_detail(raw: Any, expected_login: str, expected_tid: str) -> dict[str, Any] | None:
        """Build a strict projection of one guild-visible hero response."""
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            return None
        if _id(raw.get("tid")) != expected_tid:
            return None
        source = raw.get("hero")
        if not isinstance(source, dict):
            return None
        name = _text(source.get("name"), 64)
        if not name or name.casefold() != expected_login.casefold():
            return None

        def numeric_fields(value: Any, keys: tuple[str, ...]) -> dict[str, int | float]:
            if not isinstance(value, dict):
                return {}
            result: dict[str, int | float] = {}
            for key in keys:
                number = value.get(key)
                if isinstance(number, bool) or not isinstance(number, (int, float)):
                    continue
                parsed = float(number)
                if math.isfinite(parsed):
                    result[key] = int(parsed) if parsed.is_integer() else parsed
            return result

        safe: dict[str, Any] = {"name": name}
        for key, limit in (("role", 32), ("roleName", 80)):
            value = _text(source.get(key), limit)
            if value:
                safe[key] = value
        for key in ("level", "power"):
            value = _int(source.get(key))
            if value is not None:
                safe[key] = value

        stat_keys = ("hp", "atk", "mag", "def", "crit", "critDmg", "luck",
                     "resist", "dodge", "healPow")
        safe["st"] = numeric_fields(source.get("st"), ("hp", "atk", "mag", "def"))

        items: list[dict[str, Any]] = []
        raw_items = source.get("items")
        if isinstance(raw_items, list):
            for row in raw_items[:30]:
                if not isinstance(row, dict):
                    continue
                item_name = _text(row.get("name"), 160)
                if not item_name:
                    continue
                item: dict[str, Any] = {"name": item_name}
                for key, limit in (("id", 80), ("slot", 32), ("rarity", 32),
                                   ("role", 32), ("baseName", 160)):
                    value = _text(row.get(key), limit)
                    if value:
                        item[key] = value
                enhancement = _int(row.get("en"))
                if enhancement is not None:
                    item["en"] = enhancement
                stats = numeric_fields(row.get("stats"), stat_keys)
                if stats:
                    item["stats"] = stats
                raw_look = row.get("look")
                if isinstance(raw_look, dict):
                    look = {
                        key: value for key in ("weapon", "shield", "armor", "hat")
                        if (value := _text(raw_look.get(key), 48))
                    }
                    if look:
                        item["look"] = look
                items.append(item)
        safe["items"] = items

        raw_skills = source.get("sk")
        if isinstance(raw_skills, dict):
            skills: dict[str, Any] = {}
            class_code = _text(raw_skills.get("c"), 32)
            if class_code:
                skills["c"] = class_code
            skill_level = _int(raw_skills.get("lv"))
            if skill_level is not None:
                skills["lv"] = skill_level
            raw_trained = raw_skills.get("t")
            raw_tree = raw_skills.get("tree")
            if isinstance(raw_tree, dict):
                tree: dict[str, Any] = {}
                for key, limit in (("id", 32), ("name", 80)):
                    value = _text(raw_tree.get(key), limit)
                    if value:
                        tree[key] = value
                color = _text(raw_tree.get("color"), 7)
                if color and len(color) == 7 and color[0] == "#" and all(
                    char in "0123456789abcdefABCDEF" for char in color[1:]
                ):
                    tree["color"] = color
                branches: list[dict[str, Any]] = []
                raw_branches = raw_tree.get("branches")
                if isinstance(raw_branches, list):
                    for branch in raw_branches[:8]:
                        if not isinstance(branch, dict):
                            continue
                        branch_name = _text(branch.get("name"), 80)
                        if not branch_name:
                            continue
                        branch_safe: dict[str, Any] = {"name": branch_name}
                        for key, limit in (("id", 32), ("icon", 16)):
                            value = _text(branch.get(key), limit)
                            if value:
                                branch_safe[key] = value
                        nodes: list[dict[str, Any]] = []
                        raw_nodes = branch.get("nodes")
                        if isinstance(raw_nodes, list):
                            for node in raw_nodes[:100]:
                                if not isinstance(node, dict):
                                    continue
                                node_name = _text(node.get("name"), 120)
                                node_id = _text(node.get("id"), 64)
                                if not node_name or not node_id:
                                    continue
                                node_safe: dict[str, Any] = {"id": node_id, "name": node_name}
                                for key in ("max", "req"):
                                    value = _int(node.get(key))
                                    if value is not None:
                                        node_safe[key] = value
                                kind = _text(node.get("kind"), 24)
                                if kind in {"key", "cap"}:
                                    node_safe["kind"] = kind
                                nodes.append(node_safe)
                        branch_safe["nodes"] = nodes
                        branches.append(branch_safe)
                tree["branches"] = branches
                skills["tree"] = tree
                # Accept learned ranks only for node IDs present in this public tree.
                known_node_ids = {
                    node["id"]
                    for branch in branches
                    for node in branch["nodes"]
                }
                if isinstance(raw_trained, dict):
                    trained: dict[str, int] = {}
                    for node_id, rank in list(raw_trained.items())[:200]:
                        if node_id not in known_node_ids:
                            continue
                        rank_value = _int(rank)
                        if rank_value is not None:
                            trained[node_id] = rank_value
                    skills["t"] = trained
            safe["sk"] = skills

        raw_abilities = source.get("ab")
        if isinstance(raw_abilities, dict):
            abilities: dict[str, Any] = {}
            for ability_key in ("ab", "ult"):
                row = raw_abilities.get(ability_key)
                if not isinstance(row, dict):
                    continue
                ability: dict[str, Any] = {}
                for key, limit in (("br", 32), ("id", 64), ("name", 120),
                                   ("icon", 16), ("text", 500)):
                    value = _text(row.get(key), limit)
                    if value:
                        ability[key] = value
                for key in ("bi", "lock"):
                    value = _int(row.get(key))
                    if value is not None:
                        ability[key] = value
                if ability:
                    abilities[ability_key] = ability
            safe["ab"] = abilities

        raw_look = source.get("look")
        if isinstance(raw_look, dict):
            look: dict[str, Any] = {}
            for key, limit in (("eyes", 48), ("hat", 48), ("aura", 48)):
                value = _text(raw_look.get(key), limit)
                if value:
                    look[key] = value
            color = _text(raw_look.get("color"), 7)
            if color and len(color) == 7 and color[0] == "#" and all(
                char in "0123456789abcdefABCDEF" for char in color[1:]
            ):
                look["color"] = color
            if isinstance(raw_look.get("blush"), bool):
                look["blush"] = raw_look["blush"]
            accents = raw_look.get("acc")
            if isinstance(accents, list):
                look["acc"] = [
                    value for entry in accents[:16]
                    if (value := _text(entry, 48))
                ]
            safe["look"] = look

        raw_gear = source.get("gear")
        if isinstance(raw_gear, dict):
            gear = {
                key: value for key in ("w", "wr", "s", "sr", "a", "ar",
                                        "am", "h", "hr", "t", "tr")
                if (value := _text(raw_gear.get(key), 48))
            }
            safe["gear"] = gear
        return safe

    def _store_hero_state(
        self, guild_id: str, login: str, display_name: str | None,
        hero: dict[str, Any],
    ) -> None:
        """Replace the one current hero snapshot and its current equipped-item rows."""
        normalized_login = valid_login(login)
        normalized_guild = _id(guild_id)
        if not normalized_login or not normalized_guild or not isinstance(hero, dict):
            return
        now = utc_now()
        role = _text(hero.get("role"), 32)
        level = _int(hero.get("level"))
        power = _int(hero.get("power"))
        db = self.db.db
        db.execute("""
            INSERT INTO guild_hero_states(
                guild_id,login,display_name,role,level,power,payload_json,updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(guild_id,login) DO UPDATE SET
                display_name=COALESCE(excluded.display_name,guild_hero_states.display_name),
                role=excluded.role,level=excluded.level,power=excluded.power,
                payload_json=excluded.payload_json,updated_at=excluded.updated_at
        """, (
            normalized_guild, normalized_login, _text(display_name, 80), role,
            level, power, json_dumps(hero), now,
        ))
        db.execute(
            "DELETE FROM guild_hero_items WHERE guild_id=? AND login=? COLLATE NOCASE",
            (normalized_guild, normalized_login),
        )
        item_rows = []
        for index, item in enumerate(hero.get("items", []) if isinstance(hero.get("items"), list) else []):
            if not isinstance(item, dict) or not _text(item.get("name"), 160):
                continue
            stats = item.get("stats") if isinstance(item.get("stats"), dict) else {}
            item_rows.append((
                normalized_guild, normalized_login, index,
                _text(item.get("id"), 80), _text(item.get("name"), 160) or "",
                _text(item.get("baseName"), 160), _text(item.get("slot"), 32),
                _text(item.get("rarity"), 32), _int(item.get("en")),
                json_dumps(stats),
            ))
        if item_rows:
            db.executemany("""
                INSERT INTO guild_hero_items(
                    guild_id,login,item_index,item_id,item_name,base_name,slot,rarity,
                    enhancement,stats_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """, item_rows)
        db.commit()

    async def refresh_member_heroes(self) -> dict[str, int]:
        """Refresh a rotating batch of current guild members without storing tids or history."""
        rows = self.db.db.execute("""
            SELECT m.guild_id,m.login FROM guild_memberships AS m
            JOIN guilds AS g ON g.guild_id=m.guild_id AND g.is_listed=1
            WHERE m.active=1
            ORDER BY m.guild_id,m.login COLLATE NOCASE
        """).fetchall()
        members = [(str(row["guild_id"]), str(row["login"])) for row in rows]
        if not members:
            self.meta_set("hero_cursor", "0")
            self.db.db.commit()
            return {"attempted": 0, "updated": 0, "total": 0}

        try:
            cursor = int(self.meta_get("hero_cursor") or "0")
        except (TypeError, ValueError):
            cursor = 0
        cursor %= len(members)
        batch_size = min(self.hero_batch_size, len(members))
        selected = [members[(cursor + offset) % len(members)] for offset in range(batch_size)]
        roster_cache: dict[str, dict[str, dict[str, Any]]] = {}
        consumed = 0
        updated = 0

        for guild_id, login in selected:
            if guild_id not in roster_cache:
                try:
                    roster = await self.ctx.api.get_json(
                        "/api/guilds/guild", params={"id": guild_id}
                    )
                except GameApiError as exc:
                    if "HTTP 429" in str(exc) or "HTTP 503" in str(exc):
                        break
                    roster_cache[guild_id] = {}
                except Exception as exc:  # noqa: BLE001 - isolate one guild's roster
                    self.log.info("Состав для обновления героев недоступен (%s)", type(exc).__name__)
                    roster_cache[guild_id] = {}
                else:
                    guild = roster.get("guild") if isinstance(roster, dict) else None
                    raw_members = roster.get("members") if isinstance(roster, dict) else None
                    by_login: dict[str, dict[str, Any]] = {}
                    if (
                        isinstance(roster, dict) and roster.get("ok") is True
                        and isinstance(guild, dict) and _id(guild.get("id")) == guild_id
                        and isinstance(raw_members, list)
                    ):
                        for member in raw_members:
                            if not isinstance(member, dict):
                                continue
                            member_login = valid_login(member.get("login"))
                            role = _text(member.get("role"), 24)
                            tid_value = member.get("tid")
                            if not member_login or role not in MEMBER_ROLES:
                                continue
                            if isinstance(tid_value, bool) or not isinstance(tid_value, (str, int)):
                                continue
                            tid = str(tid_value).strip()
                            if not tid.isascii() or not tid.isdigit() or len(tid) > 24 or int(tid) <= 0:
                                continue
                            by_login[member_login.casefold()] = {
                                "tid": tid, "display_name": _text(member.get("name"), 80),
                            }
                    roster_cache[guild_id] = by_login

            member_info = roster_cache[guild_id].get(login.casefold())
            if not member_info:
                consumed += 1
                continue
            try:
                raw = await self.ctx.api.get_json(
                    "/api/guilds/hero",
                    params={"tid": member_info["tid"], "guild": guild_id},
                )
            except GameApiError as exc:
                if "HTTP 429" in str(exc) or "HTTP 503" in str(exc):
                    break
                consumed += 1
                continue
            except Exception as exc:  # noqa: BLE001 - continue with other players
                self.log.info("Данные героя пропущены (%s)", type(exc).__name__)
                consumed += 1
                continue

            hero = self._hero_detail(raw, login, member_info["tid"])
            if hero is not None:
                self._store_hero_state(
                    guild_id, login, member_info.get("display_name"), hero
                )
                updated += 1
            consumed += 1

        self.meta_set("hero_cursor", str((cursor + consumed) % len(members)))
        self.db.db.commit()
        return {"attempted": consumed, "updated": updated, "total": len(members)}

    def guild_heroes(self) -> dict[str, Any]:
        """Return the latest saved public hero state for active listed-guild members."""
        stat_keys = ("hp", "atk", "mag", "def")
        rows = self.db.db.execute("""
            SELECT s.guild_id,s.login,s.display_name,s.role,s.level,s.power,
                s.payload_json,s.updated_at,g.name AS guild_name
            FROM guild_hero_states AS s
            JOIN guilds AS g ON g.guild_id=s.guild_id AND g.is_listed=1
            JOIN guild_memberships AS m
              ON m.guild_id=s.guild_id AND m.login=s.login COLLATE NOCASE AND m.active=1
            ORDER BY s.power DESC,s.login COLLATE NOCASE
        """).fetchall()

        heroes: list[dict[str, Any]] = []
        guild_ids: set[str] = set()
        logins: set[str] = set()
        latest_update: str | None = None
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            raw_stats = payload.get("st")
            if not isinstance(raw_stats, dict):
                raw_stats = {}

            stats: dict[str, int | float | None] = {}
            for key in stat_keys:
                value = raw_stats.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    stats[key] = None
                    continue
                number = float(value)
                stats[key] = (
                    int(number) if number.is_integer() else number
                ) if math.isfinite(number) else None

            role = _text(row["role"], 32) or _text(payload.get("role"), 32)
            role_name = _text(payload.get("roleName"), 80) or role
            login = str(row["login"])
            guild_id = str(row["guild_id"])
            heroes.append({
                "login": login,
                "display_name": (
                    _text(row["display_name"], 80)
                    or _text(payload.get("name"), 64)
                    or login
                ),
                "guild_id": guild_id,
                "guild_name": _text(row["guild_name"], 120) or guild_id,
                "role": role,
                "role_name": role_name,
                "level": row["level"],
                "power": row["power"],
                "stats": stats,
                "updated_at": row["updated_at"],
            })
            guild_ids.add(guild_id)
            logins.add(login.casefold())
            updated_at = row["updated_at"]
            if updated_at and (latest_update is None or updated_at > latest_update):
                latest_update = updated_at

        return {
            "available": bool(heroes),
            "heroes": heroes,
            "counts": {
                "heroes": len(heroes),
                "players": len(logins),
                "guilds": len(guild_ids),
            },
            "updated_at": latest_update,
        }

    def guild_items(self) -> dict[str, Any]:
        """Aggregate identical current equipped-item variants across active guild members."""
        rows = self.db.db.execute("""
            SELECT i.guild_id,i.item_id,i.item_name,i.base_name,i.slot,i.rarity,i.enhancement,
                i.stats_json,i.login,m.display_name,g.name AS guild_name,s.updated_at
            FROM guild_hero_items AS i
            JOIN guild_memberships AS m
              ON m.guild_id=i.guild_id AND m.login=i.login COLLATE NOCASE AND m.active=1
            JOIN guilds AS g ON g.guild_id=i.guild_id AND g.is_listed=1
            JOIN guild_hero_states AS s
              ON s.guild_id=i.guild_id AND s.login=i.login COLLATE NOCASE
            ORDER BY i.item_name COLLATE NOCASE,i.enhancement
        """).fetchall()

        grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
        rarity_counts: dict[str, int] = {}
        total_instances = 0
        latest_update: str | None = None
        for row in rows:
            try:
                stats = json.loads(row["stats_json"])
            except (TypeError, ValueError):
                stats = {}
            if not isinstance(stats, dict):
                stats = {}
            item_name = str(row["base_name"] or row["item_name"] or "Без названия")
            # The sharpening level is a separate table field, so strip a +N suffix
            # from either source name before displaying it.
            item_name = re.sub(r"\s*\+\s*\d+\s*$", "", item_name).strip() or item_name
            item_id = row["item_id"] or item_name
            key = (
                item_id, row["slot"], row["rarity"], row["enhancement"],
                json_dumps(stats),
            )
            item = grouped.get(key)
            if item is None:
                item = {
                    "item_id": row["item_id"], "name": item_name,
                    "slot": row["slot"], "rarity": row["rarity"],
                    "enhancement": row["enhancement"], "stats": stats,
                    "quantity": 0, "player_count": 0, "owners": [],
                    "_owners": {}, "updated_at": row["updated_at"],
                }
                grouped[key] = item
            item["quantity"] += 1
            owner_key = (str(row["login"]).casefold(), str(row["guild_name"] or ""))
            owner = item["_owners"].get(owner_key)
            if owner is None:
                owner = {
                    "login": row["login"], "display_name": row["display_name"] or row["login"],
                    "guild": row["guild_name"] or row["guild_id"], "quantity": 0,
                }
                item["_owners"][owner_key] = owner
            owner["quantity"] += 1
            if row["updated_at"] and (
                item["updated_at"] is None or row["updated_at"] > item["updated_at"]
            ):
                item["updated_at"] = row["updated_at"]
            if row["updated_at"] and (
                latest_update is None or row["updated_at"] > latest_update
            ):
                latest_update = row["updated_at"]
            total_instances += 1
            rarity = str(row["rarity"] or "unknown")
            rarity_counts[rarity] = rarity_counts.get(rarity, 0) + 1

        result = []
        for item in grouped.values():
            owners = list(item.pop("_owners").values())
            owners.sort(key=lambda owner: str(owner["display_name"]).casefold())
            item["owners"] = owners
            item["player_count"] = len(owners)
            result.append(item)
        result.sort(key=lambda item: (
            str(item["name"]).casefold(),
            -1 if item["enhancement"] is None else int(item["enhancement"]),
            str(item["rarity"] or ""),
        ))
        return {
            "available": bool(result),
            "items": result,
            "counts": {
                "variants": len(result), "instances": total_instances,
                "players": self.db.db.execute("""
                    SELECT COUNT(DISTINCT s.login)
                    FROM guild_hero_states AS s
                    JOIN guilds AS g ON g.guild_id=s.guild_id AND g.is_listed=1
                    JOIN guild_memberships AS m
                      ON m.guild_id=s.guild_id AND m.login=s.login COLLATE NOCASE AND m.active=1
                """).fetchone()[0],
            },
            "rarities": [
                {"value": rarity, "count": count}
                for rarity, count in sorted(rarity_counts.items())
            ],
            "updated_at": latest_update,
        }

    async def player_hero(self, login: str) -> dict[str, Any] | None:
        """Fetch a hero after confirming current membership from a fresh guild roster.

        The roster's internal tid is transient: it is used only for the hero request
        and is never saved or returned.
        """
        normalized = valid_login(login)
        if not normalized:
            return None
        rows = self.db.db.execute(
            """
            SELECT guild_id FROM guild_memberships
            WHERE login=? COLLATE NOCASE AND active=1
            ORDER BY last_observed_at DESC LIMIT 20
            """,
            (normalized,),
        ).fetchall()
        for row in rows:
            guild_id = _id(row["guild_id"])
            if not guild_id:
                continue
            try:
                roster = await self.ctx.api.get_json(
                    "/api/guilds/guild", params={"id": guild_id}
                )
            except GameApiNotFound:
                continue
            if not isinstance(roster, dict) or roster.get("ok") is not True:
                continue
            guild = roster.get("guild")
            members = roster.get("members")
            if (
                not isinstance(guild, dict)
                or _id(guild.get("id")) != guild_id
                or not isinstance(members, list)
            ):
                continue
            matches = [
                member for member in members
                if isinstance(member, dict)
                and valid_login(member.get("login")) == normalized
                and _text(member.get("role"), 24) in MEMBER_ROLES
            ]
            if len(matches) != 1:
                continue
            raw_tid = matches[0].get("tid")
            if isinstance(raw_tid, bool) or not isinstance(raw_tid, (str, int)):
                continue
            tid = str(raw_tid).strip()
            if not tid.isascii() or not tid.isdigit() or len(tid) > 24 or int(tid) <= 0:
                continue
            try:
                hero_raw = await self.ctx.api.get_json(
                    "/api/guilds/hero", params={"tid": tid, "guild": guild_id}
                )
            except GameApiNotFound:
                continue
            hero = self._hero_detail(hero_raw, normalized, tid)
            if hero is not None:
                self._store_hero_state(
                    guild_id, normalized, _text(matches[0].get("name"), 80), hero
                )
                return hero
        return None

    def guild_profile(self, guild_id: str) -> dict[str, Any] | None:
        """Return a saved public guild card and every currently known active roster member."""
        normalized_id = str(guild_id).strip() if guild_id is not None else ""
        if not normalized_id or len(normalized_id) > 128:
            return None
        db = self.db.db
        row = db.execute(
            """
            SELECT guild_id,name,tag,emblem,level,xp,member_count,member_limit,is_open,
                description,is_listed,roster_complete,first_seen_at,last_seen_at,last_detail_at
            FROM guilds WHERE guild_id=?
            """,
            (normalized_id,),
        ).fetchone()
        if row is None:
            return None
        members = [
            dict(member) for member in db.execute(
                """
                SELECT m.login,m.display_name,m.role,m.joined_at_ms,m.first_seen_at,
                    m.last_seen_at,m.last_observed_at,s.power AS hero_power
                FROM guild_memberships AS m
                LEFT JOIN guild_hero_states AS s
                  ON s.guild_id=m.guild_id AND s.login=m.login COLLATE NOCASE
                  AND EXISTS (
                      SELECT 1 FROM guilds AS listed_guild
                      WHERE listed_guild.guild_id=m.guild_id AND listed_guild.is_listed=1
                  )
                WHERE m.guild_id=? AND m.active=1
                ORDER BY
                    CASE m.role WHEN 'leader' THEN 0 WHEN 'lead' THEN 1
                        WHEN 'officer' THEN 2 ELSE 3 END,
                    m.login COLLATE NOCASE
                """,
                (normalized_id,),
            ).fetchall()
        ]
        guild = dict(row)
        guild["is_open"] = None if guild["is_open"] is None else bool(guild["is_open"])
        guild["is_listed"] = bool(guild["is_listed"])
        guild["roster_complete"] = (
            None if guild["roster_complete"] is None else bool(guild["roster_complete"])
        )
        known_hero_powers = [
            int(member["hero_power"])
            for member in members
            if member.get("hero_power") is not None
        ]
        guild["hero_power_total"] = sum(known_hero_powers) if known_hero_powers else None
        guild["players_with_hero_power"] = len(known_hero_powers)
        return {"guild": guild, "members": members, "known_member_count": len(members)}

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        db = self.db.db
        guilds = [dict(r) for r in db.execute("""
            SELECT guild_id,name,tag,emblem,level,xp,member_count,member_limit,is_open,
                description,is_listed,roster_complete,first_seen_at,last_seen_at,last_detail_at
            FROM guilds ORDER BY is_listed DESC,member_count DESC,name COLLATE NOCASE LIMIT ?
        """, (limit,)).fetchall()]
        counts = {
            "guilds": db.execute("SELECT COUNT(*) FROM guilds").fetchone()[0],
            "listed_guilds": db.execute("SELECT COUNT(*) FROM guilds WHERE is_listed=1").fetchone()[0],
            "active_memberships": db.execute("SELECT COUNT(*) FROM guild_memberships WHERE active=1").fetchone()[0],
            "known_members": db.execute("SELECT COUNT(DISTINCT login) FROM guild_memberships").fetchone()[0],
            "member_events": db.execute("SELECT COUNT(*) FROM guild_member_events").fetchone()[0],
            "contracts": db.execute("SELECT COUNT(*) FROM guild_contracts").fetchone()[0],
        }
        board = db.execute("""
            SELECT battle_at_ms,close_at_ms,is_closed,rules_json,observed_at
            FROM guild_war_boards ORDER BY observed_at DESC LIMIT 1
        """).fetchone()
        contracts = [dict(r) for r in db.execute("""
            SELECT contract_id,battle_at_ms,kind,title,name,place,description,enemy,
                win_xp,win_coins,win_gxp,lose_xp,lose_coins,taken,first_seen_at,last_seen_at
            FROM guild_contracts ORDER BY battle_at_ms DESC,last_seen_at DESC LIMIT ?
        """, (limit,)).fetchall()]
        events = [dict(r) for r in db.execute("""
            SELECT guild_id,login,event_type,old_role,new_role,observed_at
            FROM guild_member_events ORDER BY observed_at DESC,id DESC LIMIT ?
        """, (limit,)).fetchall()]
        war = None
        if board:
            war = {
                "battle_at_ms": board["battle_at_ms"], "close_at_ms": board["close_at_ms"],
                "closed": None if board["is_closed"] is None else bool(board["is_closed"]),
                "rules": json.loads(board["rules_json"]), "observed_at": board["observed_at"],
                "contracts": contracts,
            }
        return {
            "kind": self.module_id, "available": bool(guilds or board), "counts": counts,
            "guilds": guilds, "war_board": war, "member_events": events,
            "limitations": {
                "citymon_lobbies": "not_collected_get_only_api",
                "member_departures": "inferred_from_complete_roster_snapshots",
            },
        }

    async def player_profile(self, login: str) -> dict[str, Any]:
        login = valid_login(login)
        if not login:
            return {"available": False, "stats": {}, "memberships": [], "events": []}
        db = self.db.db
        memberships = [dict(r) for r in db.execute("""
            SELECT m.guild_id,g.name AS guild_name,g.tag AS guild_tag,m.display_name,m.role,
                m.joined_at_ms,m.first_seen_at,m.last_seen_at,m.last_observed_at,m.active
            FROM guild_memberships m LEFT JOIN guilds g ON g.guild_id=m.guild_id
            WHERE m.login=? COLLATE NOCASE
            ORDER BY m.active DESC,m.last_seen_at DESC LIMIT 100
        """, (login,)).fetchall()]
        events = [dict(r) for r in db.execute("""
            SELECT e.guild_id,g.name AS guild_name,e.event_type,e.old_role,e.new_role,e.observed_at
            FROM guild_member_events e LEFT JOIN guilds g ON g.guild_id=e.guild_id
            WHERE e.login=? COLLATE NOCASE
            ORDER BY e.observed_at DESC,e.id DESC LIMIT 100
        """, (login,)).fetchall()]
        if not memberships and not events:
            return {"available": False, "stats": {}, "memberships": [], "events": []}
        return {
            "available": True,
            "stats": {
                "guilds_seen": len({r["guild_id"] for r in memberships}),
                "active_guilds": sum(1 for r in memberships if r["active"]),
                "role_changes": sum(1 for r in events if r["event_type"] == "role_changed"),
                "missing_from_roster": sum(1 for r in events if r["event_type"] == "missing_from_roster"),
            },
            "memberships": memberships, "events": events,
        }


MODULE_CLASS = GuildsModule
