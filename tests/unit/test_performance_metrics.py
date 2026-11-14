from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from app.core.database import ModuleDatabase
from app.core.performance import MAX_STEPS_PER_CYCLE, CollectorPerformanceMetrics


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


class CollectorStepMetricsTests(unittest.TestCase):
    def test_step_reports_total_time_and_sqlite_share(self):
        with tempfile.TemporaryDirectory() as directory:
            metrics = CollectorPerformanceMetrics()
            database = ModuleDatabase("timed", Path(directory), performance_metrics=metrics)
            asyncio.run(database.open())
            database.db.create_function("slow_value", 0, lambda: (time.sleep(0.03), 1)[1])

            token = metrics.begin_cycle("timed")
            with metrics.step("sql_part"):
                database.db.execute("SELECT slow_value()").fetchone()
            with metrics.step("python_part"):
                time.sleep(0.03)
            sample = metrics.finish_cycle("timed", 100.0)
            metrics.end_context(token)

            sql_part = sample["steps"]["sql_part"]
            python_part = sample["steps"]["python_part"]
            self.assertGreaterEqual(sql_part["total_ms"], 25.0)
            self.assertGreaterEqual(sql_part["db_ms"], 25.0)
            self.assertLessEqual(sql_part["db_ms"], sql_part["total_ms"])
            self.assertGreaterEqual(python_part["total_ms"], 25.0)
            self.assertEqual(python_part["db_ms"], 0.0)
            asyncio.run(database.close())

    def test_step_accumulates_calls_and_is_ignored_outside_a_cycle(self):
        metrics = CollectorPerformanceMetrics()
        with metrics.step("outside"):
            pass  # no active cycle: must not fail or record anything

        token = metrics.begin_cycle("auction")
        for _ in range(3):
            with metrics.step("loop"):
                pass
        sample = metrics.finish_cycle("auction", 10.0)
        metrics.end_context(token)

        self.assertEqual(sample["steps"]["loop"]["calls"], 3)
        self.assertNotIn("outside", sample["steps"])

    def test_step_is_recorded_even_when_the_step_raises(self):
        metrics = CollectorPerformanceMetrics()
        token = metrics.begin_cycle("auction")
        with self.assertRaises(ValueError):
            with metrics.step("broken"):
                raise ValueError("boom")
        sample = metrics.finish_cycle("auction", 5.0, status="error")
        metrics.end_context(token)
        self.assertEqual(sample["steps"]["broken"]["calls"], 1)

    def test_number_and_name_length_of_steps_are_bounded(self):
        metrics = CollectorPerformanceMetrics()
        token = metrics.begin_cycle("auction")
        for index in range(MAX_STEPS_PER_CYCLE + 10):
            with metrics.step(f"step-{index}"):
                pass
        with metrics.step("x" * 500):
            pass
        sample = metrics.finish_cycle("auction", 5.0)
        metrics.end_context(token)
        self.assertEqual(len(sample["steps"]), MAX_STEPS_PER_CYCLE)
        self.assertTrue(all(len(name) <= 48 for name in sample["steps"]))

    def test_snapshot_aggregates_steps_over_cycles_where_they_ran(self):
        metrics = CollectorPerformanceMetrics()
        for with_extra, total in ((True, 10.0), (True, 20.0), (False, 30.0)):
            token = metrics.begin_cycle("auction")
            with metrics.step("always"):
                pass
            if with_extra:
                with metrics.step("sometimes"):
                    pass
            metrics.finish_cycle("auction", total)
            metrics.end_context(token)

        steps = metrics.snapshot()["modules"]["auction"]["steps"]
        self.assertEqual(steps["always"]["cycles"], 3)
        self.assertEqual(steps["sometimes"]["cycles"], 2)
        self.assertIsNotNone(steps["always"]["last"])
        self.assertIsNone(steps["sometimes"]["last"])  # the latest cycle did not run this step
        self.assertIn("p95_ms", steps["always"]["total_ms"])
        self.assertIn("avg_ms", steps["always"]["db_ms"])

    def test_snapshot_steps_do_not_alias_internal_state(self):
        metrics = CollectorPerformanceMetrics()
        token = metrics.begin_cycle("auction")
        with metrics.step("one"):
            pass
        metrics.finish_cycle("auction", 5.0)
        metrics.end_context(token)

        first = metrics.snapshot()
        first["modules"]["auction"]["last"]["steps"]["one"]["calls"] = 999
        self.assertEqual(metrics.snapshot()["modules"]["auction"]["last"]["steps"]["one"]["calls"], 1)

    def test_measure_records_a_view_without_polluting_recent_collector_cycles(self):
        metrics = CollectorPerformanceMetrics()
        token = metrics.begin_cycle("auction")
        metrics.finish_cycle("auction", 7.0)
        metrics.end_context(token)

        with metrics.measure("auction:normalized_view"):
            with metrics.step("inner"):
                pass

        snapshot = metrics.snapshot()
        view = snapshot["modules"]["auction:normalized_view"]
        self.assertEqual(view["last"]["kind"], "view")
        self.assertEqual(view["last"]["status"], "ok")
        self.assertIn("inner", view["steps"])
        self.assertEqual([item["module"] for item in snapshot["recent_cycles"]], ["auction"])

    def test_measure_marks_errors_and_skips_overlapping_measurement(self):
        metrics = CollectorPerformanceMetrics()
        with self.assertRaises(RuntimeError):
            with metrics.measure("auction:item_profile"):
                raise RuntimeError("boom")
        self.assertEqual(metrics.snapshot()["modules"]["auction:item_profile"]["last"]["status"], "error")

        with metrics.measure("auction:search_items"):
            with metrics.measure("auction:search_items"):  # overlapping: skipped, not mixed
                pass
        self.assertEqual(metrics.snapshot()["modules"]["auction:search_items"]["cycles_total"], 1)


if __name__ == "__main__":
    unittest.main()
