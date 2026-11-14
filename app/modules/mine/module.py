from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.module import BaseModule
from app.core.utils import activity_windows, is_number, json_dumps, payload_hash, utc_now, valid_login


class MineModule(BaseModule):
    module_id = "mine"
    display_name = "Шахта"
    description = "Общая доска шахты, недельный рейтинг, участие в добыче и публичные карточки игроков."
    interval_seconds = 180

    # Only shared-world fields are admitted. The endpoint may also return `me`,
    # `news`, `crafts` and `pkx`, which describe the authenticated collector.
    # Those fields are intentionally not copied into snapshots or SQL columns.
    # Only root-level world counters plus the public board/card structures are
    # shared. Root-level fx/open/nm/dist/bi/dg/gem are omitted: some of these
    # are visitor entitlements or metadata not needed for common statistics.
    PUBLIC_ROOT_FIELDS = {"here", "hw", "hm", "hg", "st", "lk"}
    PUBLIC_FLOOR_FIELDS = {
        "name", "seed", "n", "week", "fl", "dug", "dg", "top", "hist",
        "rec", "working", "danger", "biome", "gem", "deep", "done",
        "bl", "drills", "at",
    }
    PUBLIC_LAYOUT_FIELDS = {
        "v3", "w", "h", "c", "lift", "hallBox", "fog", "shaft",
        "veins", "halls", "special", "coal", "exit", "entry",
    }
    PUBLIC_CARD_FIELDS = {"n", "lv", "pk", "lk", "g", "aw", "gh"}
    PUBLIC_GEAR_FIELDS = {"w", "wr", "wg", "s", "sr", "a", "ar", "am", "h", "hr", "t", "tr"}
    PUBLIC_LOOK_FIELDS = {"shape", "eyes", "mouth", "hat", "aura", "color", "acc", "blush"}
    PUBLIC_AWARD_FIELDS = {"id", "n", "d", "i", "t"}
    # Append-only gauge history. Global observations stay deduplicated by payload
    # hash, so they cannot reconstruct how many people were digging over time.
    ACTIVITY_RETENTION_DAYS = 45

    def __init__(self, ctx):
        super().__init__(ctx)
        self.interval_seconds = settings.mine_interval_seconds

    def player_logins(self, payload: Any) -> set[str]:
        # Logins are extracted only from explicitly understood public ranking,
        # contribution and card structures in _save_floor/_save_player_cards.
        return set()

    async def on_initialize(self) -> None:
        db = self.db.db
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS mine_global_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                context TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                players_here INTEGER,
                players_digging INTEGER,
                activity_minutes INTEGER,
                visible_players INTEGER,
                presence_count INTEGER,
                mine_name TEXT,
                district TEXT,
                biome TEXT,
                danger REAL,
                gem TEXT,
                floor_number INTEGER,
                floor_record INTEGER,
                floor_workers INTEGER,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                UNIQUE(context, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_mine_global_time
                ON mine_global_observations(context, observed_at DESC);

            CREATE TABLE IF NOT EXISTS mine_activity_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                context TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                players_here INTEGER,
                players_digging INTEGER,
                players_walking INTEGER,
                activity_minutes INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_mine_activity_time
                ON mine_activity_samples(context, observed_at);

            CREATE TABLE IF NOT EXISTS mine_floor_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                context TEXT NOT NULL,
                floor_key TEXT NOT NULL,
                seed TEXT,
                floor_number INTEGER,
                version REAL,
                week TEXT,
                biome TEXT,
                danger REAL,
                gem TEXT,
                workers INTEGER,
                dug_cells INTEGER,
                observed_at TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                UNIQUE(context, floor_key, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_mine_floor_seen
                ON mine_floor_observations(context, observed_at DESC);

            CREATE TABLE IF NOT EXISTS mine_cell_contributions (
                context TEXT NOT NULL,
                floor_key TEXT NOT NULL,
                cell_index TEXT NOT NULL,
                login TEXT NOT NULL COLLATE NOCASE,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(context, floor_key, cell_index, login)
            );
            CREATE INDEX IF NOT EXISTS idx_mine_cell_player
                ON mine_cell_contributions(login, last_seen_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mine_cell_context_login
                ON mine_cell_contributions(context,login);

            CREATE TABLE IF NOT EXISTS mine_leaderboard_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                context TEXT NOT NULL,
                floor_key TEXT NOT NULL,
                board_kind TEXT NOT NULL,
                rank_value INTEGER NOT NULL,
                login TEXT NOT NULL COLLATE NOCASE,
                work_value REAL,
                observed_at TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(context, floor_key, board_kind, login, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_mine_leaderboard_player
                ON mine_leaderboard_observations(login, observed_at DESC);

            CREATE TABLE IF NOT EXISTS mine_player_profiles (
                login TEXT PRIMARY KEY COLLATE NOCASE,
                display_name TEXT,
                level INTEGER,
                pickaxe_level INTEGER,
                gear_json TEXT,
                appearance_json TEXT,
                awards_json TEXT,
                public_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_mine_profiles_seen
                ON mine_player_profiles(last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS mine_player_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                login TEXT NOT NULL COLLATE NOCASE,
                observed_at TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(login, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_mine_player_history
                ON mine_player_observations(login, observed_at DESC);
            """
        )
        # Purge the first prototype's unfiltered mine snapshots exactly once.
        # The current collector stores only the public board projection below.
        profile_columns = {row["name"] for row in db.execute("PRAGMA table_info(mine_player_profiles)")}
        if "pickaxe_level" not in profile_columns:
            db.execute("ALTER TABLE mine_player_profiles ADD COLUMN pickaxe_level INTEGER")
            # `pk` in public mine cards is the pickaxe level (confirmed by mine.js).
        if self.meta_migrate("player_source_schema", "1"):
            await self.ctx.core_db.purge_player_source(self.module_id)
        if self.meta_migrate("privacy_schema", "4"):
            db.execute("DELETE FROM snapshots WHERE endpoint='/api/mine/state'")
            for table in (
                "mine_global_observations", "mine_floor_observations",
                "mine_cell_contributions", "mine_leaderboard_observations",
                "mine_player_profiles", "mine_player_observations",
            ):
                db.execute(f"DELETE FROM {table}")
            db.execute("DROP TABLE IF EXISTS mine_floor_contributions")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def collect_once(self) -> None:
        # This is the public mine board request used by the site's board view.
        # It does not call /api/mine/enter and does not send a mine-session `sid`.
        raw = await self.ctx.api.get_json(
            "/api/mine/state", params={"c": settings.mine_context}
        )
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            self.log.warning("Общая доска шахты пока недоступна")
            return

        public = self._public_payload(raw)
        await self._ingest_public(public)
        await self.save_snapshot("/api/mine/state", public)

        # Refresh public player cards in rotating batches. This prevents a fixed
        # alphabetical first-60 from receiving better coverage than everyone else.
        logins = self._public_logins(public)
        if logins:
            row = self.db.db.execute("SELECT value FROM mine_meta WHERE key='cards_cursor'").fetchone()
            cursor = int(row["value"]) % len(logins) if row and str(row["value"]).isdigit() else 0
            batch, next_cursor = self._card_batch(logins, cursor, 60)
            try:
                card_response = await self.ctx.api.get_json(
                    "/api/mine/state",
                    params={"c": settings.mine_context, "lk": ",".join(batch)},
                )
                if isinstance(card_response, dict) and card_response.get("ok") is True:
                    cards = self._public_payload(card_response)
                    await self._save_player_cards(cards.get("lk"))
                    # A card-only response is retained only after allow-list filtering.
                    await self.save_snapshot("/api/mine/state", cards)
                    self.db.db.execute(
                        "INSERT INTO mine_meta(key,value) VALUES('cards_cursor',?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (str(next_cursor),),
                    )
                    self.db.db.commit()
            except Exception as exc:  # board data already collected; lookup is optional
                self.log.info("Не удалось обновить публичные карточки участников шахты: %s", type(exc).__name__)

    # --- allow-list projection ---------------------------------------------------
    # Every helper below copies only explicitly named keys and only primitive values,
    # so an unexpected field added by the server later never reaches storage.

    @staticmethod
    def _scalar(value: Any) -> bool:
        return value is None or isinstance(value, (str, int, float, bool))

    @classmethod
    def _scalar_row(cls, row: Any, max_len: int = 16, allow_str: bool = True) -> bool:
        if not isinstance(row, (list, tuple)) or len(row) > max_len:
            return False
        if allow_str:
            return all(cls._scalar(item) for item in row)
        return all(item is None or isinstance(item, (int, float, bool)) for item in row)

    @staticmethod
    def _work_entry(entry: Any) -> list[Any] | dict[str, Any] | None:
        """Normalize one leaderboard row ``[login, work]`` or ``{"l": login, "u": work}``."""
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            login, work = valid_login(entry[0]), entry[1]
            return [login, work] if login and is_number(work) else None
        if isinstance(entry, dict):
            login, work = valid_login(entry.get("l")), entry.get("u")
            return {"l": login, "u": work} if login and is_number(work) else None
        return None

    @classmethod
    def _clean_layout(cls, raw_layout: dict[str, Any]) -> dict[str, Any]:
        layout = {key: raw_layout[key] for key in cls.PUBLIC_LAYOUT_FIELDS
                  if key in raw_layout and cls._scalar(raw_layout[key])}
        for key in ("c", "veins", "halls"):
            rows = raw_layout.get(key)
            if isinstance(rows, list):
                layout[key] = [list(row) for row in rows if cls._scalar_row(row)]
        return layout

    @classmethod
    def _clean_history(cls, raw_history: list[Any]) -> list[dict[str, Any]]:
        clean_history = []
        for week in raw_history:
            if not isinstance(week, dict):
                continue
            item = {key: week[key] for key in ("floor", "players") if key in week and cls._scalar(week[key])}
            entries = week.get("top")
            if isinstance(entries, list):
                item["top"] = [row for row in map(cls._work_entry, entries) if row is not None]
            clean_history.append(item)
        return clean_history

    @classmethod
    def _clean_floor(cls, raw_floor: dict[str, Any]) -> dict[str, Any]:
        structured = {"fl", "dg", "top", "hist", "bl", "drills"}
        floor = {key: value for key, value in raw_floor.items()
                 if key in cls.PUBLIC_FLOOR_FIELDS and key not in structured and cls._scalar(value)}
        # Floor geometry is shared map data, not the collector's hero state.
        if isinstance(raw_floor.get("fl"), dict):
            layout = cls._clean_layout(raw_floor["fl"])
            if layout:
                floor["fl"] = layout
        raw_bl = raw_floor.get("bl")
        if isinstance(raw_bl, dict):
            floor["bl"] = {
                str(cell): list(values[:8]) for cell, values in raw_bl.items()
                if cls._scalar_row(values, max_len=8, allow_str=False)
            }
        raw_drills = raw_floor.get("drills")
        if isinstance(raw_drills, list):
            floor["drills"] = [list(row) for row in raw_drills if cls._scalar_row(row)]
        raw_dug = raw_floor.get("dug")
        if isinstance(raw_dug, str):
            floor["dug"] = raw_dug
        elif isinstance(raw_dug, list) and all(item in (0, 1, "0", "1", False, True) for item in raw_dug):
            floor["dug"] = raw_dug
        if isinstance(raw_floor.get("top"), list):
            floor["top"] = [row for row in map(cls._work_entry, raw_floor["top"]) if row is not None]
        if isinstance(raw_floor.get("hist"), list):
            floor["hist"] = cls._clean_history(raw_floor["hist"])
        raw_contributions = raw_floor.get("dg")
        if isinstance(raw_contributions, dict):
            floor["dg"] = {
                str(cell): [login for value in values if (login := valid_login(value))]
                for cell, values in raw_contributions.items() if isinstance(values, list)
            }
        return floor

    @classmethod
    def _clean_cards(cls, raw_cards: dict[str, Any]) -> dict[str, dict[str, Any]]:
        safe_cards: dict[str, dict[str, Any]] = {}
        for raw_key, record in raw_cards.items():
            if not isinstance(record, dict):
                continue
            login = valid_login(record.get("n")) or valid_login(raw_key)
            if not login:
                continue
            card: dict[str, Any] = {"n": login}
            for key in ("lv", "pk"):
                value = record.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    card[key] = value
            for key, allowed in (("g", cls.PUBLIC_GEAR_FIELDS), ("lk", cls.PUBLIC_LOOK_FIELDS)):
                value = record.get(key)
                if isinstance(value, dict):
                    clean = {name: val for name, val in value.items() if name in allowed and
                             (cls._scalar(val) or
                              (name == "acc" and isinstance(val, list) and all(isinstance(x, str) for x in val)))}
                    if clean:
                        card[key] = clean
            awards = record.get("aw")
            if isinstance(awards, list):
                card["aw"] = [
                    {name: val for name, val in award.items() if name in cls.PUBLIC_AWARD_FIELDS and cls._scalar(val)}
                    for award in awards if isinstance(award, dict)
                ]
            if record.get("gh") in (0, 1, False, True):
                card["gh"] = int(bool(record["gh"]))
            safe_cards[login] = card
        return safe_cards

    @classmethod
    def _public_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        result = {key: data[key] for key in cls.PUBLIC_ROOT_FIELDS
                  if key in data and (key in ("st", "lk") or cls._scalar(data[key]))}
        if isinstance(result.get("st"), dict):
            result["st"] = cls._clean_floor(result["st"])
        else:
            result.pop("st", None)
        if isinstance(result.get("lk"), dict):
            result["lk"] = cls._clean_cards(result["lk"])
        else:
            result.pop("lk", None)
        # Presence payloads include map coordinates and transient movement. They
        # are never copied: PUBLIC_ROOT_FIELDS does not contain a/m/g.
        return result

    @staticmethod
    def _add_candidate(found: set[str], value: Any) -> None:
        login = valid_login(value)
        if login:
            found.add(login)

    @staticmethod
    def _card_batch(logins: list[str], cursor: int, limit: int = 60) -> tuple[list[str], int]:
        if not logins:
            return [], 0
        start = max(0, int(cursor)) % len(logins)
        batch = logins[start:start + max(1, min(limit, 60))]
        return batch, (start + len(batch)) % len(logins)

    @classmethod
    def _public_logins(cls, data: dict[str, Any]) -> list[str]:
        found: set[str] = set()
        floor = data.get("st") if isinstance(data.get("st"), dict) else {}
        contributions = floor.get("dg")
        if isinstance(contributions, dict):
            for logins in contributions.values():
                if isinstance(logins, list):
                    for login in logins:
                        cls._add_candidate(found, login)
        top = floor.get("top")
        if isinstance(top, list):
            for entry in top:
                if isinstance(entry, (list, tuple)) and entry:
                    cls._add_candidate(found, entry[0])
                elif isinstance(entry, dict):
                    cls._add_candidate(found, entry.get("l"))
        history = floor.get("hist")
        if isinstance(history, list):
            for week in history:
                if not isinstance(week, dict) or not isinstance(week.get("top"), list):
                    continue
                for entry in week["top"]:
                    if isinstance(entry, dict):
                        cls._add_candidate(found, entry.get("l"))
                    elif isinstance(entry, (list, tuple)) and entry:
                        cls._add_candidate(found, entry[0])
        cards = data.get("lk")
        if isinstance(cards, dict):
            for login in cards:
                cls._add_candidate(found, login)
        return sorted(found, key=str.lower)

    async def _ingest_public(self, data: dict[str, Any]) -> None:
        await self._save_global(data)
        floor = data.get("st")
        if isinstance(floor, dict):
            await self._save_floor(floor, data)
        await self._save_player_cards(data.get("lk"))

    async def _save_global(self, data: dict[str, Any]) -> None:
        now = utc_now()
        floor = data.get("st") if isinstance(data.get("st"), dict) else {}
        digest = payload_hash(data)
        db = self.db.db
        db.execute(
            """INSERT INTO mine_global_observations
               (context,observed_at,players_here,players_digging,activity_minutes,
                visible_players,presence_count,mine_name,district,biome,danger,gem,
                floor_number,floor_record,floor_workers,payload_hash,payload_json,seen_count)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
               ON CONFLICT(context,payload_hash) DO UPDATE SET
                 observed_at=excluded.observed_at,
                 seen_count=mine_global_observations.seen_count+1""",
            (settings.mine_context, now, data.get("here"), data.get("hw"), data.get("hm"),
             data.get("hg"), None, floor.get("name"), None,
             floor.get("biome"), floor.get("danger"),
             floor.get("gem"), floor.get("n"), floor.get("rec"),
             floor.get("working"), digest, json_dumps(data)),
        )
        # hw is the whole-mine "currently digging" counter (mine.js cnt()).
        # If the board omits it, fall back to the current floor's working count,
        # which is the same fallback the game client uses.
        digging = data.get("hw")
        if not is_number(digging):
            digging = floor.get("working")
        db.execute(
            """INSERT INTO mine_activity_samples
               (context,observed_at,players_here,players_digging,players_walking,activity_minutes)
               VALUES(?,?,?,?,?,?)""",
            (
                settings.mine_context,
                now,
                self._optional_count(data.get("here")),
                self._optional_count(digging),
                self._optional_count(data.get("hg")),
                self._optional_count(data.get("hm")),
            ),
        )
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=self.ACTIVITY_RETENTION_DAYS)
        ).isoformat(timespec="milliseconds")
        db.execute("DELETE FROM mine_activity_samples WHERE observed_at < ?", (cutoff,))
        db.commit()

    @staticmethod
    def _optional_json(value: Any) -> str | None:
        """Serialize a card section, keeping an absent one as SQL NULL."""
        return None if value is None else json_dumps(value)

    @staticmethod
    def _optional_count(value: Any) -> int | None:
        if not is_number(value):
            return None
        number = int(value)
        return number if number >= 0 else None

    def _max_diggers(
        self,
        db,
        buckets: list[tuple[str, datetime, datetime]],
    ) -> dict[str, int | None]:
        """Maximum simultaneous diggers in each bucket; None when unobserved."""
        if not buckets:
            return {}
        query = " UNION ALL ".join(
            """
            SELECT ? AS bucket, MAX(players_digging) AS diggers, COUNT(players_digging) AS samples
            FROM mine_activity_samples
            WHERE context=? AND observed_at >= ? AND observed_at < ?
            """.strip()
            for _ in buckets
        )
        params: list[str] = []
        for label, start, end in buckets:
            params.extend((
                label,
                settings.mine_context,
                start.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
                end.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
            ))
        rows = db.execute(query, params).fetchall()
        result: dict[str, int | None] = {}
        for row in rows:
            samples = int(row["samples"] or 0)
            diggers = row["diggers"]
            result[str(row["bucket"])] = int(diggers) if samples and diggers is not None else None
        return result

    @staticmethod
    def _floor_key(floor: dict[str, Any]) -> str:
        seed = floor.get("seed")
        number = floor.get("n")
        return f"{seed if seed is not None else 'unknown'}.{number if number is not None else 'unknown'}"

    @staticmethod
    def _dug_count(value: Any) -> int | None:
        if isinstance(value, str):
            return value.count("1")
        if isinstance(value, list):
            return sum(1 for item in value if item in (1, "1", True))
        return None

    async def _save_floor(self, floor: dict[str, Any], root: dict[str, Any]) -> None:
        now = utc_now()
        floor_key = self._floor_key(floor)
        digest = payload_hash(floor)
        db = self.db.db
        db.execute(
            """INSERT INTO mine_floor_observations
               (context,floor_key,seed,floor_number,version,week,biome,danger,gem,
                workers,dug_cells,observed_at,payload_hash,payload_json,seen_count)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
               ON CONFLICT(context,floor_key,payload_hash) DO UPDATE SET
                 observed_at=excluded.observed_at,
                 seen_count=mine_floor_observations.seen_count+1""",
            (settings.mine_context, floor_key,
             str(floor.get("seed")) if floor.get("seed") is not None else None,
             floor.get("n"), None, str(floor.get("week")) if floor.get("week") is not None else None,
             floor.get("biome"), floor.get("danger"),
             floor.get("gem"), floor.get("working"),
             self._dug_count(floor.get("dug")), now, digest, json_dumps(floor)),
        )

        discovered: set[str] = set()
        active_diggers: set[str] = set()
        contributions = floor.get("dg")
        if isinstance(contributions, dict):
            for cell_index, logins in contributions.items():
                if not isinstance(logins, list):
                    continue
                for value in logins:
                    login = valid_login(value)
                    if not login:
                        continue
                    db.execute(
                        """INSERT INTO mine_cell_contributions
                           (context,floor_key,cell_index,login,first_seen_at,last_seen_at,seen_count)
                           VALUES(?,?,?,?,?,?,1)
                           ON CONFLICT(context,floor_key,cell_index,login) DO UPDATE SET
                             last_seen_at=excluded.last_seen_at,
                             seen_count=mine_cell_contributions.seen_count+1""",
                        (settings.mine_context, floor_key, str(cell_index), login, now, now),
                    )
                    discovered.add(login)
                    active_diggers.add(login)

        top = floor.get("top")
        if isinstance(top, list):
            discovered |= await self._save_leaderboard(floor_key, "week", top, now)
        history = floor.get("hist")
        if isinstance(history, list):
            for old_week in history:
                if not isinstance(old_week, dict) or not isinstance(old_week.get("top"), list):
                    continue
                old_key = f"history-{old_week.get('floor', 'unknown')}"
                discovered |= await self._save_leaderboard(old_key, "history", old_week["top"], now)
        db.commit()
        # The game's current-floor dg map renders players who are actively digging.
        # Keep weekly/history board entries as passive observations only.
        await self.ctx.core_db.add_players(active_diggers, self.module_id, record_activity=False)
        await self.ctx.core_db.add_players(discovered - active_diggers, self.module_id)
        if active_diggers:
            await self.ctx.core_db.record_player_activity(
                [(login, now) for login in sorted(active_diggers)],
                self.module_id,
                kind="interaction",
            )

    async def _save_leaderboard(self, floor_key: str, kind: str, entries: list[Any], now: str) -> set[str]:
        """Store one board with a strictly increasing observation time.

        All rows from one board share a timestamp so normalized_view() can
        select the latest complete board. utc_now() has millisecond precision;
        two fast collection cycles can otherwise collide and make rows dropped
        from the new board look current. Advance by 1 ms when the wall clock
        value is not newer than the previous observation for this board.
        """
        latest = self.db.db.execute(
            """SELECT MAX(observed_at) AS observed_at
               FROM mine_leaderboard_observations
               WHERE context=? AND floor_key=? AND board_kind=?""",
            (settings.mine_context, floor_key, kind),
        ).fetchone()["observed_at"]
        observed_at = now
        if latest:
            latest_dt = datetime.fromisoformat(latest)
            now_dt = datetime.fromisoformat(now)
            if latest_dt.tzinfo is None:
                latest_dt = latest_dt.replace(tzinfo=timezone.utc)
            if now_dt.tzinfo is None:
                now_dt = now_dt.replace(tzinfo=timezone.utc)
            latest_dt = latest_dt.astimezone(timezone.utc)
            now_dt = now_dt.astimezone(timezone.utc)
            if now_dt <= latest_dt:
                observed_at = (latest_dt + timedelta(milliseconds=1)).isoformat(timespec="milliseconds")

        seen: set[str] = set()
        for rank, entry in enumerate(entries, start=1):
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                raw_login, work = entry[0], entry[1]
            elif isinstance(entry, dict):
                raw_login, work = entry.get("l"), entry.get("u")
            else:
                continue
            login = valid_login(raw_login)
            if not login:
                continue
            digest = payload_hash([rank, login, work])
            self.db.db.execute(
                """INSERT INTO mine_leaderboard_observations
                   (context,floor_key,board_kind,rank_value,login,work_value,observed_at,payload_hash,payload_json)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(context,floor_key,board_kind,login,payload_hash)
                   DO UPDATE SET observed_at=excluded.observed_at""",
                (settings.mine_context, floor_key, kind, rank, login,
                 float(work) if is_number(work) else None,
                 observed_at, digest, json_dumps(entry)),
            )
            seen.add(login)
        return seen

    async def _save_player_cards(self, players: Any) -> None:
        if not isinstance(players, dict):
            return
        now = utc_now()
        db = self.db.db
        known: dict[str, str] = {}
        for raw_key, record in players.items():
            if not isinstance(record, dict):
                continue
            login = valid_login(record.get("n")) or valid_login(raw_key)
            if not login:
                continue
            public = {key: record[key] for key in self.PUBLIC_CARD_FIELDS if key in record}
            public["n"] = login
            digest = payload_hash(public)
            db.execute(
                """INSERT INTO mine_player_observations(login,observed_at,payload_hash,payload_json)
                   VALUES(?,?,?,?) ON CONFLICT(login,payload_hash) DO NOTHING""",
                (login, now, digest, json_dumps(public)),
            )
            db.execute(
                """INSERT INTO mine_player_profiles
                   (login,display_name,level,pickaxe_level,gear_json,appearance_json,awards_json,
                    public_json,first_seen_at,last_seen_at,seen_count)
                   VALUES(?,?,?,?,?,?,?,?,?,?,1)
                   ON CONFLICT(login) DO UPDATE SET
                     display_name=excluded.display_name,level=COALESCE(excluded.level,mine_player_profiles.level),
                     pickaxe_level=COALESCE(excluded.pickaxe_level,mine_player_profiles.pickaxe_level),
                     gear_json=COALESCE(excluded.gear_json,mine_player_profiles.gear_json),
                     appearance_json=COALESCE(excluded.appearance_json,mine_player_profiles.appearance_json),
                     awards_json=COALESCE(excluded.awards_json,mine_player_profiles.awards_json),
                     public_json=excluded.public_json,last_seen_at=excluded.last_seen_at,
                     seen_count=mine_player_profiles.seen_count+1""",
                # A missing section must stay NULL: json_dumps(None) would store the
                # string "null", and COALESCE would then overwrite the earlier value.
                (login, login, record.get("lv"), record.get("pk"),
                 self._optional_json(record.get("g")),
                 self._optional_json(record.get("lk")),
                 self._optional_json(record.get("aw")),
                 json_dumps(public), now, now),
            )
            known[login] = login
        db.commit()
        await self.ctx.core_db.add_players(known, self.module_id)

    async def normalized_view(self, limit: int = 30, timezone_name: str = "UTC") -> dict[str, Any]:
        db = self.db.db
        zone = ZoneInfo(timezone_name)
        daily_buckets, hourly_buckets = activity_windows(datetime.now(zone))
        by_day = self._max_diggers(db, daily_buckets)
        by_hour = self._max_diggers(db, hourly_buckets)
        digging_timeline = [
            {"date": label, "diggers": by_day.get(label)}
            for label, _, _ in daily_buckets
        ]
        digging_hourly_timeline = [
            {"hour": label, "diggers": by_hour.get(label)}
            for label, _, _ in hourly_buckets
        ]
        latest = db.execute(
            "SELECT * FROM mine_global_observations WHERE context=? ORDER BY observed_at DESC LIMIT 1",
            (settings.mine_context,),
        ).fetchone()
        floor = db.execute(
            "SELECT * FROM mine_floor_observations WHERE context=? ORDER BY observed_at DESC LIMIT 1",
            (settings.mine_context,),
        ).fetchone()
        top = []
        if floor:
            top = [dict(row) for row in db.execute(
                """SELECT rank_value AS place,login,work_value,observed_at AS last_seen_at
                   FROM mine_leaderboard_observations
                   WHERE context=? AND floor_key=? AND board_kind='week'
                     AND observed_at=(SELECT MAX(observed_at) FROM mine_leaderboard_observations
                                      WHERE context=? AND floor_key=? AND board_kind='week')
                   ORDER BY place LIMIT ?""",
                (settings.mine_context, floor["floor_key"], settings.mine_context, floor["floor_key"],
                 max(1, min(limit, 100))),
            ).fetchall()]
        players = [dict(row) for row in db.execute(
            """WITH known AS (
                   SELECT login, MAX(last_seen_at) AS last_seen_at FROM (
                       SELECT login,last_seen_at FROM mine_player_profiles
                       UNION ALL SELECT login,last_seen_at FROM mine_cell_contributions
                       UNION ALL SELECT login,observed_at AS last_seen_at FROM mine_leaderboard_observations
                   ) GROUP BY login
               )
               SELECT known.login,COALESCE(p.display_name,known.login) AS display_name,
                      p.level,p.pickaxe_level,known.last_seen_at
               FROM known LEFT JOIN mine_player_profiles p ON p.login=known.login COLLATE NOCASE
               ORDER BY known.last_seen_at DESC,known.login LIMIT ?""",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        contributors = []
        if floor:
            contributors = [dict(row) for row in db.execute(
                """SELECT login,COUNT(DISTINCT cell_index) AS cells,
                          MAX(last_seen_at) AS last_seen_at
                   FROM mine_cell_contributions WHERE context=? AND floor_key=?
                   GROUP BY login ORDER BY cells DESC,last_seen_at DESC LIMIT ?""",
                (settings.mine_context, floor["floor_key"], max(1, min(limit, 100))),
            ).fetchall()]
        players_known = db.execute(
            """SELECT COUNT(*) FROM (
                   SELECT login FROM mine_player_profiles
                   UNION SELECT login FROM mine_cell_contributions
                   UNION SELECT login FROM mine_leaderboard_observations
               )"""
        ).fetchone()[0]
        counts = {
            "players_known": int(players_known),
            "floors_seen": int(db.execute(
                "SELECT COUNT(DISTINCT floor_key) FROM mine_floor_observations WHERE context=?",
                (settings.mine_context,),
            ).fetchone()[0]),
            "contribution_cells": int(db.execute(
                "SELECT COUNT(*) FROM mine_cell_contributions WHERE context=?",
                (settings.mine_context,),
            ).fetchone()[0]),
        }
        global_view = None
        if latest:
            global_view = {
                "observed_at": latest["observed_at"],
                "players_here": latest["players_here"],
                "players_digging": latest["players_digging"],
                "activity_minutes": latest["activity_minutes"],
                "players_walking": latest["visible_players"],
                "mine_name": latest["mine_name"],
                "district": latest["district"],
                "biome": latest["biome"],
                "danger": latest["danger"],
                "gem": latest["gem"],
                "floor_number": latest["floor_number"],
                "floor_record": latest["floor_record"],
                "floor_workers": latest["floor_workers"],
            }
        floor_view = None
        if floor:
            floor_view = {
                "floor_number": floor["floor_number"],
                "week": floor["week"],
                "biome": floor["biome"],
                "danger": floor["danger"],
                "gem": floor["gem"],
                "workers": floor["workers"],
                "dug_cells": floor["dug_cells"],
                "observed_at": floor["observed_at"],
            }
        return {
            "kind": "mine", "counts": counts,
            "global": global_view, "floor": floor_view,
            "leaderboard": top, "players": players,
            "current_floor_contributors": contributors,
            "digging_timeline": digging_timeline,
            "digging_hourly_timeline": digging_hourly_timeline,
        }

    @staticmethod
    def _decode_payload_row(row):
        if not row:
            return None
        item = dict(row)
        try:
            item["data"] = json.loads(item.pop("payload_json"))
        except (ValueError, TypeError):
            item["data"] = None
        return item

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int]]:
        """Aggregate observed mine-cell participation and known character levels."""
        normalized = sorted({
            login for raw in logins if (login := valid_login(raw))
        })
        result: dict[str, dict[str, int]] = {}
        batch_size = 400
        for offset in range(0, len(normalized), batch_size):
            batch = normalized[offset:offset + batch_size]
            placeholders = ",".join("?" for _ in batch)
            cell_rows = self.db.db.execute(
                f"""
                SELECT login, COUNT(*) AS mine_cells
                FROM mine_cell_contributions
                WHERE context=? AND login IN ({placeholders})
                GROUP BY login
                """,
                [settings.mine_context, *batch],
            ).fetchall()
            for row in cell_rows:
                login = str(row["login"]).casefold()
                result.setdefault(login, {})["mine_cells"] = int(row["mine_cells"] or 0)

            level_rows = self.db.db.execute(
                f"""
                SELECT login,
                       CASE WHEN typeof(level) IN ('integer','real') AND level>=0
                            THEN CAST(level AS INTEGER) ELSE NULL END AS player_level
                FROM mine_player_profiles
                WHERE login IN ({placeholders})
                """,
                batch,
            ).fetchall()
            for row in level_rows:
                if row["player_level"] is None:
                    continue
                login = str(row["login"]).casefold()
                result.setdefault(login, {})["player_level"] = int(row["player_level"])
        return result

    async def player_profile(self, login: str) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {"available": False}
        db = self.db.db
        profile = db.execute(
            """SELECT login,display_name,level,pickaxe_level,gear_json,appearance_json,awards_json,last_seen_at
               FROM mine_player_profiles WHERE login=? COLLATE NOCASE""",
            (normalized,),
        ).fetchone()
        profile_data = dict(profile) if profile else {
            "login": normalized, "display_name": normalized, "level": None,
            "pickaxe_level": None, "gear_json": None,
            "appearance_json": None, "awards_json": None, "last_seen_at": None,
        }
        profile = profile_data
        for column, key in (("gear_json", "gear"), ("appearance_json", "appearance"), ("awards_json", "awards")):
            try:
                profile[key] = json.loads(profile.pop(column))
            except (ValueError, TypeError):
                profile[key] = None
        contributions = [dict(row) for row in db.execute(
            """SELECT c.floor_key,MAX(f.floor_number) AS floor_number,
                      COUNT(DISTINCT c.cell_index) AS cells,MAX(c.last_seen_at) AS last_seen_at
               FROM mine_cell_contributions c LEFT JOIN mine_floor_observations f
                 ON f.context=c.context AND f.floor_key=c.floor_key
               WHERE c.login=? COLLATE NOCASE
               GROUP BY c.floor_key ORDER BY last_seen_at DESC LIMIT 50""",
            (normalized,),
        ).fetchall()]
        leaderboard = [dict(row) for row in db.execute(
            """SELECT l.floor_key,MAX(f.floor_number) AS floor_number,l.board_kind,
                      MIN(l.rank_value) AS best_place,MAX(l.work_value) AS work_value,
                      MAX(l.observed_at) AS last_seen_at
               FROM mine_leaderboard_observations l LEFT JOIN mine_floor_observations f
                 ON f.context=l.context AND f.floor_key=l.floor_key
               WHERE l.login=? COLLATE NOCASE
               GROUP BY l.floor_key,l.board_kind ORDER BY last_seen_at DESC LIMIT 50""",
            (normalized,),
        ).fetchall()]
        for row in contributions + leaderboard:
            row.pop("floor_key", None)
        available = bool(profile["last_seen_at"] or contributions or leaderboard)
        if not available:
            return {"available": False, "stats": {}, "contributions": [], "leaderboard": []}
        return {
            "available": True, "profile": profile,
            "stats": {"known_mine_cells": sum(row["cells"] for row in contributions),
                      "floors_seen": len(contributions)},
            "contributions": contributions, "leaderboard": leaderboard,
        }


MODULE_CLASS = MineModule
