from __future__ import annotations

import sqlite3
import time
import unittest

from fastapi.testclient import TestClient

from app.web.diagnostics import RequestMetrics


class RequestTimingMiddlewareTests(unittest.TestCase):
    def test_measurement_includes_sql_and_python_handler_work(self):
        import main

        previous_metrics = main.app.state.request_metrics
        metrics = RequestMetrics()
        main.app.state.request_metrics = metrics

        async def measured_endpoint():
            connection = sqlite3.connect(":memory:")
            connection.create_function("slow_sql", 0, lambda: (time.sleep(0.025), 7)[1])
            value = connection.execute("SELECT slow_sql()").fetchone()[0]
            time.sleep(0.025)
            connection.close()
            return {"value": value}

        path = "/__test/request-timing-includes-handler-work"
        main.app.add_api_route(path, measured_endpoint, methods=["GET"], name="request_timing_test")
        added_route = main.app.router.routes[-1]
        client = TestClient(main.app)
        try:
            response = client.get(path)
            snapshot = metrics.snapshot()
        finally:
            client.close()
            if added_route in main.app.router.routes:
                main.app.router.routes.remove(added_route)
            main.app.state.request_metrics = previous_metrics

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["value"], 7)
        self.assertEqual(snapshot["total_requests"], 1)
        measured = snapshot["recent"][0]
        self.assertGreaterEqual(measured["duration_ms"], 45.0)


if __name__ == "__main__":
    unittest.main()
