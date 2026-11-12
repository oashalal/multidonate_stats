from __future__ import annotations

import asyncio
import unittest

import httpx

from main import app


class StaticCacheHeadersTests(unittest.TestCase):
    def test_html_and_static_assets_are_revalidated(self):
        async def run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for path in ("/", "/static/app.js", "/static/styles.css"):
                    response = await client.get(path)
                    self.assertEqual(response.status_code, 200, path)
                    self.assertEqual(
                        response.headers.get("cache-control"),
                        "no-cache, must-revalidate",
                        path,
                    )

        asyncio.run(run())
