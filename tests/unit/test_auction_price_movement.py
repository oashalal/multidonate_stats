"""Tests for auction price movement rankings."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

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
        shared = {
            "item_id": item_id,
            "item_name": item_id.title(),
            "slot": "weapon",
            "rarity": "common",
            "enhancement": enhancement,
            "point_count": point_count,
        }
        return [
            {**shared, "edge": "first", "price": first_price, "observed_at_ms": 1_000},
            {**shared, "edge": "last", "price": last_price, "observed_at_ms": 3_000},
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
            + self.pair("zero_start", 0, 0, 100)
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

    def test_normalized_view_uses_history_and_separates_enhancement_levels(self):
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
                await auction._ingest_auction({
                    "items": {"sword": {"name": "Меч", "slot": "weapon", "rarity": "rare"}},
                    "hist": {
                        "sword": [
                            [100, 0, 0, 1_000],
                            [90, 0, 0, 2_000],
                            [80, 0, 0, 3_000],
                            [100, 5, 0, 1_000],
                            [150, 5, 0, 2_000],
                            [200, 5, 0, 3_000],
                        ],
                    },
                })
                view = await auction.normalized_view()
                self.assertEqual(
                    [(row["enhancement"], row["change_percent"]) for row in view["price_movers"]["increased"]],
                    [(5, 100.0)],
                )
                self.assertEqual(
                    [(row["enhancement"], row["change_percent"]) for row in view["price_movers"]["decreased"]],
                    [(0, -20.0)],
                )
                self.assertEqual(view["price_movers"]["increased"][0]["point_count"], 3)
            finally:
                await auction.close()
                await core.close()
                temp.cleanup()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
