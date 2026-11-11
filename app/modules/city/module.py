from __future__ import annotations

import json
from typing import Any

from app.core.config import settings
from app.core.http_client import GameApiError
from app.core.module import BaseModule
from app.core.utils import bool_to_int, is_number, json_dumps, payload_hash, utc_now


class CityModule(BaseModule):
    module_id = "city"
    display_name = "Город"
    description = "Общие городские витрины, товары и положение города."
    interval_seconds = 300

    ARRAY_SECTIONS = ("shelf1", "shelf2", "case", "mats", "amulets", "booths", "potions", "food")
    STAND_SECTIONS = ("top", "mid", "case")

    def __init__(self, ctx):
        super().__init__(ctx)
        self.interval_seconds = settings.city_interval_seconds

    async def on_initialize(self) -> None:
        self.db.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS city_store_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store_key TEXT NOT NULL,
                place TEXT,
                title TEXT,
                split INTEGER,
                payload_hash TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(store_key,payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_city_store_seen ON city_store_observations(store_key,observed_at DESC);

            CREATE TABLE IF NOT EXISTS city_catalog_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store_key TEXT NOT NULL,
                section TEXT NOT NULL,
                scope_key TEXT NOT NULL DEFAULT '',
                item_id TEXT NOT NULL,
                name TEXT,
                slot TEXT,
                rarity TEXT,
                price REAL,
                rank_value TEXT,
                rank_min TEXT,
                rank_id TEXT,
                role TEXT,
                gear TEXT,
                coins REAL,
                sale INTEGER,
                out_json TEXT,
                out_value REAL,
                price_text TEXT,
                description TEXT,
                stand TEXT,
                stand_name TEXT,
                off_text TEXT,
                drink INTEGER,
                material_type TEXT,
                look_json TEXT,
                stats_json TEXT,
                effect_json TEXT,
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE(store_key,section,scope_key,item_id)
            );
            CREATE INDEX IF NOT EXISTS idx_city_catalog_item ON city_catalog_items(item_id);
            CREATE INDEX IF NOT EXISTS idx_city_catalog_store ON city_catalog_items(store_key,section,active);

            CREATE TABLE IF NOT EXISTS city_catalog_item_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store_key TEXT NOT NULL,
                section TEXT NOT NULL,
                scope_key TEXT NOT NULL,
                item_id TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                payload_json TEXT NOT NULL,
                UNIQUE(store_key,section,scope_key,item_id,payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_city_item_history ON city_catalog_item_observations(item_id,last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS city_position_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at TEXT NOT NULL,
                fairc_0 REAL,
                fairc_1 REAL,
                fairc_2 REAL,
                payload_json TEXT NOT NULL,
                payload_hash TEXT NOT NULL UNIQUE,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS city_world_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at TEXT NOT NULL,
                fair REAL,
                live INTEGER,
                fw TEXT,
                towns_json TEXT,
                payload_json TEXT NOT NULL,
                payload_hash TEXT NOT NULL UNIQUE,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            """
        )
        # Migrate databases produced by the first scaffold build.
        migrations = {
            "city_catalog_items": {
                "out_value": "REAL", "description": "TEXT", "stand": "TEXT", "stand_name": "TEXT",
                "off_text": "TEXT", "drink": "INTEGER", "material_type": "TEXT", "look_json": "TEXT",
                "seen_count": "INTEGER NOT NULL DEFAULT 1", "active": "INTEGER NOT NULL DEFAULT 1",
            },
            "city_position_observations": {"seen_count": "INTEGER NOT NULL DEFAULT 1"},
            "city_world_observations": {"seen_count": "INTEGER NOT NULL DEFAULT 1"},
        }
        for table, columns in migrations.items():
            existing = {row["name"] for row in self.db.db.execute(f"PRAGMA table_info({table})")}
            for column, sql_type in columns.items():
                if column not in existing:
                    self.db.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
        db = self.db.db
        if self.meta_migrate("player_source_schema", "1"):
            await self.ctx.core_db.purge_player_source(self.module_id)
        if self.meta_migrate("privacy_schema", "2"):
            # Prior snapshots included visitor access/home hints. Rebuild the
            # city history from the strict shared-field projection only.
            db.execute("DELETE FROM snapshots WHERE endpoint IN ('/api/city/pos','/api/city/towns','/api/city/stock')")
            for table in (
                "city_store_observations", "city_catalog_items",
                "city_catalog_item_observations", "city_position_observations",
                "city_world_observations",
            ):
                db.execute(f"DELETE FROM {table}")
        db.execute("DROP TABLE IF EXISTS city_home_observations")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def player_logins(self, payload: Any) -> set[str]:
        # The city sources describe shared buildings and shop catalogues only.
        # They are not a player-discovery source.
        return set()

    @staticmethod
    def _shared_towns_payload(data: dict[str, Any]) -> dict[str, Any]:
        # `/api/city/towns.home` is intentionally excluded. Only shared town
        # discovery/status fields enter the module database.
        result = {key: data[key] for key in ("fair", "live", "fw") if key in data}
        rows = data.get("list")
        if isinstance(rows, list):
            # `own`, `k`, and `why` are access/ownership hints for the current
            # visitor (e.g. party/tester/left). They are not comparable for all
            # players and therefore never enter the shared dataset.
            allowed = {"id", "nm", "name", "nw", "dg"}
            result["list"] = [
                {key: row[key] for key in allowed if key in row}
                for row in rows if isinstance(row, dict)
            ]
        return result

    @staticmethod
    def _shared_position_payload(data: dict[str, Any]) -> dict[str, Any]:
        pos = data.get("pos") if isinstance(data.get("pos"), dict) else {}
        # Server positions describe public town/map locations, not a player's
        # personal coordinates. Keep only named location triples [x,y,time].
        shared_positions = {}
        for key, value in pos.items():
            if not isinstance(key, str) or not key or len(key) > 80:
                continue
            if not isinstance(value, list) or len(value) < 3:
                continue
            if not all(is_number(part) for part in value[:3]):
                continue
            shared_positions[key] = value[:3]
        return {"pos": shared_positions}

    @classmethod
    def _shared_stock_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        # Only a common shop catalogue is admitted. Unknown store/item keys are
        # dropped so a future session-scoped field cannot silently enter storage.
        if not isinstance(data, dict):
            return {}
        item_fields = {
            "id", "name", "slot", "rarity", "price", "rank", "rankMin", "rankId",
            "look", "stats", "effect", "drink", "role", "gear", "coins", "desc",
            "stand", "standName", "sale", "off", "priceText", "mat", "out",
        }
        result: dict[str, Any] = {}

        def clean_items(values):
            if not isinstance(values, list):
                return None
            return [{key: item[key] for key in item_fields if key in item}
                    for item in values if isinstance(item, dict) and item.get("id") is not None]

        for store_key, store in data.items():
            if store_key == "ok" or not isinstance(store, dict) or store.get("ok") is False:
                continue
            clean_store = {key: store[key] for key in ("place", "title", "split") if key in store}
            for section in cls.ARRAY_SECTIONS:
                values = clean_items(store.get(section))
                if values is not None:
                    clean_store[section] = values
            stands = store.get("stands")
            if isinstance(stands, list):
                clean_stands = []
                for stand in stands:
                    if not isinstance(stand, dict):
                        continue
                    item = {key: stand[key] for key in ("key", "name") if key in stand}
                    for section in cls.STAND_SECTIONS:
                        values = clean_items(stand.get(section))
                        if values is not None:
                            item[section] = values
                    clean_stands.append(item)
                clean_store["stands"] = clean_stands
            if any(key in clean_store for key in cls.ARRAY_SECTIONS) or "stands" in clean_store:
                result[str(store_key)] = clean_store
        return result

    async def collect_once(self) -> None:
        # Each endpoint is independent: a failure of one must not skip the others.
        handlers = (
            ("/api/city/pos", self._shared_position_payload, self._ingest_position),
            ("/api/city/towns", self._shared_towns_payload, self._ingest_towns),
            ("/api/city/stock", self._shared_stock_payload, self._ingest_stock),
        )
        first_error: Exception | None = None
        for endpoint, project, ingest in handlers:
            try:
                data = await self.ctx.api.get_json(endpoint)
                if not isinstance(data, dict) or data.get("ok") is not True:
                    continue
                public = project(data)
                await self.save_snapshot(endpoint, public)
                await ingest(public)
            except GameApiError as exc:
                self.log.warning("Городской источник недоступен: %s", exc)
                first_error = first_error or exc
        if first_error is not None:
            raise first_error

    async def _ingest_position(self, data: dict[str, Any]) -> None:
        pos = data.get("pos") if isinstance(data.get("pos"), dict) else {}
        fairc = pos.get("fairc") if isinstance(pos.get("fairc"), list) else []
        vals = [v if is_number(v) else None for v in fairc[:3]]
        vals += [None] * (3 - len(vals))
        digest = payload_hash(data)
        self.db.db.execute(
            """INSERT INTO city_position_observations
               (observed_at,fairc_0,fairc_1,fairc_2,payload_json,payload_hash,seen_count)
               VALUES(?,?,?,?,?,?,1)
               ON CONFLICT(payload_hash) DO UPDATE SET
                 observed_at=excluded.observed_at,seen_count=city_position_observations.seen_count+1""",
            (utc_now(), *vals, json_dumps(data), digest),
        )
        self.db.db.commit()

    async def _ingest_towns(self, data: dict[str, Any]) -> None:
        # Persist only channel/world metadata; the response's `home` is filtered
        # before this method and is never represented in the normalized schema.
        payload = {key: data.get(key) for key in ("fair", "live", "fw", "list")}
        digest = payload_hash(payload)
        self.db.db.execute(
            """INSERT INTO city_world_observations
               (observed_at,fair,live,fw,towns_json,payload_json,payload_hash,seen_count)
               VALUES(?,?,?,?,?,?,?,1)
               ON CONFLICT(payload_hash) DO UPDATE SET
                 observed_at=excluded.observed_at,seen_count=city_world_observations.seen_count+1""",
            (utc_now(), data.get("fair"),
             bool_to_int(data.get("live")),
             data.get("fw"), json_dumps(data.get("list")), json_dumps(payload), digest),
        )
        self.db.db.commit()

    async def _ingest_stock(self, data: dict[str, Any]) -> None:
        now = utc_now()
        db = self.db.db
        for store_key, store in data.items():
            if not isinstance(store, dict) or store.get("ok") is False:
                continue
            has_stock_arrays = any(isinstance(store.get(section), list) for section in self.ARRAY_SECTIONS)
            has_stands = isinstance(store.get("stands"), list)
            # Some payload groups (notably `rows`) contain item arrays without an `ok` flag.
            if store.get("ok") is not True and not (has_stock_arrays or has_stands):
                continue
            store_key = str(store_key)
            digest = payload_hash(store)
            # The stock endpoint returns the current catalogue per store. Keep old
            # entries as history, but only mark observed entries as currently present.
            db.execute("UPDATE city_catalog_items SET active=0 WHERE store_key=?", (store_key,))
            db.execute(
                """INSERT OR IGNORE INTO city_store_observations
                   (store_key,place,title,split,payload_hash,observed_at,payload_json) VALUES(?,?,?,?,?,?,?)""",
                (store_key, store.get("place"), store.get("title"),
                 bool_to_int(store.get("split")),
                 digest, now, json_dumps(store)),
            )

            for section in self.ARRAY_SECTIONS:
                values = store.get(section)
                if isinstance(values, list):
                    for item in values:
                        self._upsert_item(store_key, section, "", item, now)

            stands = store.get("stands")
            if isinstance(stands, list):
                for stand in stands:
                    if not isinstance(stand, dict):
                        continue
                    scope_key = str(stand.get("key") or stand.get("name") or "")
                    for section in self.STAND_SECTIONS:
                        values = stand.get(section)
                        if isinstance(values, list):
                            for item in values:
                                self._upsert_item(store_key, section, scope_key, item, now)
        db.commit()

    def _upsert_item(self, store_key: str, section: str, scope_key: str, item: Any, now: str) -> None:
        if not isinstance(item, dict) or item.get("id") is None:
            return
        item_id = str(item["id"])
        digest = payload_hash(item)
        self.db.db.execute(
            """INSERT INTO city_catalog_item_observations
               (store_key,section,scope_key,item_id,payload_hash,first_seen_at,last_seen_at,seen_count,payload_json)
               VALUES(?,?,?,?,?,?,?,1,?)
               ON CONFLICT(store_key,section,scope_key,item_id,payload_hash) DO UPDATE SET
                 last_seen_at=excluded.last_seen_at,seen_count=city_catalog_item_observations.seen_count+1""",
            (store_key, section, scope_key, item_id, digest, now, now, json_dumps(item)),
        )
        self.db.db.execute(
            """INSERT INTO city_catalog_items
               (store_key,section,scope_key,item_id,name,slot,rarity,price,rank_value,rank_min,rank_id,role,gear,coins,sale,
                out_json,out_value,price_text,description,stand,stand_name,off_text,drink,material_type,look_json,
                stats_json,effect_json,payload_json,first_seen_at,last_seen_at,seen_count,active)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,1)
               ON CONFLICT(store_key,section,scope_key,item_id) DO UPDATE SET
                 name=excluded.name,slot=excluded.slot,rarity=excluded.rarity,price=excluded.price,
                 rank_value=excluded.rank_value,rank_min=excluded.rank_min,rank_id=excluded.rank_id,
                 role=excluded.role,gear=excluded.gear,coins=excluded.coins,sale=excluded.sale,
                 out_json=excluded.out_json,out_value=excluded.out_value,price_text=excluded.price_text,
                 description=excluded.description,stand=excluded.stand,stand_name=excluded.stand_name,
                 off_text=excluded.off_text,drink=excluded.drink,material_type=excluded.material_type,
                 look_json=excluded.look_json,stats_json=excluded.stats_json,effect_json=excluded.effect_json,
                 payload_json=excluded.payload_json,last_seen_at=excluded.last_seen_at,
                 seen_count=city_catalog_items.seen_count+1,active=1""",
            (store_key, section, scope_key, item_id, item.get("name"), item.get("slot"), item.get("rarity"),
             item.get("price"), str(item.get("rank")) if item.get("rank") is not None else None,
             str(item.get("rankMin")) if item.get("rankMin") is not None else None,
             str(item.get("rankId")) if item.get("rankId") is not None else None,
             item.get("role"), item.get("gear"), item.get("coins"),
             bool_to_int(item.get("sale")),
             json_dumps(item.get("out")),
             item.get("out") if is_number(item.get("out")) else None,
             item.get("priceText"), item.get("desc"), item.get("stand"), item.get("standName"), item.get("off"),
             bool_to_int(item.get("drink")),
             item.get("mat"), json_dumps(item.get("look")), json_dumps(item.get("stats")),
             json_dumps(item.get("effect")), json_dumps(item), now, now),
        )

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        db = self.db.db
        counts = {
            "catalog_items": db.execute("SELECT COUNT(*) FROM city_catalog_items WHERE active=1").fetchone()[0],
            "known_catalog_items": db.execute("SELECT COUNT(*) FROM city_catalog_items").fetchone()[0],
            "item_observations": db.execute("SELECT COUNT(*) FROM city_catalog_item_observations").fetchone()[0],
            "stores": db.execute("SELECT COUNT(DISTINCT store_key) FROM city_store_observations").fetchone()[0],
            "position_samples": db.execute("SELECT COUNT(*) FROM city_position_observations").fetchone()[0],
            "world_samples": db.execute("SELECT COUNT(*) FROM city_world_observations").fetchone()[0],
        }
        sections = [dict(r) for r in db.execute(
            "SELECT store_key,section,COUNT(*) AS item_count FROM city_catalog_items WHERE active=1 GROUP BY store_key,section ORDER BY store_key,section"
        ).fetchall()]
        items = [dict(r) for r in db.execute(
            """SELECT store_key,section,scope_key,item_id,name,slot,rarity,price,coins,role,gear,sale,
                      out_value,price_text,description,stand_name,drink,material_type,active,seen_count,last_seen_at
               FROM city_catalog_items WHERE active=1 ORDER BY store_key,section,item_id LIMIT ?""",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        positions = [dict(r) for r in db.execute(
            "SELECT observed_at,fairc_0,fairc_1,fairc_2,seen_count FROM city_position_observations ORDER BY observed_at DESC LIMIT 10"
        ).fetchall()]
        worlds = [dict(r) for r in db.execute(
            "SELECT observed_at,fair,live,fw,towns_json,seen_count FROM city_world_observations ORDER BY observed_at DESC LIMIT 10"
        ).fetchall()]
        for row in worlds:
            try: row["towns"] = json.loads(row.pop("towns_json"))
            except (ValueError, TypeError): row["towns"] = []
        stores = [dict(r) for r in db.execute(
            "SELECT store_key,place,title,split,MAX(observed_at) AS last_seen_at FROM city_store_observations GROUP BY store_key ORDER BY store_key"
        ).fetchall()]
        return {"kind": "city", "counts": counts, "stores": stores, "sections": sections,
                "items": items, "positions": positions, "worlds": worlds}

    async def player_profile(self, login: str) -> dict[str, Any]:
        # These samples contain no player login fields in city endpoints.
        return {"available": False, "stats": {}, "observations": [], "events": []}


MODULE_CLASS = CityModule
