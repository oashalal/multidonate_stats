from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.web.diagnostics import RequestMetrics, route_metric_template
from app.web.debug import DebugSessionStore, LoginRateLimiter, _database_info, _read_log_files


class RequestMetricsTests(unittest.TestCase):
    def test_unmatched_route_never_records_raw_path(self):
        route = type("Route", (), {"path": None})()
        self.assertEqual(route_metric_template(route), "<unmatched>")
        self.assertEqual(route_metric_template(None), "<unmatched>")
        matched = type("Route", (), {"path": "/api/players/{login}"})()
        self.assertEqual(route_metric_template(matched), "/api/players/{login}")

    def test_groups_routes_and_statuses_without_query_strings(self):
        metrics = RequestMetrics(recent_limit=3)
        metrics.record("get", "/api/players/{login}", 200, 10)
        metrics.record("GET", "/api/players/{login}", 404, 30)
        metrics.record("POST", "/api/debug/login", 401, 4)

        snapshot = metrics.snapshot()
        self.assertEqual(snapshot["total_requests"], 3)
        self.assertEqual(snapshot["by_status"], {"2xx": 1, "4xx": 2})
        self.assertEqual(len(snapshot["routes"]), 2)
        players = next(row for row in snapshot["routes"] if row["route"] == "GET /api/players/{login}")
        self.assertEqual(players["requests"], 2)
        self.assertEqual(players["errors"], 1)
        self.assertEqual(players["average_duration_ms"], 20)
        self.assertNotIn("token=", str(snapshot))

    def test_recent_requests_are_bounded(self):
        metrics = RequestMetrics(recent_limit=2)
        for status in (200, 201, 202):
            metrics.record("GET", "/health", status, 1)
        recent = metrics.snapshot()["recent"]
        self.assertEqual([item["status"] for item in recent], [202, 201])


class DatabaseDiagnosticsTests(unittest.TestCase):
    def test_database_size_includes_wal_and_shm_sidecars_and_lists_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")
            db.commit()
            wal = Path(f"{path}-wal")
            shm = Path(f"{path}-shm")
            wal.write_bytes(b"12345")
            shm.write_bytes(b"123")
            details = _database_info(path, db)
            self.assertGreaterEqual(details["size_bytes"], 8)
            self.assertIn("sample", details["tables"])
            self.assertEqual(details["table_count"], 1)
            self.assertEqual({item["name"] for item in details["files"]}, {path.name, wal.name, shm.name})
            db.close()


class DebugSecurityPrimitiveTests(unittest.TestCase):
    def test_sessions_store_only_digest_and_expire(self):
        sessions = DebugSessionStore(ttl_seconds=60)
        token = sessions.create(now=100)
        digest = sessions._digest(token)
        self.assertTrue(sessions.is_valid(token, now=159))
        self.assertIn(digest, sessions._sessions)
        self.assertNotIn(token, sessions._sessions)
        self.assertFalse(sessions.is_valid(token, now=160))
        self.assertNotIn(digest, sessions._sessions)

    def test_rate_limiter_expires_old_failures_and_can_be_cleared(self):
        limiter = LoginRateLimiter(max_attempts=2, window_seconds=60)
        limiter.failed("ip", now=100)
        limiter.failed("ip", now=110)
        self.assertTrue(limiter.is_blocked("ip", now=120))
        self.assertFalse(limiter.is_blocked("ip", now=171))
        limiter.failed("ip", now=180)
        limiter.succeeded("ip")
        self.assertFalse(limiter.is_blocked("ip", now=181))

    def test_log_reader_redacts_session_and_debug_password(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "collector.log"
            path.write_text(
                "request lsid=secret-session-token\nDEBUG_PASSWORD=hunter2\nAuthorization: Bearer abc123\n",
                encoding="utf-8",
            )
            result = _read_log_files(Path(directory), 20)
            rendered = "\n".join(result["files"][0]["lines"])
            self.assertNotIn("secret-session-token", rendered)
            self.assertNotIn("hunter2", rendered)
            self.assertNotIn("abc123", rendered)
            self.assertEqual(rendered.count("[REDACTED]"), 3)


if __name__ == "__main__":
    unittest.main()
