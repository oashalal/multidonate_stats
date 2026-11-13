"""Tests for auction price movement rankings and profile consistency."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.auction.module import AuctionModule


class AuctionPriceMovementRankingTests(unittest.TestCase):
    @staticmethod
    def pair(
        item_id: str,
        enhancement: int | None,
        first_price: float,
        last_price: float,
        point_count: int = 3,
    ) -> list[dict]:
        key = "unknown" if enhancement is None else str(enhancement)
        shared = {
            "item_id": item_id,
            "item_name": item_id.title(),
            "slot": "weapon",
            "rarity": "common",
            "enhancement": enhancement,
            "enhancement_key": key,
            "point_count": point_count,
            "min_price": last_price,
            "max_price": last_price,
            "active_lots": 1,
        }
        return [
            {**shared, "edge": "first", "average_price": first_price, "observed_at": "2026-01-01T00:00:00+00:00"},
            {**shared, "edge": "last", "average_price": last_price, "observed_at": "2026-01-03T00:00:00+00:00"},
        ]

    def test_same_item_is_ranked_separately_for_each_enhancement(self):
        rows = (
            self.pair("sword", 0, 100, 80)
            + self.pair("sword", 5, 100, 160, point_count=4)
            + self.pair("wand", None, 50, 75)
        )
        result = AuctionModule._build_price_movement_rankings(rows)
        self.assertEqual(
            [(row["item_id"], row["enhancement"]) for row in result["increased"]],
            [("sword", 5), ("wand", None)],
        )
        self.assertEqual(
            [(row["item_id"], row["enhancement"]) for row in result["decreased"]],
            [("sword", 0)],
        )
        self.assertEqual(result["increased"][0]["change_percent"], 60.0)
        self.assertEqual(result["decreased"][0]["change_absolute"], -20.0)

    def test_requires_minimum_point_count_and_a_real_price_change(self):
        rows = (
            self.pair("too_few", 0, 100, 200, point_count=2)
            + self.pair("unchanged", 0, 100, 100)
        )
        result = AuctionModule._build_price_movement_rankings(rows)
        self.assertEqual(result["increased"], [])
        self.assertEqual(result["decreased"], [])
        self.assertEqual(result["minimum_points"], 3)

    def test_returns_five_largest_percentage_changes_in_each_direction(self):
        rows = []
        for percent in (10, 20, 30, 40, 50, 60):
            rows.extend(self.pair(f"up_{percent}", 0, 100, 100 + percent))
            rows.extend(self.pair(f"down_{percent}", 0, 100, 100 - percent))
        result = AuctionModule._build_price_movement_rankings(rows)
        self.assertEqual(len(result["increased"]), 5)
        self.assertEqual(len(result["decreased"]), 5)
        self.assertEqual(result["increased"][0]["item_id"], "up_60")
        self.assertNotIn("up_10", [row["item_id"] for row in result["increased"]])
        self.assertEqual(result["decreased"][0]["item_id"], "down_60")
        self.assertNotIn("down_10", [row["item_id"] for row in result["decreased"]])

    def test_movers_use_state_at_start_of_seven_day_window(self):
        async def run():
            temp = tempfile.TemporaryDirectory()
            root = Path(temp.name)
            core = CoreDatabase(root / "core.sqlite3")
            await core.open()
            auction = AuctionModule(ModuleContext(
                api=None, core_db=core, data_dir=root / "modules",
            ))
            await auction.initialize()
            try:
                db = auction.db.db
                historical_points = [
                    ("2026-11-03T12:00:00.000+00:00", 50.0),
                    ("2026-11-06T12:02:00.000+00:00", 100.0),
                    ("2026-11-07T12:00:00.000+00:00", 120.0),
                ]
                for index, (observed_at, price) in enumerate(historical_points):
                    db.execute(
                        """INSERT INTO auction_item_enhancement_samples
                           (item_id,enhancement_key,enhancement,sample_hash,active_lots,total_quantity,
                            average_price,min_price,max_price,observed_at,last_seen_at,seen_count)
                           VALUES('sword','0',0,?,1,1,?,?,?, ?, ?,1)""",
                        (f"seed-{index}", price, price, price, observed_at, observed_at),
                    )

                fixed_now = "2026-11-13T12:00:00.000+00:00"
                with patch("app.modules.auction.module.utc_now", return_value=fixed_now):
                    await auction._ingest_auction({
                        "lots": [
                            {"id": "current", "i": "sword", "n": 1, "p": 150, "en": 0},
                        ],
                    })
                    view = await auction.normalized_view()

                mover = next(row for row in view["price_movers"]["increased"])
                profile = await auction.item_profile("sword", enhancement_key="0")
                # The 50.0 sample (11-03) is the latest one at or before the window start
                # (11-06T12:00), so it is the price the position had when the window opened.
                self.assertEqual(mover["first_price"], 50.0)
                self.assertEqual(mover["last_price"], 150.0)
                self.assertEqual(
                    mover["first_observed_at"],
                    "2026-11-03T12:00:00.000+00:00",
                )
                self.assertEqual(mover["point_count"], 4)
                self.assertEqual(profile["history_point_count"], mover["point_count"])
            finally:
                await auction.close()
                await core.close()
                temp.cleanup()

        asyncio.run(run())

    def test_movers_and_clicked_enhancement_profile_share_points_and_prices(self):
        async def run():
            temp = tempfile.TemporaryDirectory()
            root = Path(temp.name)
            core = CoreDatabase(root / "core.sqlite3")
            await core.open()
            auction = AuctionModule(ModuleContext(
                api=None, core_db=core, data_dir=root / "modules",
            ))
            await auction.initialize()
            try:
                snapshots = [(100, 200), (90, 220), (80, 240)]
                for plain_price, enhanced_price in snapshots:
                    await auction._ingest_auction({
                        "lots": [
                            {"id": "plain", "i": "sword", "n": 2, "p": plain_price, "en": 0},
                            {"id": "enhanced", "i": "sword", "n": 2, "p": enhanced_price, "en": 5},
                        ],
                    })

                view = await auction.normalized_view()
                decreased = next(row for row in view["price_movers"]["decreased"] if row["enhancement"] == 0)
                increased = next(row for row in view["price_movers"]["increased"] if row["enhancement"] == 5)
                plain_profile = await auction.item_profile("sword", enhancement_key="0")
                enhanced_profile = await auction.item_profile("sword", enhancement_key="5")

                self.assertEqual(decreased["point_count"], 3)
                self.assertEqual(plain_profile["history_point_count"], decreased["point_count"])
                self.assertEqual(len(plain_profile["history"]), decreased["point_count"])
                self.assertEqual(decreased["min_price"], plain_profile["current"]["min_price"])
                self.assertEqual(decreased["max_price"], plain_profile["current"]["max_price"])
                self.assertEqual((decreased["min_price"], decreased["max_price"]), (40, 40))

                self.assertEqual(increased["point_count"], 3)
                self.assertEqual(enhanced_profile["history_point_count"], increased["point_count"])
                self.assertEqual(len(enhanced_profile["history"]), increased["point_count"])
                self.assertEqual(increased["min_price"], enhanced_profile["current"]["min_price"])
                self.assertEqual(increased["max_price"], enhanced_profile["current"]["max_price"])
                self.assertEqual((increased["min_price"], increased["max_price"]), (120, 120))
            finally:
                await auction.close()
                await core.close()
                temp.cleanup()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
