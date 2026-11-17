from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web import debug
from app.web.diagnostics import RequestMetrics
from app.core.performance import CollectorPerformanceMetrics


class FakeModule:
    module_id = "fake"

    def __init__(self, path: Path):
        self.name = "Fake module"
        self.description = "Test module"
        self.enabled = True
        self.last_success_at = "2026-11-11T10:00:00+00:00"
        self.last_error = None
        self.last_run_duration_ms = 12.5
        self.interval_seconds = 60
        self.db_path = path
        self.db_connection = sqlite3.connect(path, check_same_thread=False)
        self.db_connection.execute("CREATE TABLE example(id INTEGER PRIMARY KEY)")
        self.db_connection.commit()
        self.db = SimpleNamespace(path=path, db=self.db_connection, _db=self.db_connection)

    async def summary(self):
        return {"id": self.module_id, "name": self.name, "description": self.description,
                "enabled": self.enabled, "last_success_at": self.last_success_at, "has_issue": False}


class FakeArenaModule:
    module_id = "arena"

    def __init__(self):
        self.next_fight_id = 3250

    def debug_scan_state(self):
        return {"next_fight_id": self.next_fight_id, "last_scan_at": None, "batch_size": 20}

    async def set_scan_cursor(self, fight_id: int):
        self.next_fight_id = fight_id
        return self.debug_scan_state()


class FakeRegistry:
    def __init__(self, module, arena=None):
        self.module = module
        self.arena = arena

    def all(self):
        return [self.module]

    def get(self, module_id):
        if module_id == self.module.module_id:
            return self.module
        if self.arena and module_id == self.arena.module_id:
            return self.arena
        return None


class DebugApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.log_dir = self.root / "logs"
        self.log_dir.mkdir()
        (self.log_dir / "collector.log").write_text("normal log line\nlsid=my-secret\n", encoding="utf-8")
        self.core_path = self.root / "core.sqlite3"
        self.core_connection = sqlite3.connect(self.core_path, check_same_thread=False)
        self.core_connection.row_factory = sqlite3.Row
        self.core_connection.execute("CREATE TABLE core_sample(id INTEGER PRIMARY KEY)")
        self.core_connection.execute(
            "CREATE TABLE collection_runs(id INTEGER PRIMARY KEY, module TEXT, started_at TEXT, finished_at TEXT, status TEXT, message TEXT)"
        )
        self.core_connection.execute(
            "INSERT INTO collection_runs(module, started_at, finished_at, status) VALUES('fake', '2026-11-11T09:59:00+00:00', '2026-11-11T10:00:00+00:00', 'ok')"
        )
        self.core_connection.commit()
        self.module = FakeModule(self.root / "fake.sqlite3")
        self.arena = FakeArenaModule()
        self.app = FastAPI()
        self.app.include_router(debug.router)
        self.app.state.module_registry = FakeRegistry(self.module, self.arena)
        self.app.state.core_db = SimpleNamespace(path=self.core_path, db=self.core_connection)
        self.app.state.started_at = "2026-11-11T10:00:00+00:00"
        self.app.state.request_metrics = RequestMetrics()
        self.app.state.performance_metrics = CollectorPerformanceMetrics()
        self.app.state.request_metrics.record("GET", "/api/example", 200, 18.5)
        self.settings = SimpleNamespace(
            debug_password="correct horse battery",
            debug_session_ttl_seconds=3600,
            debug_cookie_secure=False,
            log_dir=self.log_dir,
        )
        self.sessions = debug.DebugSessionStore(3600)
        self.limiter = debug.LoginRateLimiter()
        self.settings_patch = patch.object(debug, "settings", self.settings)
        self.sessions_patch = patch.object(debug, "_sessions", self.sessions)
        self.limiter_patch = patch.object(debug, "_login_limiter", self.limiter)
        self.settings_patch.start()
        self.sessions_patch.start()
        self.limiter_patch.start()
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.settings_patch.stop()
        self.sessions_patch.stop()
        self.limiter_patch.stop()
        self.core_connection.close()
        self.module.db_connection.close()
        self.temp.cleanup()

    def test_diagnostics_are_rejected_without_login_and_when_password_is_disabled(self):
        response = self.client.get("/api/debug/overview")
        self.assertEqual(response.status_code, 401)
        with patch.object(debug, "settings", SimpleNamespace(debug_password="")):
            self.assertEqual(self.client.get("/api/debug/session").status_code, 404)
            self.assertEqual(self.client.post("/api/debug/login", json={"password": "anything"}).status_code, 404)

    def test_login_protects_overview_and_logout_revokes_session(self):
        bad = self.client.post("/api/debug/login", json={"password": "wrong"})
        self.assertEqual(bad.status_code, 401)

        login = self.client.post("/api/debug/login", json={"password": "correct horse battery"})
        self.assertEqual(login.status_code, 200)
        cookie = login.cookies.get(debug.SESSION_COOKIE)
        self.assertTrue(cookie)
        set_cookie = login.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie)
        self.assertIn("samesite=strict", set_cookie)

        overview = self.client.get("/api/debug/overview")
        self.assertEqual(overview.status_code, 200)
        data = overview.json()
        self.assertEqual(data["server"]["version"], self.app.version)
        self.assertEqual(data["server"]["started_at"], self.app.state.started_at)
        self.assertEqual(data["modules"][0]["id"], "fake")
        self.assertEqual(data["modules"][0]["last_run"]["status"], "ok")
        self.assertIn("event_loop", data["performance"])
        self.assertEqual(data["performance"]["modules"], {})
        self.assertEqual(data["requests"]["latency"]["sample_count"], 1)
        self.assertEqual(data["requests"]["latency"]["p95_duration_ms"], 18.5)
        self.assertEqual(data["requests"]["latency"]["max_since_start_duration_ms"], 18.5)
        self.assertEqual(len(data["requests"]["latency_timeline"]), 60)
        self.assertIn("fake.sqlite3", [row["database"]["name"] for row in data["databases"]["modules"]])
        self.assertIn("core_sample", data["databases"]["core"]["tables"])

        logs = self.client.get("/api/debug/logs")
        self.assertEqual(logs.status_code, 200)
        joined = "\n".join(logs.json()["files"][0]["lines"])
        self.assertNotIn("my-secret", joined)

        logout = self.client.post("/api/debug/logout")
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.get("/api/debug/overview").status_code, 401)

    def test_arena_scan_cursor_requires_debug_session_and_can_be_changed(self):
        self.assertEqual(self.client.get("/api/debug/arena").status_code, 401)

        login = self.client.post("/api/debug/login", json={"password": "correct horse battery"})
        self.assertEqual(login.status_code, 200)

        current = self.client.get("/api/debug/arena")
        self.assertEqual(current.status_code, 200)
        self.assertEqual(current.json()["next_fight_id"], 3250)

        updated = self.client.post("/api/debug/arena/cursor", json={"fight_id": 4100})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["next_fight_id"], 4100)
        self.assertEqual(self.client.get("/api/debug/arena").json()["next_fight_id"], 4100)

        invalid = self.client.post("/api/debug/arena/cursor", json={"fight_id": 0})
        self.assertEqual(invalid.status_code, 422)

    def test_login_attempts_are_rate_limited(self):
        for _ in range(debug.LOGIN_MAX_ATTEMPTS):
            response = self.client.post("/api/debug/login", json={"password": "wrong"})
            self.assertEqual(response.status_code, 401)
        blocked = self.client.post("/api/debug/login", json={"password": "correct horse battery"})
        self.assertEqual(blocked.status_code, 429)


if __name__ == "__main__":
    unittest.main()
