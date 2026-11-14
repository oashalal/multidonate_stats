"""Debug phase metrics of the auction collector cycle and site reads."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.core.performance import CollectorPerformanceMetrics
from app.modules.auction.module import AuctionModule

EXPECTED_CYCLE_STEPS = {
    "payload_filter", "snapshot_db", "snapshot_players", "catalog", "config",
    "lots_prepare", "lots_deactivate", "lots_upsert", "players", "item_samples",
    "enhancement_samples", "cohort_samples", "market_sample", "price_points",
    "reference_values", "commit",
}


class FakeApi:
    """Mock transport: never touches the real game server."""

    def __init__(self, payload):
        self.payload = payload
        self.paths: list[str] = []

    async def get_json(self, path):
        self.paths.append(path)
        return self.payload


def payload():
    return {
        "ok": True,
        "items": {"sword": {"name": "Sword", "slot": "weapon", "rarity": "rare"}},
        "lots": [
            {"id": "l1", "s": "alice", "sn": "Alice", "i": "sword", "n": 1, "p": 100, "en": 0},
            {"id": "l2", "s": "bob", "sn": "Bob", "i": "sword", "n": 2, "p": 300, "en": 1},
        ],
        "hist": {"sword": [[100, 0, 0, 1_700_000_000_000]]},
        "vals": {"sword": 50},
        "cfg": {"on": True, "com": 5},
    }


def run_with_metrics(scenario):
    async def runner():
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            metrics = CollectorPerformanceMetrics()
            core = CoreDatabase(root / "core.sqlite3", performance_metrics=metrics)
            await core.open()
            api = FakeApi(payload())
            module = AuctionModule(ModuleContext(
                api=api, core_db=core, data_dir=root / "modules", performance_metrics=metrics))
            await module.initialize()
            try:
                return await scenario(module, metrics)
            finally:
                await module.close()
                await core.close()

    return asyncio.run(runner())


class AuctionCollectorStepTests(unittest.TestCase):
    def test_collect_cycle_reports_every_step_with_sqlite_share(self):
        async def scenario(module, metrics):
            token = metrics.begin_cycle("auction")
            await module.collect_once()
            sample = metrics.finish_cycle("auction", 1000.0)
            metrics.end_context(token)
            return sample

        sample = run_with_metrics(scenario)
        self.assertEqual(set(sample["steps"]), EXPECTED_CYCLE_STEPS)
        for name, step in sample["steps"].items():
            self.assertGreaterEqual(step["total_ms"], 0.0, name)
            self.assertLessEqual(step["db_ms"], step["total_ms"] + 1.0, name)
        # Steps that only write to SQLite must be seen by the SQLite timer.
        self.assertGreater(sample["steps"]["lots_upsert"]["db_ms"], 0.0)
        self.assertGreater(sample["steps"]["commit"]["db_ms"], 0.0)
        # A step never exceeds the module's total SQLite time, which includes the core database.
        self.assertGreaterEqual(sample["db_ms"], sample["steps"]["snapshot_players"]["db_ms"])

    def test_cycle_still_stores_the_same_data_with_metrics_enabled(self):
        async def scenario(module, metrics):
            token = metrics.begin_cycle("auction")
            await module.collect_once()
            metrics.finish_cycle("auction", 1.0)
            metrics.end_context(token)
            db = module.db.db
            return (
                db.execute("SELECT COUNT(*) FROM auction_lots_current WHERE active=1").fetchone()[0],
                db.execute("SELECT COUNT(*) FROM auction_catalog_items").fetchone()[0],
                db.execute("SELECT COUNT(*) FROM auction_price_points").fetchone()[0],
                db.execute("SELECT value_numeric FROM auction_reference_values").fetchone()[0],
                db.execute("SELECT com_value FROM auction_config").fetchone()[0],
            )

        self.assertEqual(run_with_metrics(scenario), (2, 1, 1, 50.0, 5))

    def test_site_reads_are_measured_as_views_with_substeps(self):
        async def scenario(module, metrics):
            token = metrics.begin_cycle("auction")
            await module.collect_once()
            metrics.finish_cycle("auction", 1.0)
            metrics.end_context(token)

            await module.normalized_view(20)
            await module.search_items("sw", 10)
            await module.item_profile("sword", 100)
            return metrics.snapshot()

        snapshot = run_with_metrics(scenario)
        for name in ("normalized_view", "search_items", "item_profile"):
            view = snapshot["modules"][f"auction:{name}"]
            self.assertEqual(view["last"]["kind"], "view")
            self.assertEqual(view["last"]["status"], "ok")
            self.assertGreater(view["last"]["db_ms"], 0.0)
        normalized_steps = set(snapshot["modules"]["auction:normalized_view"]["steps"])
        self.assertTrue(
            {"counts", "price_movers_sql", "price_movers_build", "lists",
             "theoretical_revenue", "market_analytics"} <= normalized_steps
        )
        # Reads must not displace collector cycles from the list of recent cycles.
        self.assertEqual({item["module"] for item in snapshot["recent_cycles"]}, {"auction"})

    def test_module_works_unchanged_without_metrics(self):
        async def runner():
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                core = CoreDatabase(root / "core.sqlite3")
                await core.open()
                module = AuctionModule(ModuleContext(
                    api=FakeApi(payload()), core_db=core, data_dir=root / "modules"))
                await module.initialize()
                try:
                    await module.collect_once()
                    view = await module.normalized_view(5)
                    found = await module.search_items("sword", 5)
                    return view["counts"]["active_lots"], found["total"]
                finally:
                    await module.close()
                    await core.close()

        self.assertEqual(asyncio.run(runner()), (2, 1))


if __name__ == "__main__":
    unittest.main()
