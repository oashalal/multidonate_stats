from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.mine.module import MineModule
from app.web.api import router as public_router


class MineActivityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())
        self.module = MineModule(ModuleContext(
            api=None, core_db=self.core, data_dir=self.root / "modules",
        ))
        asyncio.run(self.module.initialize())

    def tearDown(self):
        asyncio.run(self.module.close())
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def test_repeated_board_appends_digger_samples_without_duplicating_globals(self):
        payload = {
            "here": 10, "hw": 4, "hm": 30, "hg": 6,
            "st": {"name": "Шахта", "working": 2, "n": 3},
        }

        async def run():
            await self.module._save_global(payload)
            await self.module._save_global(payload)

        asyncio.run(run())
        db = self.module.db.db
        self.assertEqual(db.execute("SELECT COUNT(*) FROM mine_global_observations").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT seen_count FROM mine_global_observations").fetchone()[0], 2)
        samples = db.execute(
            "SELECT players_here, players_digging, players_walking, activity_minutes FROM mine_activity_samples"
        ).fetchall()
        self.assertEqual(len(samples), 2)
        self.assertEqual(tuple(samples[0]), (10, 4, 6, 30))
        columns = {row["name"] for row in db.execute("PRAGMA table_info(mine_activity_samples)")}
        self.assertNotIn("payload_json", columns)
        self.assertNotIn("login", columns)

    def test_missing_hw_falls_back_to_floor_workers_and_old_samples_are_pruned(self):
        stale = (datetime.now(timezone.utc) - timedelta(days=50)).isoformat(timespec="milliseconds")
        self.module.db.db.execute(
            """INSERT INTO mine_activity_samples
               (context, observed_at, players_here, players_digging, players_walking, activity_minutes)
               VALUES('home', ?, 1, 1, 1, 1)""",
            (stale,),
        )
        self.module.db.db.commit()

        async def run():
            await self.module._save_global({"here": "nope", "hg": -1, "st": {"working": 7}})

        asyncio.run(run())
        rows = self.module.db.db.execute(
            "SELECT players_here, players_digging, players_walking FROM mine_activity_samples"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(tuple(rows[0]), (None, 7, None))

    def test_digging_timelines_use_local_day_and_hour_maximums(self):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = cls(2026, 11, 11, 23, 15, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        rows = [
            ("2026-11-11T21:30:00.000+00:00", 4),
            ("2026-11-11T21:40:00.000+00:00", 9),
            ("2026-11-11T22:30:00.000+00:00", 2),
        ]
        self.module.db.db.executemany(
            """INSERT INTO mine_activity_samples
               (context, observed_at, players_digging) VALUES('home', ?, ?)""",
            rows,
        )
        self.module.db.db.commit()

        with patch("app.modules.mine.module.datetime", FrozenDateTime):
            view = asyncio.run(self.module.normalized_view(20, timezone_name="Europe/Vilnius"))

        days = {row["date"]: row["diggers"] for row in view["digging_timeline"]}
        self.assertEqual(len(view["digging_timeline"]), 30)
        self.assertEqual(days["2026-11-11"], 9)
        self.assertEqual(days["2026-11-12"], 2)
        self.assertIsNone(days["2026-11-10"])

        hours = {row["hour"]: row["diggers"] for row in view["digging_hourly_timeline"]}
        self.assertEqual(len(view["digging_hourly_timeline"]), 24)
        self.assertEqual(hours["2026-11-11T23:00+02:00"], 9)
        self.assertEqual(hours["2026-11-12T00:00+02:00"], 2)

    def test_existing_mine_rows_survive_activity_table_creation(self):
        asyncio.run(self.module.close())
        db_path = self.root / "modules" / "mine.sqlite3"
        import sqlite3
        raw = sqlite3.connect(db_path)
        raw.execute(
            """INSERT INTO mine_global_observations
               (context, observed_at, payload_hash, payload_json, players_digging)
               VALUES('home', '2026-11-01T00:00:00.000+00:00', 'kept', '{}', 3)"""
        )
        raw.execute("DROP TABLE mine_activity_samples")
        raw.commit()
        raw.close()

        reopened = MineModule(ModuleContext(api=None, core_db=self.core, data_dir=self.root / "modules"))
        asyncio.run(reopened.initialize())
        kept = reopened.db.db.execute(
            "SELECT players_digging FROM mine_global_observations"
        ).fetchone()[0]
        self.assertEqual(kept, 3)
        self.assertEqual(reopened.db.db.execute("SELECT COUNT(*) FROM mine_activity_samples").fetchone()[0], 0)
        asyncio.run(reopened.close())
        self.module = MineModule(ModuleContext(api=None, core_db=self.core, data_dir=self.root / "modules"))
        asyncio.run(self.module.initialize())

    def test_current_diggers_contribute_to_estimated_activity_but_leaderboards_do_not(self):
        floor = {
            "seed": "mine-seed",
            "n": 7,
            "dg": {"12": ["miner"]},
            "top": [["weekly", 120]],
            "hist": [{"floor": 6, "top": [["historical", 80]]}],
        }
        timestamps = [
            "2026-11-12T10:00:00.000+00:00",
            "2026-11-12T10:05:00.000+00:00",
        ]

        with patch("app.modules.mine.module.utc_now", side_effect=timestamps):
            asyncio.run(self.module._save_floor(floor, {}))
            asyncio.run(self.module._save_floor(floor, {}))

        miner = asyncio.run(self.core.get_player_activity("miner"))
        self.assertEqual(miner["mine_presence_count"], 2)
        self.assertEqual(miner["public_message_count"], 0)
        self.assertEqual(miner["interaction_count"], 2)
        self.assertEqual(miner["estimated_playtime_minutes"], 5)
        mine_events = [
            row for row in miner["events"]
            if row["source"] == "mine" and row["kind"] == "interaction"
        ]
        self.assertEqual(len(mine_events), 1)
        self.assertEqual(mine_events[0]["seen_count"], 2)
        self.assertEqual(mine_events[0]["first_seen_at"], timestamps[0])
        self.assertEqual(mine_events[0]["last_seen_at"], timestamps[1])

        weekly = asyncio.run(self.core.get_player_activity("weekly"))
        historical = asyncio.run(self.core.get_player_activity("historical"))
        self.assertIsNone(weekly["estimated_playtime_minutes"])
        self.assertIsNone(historical["estimated_playtime_minutes"])
        self.assertTrue(all(row["kind"] == "observation" for row in weekly["events"]))
        self.assertTrue(all(row["kind"] == "observation" for row in historical["events"]))

    def test_mine_normalized_api_validates_timezone(self):
        class Registry:
            def all(inner_self):
                return [self.module]

            def get(inner_self, module_id):
                return self.module if module_id == "mine" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        client = TestClient(app)
        try:
            valid = client.get("/api/modules/mine/normalized?tz=Europe%2FVilnius")
            invalid = client.get("/api/modules/mine/normalized?tz=Not%2FAZone")
        finally:
            client.close()
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(len(valid.json()["digging_timeline"]), 30)
        self.assertEqual(invalid.status_code, 400)


if __name__ == "__main__":
    unittest.main()
