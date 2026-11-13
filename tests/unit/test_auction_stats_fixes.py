"""Regression tests for auction statistics edge cases."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.auction.module import AuctionModule


def lot(lot_id, price, quantity=1, enhancement=0, seller="alice"):
    return {"id": lot_id, "i": "sword", "n": quantity, "p": price, "en": enhancement, "s": seller}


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


def stamp(days_ago: float) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return moment.isoformat(timespec="milliseconds")


class AuctionStatsFixTests(unittest.TestCase):
    def test_window_baseline_is_state_at_window_start(self):
        async def scenario(auction):
            for price in (100, 120, 300):
                await auction._ingest_auction({"lots": [lot("a", price)]})
            db = auction.db.db
            ids = [r[0] for r in db.execute(
                "SELECT id FROM auction_item_enhancement_samples ORDER BY id")]
            for sample_id, days in zip(ids, (30, 20)):
                db.execute("UPDATE auction_item_enhancement_samples SET observed_at=? WHERE id=?",
                           (stamp(days), sample_id))
            db.commit()
            return await auction.normalized_view()

        view = run_with_module(scenario)
        # 120 was the price when the 7-day window opened; the jump to 300 happened inside it.
        rows = view["price_movers"]["increased"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["first_price"], 120)
        self.assertEqual(rows[0]["last_price"], 300)
        self.assertEqual(rows[0]["change_percent"], 150.0)

    def test_baseline_falls_back_to_first_in_window_sample(self):
        async def scenario(auction):
            for price in (100, 150, 200):
                await auction._ingest_auction({"lots": [lot("a", price)]})
            return await auction.normalized_view()

        rows = run_with_module(scenario)["price_movers"]["increased"]
        self.assertEqual((rows[0]["first_price"], rows[0]["last_price"]), (100, 200))

    def test_single_empty_response_keeps_lots_active(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("a", 100), lot("b", 200)]})
            await auction._ingest_auction({"lots": []})
            after_one = (await auction.player_profile("alice"))["stats"]
            samples_after_one = auction.db.db.execute(
                "SELECT COUNT(*) FROM auction_item_enhancement_samples").fetchone()[0]
            await auction._ingest_auction({"lots": []})
            after_two = (await auction.player_profile("alice"))["stats"]
            return after_one, samples_after_one, after_two

        after_one, samples_after_one, after_two = run_with_module(scenario)
        self.assertEqual((after_one["active_lots"], after_one["disappeared_lots"]), (2, 0))
        self.assertEqual(after_one["estimated_gross_revenue"], 0)
        self.assertEqual(samples_after_one, 1)
        self.assertEqual((after_two["active_lots"], after_two["disappeared_lots"]), (0, 2))

    def test_non_empty_response_resets_empty_streak(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("a", 100)]})
            await auction._ingest_auction({"lots": []})
            await auction._ingest_auction({"lots": [lot("a", 100)]})
            await auction._ingest_auction({"lots": []})
            return (await auction.player_profile("alice"))["stats"]

        stats = run_with_module(scenario)
        self.assertEqual(stats["active_lots"], 1)

    def test_zero_quantity_counts_as_one_everywhere(self):
        async def scenario(auction):
            await auction._ingest_auction({"lots": [lot("a", 100, quantity=0), lot("b", 100, quantity=2)]})
            profile = await auction.item_profile("sword")
            search = await auction.search_items("sword")
            return profile["current"], search["items"][0]["enhancement_prices"][0]

        current, by_enh = run_with_module(scenario)
        self.assertEqual(current["total_quantity"], 3)
        self.assertEqual(by_enh["total_quantity"], 3)
        self.assertAlmostEqual(current["average_price"], 200 / 3, places=2)


if __name__ == "__main__":
    unittest.main()
