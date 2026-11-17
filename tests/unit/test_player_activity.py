from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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

    def test_rolling_activity_windows_preserve_history_and_ignore_passive_auction_sightings(self):
        now = datetime.now(timezone.utc)
        asyncio.run(self.core.add_players(
            {"alice": "Alice", "bob": "Bob"}, "auction"
        ))
        # Pin both recent events inside the same completed 30-minute bucket.
        # Using now-5m and now-2m directly can straddle a half-hour boundary,
        # making this expected count depend on the wall-clock minute at test time.
        current_bucket_start = now.replace(
            minute=(now.minute // 30) * 30, second=0, microsecond=0
        )
        recent_chat_at = current_bucket_start - timedelta(minutes=5)
        recent_auction_at = current_bucket_start - timedelta(minutes=2)
        self.assertEqual(
            self.core._activity_bucket(recent_chat_at.isoformat()),
            self.core._activity_bucket(recent_auction_at.isoformat()),
        )
        asyncio.run(self.core.record_player_activity([
            ("alice", (now - timedelta(days=3)).isoformat(timespec="milliseconds")),
            ("alice", recent_chat_at.isoformat(timespec="milliseconds")),
        ], "chat", kind="interaction"))
        # A new listing is an interaction in the same known activity bucket.
        asyncio.run(self.core.record_player_activity([
            ("alice", recent_auction_at.isoformat(timespec="milliseconds")),
        ], "auction", kind="interaction"))

        weekly = self.core.get_activity_windows_for_logins(
            ["alice", "bob"],
            since=now - timedelta(days=7),
            until=now,
        )
        daily = self.core.get_activity_windows_for_logins(
            ["alice", "bob"],
            since=now - timedelta(hours=24),
            until=now,
        )

        self.assertEqual(weekly.get("alice"), 2)
        self.assertEqual(daily.get("alice"), 1)
        self.assertEqual(weekly.get("bob", 0), 0)
        self.assertEqual(daily.get("bob", 0), 0)
        # Existing passive observations are retained; only their contribution is excluded.
        retained = self.core.db.execute(
            "SELECT COUNT(*) FROM player_activity "
            "WHERE source='auction' AND kind='observation'"
        ).fetchone()[0]
        self.assertEqual(retained, 2)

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
        self.assertEqual(activity["public_message_count"], 3)
        self.assertEqual(activity["mine_presence_count"], 0)
        self.assertEqual(activity["sessions_count"], 2)
        self.assertEqual(activity["estimated_playtime_minutes"], 20)
        self.assertEqual(activity["estimate_basis"], "public_chat_and_mine_presence")

    def test_mine_presence_extends_estimate_and_overlapping_sources_are_not_double_counted(self):
        asyncio.run(self.core.upsert_player("alice", "mine", "Alice"))
        asyncio.run(self.core.record_player_activity([
            ("alice", "2026-11-10T10:00:00+00:00"),
            ("alice", "2026-11-10T10:10:00+00:00"),
        ], "chat"))
        asyncio.run(self.core.record_player_activity([
            ("alice", "2026-11-10T10:05:00+00:00"),
            ("alice", "2026-11-10T10:15:00+00:00"),
        ], "mine"))

        activity = asyncio.run(self.core.get_player_activity("alice"))

        self.assertEqual(activity["public_message_count"], 2)
        self.assertEqual(activity["mine_presence_count"], 2)
        self.assertEqual(activity["interaction_count"], 4)
        self.assertEqual(activity["sessions_count"], 1)
        self.assertEqual(activity["estimated_playtime_minutes"], 15)

    def test_activity_overview_aggregates_windows_and_ranks_players(self):
        now = datetime(2026, 11, 12, 12, 40, tzinfo=timezone.utc)
        asyncio.run(self.core.upsert_player(
            "alice", "mine", "Alice", "2026-11-12T12:10:00+00:00"
        ))
        asyncio.run(self.core.upsert_player(
            "alice", "auction", "Alice", "2026-11-12T12:15:00+00:00"
        ))
        asyncio.run(self.core.upsert_player(
            "alice", "chat", "Alice", "2026-11-12T12:18:00+00:00"
        ))
        asyncio.run(self.core.record_player_activity([
            ("alice", "2026-11-12T12:20:00+00:00"),
            ("alice", "2026-11-12T12:25:00+00:00"),
        ], "chat"))
        asyncio.run(self.core.record_player_activity([
            ("alice", "2026-11-12T12:26:00+00:00"),
        ], "mine"))
        asyncio.run(self.core.upsert_player(
            "bob", "mine", "Bob", "2026-11-10T10:00:00+00:00"
        ))
        # A player seen only as an existing auction seller must not appear active.
        asyncio.run(self.core.upsert_player(
            "carol", "auction", "Carol", "2026-11-12T12:16:00+00:00"
        ))

        overview = asyncio.run(self.core.get_activity_overview(
            limit=10, timezone_name="UTC", now=now
        ))
        day = overview["periods"]["24h"]
        month = overview["periods"]["30d"]

        self.assertEqual(day["totals"], {
            "active_players": 1,
            "active_windows": 1,
            "public_interactions": 2,
            "mine_presence_count": 1,
            "observation_buckets": 2,
            "source_count": 2,
        })
        self.assertEqual(month["totals"]["active_players"], 2)
        self.assertEqual(month["totals"]["active_windows"], 2)
        self.assertEqual(month["totals"]["public_interactions"], 2)
        self.assertEqual(month["totals"]["mine_presence_count"], 1)
        self.assertEqual(month["totals"]["observation_buckets"], 3)
        self.assertEqual(len(day["timeline"]), 24)
        self.assertEqual(len(month["timeline"]), 30)
        active_hour = next(
            row for row in day["timeline"] if row["hour"] == "2026-11-12T12:00+00:00"
        )
        self.assertEqual(active_hour["active_players"], 1)
        self.assertEqual(active_hour["mine_presence_count"], 1)
        active_day = next(
            row for row in month["timeline"] if row["date"] == "2026-11-12"
        )
        self.assertEqual(active_day["active_players"], 1)
        self.assertEqual(day["top_players"][0]["login"], "alice")
        self.assertNotIn("carol", {row["login"] for row in month["top_players"]})
        self.assertEqual(day["top_players"][0]["active_windows"], 1)
        self.assertEqual(day["top_players"][0]["public_interactions"], 2)
        self.assertEqual(day["top_players"][0]["mine_presence_count"], 1)
        self.assertEqual(day["top_players"][0]["source_count"], 2)
        self.assertEqual(overview["definitions"]["active_windows_minutes"], 30)

    def test_invalid_login_is_not_added_to_activity(self):
        asyncio.run(self.core.record_player_activity(
            [("not a login!", "2026-11-10T10:00:00+00:00")], "chat"
        ))
        activity = asyncio.run(self.core.get_player_activity("not a login!"))
        self.assertFalse(activity["available"])
        self.assertEqual(activity["events"], [])


if __name__ == "__main__":
    unittest.main()
