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


class FakeGuildItemsModule:
    module_id = "guilds"
    enabled = True

    def guild_items(self):
        return {
            "available": True,
            "items": [{"name": "Меч", "enhancement": 3, "quantity": 2}],
            "counts": {"variants": 1, "instances": 2, "players": 2},
        }

    def guild_heroes(self):
        return {
            "available": True,
            "heroes": [{
                "login": "alice", "display_name": "Alice", "guild_name": "Wolves",
                "role_name": "Маг", "level": 12, "power": 1200,
                "stats": {"hp": 500, "atk": 70, "mag": 90, "def": 40},
            }],
            "counts": {"heroes": 1, "players": 1, "guilds": 1},
        }

    def guild_profile(self, guild_id):
        return {
            "guild": {
                "guild_id": guild_id, "name": "Wolves", "level": 5, "xp": 100,
                "member_count": 2, "is_open": False, "is_listed": True,
                "roster_complete": True, "last_detail_at": None, "last_seen_at": None,
                "description": None,
            },
            "members": [
                {"login": "alice", "display_name": "Alice", "role": "member", "hero_power": 1200},
                {"login": "bob", "display_name": "Bob", "role": "member", "hero_power": 900},
            ],
            "known_member_count": 2,
        }

    async def normalized_view(self, limit=30):
        return {"kind": "guilds", "counts": {}, "guilds": [], "member_events": []}

    def ranking_memberships(self):
        return [{
            "guild_id": "10", "name": "Wolves", "tag": "WLF",
            "guild_level": 5, "guild_xp": 100, "member_count": 2,
            "is_listed": True, "roster_complete": True,
            "members": ["alice", "bob"], "hero_power_total": 2100,
            "players_with_hero_power": 2,
        }]


class FakeMineMetricsModule:
    enabled = True

    def guild_member_metrics(self, logins):
        levels = {"alice": 12, "bob": 8}
        return {
            login: {"player_level": levels[login]}
            for login in logins if login in levels
        }


class FakeRegistry:
    def all(self):
        return [FakeModule()]

    def get(self, module_id):
        if module_id == "guilds":
            return FakeGuildItemsModule()
        if module_id == "mine":
            return FakeMineMetricsModule()
        return None


class FakeActivityDatabase:
    async def get_activity_overview(self, limit=20, timezone_name="UTC"):
        return {"limit": limit, "timezone": timezone_name}

    def get_activity_windows_for_logins(self, logins, since, until):
        return {login: 0 for login in logins}


class PublicApiTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = FakeRegistry()
        app.state.core_db = FakeActivityDatabase()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_activity_endpoint_validates_timezone_and_limit(self):
        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = FakeRegistry()
        app.state.core_db = FakeActivityDatabase()
        client = TestClient(app)
        try:
            valid = client.get("/api/activity?limit=12&tz=Europe%2FTallinn")
            invalid_zone = client.get("/api/activity?tz=Not%2FAZone")
            invalid_limit = client.get("/api/activity?limit=0")
        finally:
            client.close()

        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.json(), {"limit": 12, "timezone": "Europe/Tallinn"})
        self.assertEqual(invalid_zone.status_code, 400)
        self.assertEqual(invalid_limit.status_code, 422)

    def test_guild_items_endpoint_returns_current_aggregates(self):
        response = self.client.get("/api/modules/guilds/items")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["items"][0]["enhancement"], 3)
        self.assertEqual(body["counts"]["instances"], 2)

    def test_guild_heroes_endpoint_returns_current_hero_stats(self):
        response = self.client.get("/api/modules/guilds/heroes")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["heroes"][0]["power"], 1200)
        self.assertEqual(body["heroes"][0]["stats"], {
            "hp": 500, "atk": 70, "mag": 90, "def": 40,
        })

    def test_guild_ranking_exposes_total_hero_power_and_player_coverage(self):
        response = self.client.get("/api/modules/guilds/normalized")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        guild = body["ranking"]["items"][0]
        self.assertEqual(guild["hero_power_total"], 2100)
        self.assertEqual(guild["players_with_hero_power"], 2)
        self.assertEqual(guild["total_player_levels"], 20)
        self.assertEqual(guild["average_player_level"], 10)
        self.assertEqual(guild["players_with_level"], 2)

    def test_guild_detail_includes_saved_hero_power_for_each_member(self):
        response = self.client.get("/api/modules/guilds/10")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            {member["login"]: member["hero_power"] for member in body["members"]},
            {"alice": 1200, "bob": 900},
        )

    def test_public_status_remains_coarse_and_does_not_expose_debug_fields(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body, {"ok": True, "modules": {"total": 1, "enabled": 1, "with_issues": 0}})
        self.assertNotIn("last_error", str(body))
        self.assertNotIn("database", str(body))


if __name__ == "__main__":
    unittest.main()
