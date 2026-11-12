from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from app.core.database import CoreDatabase


class PlayerActivityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.core = CoreDatabase(Path(self.temp.name) / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def test_module_discoveries_are_recorded_and_merged_by_player(self):
        asyncio.run(self.core.add_players({"Alice": "Алиса"}, "auction"))
        asyncio.run(self.core.add_players({"alice": "Алиса"}, "mine"))
        activity = asyncio.run(self.core.get_player_activity("ALICE"))

        self.assertTrue(activity["available"])
        self.assertEqual({row["source"] for row in activity["events"]}, {"auction", "mine"})
        self.assertTrue(all(row["kind"] == "observation" for row in activity["events"]))
        self.assertIsNone(activity["estimated_playtime_minutes"])

    def test_interaction_duration_uses_message_timestamps_and_session_gap(self):
        observations = [
            ("alice", "2026-11-10T10:00:00+00:00"),
            ("alice", "2026-11-10T10:20:00+00:00"),
            ("alice", "2026-11-10T11:00:00+00:00"),
        ]
        asyncio.run(self.core.record_player_activity(observations, "chat"))
        activity = asyncio.run(self.core.get_player_activity("alice"))

        self.assertEqual(activity["interaction_count"], 3)
        self.assertEqual(activity["sessions_count"], 2)
        self.assertEqual(activity["estimated_playtime_minutes"], 20)
        self.assertEqual(activity["estimate_basis"], "public_interactions_only")

    def test_invalid_login_is_not_added_to_activity(self):
        asyncio.run(self.core.record_player_activity(
            [("not a login!", "2026-11-10T10:00:00+00:00")], "chat"
        ))
        activity = asyncio.run(self.core.get_player_activity("not a login!"))
        self.assertFalse(activity["available"])
        self.assertEqual(activity["events"], [])


if __name__ == "__main__":
    unittest.main()
