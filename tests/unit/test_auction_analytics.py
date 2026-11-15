"""Tests for market-wide auction analytics and backwards-compatible storage."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.auction.module import AuctionModule


def lot(lot_id: str, item_id: str, price: int, quantity: int = 1, seller: str = "alice"):
    return {
        "id": lot_id,
        "i": item_id,
        "n": quantity,
        "p": price,
        "en": 0,
        "s": seller,
    }


def run_with_module(coro_factory):
    async def runner():
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        core = CoreDatabase(root / "core.sqlite3")
        await core.open()
        auction = AuctionModule(ModuleContext(api=None, core_db=core, data_dir=root / "modules"))
        await auction.initialize()
        try:
            return await coro_factory(auction)
        finally:
            await auction.close()
            await core.close()
            temp.cleanup()
    return asyncio.run(runner())


class AuctionAnalyticsTests(unittest.TestCase):
    def test_market_snapshot_calculates_weighted_mean_median_and_distribution(self):
        async def scenario(auction):
            await auction._ingest_auction({
                "items": {
                    "sword": {"name": "Меч", "slot": "weapon", "rarity": "rare"},
                },
                "lots": [
                    lot("s1", "sword", 200, quantity=2, seller="alice"),
                    lot("s2", "sword", 90, quantity=1, seller="bob"),
                ],
            })
            analytics = auction._market_analytics()
            return analytics

        analytics = run_with_module(scenario)
        current = analytics["current"]
        self.assertEqual(current["active_lots"], 2)
        self.assertEqual(current["total_quantity"], 3)
        self.assertEqual(current["priced_lots"], 2)
        self.assertEqual(current["gross_asking_value"], 290)
        self.assertEqual(current["active_sellers"], 2)
        self.assertEqual(current["active_items"], 1)
        self.assertEqual(current["average_unit_price"], 96.67)
        self.assertEqual(current["median_unit_price"], 95)
        self.assertEqual(analytics["slots"][0]["key"], "weapon")
        self.assertEqual(analytics["slots"][0]["active_lots"], 2)
        self.assertEqual(analytics["top_items"][0]["item_id"], "sword")
        self.assertEqual(analytics["history_point_count"], 1)
        self.assertEqual(analytics["history"][0]["active_lots"], 2)

    def test_unchanged_market_updates_seen_count_without_flooding_history(self):
        async def scenario(auction):
            payload = {"lots": [lot("s1", "sword", 200, quantity=2)]}
            await auction._ingest_auction(payload)
            await auction._ingest_auction(payload)
            row = auction.db.db.execute(
                "SELECT seen_count FROM auction_market_samples ORDER BY id DESC LIMIT 1"
            ).fetchone()
            count = auction.db.db.execute(
                "SELECT COUNT(*) FROM auction_market_samples"
            ).fetchone()[0]
            return row["seen_count"], count

        seen_count, sample_count = run_with_module(scenario)
        self.assertEqual(seen_count, 2)
        self.assertEqual(sample_count, 1)

    def test_only_first_appearance_of_a_lot_records_auction_activity(self):
        async def scenario(auction):
            core = auction.ctx.core_db
            self.assertEqual(
                auction.player_logins({"lots": [lot("stable", "sword", 100)]}),
                set(),
            )
            await auction.save_snapshot(
                "/api/auction", {"lots": [lot("stable", "sword", 100)]}
            )
            await auction._ingest_auction({"lots": [lot("stable", "sword", 100)]})
            await auction._ingest_auction({"lots": [lot("stable", "sword", 100)]})
            # Updating the price of an existing lot is not a new listing.
            await auction._ingest_auction({"lots": [lot("stable", "sword", 125)]})
            # A genuinely new lot ID records one event for its seller.
            await auction._ingest_auction({
                "lots": [
                    lot("stable", "sword", 125),
                    lot("new", "shield", 250, seller="bob"),
                ],
            })
            rows = core.db.execute(
                "SELECT login,kind,seen_count FROM player_activity "
                "WHERE source='auction' ORDER BY login"
            ).fetchall()
            return [(row["login"], row["kind"], row["seen_count"]) for row in rows]

        rows = run_with_module(scenario)
        self.assertEqual(rows, [
            ("alice", "interaction", 1),
            ("bob", "interaction", 1),
        ])

    def test_returning_to_a_previous_market_state_creates_a_new_point(self):
        async def scenario(auction):
            state_a = {"lots": [lot("a", "sword", 100)]}
            state_b = {"lots": [lot("b", "sword", 200)]}
            await auction._ingest_auction(state_a)
            await auction._ingest_auction(state_b)
            await auction._ingest_auction(state_a)
            return auction.db.db.execute(
                "SELECT active_lots,gross_asking_value FROM auction_market_samples ORDER BY id"
            ).fetchall()

        rows = run_with_module(scenario)
        self.assertEqual(
            [(row["active_lots"], row["gross_asking_value"]) for row in rows],
            [(1, 100), (1, 200), (1, 100)],
        )

    def test_item_search_sorts_and_pages_without_changing_total(self):
        async def scenario(auction):
            await auction._ingest_auction({
                "items": {
                    "z_item": {"name": "Щит", "slot": "shield"},
                    "a_item": {"name": "Арбалет", "slot": "weapon"},
                    "m_item": {"name": "Меч", "slot": "weapon"},
                },
                "lots": [
                    lot("z", "z_item", 100),
                    lot("a", "a_item", 200),
                    lot("m", "m_item", 300),
                ],
            })
            page = await auction.search_items("", limit=1, sort="name", offset=1)
            return page

        page = run_with_module(scenario)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(page["sort"], "name")
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["items"][0]["item_id"], "m_item")


    def test_item_cohort_history_excludes_old_listings_for_short_periods(self):
        async def scenario(auction):
            await auction._ingest_auction({
                "items": {"sword": {"name": "Меч", "slot": "weapon"}},
                "lots": [
                    lot("old", "sword", 100, quantity=1, seller="alice"),
                    lot("new", "sword", 100, quantity=2, seller="bob"),
                ],
            })
            now = datetime.now(timezone.utc)
            old_seen = (now - timedelta(days=2)).isoformat(timespec="milliseconds")
            auction.db.db.execute(
                "UPDATE auction_lots_current SET first_seen_at=? WHERE lot_id='old'",
                (old_seen,),
            )
            observed = now.isoformat(timespec="milliseconds")
            auction._record_item_listing_cohort_samples(observed)
            auction.db.db.commit()
            return await auction.item_profile("sword")

        profile = run_with_module(scenario)
        day = profile["cohort_history"]["day"][-1]
        hour = profile["cohort_history"]["hour"][-1]
        week = profile["cohort_history"]["week"][-1]
        self.assertEqual(day["active_lots"], 1)
        self.assertEqual(day["total_quantity"], 2)
        self.assertEqual(day["average_price"], 50)
        self.assertEqual(hour["active_lots"], 1)
        self.assertEqual(week["active_lots"], 2)
        self.assertEqual(week["total_quantity"], 3)

    def test_cohort_history_records_zero_when_new_listing_ages_out(self):
        async def scenario(auction):
            await auction._ingest_auction({
                "lots": [lot("old", "sword", 100, quantity=1)],
            })
            now = datetime.now(timezone.utc)
            old_seen = (now - timedelta(hours=2)).isoformat(timespec="milliseconds")
            auction.db.db.execute(
                "UPDATE auction_lots_current SET first_seen_at=? WHERE lot_id='old'",
                (old_seen,),
            )
            observed = now.isoformat(timespec="milliseconds")
            auction._record_item_listing_cohort_samples(observed)
            auction.db.db.commit()
            profile = await auction.item_profile("sword")
            return profile["cohort_history"]["hour"][-1]

        point = run_with_module(scenario)
        self.assertEqual(point["active_lots"], 0)
        self.assertEqual(point["total_quantity"], 0)
        self.assertIsNone(point["average_price"])

    def test_profile_exposes_current_asking_value_after_per_lot_commission(self):
        async def scenario(auction):
            await auction._ingest_auction({
                "cfg": {"com": 10},
                "lots": [
                    lot("active", "sword", 120, quantity=2),
                    lot("disappeared", "sword", 99, quantity=1),
                ],
            })
            await auction._ingest_auction({
                "lots": [lot("active", "sword", 120, quantity=2)],
            })
            return await auction.player_profile("alice")

        profile = run_with_module(scenario)
        stats = profile["stats"]
        self.assertEqual(stats["active_lots"], 1)
        self.assertEqual(stats["active_quantity"], 2)
        self.assertEqual(stats["active_asking_value"], 120)
        self.assertEqual(stats["active_sales_commission"], 12)
        self.assertEqual(stats["active_net_asking_value"], 108)
        self.assertEqual(stats["active_average_unit_price"], 60)
        self.assertEqual(stats["disappeared_lots"], 1)
        self.assertEqual(profile["trade_items"][0]["active_asking_value"], 120)
        self.assertEqual(profile["trade_items"][0]["active_net_asking_value"], 108)

    def test_reinitialization_preserves_existing_auction_history_rows(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("s1", "sword", 100)]})
            before = {
                "lots": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_lots_current"
                ).fetchone()[0],
                "observations": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_lot_observations"
                ).fetchone()[0],
                "item_samples": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_item_samples"
                ).fetchone()[0],
                "market_samples": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_market_samples"
                ).fetchone()[0],
            }
            await auction.on_initialize()
            after = {
                "lots": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_lots_current"
                ).fetchone()[0],
                "observations": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_lot_observations"
                ).fetchone()[0],
                "item_samples": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_item_samples"
                ).fetchone()[0],
                "market_samples": auction.db.db.execute(
                    "SELECT COUNT(*) FROM auction_market_samples"
                ).fetchone()[0],
            }
            return before, after

        before, after = run_with_module(scenario)
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()


class AuctionWriteOptimisationTests(unittest.TestCase):
    def test_raw_payload_is_not_stored_and_old_snapshots_are_dropped(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("a", "sword", 100)]})
            auction.db.db.commit()
            return auction.db.db.execute(
                "SELECT COUNT(*) FROM snapshots WHERE endpoint='/api/auction'"
            ).fetchone()[0]

        self.assertEqual(run_with_module(scenario), 0)

    def test_cohort_cache_matches_database_and_heartbeat_updates_by_id(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("a", "sword", 100)]})
            now = datetime.now(timezone.utc)
            for offset in (0, 60, 120):
                auction._record_item_listing_cohort_samples(
                    (now + timedelta(seconds=offset)).isoformat(timespec="milliseconds")
                )
            auction.db.db.commit()
            rows = auction.db.db.execute(
                "SELECT window_key,seen_count FROM auction_item_listing_cohort_samples"
                " WHERE item_id='sword' AND enhancement_key='all'"
            ).fetchall()
            # A cold cache (process restart) must continue the same rows instead of duplicating.
            auction._cohort_latest.clear()
            auction._record_item_listing_cohort_samples(
                (now + timedelta(seconds=180)).isoformat(timespec="milliseconds")
            )
            auction.db.db.commit()
            after = auction.db.db.execute(
                "SELECT COUNT(*) FROM auction_item_listing_cohort_samples WHERE item_id='sword'"
            ).fetchone()[0]
            return [tuple(r) for r in rows], after

        rows, after = run_with_module(scenario)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(count == 4 for _window, count in rows))
        self.assertEqual(after, 6)  # 3 windows x (all, unknown) positions
