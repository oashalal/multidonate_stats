from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any

from app.core.config import settings
from app.core.module import BaseModule, ModuleContext, measured_view
from app.core.utils import bool_to_int, is_number, json_dumps, payload_hash, utc_now, valid_login


class AuctionModule(BaseModule):
    module_id = "auction"
    display_name = "Аукцион"
    description = "Текущие объявления, продавцы, каталог предметов и динамика цен."
    interval_seconds = 120
    PRICE_MOVEMENT_MIN_POINTS = 3
    PRICE_MOVEMENT_LIMIT = 5
    PRICE_MOVEMENT_WINDOW_DAYS = 7
    THEORETICAL_REVENUE_LIMIT = 10

    def __init__(self, ctx: ModuleContext):
        super().__init__(ctx)
        self._empty_lots_streak = 0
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
            CREATE TABLE IF NOT EXISTS auction_item_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL,
                sample_hash TEXT NOT NULL,
                active_lots INTEGER NOT NULL,
                total_quantity INTEGER NOT NULL,
                average_price REAL,
                min_price REAL,
                max_price REAL,
                enhancement_counts_json TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_auction_item_samples_item_time
                ON auction_item_samples(item_id, id);
            CREATE TABLE IF NOT EXISTS auction_item_enhancement_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL,
                enhancement_key TEXT NOT NULL,
                enhancement INTEGER,
                sample_hash TEXT NOT NULL,
                active_lots INTEGER NOT NULL,
                total_quantity INTEGER NOT NULL,
                average_price REAL,
                min_price REAL,
                max_price REAL,
                observed_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_auction_enh_samples_item_level_time
                ON auction_item_enhancement_samples(item_id, enhancement_key, id);
            CREATE TABLE IF NOT EXISTS auction_item_listing_cohort_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL,
                window_key TEXT NOT NULL,
                enhancement_key TEXT NOT NULL,
                sample_hash TEXT NOT NULL,
                active_lots INTEGER NOT NULL,
                total_quantity INTEGER NOT NULL,
                priced_lots INTEGER NOT NULL,
                average_price REAL,
                min_price REAL,
                max_price REAL,
                observed_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_auction_listing_cohort_history
                ON auction_item_listing_cohort_samples(item_id,window_key,enhancement_key,id);
            CREATE TABLE IF NOT EXISTS auction_market_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sample_hash TEXT NOT NULL,
                active_lots INTEGER NOT NULL,
                total_quantity INTEGER NOT NULL,
                priced_lots INTEGER NOT NULL,
                gross_asking_value REAL NOT NULL,
                average_unit_price REAL,
                median_unit_price REAL,
                min_unit_price REAL,
                max_unit_price REAL,
                active_sellers INTEGER NOT NULL,
                active_items INTEGER NOT NULL,
                slot_counts_json TEXT NOT NULL,
                rarity_counts_json TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_auction_market_samples_time
                ON auction_market_samples(observed_at DESC,id DESC);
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
        self.db.db.execute("CREATE INDEX IF NOT EXISTS idx_auction_lots_seller_active ON auction_lots_current(seller_login,active)")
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
        # Old item samples stored per-lot prices. Clear them so unit prices are
        # never plotted on the same chart as values with the previous meaning.
        if self.meta_migrate("auction_unit_price_history_schema", "1"):
            self.db.db.execute("DELETE FROM auction_item_samples")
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
        with self.step("payload_filter"):
            auction = self._shared_payload(raw)
        await self.save_snapshot("/api/auction", auction)
        await self._ingest_auction(auction)


    async def _ingest_auction(self, data: dict[str, Any]) -> None:
        now = utc_now()
        db = self.db.db

        with self.step("catalog"):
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

        with self.step("config"):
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
        if isinstance(lots, list) and not lots and self._lots_wipe_pending(db):
            # A single empty list while lots were active is more likely a transient or
            # partial API answer than a market with zero listings. Keep the previous state
            # (otherwise every lot looks "sold" and a zero-lot sample is recorded); a
            # second consecutive empty answer is accepted as real.
            lots = None
        elif isinstance(lots, list):
            self._empty_lots_streak = 0
        if isinstance(lots, list):
            # This endpoint returns the current marketplace list. Keep disappeared
            # lots for historical profiling, but do not present them as still active.
            with self.step("lots_prepare"):
                previous_active_items = {
                    str(row["item_id"]) for row in db.execute(
                        "SELECT DISTINCT item_id FROM auction_lots_current WHERE active=1 AND item_id IS NOT NULL"
                    ).fetchall()
                }
                current_item_ids = {
                    str(lot.get("i")) for lot in lots
                    if isinstance(lot, dict) and lot.get("i") is not None
                }
                affected_item_ids = previous_active_items | current_item_ids
            with self.step("lots_deactivate"):
                db.execute("UPDATE auction_lots_current SET active=0")
            sellers: dict[str, str] = {}
            new_lot_sellers: dict[str, str] = {}
            with self.step("lots_upsert"):
                for lot in lots:
                    if not isinstance(lot, dict) or lot.get("id") is None:
                        continue
                    lot_id = str(lot["id"])
                    seller = valid_login(lot.get("s"))
                    is_new_lot = db.execute(
                        "SELECT 1 FROM auction_lots_current WHERE lot_id=?",
                        (lot_id,),
                    ).fetchone() is None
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
                        seller_name = str(lot.get("sn") or seller)
                        sellers[seller] = seller_name
                        if is_new_lot:
                            new_lot_sellers[seller] = seller_name

            with self.step("players"):
                # Current listings update the shared player registry, but their
                # continued presence is not a new activity signal.
                await self.ctx.core_db.add_players(
                    sellers, self.module_id, record_activity=False
                )
                if new_lot_sellers:
                    await self.ctx.core_db.record_player_activity(
                        [(login, now) for login in sorted(new_lot_sellers)],
                        self.module_id,
                        kind="interaction",
                    )
            with self.step("item_samples"):
                self._record_item_samples(affected_item_ids, now)
            with self.step("enhancement_samples"):
                self._record_item_enhancement_samples(affected_item_ids, now)
            with self.step("cohort_samples"):
                self._record_item_listing_cohort_samples(now)
            with self.step("market_sample"):
                self._record_market_sample(now)

        # hist points are positional arrays. The site's auction.js reads r[0] as the
        # sale price and r[1] as the item enhancement level (see usual()); the other two
        # positions are not confirmed, so storage keeps neutral value_N columns.
        with self.step("price_points"):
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

        with self.step("reference_values"):
            vals = data.get("vals")
            if isinstance(vals, dict):
                for item_id, value in vals.items():
                    if is_number(value):
                        db.execute(
                            """INSERT INTO auction_reference_values(item_id,value_numeric,updated_at) VALUES(?,?,?)
                               ON CONFLICT(item_id) DO UPDATE SET value_numeric=excluded.value_numeric,updated_at=excluded.updated_at""",
                            (str(item_id), float(value), now),
                        )
        with self.step("commit"):
            db.commit()

    def _record_item_samples(self, item_ids: set[str], observed_at: str) -> None:
        """Store a compact time series only when a seen item's market state changes."""
        db = self.db.db
        for item_id in sorted(item_ids):
            current = db.execute(
                """SELECT COUNT(*) AS lot_count,
                          COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)), 0) AS total_quantity,
                          SUM(CASE WHEN price IS NOT NULL THEN CAST(price AS REAL) ELSE 0 END)
                            / NULLIF(SUM(CASE WHEN price IS NOT NULL THEN COALESCE(NULLIF(quantity, 0), 1) ELSE 0 END), 0)
                            AS average_price,
                          MIN(CASE WHEN price IS NOT NULL
                                   THEN CAST(price AS REAL) / COALESCE(NULLIF(quantity, 0), 1) END) AS min_price,
                          MAX(CASE WHEN price IS NOT NULL
                                   THEN CAST(price AS REAL) / COALESCE(NULLIF(quantity, 0), 1) END) AS max_price
                   FROM auction_lots_current WHERE item_id=? AND active=1""",
                (item_id,),
            ).fetchone()
            enhancement_counts: dict[str, int] = {}
            rows = db.execute(
                """SELECT enhancement, COUNT(*) AS lot_count
                   FROM auction_lots_current WHERE item_id=? AND active=1
                   GROUP BY enhancement""",
                (item_id,),
            ).fetchall()
            for row in rows:
                key = str(int(row["enhancement"])) if row["enhancement"] is not None else "unknown"
                enhancement_counts[key] = int(row["lot_count"])

            avg_price = round(float(current["average_price"]), 2) if current["average_price"] is not None else None
            sample = {
                "active_lots": int(current["lot_count"]),
                "total_quantity": int(current["total_quantity"] or 0),
                "average_price": avg_price,
                "min_price": current["min_price"],
                "max_price": current["max_price"],
                "enhancement_counts": enhancement_counts,
            }
            digest = payload_hash(sample)
            previous = db.execute(
                "SELECT id, sample_hash FROM auction_item_samples WHERE item_id=? ORDER BY id DESC LIMIT 1",
                (item_id,),
            ).fetchone()
            if previous and previous["sample_hash"] == digest:
                db.execute(
                    "UPDATE auction_item_samples SET last_seen_at=?, seen_count=seen_count+1 WHERE id=?",
                    (observed_at, previous["id"]),
                )
                continue

            db.execute(
                """INSERT INTO auction_item_samples
                   (item_id,sample_hash,active_lots,total_quantity,average_price,min_price,max_price,
                    enhancement_counts_json,observed_at,last_seen_at,seen_count)
                   VALUES(?,?,?,?,?,?,?,?,?,?,1)""",
                (item_id, digest, sample["active_lots"], sample["total_quantity"], sample["average_price"],
                 sample["min_price"], sample["max_price"], json_dumps(enhancement_counts),
                 observed_at, observed_at),
            )

    def _record_item_enhancement_samples(self, item_ids: set[str], observed_at: str) -> None:
        """Store one deduplicated price sample per item and enhancement level."""
        db = self.db.db
        for item_id in sorted(item_ids):
            existing_keys = {
                str(row["enhancement_key"])
                for row in db.execute(
                    "SELECT DISTINCT enhancement_key FROM auction_item_enhancement_samples WHERE item_id=?",
                    (item_id,),
                ).fetchall()
            }
            current_levels = db.execute(
                """SELECT DISTINCT enhancement FROM auction_lots_current
                   WHERE item_id=? AND active=1""",
                (item_id,),
            ).fetchall()
            current_keys = {
                str(int(row["enhancement"])) if row["enhancement"] is not None else "unknown"
                for row in current_levels
            }

            # Also sample previous levels after their final lot disappears, so the
            # history does not leave an expired position looking active.
            for enhancement_key in sorted(existing_keys | current_keys):
                enhancement = None if enhancement_key == "unknown" else int(enhancement_key)
                current = db.execute(
                    """SELECT COUNT(*) AS lot_count,
                              COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                              SUM(CASE WHEN price IS NOT NULL THEN CAST(price AS REAL) ELSE 0 END)
                                / NULLIF(SUM(CASE WHEN price IS NOT NULL
                                                  THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END),0)
                                AS average_price,
                              MIN(CASE WHEN price IS NOT NULL
                                       THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_price,
                              MAX(CASE WHEN price IS NOT NULL
                                       THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_price
                       FROM auction_lots_current
                       WHERE item_id=? AND active=1 AND enhancement IS ?""",
                    (item_id, enhancement),
                ).fetchone()

                sample = {
                    "active_lots": int(current["lot_count"] or 0),
                    "total_quantity": int(current["total_quantity"] or 0),
                    "average_price": (
                        round(float(current["average_price"]), 2)
                        if current["average_price"] is not None else None
                    ),
                    "min_price": current["min_price"],
                    "max_price": current["max_price"],
                }
                digest = payload_hash(sample)
                previous = db.execute(
                    """SELECT id,sample_hash FROM auction_item_enhancement_samples
                       WHERE item_id=? AND enhancement_key=? ORDER BY id DESC LIMIT 1""",
                    (item_id, enhancement_key),
                ).fetchone()
                if previous and previous["sample_hash"] == digest:
                    db.execute(
                        """UPDATE auction_item_enhancement_samples
                           SET last_seen_at=?,seen_count=seen_count+1 WHERE id=?""",
                        (observed_at, previous["id"]),
                    )
                    continue

                db.execute(
                    """INSERT INTO auction_item_enhancement_samples
                       (item_id,enhancement_key,enhancement,sample_hash,active_lots,total_quantity,
                        average_price,min_price,max_price,observed_at,last_seen_at,seen_count)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,1)""",
                    (
                        item_id, enhancement_key, enhancement, digest,
                        sample["active_lots"], sample["total_quantity"], sample["average_price"],
                        sample["min_price"], sample["max_price"], observed_at, observed_at,
                    ),
                )


    def _current_market_metrics(self) -> dict[str, Any]:
        """Build a market-wide view from the current public listings."""
        rows = self.db.db.execute(
            """SELECT l.seller_login,l.item_id,l.quantity,l.price,
                      c.name AS item_name,c.slot,c.rarity
               FROM auction_lots_current l
               LEFT JOIN auction_catalog_items c ON c.item_id=l.item_id
               WHERE l.active=1"""
        ).fetchall()
        slot_groups: dict[str, dict[str, Any]] = {}
        rarity_groups: dict[str, dict[str, Any]] = {}
        item_groups: dict[str, dict[str, Any]] = {}
        sellers: set[str] = set()
        items: set[str] = set()
        unit_prices: list[float] = []
        total_quantity = 0
        priced_quantity = 0
        priced_lots = 0
        gross_asking_value = 0.0

        def quantity_of(value: Any) -> int:
            try:
                quantity = int(value or 0)
            except (TypeError, ValueError, OverflowError):
                quantity = 0
            return max(1, quantity)

        def add_group(groups: dict[str, dict[str, Any]], key: str) -> dict[str, Any]:
            group = groups.setdefault(key, {
                "key": key, "active_lots": 0, "total_quantity": 0,
                "gross_asking_value": 0.0, "priced_lots": 0, "priced_quantity": 0,
            })
            group["active_lots"] += 1
            return group

        for row in rows:
            quantity = quantity_of(row["quantity"])
            total_quantity += quantity
            seller = str(row["seller_login"] or "").strip()
            item_id = str(row["item_id"] or "").strip()
            if seller:
                sellers.add(seller.casefold())
            if item_id:
                items.add(item_id)

            slot_key = str(row["slot"] or "unknown")
            rarity_key = str(row["rarity"] or "unknown")
            slot_group = add_group(slot_groups, slot_key)
            rarity_group = add_group(rarity_groups, rarity_key)
            slot_group["total_quantity"] += quantity
            rarity_group["total_quantity"] += quantity

            item_group = item_groups.setdefault(item_id or "unknown", {
                "item_id": item_id or "unknown",
                "item_name": str(row["item_name"] or item_id or "Неизвестный предмет"),
                "active_lots": 0, "total_quantity": 0, "priced_quantity": 0,
                "gross_asking_value": 0.0, "priced_lots": 0,
                "unit_prices": [],
            })
            item_group["active_lots"] += 1
            item_group["total_quantity"] += quantity

            price = row["price"]
            if not is_number(price):
                continue
            numeric_price = float(price)
            if not math.isfinite(numeric_price) or numeric_price < 0:
                continue

            unit_price = numeric_price / quantity
            unit_prices.append(unit_price)
            priced_lots += 1
            priced_quantity += quantity
            gross_asking_value += numeric_price
            for group in (slot_group, rarity_group):
                group["gross_asking_value"] += numeric_price
                group["priced_lots"] += 1
                group["priced_quantity"] += quantity
            item_group["gross_asking_value"] += numeric_price
            item_group["priced_quantity"] += quantity
            item_group["priced_lots"] += 1
            item_group["unit_prices"].append(unit_price)

        sorted_prices = sorted(unit_prices)
        if sorted_prices:
            middle = len(sorted_prices) // 2
            median_price = (
                sorted_prices[middle]
                if len(sorted_prices) % 2
                else (sorted_prices[middle - 1] + sorted_prices[middle]) / 2
            )
            average_price = gross_asking_value / priced_quantity if priced_quantity else None
            min_price = sorted_prices[0]
            max_price = sorted_prices[-1]
        else:
            average_price = median_price = min_price = max_price = None

        def finish_groups(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
            result = []
            for group in groups.values():
                row_data = dict(group)
                row_data["gross_asking_value"] = round(float(row_data["gross_asking_value"]), 2)
                priced_quantity = int(row_data["priced_quantity"])
                row_data["average_unit_price"] = (
                    round(row_data["gross_asking_value"] / priced_quantity, 2)
                    if row_data["priced_lots"] and priced_quantity else None
                )
                result.append(row_data)
            result.sort(key=lambda group: (-group["active_lots"], str(group["key"]).casefold()))
            return result

        top_items = []
        for group in item_groups.values():
            unit_values = group.pop("unit_prices")
            group["gross_asking_value"] = round(float(group["gross_asking_value"]), 2)
            group["average_unit_price"] = (
                round(group["gross_asking_value"] / group["priced_quantity"], 2)
                if group["priced_quantity"] else None
            )
            group["min_unit_price"] = round(min(unit_values), 2) if unit_values else None
            group["max_unit_price"] = round(max(unit_values), 2) if unit_values else None
            top_items.append(group)
        top_items.sort(
            key=lambda group: (
                -float(group["gross_asking_value"]),
                -int(group["active_lots"]),
                str(group["item_name"]).casefold(),
            )
        )

        return {
            "active_lots": len(rows),
            "total_quantity": total_quantity,
            "priced_lots": priced_lots,
            "unpriced_lots": len(rows) - priced_lots,
            "gross_asking_value": round(gross_asking_value, 2),
            "average_unit_price": round(average_price, 2) if average_price is not None else None,
            "median_unit_price": round(median_price, 2) if median_price is not None else None,
            "min_unit_price": round(min_price, 2) if min_price is not None else None,
            "max_unit_price": round(max_price, 2) if max_price is not None else None,
            "active_sellers": len(sellers),
            "active_items": len(items),
            "slots": finish_groups(slot_groups),
            "rarities": finish_groups(rarity_groups),
            "top_items": top_items[:12],
        }

    def _record_market_sample(self, observed_at: str) -> None:
        """Persist a compact market time-series point, with a five-minute heartbeat."""
        metrics = self._current_market_metrics()
        sample = {
            key: metrics[key] for key in (
                "active_lots", "total_quantity", "priced_lots", "gross_asking_value",
                "average_unit_price", "median_unit_price", "min_unit_price", "max_unit_price",
                "active_sellers", "active_items",
            )
        }
        slot_counts = {row["key"]: row["active_lots"] for row in metrics["slots"]}
        rarity_counts = {row["key"]: row["active_lots"] for row in metrics["rarities"]}
        digest = payload_hash({
            **sample,
            "slot_counts": slot_counts,
            "rarity_counts": rarity_counts,
        })
        db = self.db.db
        previous = db.execute(
            """SELECT id,sample_hash,observed_at FROM auction_market_samples
               ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        if previous and previous["sample_hash"] == digest:
            try:
                elapsed = (
                    datetime.fromisoformat(observed_at)
                    - datetime.fromisoformat(previous["observed_at"])
                ).total_seconds()
            except (TypeError, ValueError, OverflowError):
                elapsed = 300
            if 0 <= elapsed < 300:
                db.execute(
                    """UPDATE auction_market_samples
                       SET last_seen_at=?,seen_count=seen_count+1 WHERE id=?""",
                    (observed_at, previous["id"]),
                )
                return

        db.execute(
            """INSERT INTO auction_market_samples
               (sample_hash,active_lots,total_quantity,priced_lots,gross_asking_value,
                average_unit_price,median_unit_price,min_unit_price,max_unit_price,
                active_sellers,active_items,slot_counts_json,rarity_counts_json,
                observed_at,last_seen_at,seen_count)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
            (
                digest, sample["active_lots"], sample["total_quantity"], sample["priced_lots"],
                sample["gross_asking_value"], sample["average_unit_price"], sample["median_unit_price"],
                sample["min_unit_price"], sample["max_unit_price"], sample["active_sellers"],
                sample["active_items"], json_dumps(slot_counts), json_dumps(rarity_counts),
                observed_at, observed_at,
            ),
        )

    def _market_analytics(self, history_limit: int = 2000) -> dict[str, Any]:
        """Return current market composition plus bounded market-wide history."""
        db = self.db.db
        safe_limit = max(1, min(int(history_limit), 5000))
        total_points = int(db.execute(
            "SELECT COUNT(*) FROM auction_market_samples"
        ).fetchone()[0])
        rows = db.execute(
            """SELECT observed_at,last_seen_at,seen_count,active_lots,total_quantity,
                      priced_lots,gross_asking_value,average_unit_price,median_unit_price,
                      min_unit_price,max_unit_price,active_sellers,active_items
               FROM auction_market_samples ORDER BY id DESC LIMIT ?""",
            (safe_limit,),
        ).fetchall()
        history = [dict(row) for row in reversed(rows)]
        metrics = self._current_market_metrics()
        current = {
            key: value for key, value in metrics.items()
            if key not in {"slots", "rarities", "top_items"}
        }
        return {
            "current": current,
            "slots": metrics["slots"],
            "rarities": metrics["rarities"],
            "top_items": metrics["top_items"],
            "history": history,
            "history_point_count": total_points,
            "history_truncated": total_points > len(history),
        }


    def _record_item_listing_cohort_samples(self, observed_at: str) -> None:
        """Track item prices/counts using only lots newly listed within rolling windows."""
        db = self.db.db
        try:
            moment = datetime.fromisoformat(observed_at)
        except (TypeError, ValueError):
            return

        windows = {
            "hour": timedelta(hours=1),
            "day": timedelta(days=1),
            "week": timedelta(days=7),
        }
        for window_key, duration in windows.items():
            cutoff = (moment - duration).isoformat(timespec="milliseconds")
            rows = db.execute(
                """SELECT item_id,enhancement_key,COUNT(*) AS active_lots,
                          COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                          SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN 1 ELSE 0 END) AS priced_lots,
                          SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL) ELSE 0 END)
                            / NULLIF(SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                              THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END),0)
                            AS average_price,
                          MIN(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_price,
                          MAX(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_price
                   FROM (
                       SELECT item_id,'all' AS enhancement_key,quantity,price,first_seen_at
                       FROM auction_lots_current
                       WHERE active=1 AND item_id IS NOT NULL AND first_seen_at>=?
                       UNION ALL
                       SELECT item_id,
                              COALESCE(CAST(enhancement AS TEXT),'unknown') AS enhancement_key,
                              quantity,price,first_seen_at
                       FROM auction_lots_current
                       WHERE active=1 AND item_id IS NOT NULL AND first_seen_at>=?
                   )
                   GROUP BY item_id,enhancement_key""",
                (cutoff, cutoff),
            ).fetchall()
            current: dict[tuple[str, str], dict[str, Any]] = {}
            for row in rows:
                key = (str(row["item_id"]), str(row["enhancement_key"]))
                metrics = {
                    "active_lots": int(row["active_lots"] or 0),
                    "total_quantity": int(row["total_quantity"] or 0),
                    "priced_lots": int(row["priced_lots"] or 0),
                    "average_price": (
                        round(float(row["average_price"]), 2)
                        if row["average_price"] is not None else None
                    ),
                    "min_price": (
                        round(float(row["min_price"]), 2)
                        if row["min_price"] is not None else None
                    ),
                    "max_price": (
                        round(float(row["max_price"]), 2)
                        if row["max_price"] is not None else None
                    ),
                }
                current[key] = metrics

            latest_rows = db.execute(
                """SELECT item_id,enhancement_key,sample_hash,observed_at
                   FROM (
                       SELECT item_id,enhancement_key,sample_hash,observed_at,
                              ROW_NUMBER() OVER (
                                  PARTITION BY item_id,enhancement_key
                                  ORDER BY id DESC
                              ) AS latest_rank
                       FROM auction_item_listing_cohort_samples
                       WHERE window_key=?
                   )
                   WHERE latest_rank=1""",
                (window_key,),
            ).fetchall()
            previous = {
                (str(row["item_id"]), str(row["enhancement_key"])): row
                for row in latest_rows
            }

            inserts: list[tuple[Any, ...]] = []
            updates: list[tuple[Any, ...]] = []
            for key in current.keys() | previous.keys():
                metrics = current.get(key, {
                    "active_lots": 0,
                    "total_quantity": 0,
                    "priced_lots": 0,
                    "average_price": None,
                    "min_price": None,
                    "max_price": None,
                })
                digest = payload_hash(metrics)
                old = previous.get(key)
                if old and old["sample_hash"] == digest:
                    try:
                        elapsed = (
                            moment - datetime.fromisoformat(old["observed_at"])
                        ).total_seconds()
                    except (TypeError, ValueError, OverflowError):
                        elapsed = 300
                    if 0 <= elapsed < 300:
                        updates.append((observed_at, old["item_id"], window_key,
                                        old["enhancement_key"], old["sample_hash"]))
                        continue

                inserts.append((
                    key[0], window_key, key[1], digest,
                    metrics["active_lots"], metrics["total_quantity"], metrics["priced_lots"],
                    metrics["average_price"], metrics["min_price"], metrics["max_price"],
                    observed_at, observed_at,
                ))

            if updates:
                db.executemany(
                    """UPDATE auction_item_listing_cohort_samples
                       SET last_seen_at=?,seen_count=seen_count+1
                       WHERE item_id=? AND window_key=? AND enhancement_key=? AND sample_hash=?
                         AND id=(SELECT MAX(id) FROM auction_item_listing_cohort_samples
                                 WHERE item_id=? AND window_key=? AND enhancement_key=?
                                   AND sample_hash=?)""",
                    [
                        (seen_at, item_id, window, enhancement, digest,
                         item_id, window, enhancement, digest)
                        for seen_at, item_id, window, enhancement, digest in updates
                    ],
                )
            if inserts:
                db.executemany(
                    """INSERT INTO auction_item_listing_cohort_samples
                       (item_id,window_key,enhancement_key,sample_hash,active_lots,total_quantity,
                        priced_lots,average_price,min_price,max_price,observed_at,last_seen_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    inserts,
                )

    def _lots_wipe_pending(self, db: Any) -> bool:
        """True when an empty lot list should be ignored once (active lots exist)."""
        has_active = db.execute(
            "SELECT 1 FROM auction_lots_current WHERE active=1 LIMIT 1"
        ).fetchone()
        if not has_active:
            return False
        self._empty_lots_streak += 1
        return self._empty_lots_streak < 2

    @staticmethod
    def _build_price_movement_rankings(
        rows: list[Any], min_points: int = 3, limit: int = 5
    ) -> dict[str, Any]:
        """Rank active item/enhancement positions using the same samples as item profiles."""
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            item_id = str(row["item_id"] or "").strip()
            enhancement_key = str(row["enhancement_key"] or "unknown")
            edge = row["edge"]
            if not item_id or edge not in {"first", "last"}:
                continue
            try:
                price = float(row["average_price"])
                point_count = int(row["point_count"])
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(price) or price <= 0:
                continue

            raw_enhancement = row["enhancement"]
            if raw_enhancement is None:
                enhancement = None
            else:
                try:
                    enhancement = int(raw_enhancement)
                except (TypeError, ValueError, OverflowError):
                    continue
                if enhancement < 0:
                    continue

            group = grouped.setdefault((item_id, enhancement_key), {
                "item_id": item_id,
                "item_name": str(row["item_name"] or item_id),
                "slot": row["slot"],
                "rarity": row["rarity"],
                "enhancement": enhancement,
                "enhancement_key": enhancement_key,
                "point_count": point_count,
                "first": None,
                "last": None,
            })
            group["point_count"] = max(group["point_count"], point_count)
            group[edge] = {
                "average_price": price,
                "min_price": row["min_price"],
                "max_price": row["max_price"],
                "active_lots": int(row["active_lots"] or 0),
                "observed_at": row["observed_at"],
            }

        increased: list[dict[str, Any]] = []
        decreased: list[dict[str, Any]] = []
        for group in grouped.values():
            first = group["first"]
            last = group["last"]
            if group["point_count"] < min_points or first is None or last is None:
                continue
            delta = last["average_price"] - first["average_price"]
            if abs(delta) < 1e-12:
                continue
            movement = {
                "item_id": group["item_id"],
                "item_name": group["item_name"],
                "slot": group["slot"],
                "rarity": group["rarity"],
                "enhancement": group["enhancement"],
                "enhancement_key": group["enhancement_key"],
                "first_price": round(first["average_price"], 2),
                "last_price": round(last["average_price"], 2),
                "change_absolute": round(delta, 2),
                "change_percent": round(delta / first["average_price"] * 100, 2),
                "min_price": last["min_price"],
                "max_price": last["max_price"],
                "active_lots": last["active_lots"],
                "point_count": group["point_count"],
                "first_observed_at": first["observed_at"],
                "last_observed_at": last["observed_at"],
            }
            (increased if delta > 0 else decreased).append(movement)

        stable_name = lambda row: (
            row["item_name"].casefold(), row["item_id"], row["enhancement_key"]
        )
        increased.sort(key=lambda row: (
            -row["change_percent"], -row["change_absolute"], *stable_name(row)
        ))
        decreased.sort(key=lambda row: (
            row["change_percent"], row["change_absolute"], *stable_name(row)
        ))
        safe_limit = max(1, min(int(limit), 20))
        return {
            "minimum_points": max(2, int(min_points)),
            "top_count": safe_limit,
            "increased": increased[:safe_limit],
            "decreased": decreased[:safe_limit],
        }

    @measured_view("search_items")
    async def search_items(
        self,
        query: str = "",
        limit: int = 20,
        rarity: str = "",
        slot: str = "",
        sort: str = "activity",
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search observed items with facets, market summaries and stable pagination."""
        db = self.db.db
        rows = db.execute(
            """WITH observed AS (
                   SELECT item_id, MAX(last_seen_at) AS last_seen_at
                   FROM (
                       SELECT item_id,last_seen_at FROM auction_lots_current WHERE item_id IS NOT NULL
                       UNION ALL
                       SELECT item_id,last_seen_at FROM auction_price_points
                   )
                   GROUP BY item_id
               ), active AS (
                   SELECT item_id, COUNT(*) AS active_lots,
                          COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                          SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN price ELSE 0 END) AS gross_asking_value,
                          SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL) ELSE 0 END)
                            / NULLIF(SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                              THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END),0)
                            AS average_unit_price,
                          MIN(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_unit_price,
                          MAX(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                   THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_unit_price
                   FROM auction_lots_current WHERE active=1 GROUP BY item_id
               ), prices AS (
                   SELECT item_id, COUNT(*) AS price_points
                   FROM auction_price_points GROUP BY item_id
               )
               SELECT o.item_id, COALESCE(NULLIF(c.name,''),o.item_id) AS name,
                      c.slot,c.rarity,c.role,c.gear,COALESCE(a.active_lots,0) AS active_lots,
                      COALESCE(a.total_quantity,0) AS total_quantity,
                      COALESCE(a.gross_asking_value,0) AS gross_asking_value,
                      a.average_unit_price,a.min_unit_price,a.max_unit_price,
                      COALESCE(p.price_points,0) AS price_points,o.last_seen_at
               FROM observed o
               LEFT JOIN auction_catalog_items c ON c.item_id=o.item_id
               LEFT JOIN active a ON a.item_id=o.item_id
               LEFT JOIN prices p ON p.item_id=o.item_id"""
        ).fetchall()

        normalized_query = str(query or "").strip().casefold().replace("ё", "е")
        normalized_rarity = str(rarity or "").strip().casefold()
        normalized_slot = str(slot or "").strip().casefold()
        allowed_sorts = {"activity", "recent", "name", "lots", "price-low", "price-high", "value"}
        selected_sort = str(sort or "activity").strip().casefold()
        if selected_sort not in allowed_sorts:
            selected_sort = "activity"
        facets = {
            "rarities": sorted({str(row["rarity"]) for row in rows if row["rarity"]}),
            "slots": sorted({str(row["slot"]) for row in rows if row["slot"]}),
        }
        found = []
        for raw_row in rows:
            item = dict(raw_row)
            name = str(item.get("name") or "")
            item_id = str(item.get("item_id") or "")
            haystack = f"{name} {item_id}".casefold().replace("ё", "е")
            if normalized_query and normalized_query not in haystack:
                continue
            if normalized_rarity and str(item.get("rarity") or "").casefold() != normalized_rarity:
                continue
            if normalized_slot and str(item.get("slot") or "").casefold() != normalized_slot:
                continue
            if normalized_query:
                if item_id.casefold() == normalized_query:
                    relevance = 0
                elif name.casefold().replace("ё", "е").startswith(normalized_query):
                    relevance = 1
                else:
                    relevance = 2
            else:
                relevance = 0
            item["_relevance"] = relevance
            found.append(item)

        def price_key(row: dict[str, Any]) -> tuple[int, float]:
            value = row.get("average_unit_price")
            return (1, 0.0) if value is None else (0, float(value))

        if selected_sort == "name":
            found.sort(key=lambda row: (
                row["name"].casefold(), row["item_id"].casefold()
            ))
        elif selected_sort == "recent":
            found.sort(
                key=lambda row: str(row["last_seen_at"] or ""),
                reverse=True,
            )
        elif selected_sort == "lots":
            found.sort(key=lambda row: (
                -int(row["active_lots"]), -int(row["total_quantity"]), row["name"].casefold()
            ))
        elif selected_sort == "price-low":
            found.sort(key=lambda row: (
                *price_key(row), row["name"].casefold()
            ))
        elif selected_sort == "price-high":
            found.sort(key=lambda row: (
                price_key(row)[0], -price_key(row)[1], row["name"].casefold()
            ))
        elif selected_sort == "value":
            found.sort(key=lambda row: (
                -float(row["gross_asking_value"] or 0), row["name"].casefold()
            ))
        else:
            # Stable multi-pass sort keeps exact-ID/name matches first, then favors
            # busy items and the most recently observed market state.
            found.sort(key=lambda row: row["name"].casefold())
            found.sort(
                key=lambda row: str(row["last_seen_at"] or ""),
                reverse=True,
            )
            found.sort(key=lambda row: -int(row["active_lots"]))
            found.sort(key=lambda row: row["_relevance"])

        total = len(found)
        safe_limit = max(1, min(int(limit), 100))
        safe_offset = max(0, min(int(offset), 100000))
        selected_items = found[safe_offset:safe_offset + safe_limit]
        for item in selected_items:
            item.pop("_relevance", None)

        # Current per-enhancement unit prices are derived from active lots only.
        if selected_items:
            item_ids = [str(item["item_id"]) for item in selected_items]
            placeholders = ",".join("?" for _ in item_ids)
            enhancement_rows = db.execute(
                f"""SELECT item_id,enhancement,COUNT(*) AS active_lots,
                           COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                           SUM(CASE WHEN price IS NOT NULL THEN CAST(price AS REAL) ELSE 0 END)
                             / NULLIF(SUM(CASE WHEN price IS NOT NULL
                                               THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END),0)
                             AS average_price,
                           MIN(CASE WHEN price IS NOT NULL
                                    THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_price,
                           MAX(CASE WHEN price IS NOT NULL
                                    THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_price
                    FROM auction_lots_current
                    WHERE active=1 AND item_id IN ({placeholders})
                    GROUP BY item_id,enhancement
                    ORDER BY item_id,enhancement IS NULL,enhancement""",
                item_ids,
            ).fetchall()
            prices_by_item: dict[str, list[dict[str, Any]]] = {}
            for price_row in enhancement_rows:
                average_price = price_row["average_price"]
                prices_by_item.setdefault(str(price_row["item_id"]), []).append({
                    "enhancement": (
                        int(price_row["enhancement"])
                        if price_row["enhancement"] is not None else None
                    ),
                    "active_lots": int(price_row["active_lots"]),
                    "total_quantity": int(price_row["total_quantity"] or 0),
                    "average_price": (
                        round(float(average_price), 2)
                        if average_price is not None else None
                    ),
                    "min_price": price_row["min_price"],
                    "max_price": price_row["max_price"],
                })
            for item in selected_items:
                item["enhancement_prices"] = prices_by_item.get(str(item["item_id"]), [])

        return {
            "query": str(query or ""),
            "rarity": str(rarity or ""),
            "slot": str(slot or ""),
            "sort": selected_sort,
            "offset": safe_offset,
            "limit": safe_limit,
            "total": total,
            "filters": facets,
            "items": selected_items,
        }

    @staticmethod
    def _enhancement_summary(counts: Any) -> tuple[float | None, bool]:
        """Return lot-weighted mean level and whether any positive enhancement was seen."""
        if not isinstance(counts, dict):
            return None, False
        weighted_level = 0
        known_lots = 0
        has_enhancement = False
        for raw_level, raw_count in counts.items():
            try:
                level = int(raw_level)
                lot_count = int(raw_count)
            except (TypeError, ValueError, OverflowError):
                continue
            if level < 0 or lot_count <= 0:
                continue
            weighted_level += level * lot_count
            known_lots += lot_count
            if level > 0:
                has_enhancement = True
        average = round(weighted_level / known_lots, 2) if known_lots else None
        return average, has_enhancement

    @measured_view("item_profile")
    async def item_profile(
        self,
        item_id: str,
        history_limit: int = 1000,
        enhancement_key: str | None = None,
    ) -> dict[str, Any]:
        """Return current aggregates and matching history, optionally for one enhancement."""
        normalized_id = str(item_id or "").strip()
        if not normalized_id or len(normalized_id) > 160:
            return {"available": False, "item": None, "current": {}, "history": []}

        enhancement_selected = enhancement_key is not None
        selected_enhancement: int | None = None
        if enhancement_selected:
            if enhancement_key == "unknown":
                selected_enhancement = None
            else:
                try:
                    selected_enhancement = int(str(enhancement_key))
                except (TypeError, ValueError, OverflowError):
                    return {"available": False, "item": None, "current": {}, "history": []}
                if selected_enhancement < 0:
                    return {"available": False, "item": None, "current": {}, "history": []}
                enhancement_key = str(selected_enhancement)

        db = self.db.db
        seen = db.execute(
            """SELECT 1 FROM auction_lots_current WHERE item_id=?
               UNION ALL SELECT 1 FROM auction_price_points WHERE item_id=? LIMIT 1""",
            (normalized_id, normalized_id),
        ).fetchone()
        if not seen:
            return {"available": False, "item": None, "current": {}, "history": []}

        catalog_row = db.execute(
            """SELECT item_id,name,slot,rarity,role,gear,stats_json,first_seen_at,last_seen_at
               FROM auction_catalog_items WHERE item_id=?""",
            (normalized_id,),
        ).fetchone()
        item = dict(catalog_row) if catalog_row else {"item_id": normalized_id, "name": normalized_id}
        try:
            item["stats"] = json.loads(item.pop("stats_json")) if "stats_json" in item else None
        except (ValueError, TypeError):
            item["stats"] = None

        current_sql = """SELECT COUNT(*) AS lot_count,
                                COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                                SUM(CASE WHEN price IS NOT NULL THEN CAST(price AS REAL) ELSE 0 END)
                                  / NULLIF(SUM(CASE WHEN price IS NOT NULL
                                                    THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END),0)
                                  AS average_price,
                                MIN(CASE WHEN price IS NOT NULL
                                         THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_price,
                                MAX(CASE WHEN price IS NOT NULL
                                         THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_price,
                                SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                         THEN CAST(price AS REAL) ELSE 0 END) AS gross_asking_value,
                                SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                         THEN 1 ELSE 0 END) AS priced_lots
                         FROM auction_lots_current WHERE item_id=? AND active=1"""
        current_params: list[Any] = [normalized_id]
        if enhancement_selected:
            current_sql += " AND enhancement IS ?"
            current_params.append(selected_enhancement)
        current_row = db.execute(current_sql, current_params).fetchone()

        distribution_sql = """SELECT enhancement,COUNT(*) AS lot_count,
                                      COALESCE(SUM(COALESCE(NULLIF(quantity,0),1)),0) AS total_quantity,
                                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                               THEN CAST(price AS REAL) ELSE 0 END) AS gross_asking_value,
                                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                               THEN COALESCE(NULLIF(quantity,0),1) ELSE 0 END) AS priced_quantity,
                                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                               THEN 1 ELSE 0 END) AS priced_lots,
                                      MIN(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                               THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS min_price,
                                      MAX(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                                               THEN CAST(price AS REAL)/COALESCE(NULLIF(quantity,0),1) END) AS max_price
                               FROM auction_lots_current
                               WHERE item_id=? AND active=1"""
        distribution_params: list[Any] = [normalized_id]
        if enhancement_selected:
            distribution_sql += " AND enhancement IS ?"
            distribution_params.append(selected_enhancement)
        distribution_sql += " GROUP BY enhancement ORDER BY enhancement IS NULL,enhancement"
        enhancement_rows = db.execute(distribution_sql, distribution_params).fetchall()
        distribution = []
        for row in enhancement_rows:
            priced_quantity = int(row["priced_quantity"] or 0)
            gross_value = float(row["gross_asking_value"] or 0)
            distribution.append({
                "enhancement": int(row["enhancement"]) if row["enhancement"] is not None else None,
                "lot_count": int(row["lot_count"]),
                "total_quantity": int(row["total_quantity"] or 0),
                "priced_lots": int(row["priced_lots"] or 0),
                "gross_asking_value": round(gross_value, 2),
                "average_price": round(gross_value / priced_quantity, 2) if priced_quantity else None,
                "min_price": round(float(row["min_price"]), 2) if row["min_price"] is not None else None,
                "max_price": round(float(row["max_price"]), 2) if row["max_price"] is not None else None,
            })
        enhancement_prices = distribution
        distribution = [
            {"enhancement": row["enhancement"], "lot_count": row["lot_count"]}
            for row in enhancement_prices
        ]
        has_enhancement = (
            selected_enhancement is not None and selected_enhancement > 0
            if enhancement_selected else any(
                row["enhancement"] is not None and int(row["enhancement"]) > 0
                for row in enhancement_rows
            )
        )

        safe_history_limit = max(1, min(int(history_limit), 2000))
        if enhancement_selected:
            history_filter = (
                "item_id=? AND enhancement_key=? AND active_lots>0 AND average_price>0"
            )
            history_params = (normalized_id, str(enhancement_key))
            history_point_count = int(db.execute(
                f"SELECT COUNT(*) FROM auction_item_enhancement_samples WHERE {history_filter}",
                history_params,
            ).fetchone()[0])
            history_rows = db.execute(
                """SELECT active_lots,total_quantity,average_price,min_price,max_price,
                          observed_at,last_seen_at,seen_count
                   FROM auction_item_enhancement_samples
                   WHERE item_id=? AND enhancement_key=? AND active_lots>0 AND average_price>0
                   ORDER BY id DESC LIMIT ?""",
                (normalized_id, str(enhancement_key), safe_history_limit),
            ).fetchall()
            history = [dict(row) for row in reversed(history_rows)]
        else:
            history_point_count = int(db.execute(
                "SELECT COUNT(*) FROM auction_item_samples WHERE item_id=?",
                (normalized_id,),
            ).fetchone()[0])
            history_rows = db.execute(
                """SELECT active_lots,total_quantity,average_price,min_price,max_price,
                          enhancement_counts_json,observed_at,last_seen_at,seen_count
                   FROM auction_item_samples WHERE item_id=? ORDER BY id DESC LIMIT ?""",
                (normalized_id, safe_history_limit),
            ).fetchall()
            history = []
            for row in reversed(history_rows):
                point = dict(row)
                try:
                    point["enhancement_counts"] = json.loads(point.pop("enhancement_counts_json"))
                except (ValueError, TypeError):
                    point["enhancement_counts"] = {}
                point["average_enhancement"], _ = self._enhancement_summary(point["enhancement_counts"])
                history.append(point)

            # Keep the historical enhancement indicator in the unfiltered item view.
            enhancement_samples = db.execute(
                "SELECT enhancement_counts_json FROM auction_item_samples WHERE item_id=?",
                (normalized_id,),
            ).fetchall()
            for sample_row in enhancement_samples:
                try:
                    sample_counts = json.loads(sample_row["enhancement_counts_json"])
                except (ValueError, TypeError):
                    sample_counts = {}
                if self._enhancement_summary(sample_counts)[1]:
                    has_enhancement = True
                    break

        cohort_group_key = (
            "unknown" if selected_enhancement is None
            else str(selected_enhancement)
        ) if enhancement_selected else "all"
        cohort_history: dict[str, list[dict[str, Any]]] = {}
        cohort_history_point_counts: dict[str, int] = {}
        for window_key in ("hour", "day", "week"):
            cohort_filter = "item_id=? AND window_key=? AND enhancement_key=?"
            cohort_params = (normalized_id, window_key, cohort_group_key)
            cohort_history_point_counts[window_key] = int(db.execute(
                f"SELECT COUNT(*) FROM auction_item_listing_cohort_samples WHERE {cohort_filter}",
                cohort_params,
            ).fetchone()[0])
            cohort_rows = db.execute(
                """SELECT active_lots,total_quantity,priced_lots,average_price,min_price,max_price,
                          observed_at,last_seen_at,seen_count
                   FROM auction_item_listing_cohort_samples
                   WHERE item_id=? AND window_key=? AND enhancement_key=?
                   ORDER BY id DESC LIMIT ?""",
                (normalized_id, window_key, cohort_group_key, safe_history_limit),
            ).fetchall()
            cohort_history[window_key] = [dict(row) for row in reversed(cohort_rows)]

        current = dict(current_row)
        current["lot_count"] = int(current["lot_count"] or 0)
        current["total_quantity"] = int(current["total_quantity"] or 0)
        current["priced_lots"] = int(current.get("priced_lots") or 0)
        current["gross_asking_value"] = round(float(current.get("gross_asking_value") or 0), 2)
        if current["average_price"] is not None:
            current["average_price"] = round(float(current["average_price"]), 2)
        return {
            "available": True,
            "item": item,
            "current": current,
            "enhancement_distribution": distribution,
            "enhancement_prices": enhancement_prices,
            "has_enhancement": has_enhancement,
            "enhancement_selected": enhancement_selected,
            "selected_enhancement": selected_enhancement,
            "history": history,
            "history_point_count": history_point_count,
            "cohort_history": cohort_history,
            "cohort_history_point_counts": cohort_history_point_counts,
        }

    @staticmethod
    def _commission_percent(value: Any) -> float | None:
        """Return a valid configured sale-commission percentage, if known."""
        if not is_number(value):
            return None
        percent = float(value)
        if not math.isfinite(percent) or percent < 0:
            return None
        return percent

    def _build_theoretical_revenue_ranking(
        self, commission_percent: float | None
    ) -> dict[str, Any]:
        """Rank sellers by net proceeds if every currently active priced lot sold."""
        if commission_percent is None:
            return {"available": False, "commission_percent": None, "players": []}

        rows = self.db.db.execute(
            """SELECT seller_login,
                      MAX(NULLIF(seller_name,'')) AS seller_name,
                      COUNT(*) AS active_lots,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                               THEN 1 ELSE 0 END) AS priced_lots,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                               THEN price ELSE 0 END) AS gross_revenue,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                               THEN CAST(CAST(price AS REAL) * ? / 100 AS INTEGER)
                               ELSE 0 END) AS sales_commission
               FROM auction_lots_current
               WHERE active=1 AND seller_login IS NOT NULL
               GROUP BY seller_login
               HAVING priced_lots>0""",
            (commission_percent,),
        ).fetchall()

        players = []
        for row in rows:
            gross_revenue = row["gross_revenue"] or 0
            sales_commission = int(row["sales_commission"] or 0)
            players.append({
                "seller_login": row["seller_login"],
                "seller_name": row["seller_name"] or row["seller_login"],
                "active_lots": int(row["active_lots"] or 0),
                "priced_lots": int(row["priced_lots"] or 0),
                "gross_revenue": gross_revenue,
                "sales_commission": sales_commission,
                "net_revenue": gross_revenue - sales_commission,
            })

        players.sort(
            key=lambda player: (
                -float(player["net_revenue"]),
                -float(player["gross_revenue"]),
                str(player["seller_login"]).casefold(),
            )
        )
        return {
            "available": True,
            "commission_percent": commission_percent,
            "players": players[:self.THEORETICAL_REVENUE_LIMIT],
        }

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int]]:
        """Count each guild member's currently active auction lots."""
        normalized = sorted({
            login for raw in logins if (login := valid_login(raw))
        })
        result: dict[str, dict[str, int]] = {}
        batch_size = 400
        for offset in range(0, len(normalized), batch_size):
            batch = normalized[offset:offset + batch_size]
            placeholders = ",".join("?" for _ in batch)
            rows = self.db.db.execute(
                f"""
                SELECT seller_login AS login, COUNT(*) AS active_lots
                FROM auction_lots_current
                WHERE active=1 AND seller_login IN ({placeholders})
                GROUP BY seller_login
                """,
                batch,
            ).fetchall()
            for row in rows:
                login = str(row["login"]).casefold()
                result[login] = {"active_lots": int(row["active_lots"] or 0)}
        return result

    async def player_profile(self, login: str) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {"available": False, "stats": {}, "lots": [], "history": []}
        rows = self.db.db.execute(
            """SELECT l.lot_id,l.item_id,COALESCE(c.name,l.item_id) AS item_name,
                      l.quantity,l.price,l.enhancement,l.stats_json,l.active,l.first_seen_at,l.last_seen_at
               FROM auction_lots_current l LEFT JOIN auction_catalog_items c ON c.item_id=l.item_id
               WHERE l.seller_login=? ORDER BY l.active DESC,l.last_seen_at DESC""",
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
        commission_row = self.db.db.execute(
            "SELECT com_value FROM auction_config WHERE singleton_id=1"
        ).fetchone()
        commission_percent = self._commission_percent(
            commission_row["com_value"] if commission_row else None
        )
        disappeared = self.db.db.execute(
            """SELECT COUNT(*) AS disappeared_lots,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0 THEN 1 ELSE 0 END)
                        AS priced_disappeared_lots,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0 THEN price ELSE 0 END)
                        AS estimated_gross_revenue,
                      SUM(CASE WHEN typeof(price) IN ('integer','real') AND price>=0
                               THEN CAST(CAST(price AS REAL) * ? / 100 AS INTEGER)
                               ELSE 0 END) AS estimated_sales_commission
               FROM auction_lots_current
               WHERE seller_login=? AND active=0""",
            (commission_percent, normalized),
        ).fetchone()
        estimated_gross_revenue = disappeared["estimated_gross_revenue"] or 0
        estimated_sales_commission = (
            int(disappeared["estimated_sales_commission"] or 0)
            if commission_percent is not None else None
        )
        estimated_net_revenue = (
            estimated_gross_revenue - estimated_sales_commission
            if estimated_sales_commission is not None else None
        )
        active_rows = [lot for lot in lots if lot.get("active")]
        active_quantity = 0
        active_asking_value = 0.0
        active_priced_lots = 0
        active_sales_commission = 0
        active_priced_quantity = 0
        active_unit_prices: list[float] = []
        for lot in active_rows:
            try:
                quantity = int(lot.get("quantity") or 0)
            except (TypeError, ValueError, OverflowError):
                quantity = 0
            quantity = max(1, quantity)
            active_quantity += quantity
            price = lot.get("price")
            if not is_number(price) or float(price) < 0 or not math.isfinite(float(price)):
                continue
            numeric_price = float(price)
            active_priced_lots += 1
            active_asking_value += numeric_price
            active_priced_quantity += quantity
            active_unit_prices.append(numeric_price / quantity)
            if commission_percent is not None:
                active_sales_commission += math.floor(numeric_price * commission_percent / 100)

        # A separate item-level view supports a configurable trade-cycle estimate.
        # Lot price is the price of the whole lot; quantity is counted independently.
        trade_rows = self.db.db.execute(
            """SELECT l.item_id,
                      COALESCE(MAX(NULLIF(c.name,'')), l.item_id) AS item_name,
                      SUM(CASE WHEN l.active=1 THEN 1 ELSE 0 END) AS active_lots,
                      SUM(CASE WHEN l.active=1
                               THEN MAX(0,CAST(COALESCE(NULLIF(l.quantity,0),1) AS INTEGER))
                               ELSE 0 END) AS active_quantity,
                      SUM(CASE WHEN l.active=0 THEN 1 ELSE 0 END) AS disappeared_lots,
                      SUM(CASE WHEN l.active=0
                               THEN MAX(0,CAST(COALESCE(NULLIF(l.quantity,0),1) AS INTEGER))
                               ELSE 0 END) AS disappeared_quantity,
                      SUM(CASE WHEN l.active=0
                                    AND typeof(l.price) IN ('integer','real') AND l.price>=0
                               THEN l.price ELSE 0 END) AS gross_proceeds,
                      SUM(CASE WHEN l.active=0
                                    AND typeof(l.price) IN ('integer','real') AND l.price>=0
                               THEN 1 ELSE 0 END) AS priced_disappeared_lots,
                      SUM(CASE WHEN l.active=0
                                    AND NOT (typeof(l.price) IN ('integer','real') AND l.price>=0)
                               THEN 1 ELSE 0 END) AS unpriced_disappeared_lots
               FROM auction_lots_current l
               LEFT JOIN auction_catalog_items c ON c.item_id=l.item_id
               WHERE l.seller_login=? AND l.item_id IS NOT NULL
               GROUP BY l.item_id
               ORDER BY disappeared_quantity DESC,active_quantity DESC,item_name COLLATE NOCASE""",
            (normalized,),
        ).fetchall()
        trade_items = []
        for trade_row in trade_rows:
            item = dict(trade_row)
            for key in (
                "active_lots", "active_quantity", "disappeared_lots",
                "disappeared_quantity", "priced_disappeared_lots",
                "unpriced_disappeared_lots",
            ):
                item[key] = int(item.get(key) or 0)
            item["gross_proceeds"] = item.get("gross_proceeds") or 0
            item["pricing_complete"] = item["unpriced_disappeared_lots"] == 0
            active_item_lots = [
                lot for lot in active_rows if str(lot.get("item_id") or "") == str(item.get("item_id") or "")
            ]
            item["active_asking_value"] = round(sum(
                float(lot["price"]) for lot in active_item_lots
                if is_number(lot.get("price")) and math.isfinite(float(lot["price"])) and float(lot["price"]) >= 0
            ), 2)
            item["active_priced_lots"] = sum(
                1 for lot in active_item_lots
                if is_number(lot.get("price")) and math.isfinite(float(lot["price"])) and float(lot["price"]) >= 0
            )
            item["active_unpriced_lots"] = item["active_lots"] - item["active_priced_lots"]
            item["active_sales_commission"] = (
                sum(math.floor(float(lot["price"]) * commission_percent / 100)
                    for lot in active_item_lots
                    if is_number(lot.get("price")) and math.isfinite(float(lot["price"])) and float(lot["price"]) >= 0)
                if commission_percent is not None else None
            )
            item["active_net_asking_value"] = (
                item["active_asking_value"] - item["active_sales_commission"]
                if item["active_sales_commission"] is not None else None
            )
            active_price_pairs = [
                (float(lot["price"]), max(1, int(lot.get("quantity") or 0)))
                for lot in active_item_lots
                if is_number(lot.get("price")) and math.isfinite(float(lot["price"])) and float(lot["price"]) >= 0
            ]
            item["active_average_unit_price"] = (
                round(sum(price for price, _ in active_price_pairs) / sum(quantity for _, quantity in active_price_pairs), 2)
                if active_price_pairs else None
            )
            item["active_min_unit_price"] = (
                round(min(price / quantity for price, quantity in active_price_pairs), 2)
                if active_price_pairs else None
            )
            item["active_max_unit_price"] = (
                round(max(price / quantity for price, quantity in active_price_pairs), 2)
                if active_price_pairs else None
            )
            trade_items.append(item)
        return {
            "available": bool(lots or history),
            "stats": {
                "active_lots": active_count,
                "known_lots": len(lots),
                "lot_observations": len(history),
                "disappeared_lots": int(disappeared["disappeared_lots"] or 0),
                "priced_disappeared_lots": int(disappeared["priced_disappeared_lots"] or 0),
                "estimated_gross_revenue": estimated_gross_revenue,
                "sales_commission_percent": commission_percent,
                "estimated_sales_commission": estimated_sales_commission,
                "estimated_net_revenue": estimated_net_revenue,
                "active_quantity": active_quantity,
                "active_priced_lots": active_priced_lots,
                "active_unpriced_lots": len(active_rows) - active_priced_lots,
                "active_asking_value": round(active_asking_value, 2),
                "active_sales_commission": (
                    active_sales_commission if commission_percent is not None else None
                ),
                "active_net_asking_value": (
                    round(active_asking_value - active_sales_commission, 2)
                    if commission_percent is not None else None
                ),
                "active_average_unit_price": (
                    round(active_asking_value / active_priced_quantity, 2)
                    if active_priced_quantity else None
                ),
                "active_min_unit_price": round(min(active_unit_prices), 2) if active_unit_prices else None,
                "active_max_unit_price": round(max(active_unit_prices), 2) if active_unit_prices else None,
            },
            "lots": lots,
            "history": history,
            "trade_items": trade_items,
        }

    @measured_view("normalized_view")
    async def normalized_view(self, limit: int = 30) -> dict[str, Any]:
        db = self.db.db
        with self.step("counts"):
            counts = {
                "catalog_items": int(db.execute("SELECT COUNT(*) FROM auction_catalog_items").fetchone()[0]),
                "known_lots": int(db.execute("SELECT COUNT(*) FROM auction_lots_current").fetchone()[0]),
                "active_lots": int(db.execute("SELECT COUNT(*) FROM auction_lots_current WHERE active=1").fetchone()[0]),
                "sellers": int(db.execute("SELECT COUNT(DISTINCT seller_login) FROM auction_lots_current WHERE seller_login IS NOT NULL").fetchone()[0]),
                "price_points": int(db.execute("SELECT COUNT(*) FROM auction_price_points").fetchone()[0]),
                "market_samples": int(db.execute(
                    "SELECT COUNT(*) FROM auction_item_enhancement_samples WHERE active_lots>0 AND average_price>0"
                ).fetchone()[0]),
                "market_snapshots": int(db.execute(
                    "SELECT COUNT(*) FROM auction_market_samples"
                ).fetchone()[0]),
            }
        window_start = (
            datetime.fromisoformat(utc_now()) - timedelta(days=self.PRICE_MOVEMENT_WINDOW_DAYS)
        ).isoformat(timespec="milliseconds")
        with self.step("price_movers_sql"):
            movement_rows = db.execute(
                """WITH latest_position AS (
                       SELECT item_id,enhancement_key,active_lots,
                              ROW_NUMBER() OVER (
                                  PARTITION BY item_id,enhancement_key
                                  ORDER BY observed_at DESC,id DESC
                              ) AS latest_rank
                       FROM auction_item_enhancement_samples
                   ),
                   valid_samples AS (
                       SELECT s.id,s.item_id,s.enhancement_key,s.enhancement,s.average_price,
                              s.min_price,s.max_price,s.active_lots,s.observed_at,
                              COALESCE(NULLIF(c.name,''),s.item_id) AS item_name,c.slot,c.rarity
                       FROM auction_item_enhancement_samples s
                       INNER JOIN latest_position current_position
                         ON current_position.item_id=s.item_id
                        AND current_position.enhancement_key=s.enhancement_key
                        AND current_position.latest_rank=1
                        AND current_position.active_lots>0
                       LEFT JOIN auction_catalog_items c ON c.item_id=s.item_id
                       WHERE s.active_lots>0 AND s.average_price>0
                   ),
                   history_stats AS (
                       SELECT item_id,enhancement_key,COUNT(*) AS point_count
                       FROM valid_samples
                       GROUP BY item_id,enhancement_key
                   ),
                   start_candidates AS (
                       -- Samples are written only when the state changes, so the price at the
                       -- window start is the latest sample at or before it. Only when the position
                       -- appeared later does the earliest in-window sample become the baseline.
                       SELECT id,item_id,enhancement_key,
                              ROW_NUMBER() OVER (
                                  PARTITION BY item_id,enhancement_key
                                  ORDER BY CASE WHEN julianday(observed_at)<=julianday(?) THEN 0 ELSE 1 END,
                                           CASE WHEN julianday(observed_at)<=julianday(?)
                                                THEN -julianday(observed_at) ELSE julianday(observed_at) END,
                                           id ASC
                              ) AS start_rank
                       FROM valid_samples
                   ),
                   latest_candidates AS (
                       SELECT id,item_id,enhancement_key,
                              ROW_NUMBER() OVER (
                                  PARTITION BY item_id,enhancement_key
                                  ORDER BY julianday(observed_at) DESC,id DESC
                              ) AS latest_rank
                       FROM valid_samples
                   ),
                   selected AS (
                       SELECT s.id,s.item_id,s.enhancement_key,s.enhancement,s.average_price,
                              s.min_price,s.max_price,s.active_lots,s.observed_at,
                              s.item_name,s.slot,s.rarity,h.point_count,'first' AS edge
                       FROM start_candidates b
                       INNER JOIN valid_samples s ON s.id=b.id
                       INNER JOIN history_stats h
                         ON h.item_id=s.item_id AND h.enhancement_key=s.enhancement_key
                       WHERE b.start_rank=1 AND h.point_count>=?
                       UNION ALL
                       SELECT s.id,s.item_id,s.enhancement_key,s.enhancement,s.average_price,
                              s.min_price,s.max_price,s.active_lots,s.observed_at,
                              s.item_name,s.slot,s.rarity,h.point_count,'last' AS edge
                       FROM latest_candidates l
                       INNER JOIN valid_samples s ON s.id=l.id
                       INNER JOIN history_stats h
                         ON h.item_id=s.item_id AND h.enhancement_key=s.enhancement_key
                       WHERE l.latest_rank=1 AND h.point_count>=?
                   )
                   SELECT id,item_id,enhancement_key,enhancement,average_price,min_price,max_price,
                          active_lots,observed_at,item_name,slot,rarity,point_count,edge
                   FROM selected
                   ORDER BY item_id,enhancement_key,observed_at,id,edge""",
                (
                    window_start,
                    window_start,
                    self.PRICE_MOVEMENT_MIN_POINTS,
                    self.PRICE_MOVEMENT_MIN_POINTS,
                ),
            ).fetchall()
        with self.step("price_movers_build"):
            price_movers = self._build_price_movement_rankings(
                movement_rows, self.PRICE_MOVEMENT_MIN_POINTS, self.PRICE_MOVEMENT_LIMIT
            )
        with self.step("lists"):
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
        commission_percent = self._commission_percent(
            config.get("com_value") if config else None
        )
        with self.step("theoretical_revenue"):
            theoretical_revenue = self._build_theoretical_revenue_ranking(commission_percent)
        for item in items:
            try: item["stats"] = json.loads(item.pop("stats_json"))
            except (ValueError, TypeError): item["stats"] = None
        with self.step("market_analytics"):
            market_analytics = self._market_analytics(2000)
        return {"kind": "auction", "counts": counts, "config": config, "items": items,
                "lots": lots, "price_points": price_points, "price_movers": price_movers,
                "theoretical_revenue": theoretical_revenue,
                "market_analytics": market_analytics,
                "reference_values": reference_values}


MODULE_CLASS = AuctionModule
