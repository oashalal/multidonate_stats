from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from app.core.database import ModuleDatabase
from app.core.performance import CollectorPerformanceMetrics


class CollectorPerformanceMetricsTests(unittest.TestCase):
    def test_cycle_metrics_split_http_parse_db_and_processing_time(self):
        metrics = CollectorPerformanceMetrics(cycle_history=5)
        token = metrics.begin_cycle("auction")

        metrics.record("http_ms", 12.5)
        metrics.record("parse_ms", 2.0)
        metrics.record("db_ms", 4.5)
        sample = metrics.finish_cycle("auction", 30.0, status="ok")
        metrics.end_context(token)

        self.assertEqual(sample["http_ms"], 12.5)
        self.assertEqual(sample["parse_ms"], 2.0)
        self.assertEqual(sample["db_ms"], 4.5)
        self.assertEqual(sample["processing_ms"], 11.0)
        self.assertEqual(sample["total_ms"], 30.0)

        snapshot = metrics.snapshot()
        auction = snapshot["modules"]["auction"]
        self.assertEqual(auction["cycles_total"], 1)
        self.assertEqual(auction["last"]["status"], "ok")
        self.assertEqual(auction["phases"]["total_ms"]["p95_ms"], 30.0)

    def test_metrics_are_bounded_and_keep_recent_cycles(self):
        metrics = CollectorPerformanceMetrics(cycle_history=2)
        for duration in (10, 20, 30):
            token = metrics.begin_cycle("city")
            metrics.finish_cycle("city", duration)
            metrics.end_context(token)

        city = metrics.snapshot()["modules"]["city"]
        self.assertEqual(city["cycles_total"], 3)
        self.assertEqual(city["window_samples"], 2)
        self.assertEqual(city["last"]["total_ms"], 30.0)
        self.assertEqual(city["phases"]["total_ms"]["avg_ms"], 25.0)

    def test_event_loop_lag_reports_percentiles_and_threshold_counts(self):
        metrics = CollectorPerformanceMetrics()
        for value in (5, 60, 150):
            metrics.record_event_loop_lag(value)

        lag = metrics.snapshot()["event_loop"]
        self.assertEqual(lag["avg_ms"], round((5 + 60 + 150) / 3, 2))
        self.assertEqual(lag["p50_ms"], 60.0)
        self.assertEqual(lag["p95_ms"], 150.0)
        self.assertEqual(lag["max_ms"], 150.0)
        self.assertEqual(lag["over_50_ms"], 2)
        self.assertEqual(lag["over_100_ms"], 1)

    def test_event_loop_monitor_starts_sampling_and_can_be_cancelled(self):
        metrics = CollectorPerformanceMetrics(lag_interval=0.05)

        async def run_monitor():
            task = asyncio.create_task(metrics.monitor_event_loop())
            await asyncio.sleep(0.18)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(run_monitor())
        self.assertGreaterEqual(metrics.snapshot()["event_loop"]["samples_total"], 2)

    def test_sqlite_execute_fetch_and_commit_are_measured_inside_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            metrics = CollectorPerformanceMetrics()
            database = ModuleDatabase("timed", Path(directory), performance_metrics=metrics)
            asyncio.run(database.open())
            database.db.create_function("slow_value", 0, lambda: (time.sleep(0.025), 1)[1])

            token = metrics.begin_cycle("timed")
            started = time.perf_counter()
            row = database.db.execute("SELECT slow_value() AS result").fetchone()
            database.db.commit()
            duration = (time.perf_counter() - started) * 1000
            sample = metrics.finish_cycle("timed", duration)
            metrics.end_context(token)

            self.assertEqual(row["result"], 1)
            self.assertGreaterEqual(sample["db_ms"], 20.0)
            self.assertGreaterEqual(sample["total_ms"], sample["db_ms"])
            asyncio.run(database.close())


if __name__ == "__main__":
    unittest.main()
