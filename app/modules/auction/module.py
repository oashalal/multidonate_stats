from __future__ import annotations

import json
from typing import Any

from app.core.config import settings
from app.core.module import BaseModule, ModuleContext
from app.core.utils import bool_to_int, is_number, json_dumps, payload_hash, utc_now, valid_login


class AuctionModule(BaseModule):
    module_id = "auction"
    display_name = "Аукцион"
    description = "Текущие объявления, продавцы, каталог предметов и динамика цен."
    interval_seconds = 120

    def __init__(self, ctx: ModuleContext):
        super().__init__(ctx)
        self.interval_seconds = settings.auction_interval_seconds

    async def on_initialize(self) -> None:
        self.db.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS auction_catalog_items (
                item_id TEXT PRIMARY KEY,
                name TEXT,
                slot TEXT,
                rarity TEXT,
                role TEXT,
                gear TEXT,
                stats_json TEXT,
                base_json TEXT,
                look_json TEXT,
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auction_lots_current (
                lot_id TEXT PRIMARY KEY,
                seller_login TEXT,
                seller_name TEXT,
                item_id TEXT,
                quantity INTEGER,
                price INTEGER,
                field_at NUMERIC,
                field_u NUMERIC,
                enhancement INTEGER,
                stats_json TEXT,
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_auction_lots_seller ON auction_lots_current(seller_login);
            CREATE INDEX IF NOT EXISTS idx_auction_lots_item ON auction_lots_current(item_id);
            CREATE INDEX IF NOT EXISTS idx_auction_lots_price ON auction_lots_current(price);
            CREATE TABLE IF NOT EXISTS auction_lot_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lot_id TEXT NOT NULL,
                seller_login TEXT,
                payload_hash TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                payload_json TEXT NOT NULL,
                UNIQUE(lot_id, payload_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_auction_lot_obs_seen ON auction_lot_observations(last_seen_at DESC);
            CREATE TABLE IF NOT EXISTS auction_price_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL,
                point_hash TEXT NOT NULL,
                value_0 REAL,
                value_1 REAL,
                value_2 REAL,
                value_3 REAL,
                observed_at_ms INTEGER,
                values_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                UNIQUE(item_id, point_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_auction_price_item_time ON auction_price_points(item_id, observed_at_ms DESC);
            CREATE TABLE IF NOT EXISTS auction_reference_values (
                item_id TEXT PRIMARY KEY,
                value_numeric REAL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auction_config (
                singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
                enabled INTEGER,
                public_listings INTEGER,
                fee_pct REAL,
                fee_min REAL,
                com_value REAL,
                max_price REAL,
                max_lots INTEGER,
                hours_json TEXT,
                bonus_json TEXT,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        # The auction journal endpoint is account-scoped in the game client.
        # Never retain that data in shared statistics from the collector session.
        self.db.db.execute("DELETE FROM snapshots WHERE endpoint LIKE '/api/journal%'")
        self.db.db.execute("DELETE FROM events WHERE event_type='auction_journal'")
        self.db.db.execute("DROP TABLE IF EXISTS auction_journal")
        self.db.db.execute("DROP TABLE IF EXISTS auction_history_item_labels")
        if self.meta_migrate("player_source_schema", "1"):
            await self.ctx.core_db.purge_player_source(self.module_id)
        if self.meta_migrate("privacy_schema", "2"):
            # Discard unfiltered snapshots/observations from the early prototype.
            self.db.db.execute("DELETE FROM snapshots WHERE endpoint='/api/auction'")
            for table in (
                "auction_catalog_items", "auction_lots_current", "auction_lot_observations",
                "auction_price_points", "auction_reference_values", "auction_config",
            ):
                self.db.db.execute(f"DELETE FROM {table}")
        # Small in-place migration for databases created by the initial scaffold.
        lot_columns = {row["name"] for row in self.db.db.execute("PRAGMA table_info(auction_lots_current)")}
        if "active" not in lot_columns:
            self.db.db.execute("ALTER TABLE auction_lots_current ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        lot_columns = {row["name"] for row in self.db.db.execute("PRAGMA table_info(auction_lots_current)")}
        for column in ("field_at", "field_u"):
            if column not in lot_columns:
                self.db.db.execute(f"ALTER TABLE auction_lots_current ADD COLUMN {column} NUMERIC")
        # Preserve values from an early draft that used speculative column names.
        if "created_at_ms" in lot_columns:
            self.db.db.execute(
                "UPDATE auction_lots_current SET field_at=created_at_ms WHERE field_at IS NULL"
            )
        if "expires_at_ms" in lot_columns:
            self.db.db.execute(
                "UPDATE auction_lots_current SET field_u=expires_at_ms WHERE field_u IS NULL"
            )
        cfg_columns = {row["name"] for row in self.db.db.execute("PRAGMA table_info(auction_config)")}
        if "com_value" not in cfg_columns:
            self.db.db.execute("ALTER TABLE auction_config ADD COLUMN com_value REAL")
            if "commission_value" in cfg_columns:
                self.db.db.execute("UPDATE auction_config SET com_value=commission_value")
        ref_columns = {row["name"] for row in self.db.db.execute("PRAGMA table_info(auction_reference_values)")}
        if "value_numeric" not in ref_columns:
            self.db.db.execute("ALTER TABLE auction_reference_values ADD COLUMN value_numeric REAL")
            if "reference_value" in ref_columns:
                self.db.db.execute("UPDATE auction_reference_values SET value_numeric=reference_value")
        self._migrate_observation_sellers()
        self.db.db.commit()
        self.db.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def _migrate_observation_sellers(self) -> None:
        """Add an indexed seller column so profiles never scan JSON text with LIKE."""
        db = self.db.db
        columns = {row["name"] for row in db.execute("PRAGMA table_info(auction_lot_observations)")}
        if "seller_login" not in columns:
            db.execute("ALTER TABLE auction_lot_observations ADD COLUMN seller_login TEXT")
        pending = db.execute(
            "SELECT id, payload_json FROM auction_lot_observations WHERE seller_login IS NULL"
        ).fetchall()
        for row in pending:
            try:
                seller = valid_login(json.loads(row["payload_json"]).get("s"))
            except (ValueError, TypeError, AttributeError):
                seller = None
            if seller:
                db.execute("UPDATE auction_lot_observations SET seller_login=? WHERE id=?", (seller, row["id"]))
        db.execute("CREATE INDEX IF NOT EXISTS idx_auction_lot_obs_seller ON auction_lot_observations(seller_login, last_seen_at DESC)")

    def player_logins(self, payload: Any) -> set[str]:
        found: set[str] = set()
        if isinstance(payload, dict):
            lots = payload.get("lots")
            if isinstance(lots, list):
                for lot in lots:
                    if isinstance(lot, dict):
                        login = valid_login(lot.get("s"))
                        if login:
                            found.add(login)
        return found

    @staticmethod
    def _shared_payload(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        result: dict[str, Any] = {}
        item_fields = {"name", "slot", "rarity", "stats", "role", "base", "gear", "look"}
        items = data.get("items")
        if isinstance(items, dict):
            result["items"] = {
                str(item_id): {key: item[key] for key in item_fields if key in item}
                for item_id, item in items.items() if isinstance(item, dict)
            }
        lot_fields = {"id", "s", "sn", "i", "n", "en", "p", "at", "u", "st"}
        lots = data.get("lots")
        if isinstance(lots, list):
            clean_lots = []
            for lot in lots:
                if not isinstance(lot, dict) or lot.get("id") is None:
                    continue
                clean = {key: lot[key] for key in lot_fields if key in lot and key != "s"}
                seller = valid_login(lot.get("s"))
                if seller:
                    clean["s"] = seller
                clean_lots.append(clean)
            result["lots"] = clean_lots
        hist = data.get("hist")
        if isinstance(hist, dict):
            result["hist"] = {
                str(item_id): [
                    [point[index] if is_number(point[index]) else None
                     for index in range(min(4, len(point)))]
                    for point in points if isinstance(point, list)
                ]
                for item_id, points in hist.items() if isinstance(points, list)
            }
        vals = data.get("vals")
        if isinstance(vals, dict):
            result["vals"] = {
                str(item_id): value for item_id, value in vals.items()
                if is_number(value)
            }
        cfg = data.get("cfg")
        if isinstance(cfg, dict):
            cfg_fields = {"on", "pub", "feePct", "feeMin", "com", "maxPrice", "maxLots", "hours", "bonus"}
            result["cfg"] = {key: cfg[key] for key in cfg_fields if key in cfg}
        return result

    async def collect_once(self) -> None:
        raw = await self.ctx.api.get_json("/api/auction")
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            self.log.warning("Общие данные аукциона пока недоступны")
            return
        auction = self._shared_payload(raw)
        await self.save_snapshot("/api/auction", auction)
        await self._ingest_auction(auction)


    async def _ingest_auction(self, data: dict[str, Any]) -> None:
        now = utc_now()
        db = self.db.db

        items = data.get("items")
        if isinstance(items, dict):
            for item_id, item in items.items():
                if not isinstance(item, dict):
                    continue
                db.execute(
                    """INSERT INTO auction_catalog_items
                       (item_id,name,slot,rarity,role,gear,stats_json,base_json,look_json,payload_json,first_seen_at,last_seen_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(item_id) DO UPDATE SET name=excluded.name,slot=excluded.slot,
                         rarity=excluded.rarity,role=excluded.role,gear=excluded.gear,
                         stats_json=excluded.stats_json,base_json=excluded.base_json,look_json=excluded.look_json,
                         payload_json=excluded.payload_json,last_seen_at=excluded.last_seen_at""",
                    (str(item_id), item.get("name"), item.get("slot"), item.get("rarity"), item.get("role"),
                     item.get("gear"), json_dumps(item.get("stats")), json_dumps(item.get("base")),
                     json_dumps(item.get("look")), json_dumps(item), now, now),
                )

        cfg = data.get("cfg")
        if isinstance(cfg, dict):
            db.execute(
                """INSERT INTO auction_config
                   (singleton_id,enabled,public_listings,fee_pct,fee_min,com_value,max_price,max_lots,
                    hours_json,bonus_json,payload_json,updated_at)
                   VALUES(1,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(singleton_id) DO UPDATE SET enabled=excluded.enabled,
                     public_listings=excluded.public_listings,fee_pct=excluded.fee_pct,fee_min=excluded.fee_min,
                     com_value=excluded.com_value,max_price=excluded.max_price,max_lots=excluded.max_lots,
                     hours_json=excluded.hours_json,bonus_json=excluded.bonus_json,
                     payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                (bool_to_int(cfg.get("on")),
                 bool_to_int(cfg.get("pub")),
                 cfg.get("feePct"), cfg.get("feeMin"), cfg.get("com"), cfg.get("maxPrice"), cfg.get("maxLots"),
                 json_dumps(cfg.get("hours")), json_dumps(cfg.get("bonus")), json_dumps(cfg), now),
            )

        lots = data.get("lots")
        if isinstance(lots, list):
            # This endpoint returns the current marketplace list. Keep disappeared
            # lots for historical profiling, but do not present them as still active.
            db.execute("UPDATE auction_lots_current SET active=0")
            sellers: dict[str, str] = {}
            for lot in lots:
                if not isinstance(lot, dict) or lot.get("id") is None:
                    continue
                lot_id = str(lot["id"])
                seller = valid_login(lot.get("s"))
                digest = payload_hash(lot)
                db.execute(
                    """INSERT INTO auction_lot_observations(lot_id,seller_login,payload_hash,first_seen_at,last_seen_at,seen_count,payload_json)
                       VALUES(?,?,?,?,?,1,?)
                       ON CONFLICT(lot_id,payload_hash) DO UPDATE SET
                         seller_login=COALESCE(auction_lot_observations.seller_login,excluded.seller_login),
                         last_seen_at=excluded.last_seen_at,seen_count=auction_lot_observations.seen_count+1""",
                    (lot_id, seller, digest, now, now, json_dumps(lot)),
                )
                db.execute(
                    """INSERT INTO auction_lots_current
                       (lot_id,seller_login,seller_name,item_id,quantity,price,field_at,field_u,
                        enhancement,stats_json,payload_json,first_seen_at,last_seen_at,seen_count,active)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,1)
                       ON CONFLICT(lot_id) DO UPDATE SET
                         seller_login=excluded.seller_login,seller_name=excluded.seller_name,item_id=excluded.item_id,
                         quantity=excluded.quantity,price=excluded.price,field_at=excluded.field_at,
                         field_u=excluded.field_u,enhancement=excluded.enhancement,
                         stats_json=excluded.stats_json,payload_json=excluded.payload_json,
                         last_seen_at=excluded.last_seen_at,seen_count=auction_lots_current.seen_count+1,active=1""",
                    (lot_id, seller, lot.get("sn"), lot.get("i"), lot.get("n"), lot.get("p"), lot.get("at"),
                     lot.get("u"), lot.get("en"), json_dumps(lot.get("st")), json_dumps(lot), now, now),
                )
                if seller:
                    sellers[seller] = str(lot.get("sn") or seller)

            await self.ctx.core_db.add_players(sellers, self.module_id)

        # hist points are positional arrays. The site's auction.js reads r[0] as the
        # sale price and r[1] as the item enhancement level (see usual()); the other two
        # positions are not confirmed, so storage keeps neutral value_N columns.
        hist = data.get("hist")
        if isinstance(hist, dict):
            for item_id, points in hist.items():
                if not isinstance(points, list):
                    continue
                for point in points:
                    if not isinstance(point, list):
                        continue
                    digest = payload_hash(point)
                    values = [(point[i] if len(point) > i and is_number(point[i]) else None) for i in range(4)]
                    observed = int(values[3]) if values[3] is not None else None
                    db.execute(
                        """INSERT INTO auction_price_points
                           (item_id,point_hash,value_0,value_1,value_2,value_3,observed_at_ms,values_json,first_seen_at,last_seen_at,seen_count)
                           VALUES(?,?,?,?,?,?,?,?,?,?,1)
                           ON CONFLICT(item_id,point_hash) DO UPDATE SET
                             last_seen_at=excluded.last_seen_at,seen_count=auction_price_points.seen_count+1""",
                        (str(item_id), digest, *values, observed, json_dumps(point), now, now),
                    )

        vals = data.get("vals")
        if isinstance(vals, dict):
            for item_id, value in vals.items():
                if is_number(value):
                    db.execute(
                        """INSERT INTO auction_reference_values(item_id,value_numeric,updated_at) VALUES(?,?,?)
                           ON CONFLICT(item_id) DO UPDATE SET value_numeric=excluded.value_numeric,updated_at=excluded.updated_at""",
                        (str(item_id), float(value), now),
                    )
        db.commit()

    async def player_profile(self, login: str) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {"available": False, "stats": {}, "lots": [], "history": []}
        rows = self.db.db.execute(
            """SELECT l.lot_id,l.item_id,COALESCE(c.name,l.item_id) AS item_name,
                      l.quantity,l.price,l.enhancement,l.stats_json,l.active,l.first_seen_at,l.last_seen_at
               FROM auction_lots_current l LEFT JOIN auction_catalog_items c ON c.item_id=l.item_id
               WHERE l.seller_login=? ORDER BY l.active DESC,l.last_seen_at DESC LIMIT 100""",
            (normalized,),
        ).fetchall()
        lots = []
        for row in rows:
            item = dict(row)
            try: item["stats"] = json.loads(item.pop("stats_json"))
            except (ValueError, TypeError): item["stats"] = None
            lots.append(item)
        history_rows = self.db.db.execute(
            """SELECT lot_id,first_seen_at,last_seen_at,seen_count,payload_json
               FROM auction_lot_observations WHERE seller_login=?
               ORDER BY last_seen_at DESC LIMIT 100""",
            (normalized,),
        ).fetchall()
        history = []
        for row in history_rows:
            try: payload = json.loads(row["payload_json"])
            except (ValueError, TypeError): payload = {}
            history.append({"lot_id": row["lot_id"], "first_seen_at": row["first_seen_at"],
                            "last_seen_at": row["last_seen_at"], "seen_count": row["seen_count"],
                            "item_id": payload.get("i"), "quantity": payload.get("n"),
                            "price": payload.get("p"), "enhancement": payload.get("en")})
        active_count = sum(1 for lot in lots if lot.get("active"))
        return {
            "available": bool(lots or history),
            "stats": {"active_lots": active_count, "known_lots": len(lots), "lot_observations": len(history)},
            "lots": lots,
            "history": history,
        }

    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        db = self.db.db
        counts = {
            "catalog_items": int(db.execute("SELECT COUNT(*) FROM auction_catalog_items").fetchone()[0]),
            "known_lots": int(db.execute("SELECT COUNT(*) FROM auction_lots_current").fetchone()[0]),
            "active_lots": int(db.execute("SELECT COUNT(*) FROM auction_lots_current WHERE active=1").fetchone()[0]),
            "sellers": int(db.execute("SELECT COUNT(DISTINCT seller_login) FROM auction_lots_current WHERE seller_login IS NOT NULL").fetchone()[0]),
            "price_points": int(db.execute("SELECT COUNT(*) FROM auction_price_points").fetchone()[0]),
        }
        items = [dict(r) for r in db.execute(
            "SELECT item_id,name,slot,rarity,role,gear,stats_json FROM auction_catalog_items ORDER BY name,item_id LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        lots = [dict(r) for r in db.execute(
            """SELECT l.lot_id,l.seller_login,l.seller_name,l.item_id,COALESCE(c.name,l.item_id) AS item_name,
                      l.quantity,l.price,l.enhancement,l.active,l.last_seen_at
               FROM auction_lots_current l LEFT JOIN auction_catalog_items c ON c.item_id=l.item_id
               ORDER BY l.active DESC,l.last_seen_at DESC LIMIT ?""",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        price_points = [dict(r) for r in db.execute(
            "SELECT item_id,value_0,value_1,value_2,value_3,value_0 AS price,value_1 AS enhancement,"
            "observed_at_ms,last_seen_at FROM auction_price_points ORDER BY observed_at_ms DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        reference_values = [dict(r) for r in db.execute(
            "SELECT item_id,value_numeric,updated_at FROM auction_reference_values ORDER BY updated_at DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()]
        config_row = db.execute(
            "SELECT enabled,public_listings,fee_pct,fee_min,com_value,max_price,max_lots,hours_json,bonus_json,updated_at FROM auction_config WHERE singleton_id=1"
        ).fetchone()
        config = dict(config_row) if config_row else None
        if config:
            for key in ("hours_json", "bonus_json"):
                try: config[key.removesuffix("_json")] = json.loads(config.pop(key))
                except (ValueError, TypeError): config[key.removesuffix("_json")] = None
        for item in items:
            try: item["stats"] = json.loads(item.pop("stats_json"))
            except (ValueError, TypeError): item["stats"] = None
        return {"kind": "auction", "counts": counts, "config": config, "items": items,
                "lots": lots, "price_points": price_points, "reference_values": reference_values}


MODULE_CLASS = AuctionModule
