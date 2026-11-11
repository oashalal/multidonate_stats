from __future__ import annotations

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web.api import router as public_router


class FakeModule:
    module_id = "sample"

    async def summary(self):
        return {
            "id": "sample",
            "name": "Sample",
            "enabled": True,
            "has_issue": False,
            "last_success_at": "2026-11-11T10:00:00+00:00",
        }


class FakeRegistry:
    def all(self):
        return [FakeModule()]


class PublicApiTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = FakeRegistry()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_public_status_remains_coarse_and_does_not_expose_debug_fields(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body, {"ok": True, "modules": {"total": 1, "enabled": 1, "with_issues": 0}})
        self.assertNotIn("last_error", str(body))
        self.assertNotIn("database", str(body))


if __name__ == "__main__":
    unittest.main()
