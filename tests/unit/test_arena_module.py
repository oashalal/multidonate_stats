from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core.database import CoreDatabase
from app.core.http_client import GameApiNotFound
from app.core.module import ModuleContext
from app.modules.arena.module import ArenaModule, normalize_fight


def fight_payload(fight_id: int = 3275) -> dict:
    return {
        "ok": True,
        "fight": {
            "id": fight_id,
            "kind": "duel",
            "at": 1794945761918,
            "seed": "2:d3275:1794945761918",
            "atk": "alice",
            "def": "bob",
            "atkName": "alice",
            "defName": "bob",
            "winner": "atk",
            "rounds": 1,
            "why": "wipe",
            "hp": {"atk": 100, "def": 0},
            "rating": {
                "atk": {"from": 1030, "d": 16},
                "def": {"from": 1024, "d": -8},
            },
            "teams": {
                "atk": [
                    {
                        "k": "a0", "login": "alice", "name": "Alice", "role": "mage",
                        "level": 10, "line": 0, "hp": 100, "hp0": 90, "luck": 12.5,
                        "look": {"eyes": "void", "acc": ["cape"], "private": "drop"},
                        "gear": {"w": "staff", "wr": "epic", "private": "drop"},
                        "password": "must-not-persist",
                    },
                    {
                        "k": "a1", "login": "healer", "name": "Healer", "role": "priest",
                        "level": 9, "line": 1, "hp": 80, "luck": 10,
                    },
                ],
                "def": [
                    {
                        "k": "d0", "login": "bob", "name": "Bob", "role": "paladin",
                        "level": 10, "line": 0, "hp": 120, "luck": 8,
                    },
                    {
                        "k": "d1", "login": "enemyarcher", "name": "Enemy Archer",
                        "role": "archer", "level": 9, "line": 1, "hp": 70, "luck": 14,
                    },
                ],
            },
            "log": [
                {"t": "round", "r": 1, "order": ["d0", "a0", "a1", "d1"]},
                {"t": "hit", "r": 1, "a": "a0", "d": "d0", "sk": "slash",
                 "dmg": 40, "hp": 80, "crit": 1, "kill": 0, "secret": "drop"},
                {"t": "heal", "r": 1, "a": "a1", "d": "a0", "amt": 20, "hp": 100, "au": "mend"},
                {"t": "ab", "r": 1, "a": "a0", "id": "fireball", "name": "Fireball",
                 "slot": "ult", "to": ["d0"]},
                {"t": "hit", "r": 1, "a": "a0", "d": "d0", "dmg": 80,
                 "hp": 0, "crit": 0, "kill": 1},
                {"t": "st", "r": 1, "d": "d1", "st": "poison", "on": 1},
                {"t": "end", "winner": "atk", "rounds": 1, "why": "wipe",
                 "hp": {"atk": 100, "def": 0}},
            ],
            "lt": 1,
            "ab": 1,
            "acts": {"slash": "Рубящий удар", "mend": "Лечение"},
            "me": {"login": "collector_private"},
            "private_root": "drop",
        },
    }


class FakeApi:
    def __init__(self, responses: dict[int, dict] | None = None):
        self.responses = responses or {}
        self.errors: dict[int, Exception] = {}
        self.calls: list[tuple[str, dict]] = []

    async def get_json(self, path: str, params: dict | None = None):
        params = dict(params or {})
        self.calls.append((path, params))
        fight_id = int(params["id"])
        if fight_id in self.errors:
            raise self.errors[fight_id]
        if fight_id not in self.responses:
            raise GameApiNotFound(f"{path}: HTTP 404")
        return self.responses[fight_id]


class ArenaModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.modules = []
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        for module in self.modules:
            asyncio.run(module.close())
        asyncio.run(self.core.close())
        self.temp.cleanup()

    async def make_module(self, api: FakeApi, **overrides):
        config = {
            "arena_interval_seconds": 60,
            "arena_start_fight_id": 3275,
        }
        config.update(overrides)
        ctx = ModuleContext(api=api, core_db=self.core, data_dir=self.root / "modules")
        with patch("app.modules.arena.module.settings", SimpleNamespace(**config)):
            module = ArenaModule(ctx)
        await module.initialize()
        self.modules.append(module)
        return module

    def test_normalizer_whitelists_public_fight_and_excludes_session_fields(self):
        normalized = normalize_fight(fight_payload(), requested_id=3275)
        self.assertIsNotNone(normalized)
        self.assertEqual(normalized["winner"], "atk")
        self.assertEqual(normalized["teams"]["atk"][0]["login"], "alice")
        self.assertEqual(normalized["teams"]["atk"][0]["role"], "mage")
        self.assertEqual(normalized["teams"]["atk"][0]["starting_hp"], 90)
        self.assertNotIn("password", normalized["teams"]["atk"][0])
        self.assertNotIn("private", normalized["teams"]["atk"][0]["look"])
        self.assertNotIn("private", normalized["teams"]["atk"][0]["gear"])
        self.assertNotIn("me", normalized)
        self.assertNotIn("private_root", normalized)
        self.assertTrue(all("secret" not in event for event in normalized["log"]))
        self.assertIsNone(normalize_fight(fight_payload(), requested_id=9999))

    def test_normalized_storage_profiles_classes_actions_and_opponents(self):
        async def run():
            module = await self.make_module(FakeApi())
            normalized = normalize_fight(fight_payload(), requested_id=3275)
            module.db.db.execute("BEGIN")
            inserted, names = module._insert_fight(normalized)
            module.db.db.commit()
            self.assertTrue(inserted)
            await self.core.add_players(names, "arena")

            # The fight ID is the idempotency key; repeated ingestion does not double-count.
            inserted_again, _ = module._insert_fight(normalized)
            self.assertFalse(inserted_again)
            module.db.db.commit()

            view = await module.normalized_view(50)
            self.assertEqual(view["counts"]["fights"], 1)
            self.assertEqual(view["counts"]["ranked_fights"], 1)
            self.assertEqual(view["counts"]["players"], 4)
            self.assertEqual(view["counts"]["events"], 7)
            alice_row = next(row for row in view["players"] if row["login"] == "alice")
            self.assertEqual(alice_row["wins"], 1)
            self.assertEqual(alice_row["losses"], 0)
            self.assertEqual(alice_row["win_rate"], 100.0)
            self.assertEqual(alice_row["damage_dealt"], 120)
            self.assertEqual(alice_row["avg_damage"], 120)
            mage_class = next(row for row in view["classes"] if row["role"] == "mage")
            self.assertEqual(mage_class["avg_hp"], 100)
            self.assertEqual(mage_class["rating_delta"], 16)
            alice_leaderboard = next(row for row in view["players"] if row["login"] == "alice")
            self.assertEqual(alice_leaderboard["avg_hp"], 100)
            self.assertEqual(alice_leaderboard["rating_delta"], 16)
            self.assertTrue(any(row["role"] == "mage" and row["opponent_role"] == "paladin"
                                for row in view["class_matchups"]))
            self.assertTrue(view["compositions"])
            self.assertEqual(view["recent_fights"][0]["fight_id"], 3275)

            profile = await module.player_profile("alice")
            self.assertTrue(profile["available"])
            self.assertEqual(profile["stats"]["fights"], 1)
            self.assertEqual(profile["stats"]["attack_fights"], 1)
            self.assertEqual(profile["stats"]["defense_fights"], 0)
            self.assertEqual(profile["stats"]["wins"], 1)
            self.assertEqual(profile["stats"]["damage_dealt"], 120)
            self.assertEqual(profile["stats"]["avg_hp"], 100)
            self.assertEqual(profile["stats"]["rating_delta"], 16)
            self.assertEqual(profile["fights"][0]["my_rating_delta"], 16)
            self.assertEqual(profile["stats"]["critical_hits"], 1)
            self.assertEqual(profile["stats"]["abilities"], 1)
            self.assertEqual(profile["stats"]["win_rate"], 100.0)
            self.assertEqual(profile["roles"][0]["role"], "mage")
            self.assertEqual(profile["roles"][0]["avg_hp"], 100)
            self.assertEqual(profile["roles"][0]["rating_delta"], 16)
            self.assertTrue(any(row["action_code"] == "slash" for row in profile["actions"]))
            self.assertTrue(any(row["action_code"] == "fireball" for row in profile["actions"]))
            bob = next(row for row in profile["opponents"] if row["login"] == "bob")
            self.assertEqual(bob["wins"], 1)
            self.assertEqual(bob["losses"], 0)
            self.assertEqual(profile["fights"][0]["result"], "win")
            self.assertEqual(set(profile["fights"][0]["opponents"]), {"bob", "enemyarcher"})

            stored_json = module.db.db.execute(
                "SELECT payload_json FROM arena_fights WHERE fight_id=3275"
            ).fetchone()["payload_json"]
            self.assertNotIn("collector_private", stored_json)
            self.assertNotIn("must-not-persist", stored_json)
            self.assertFalse((await module.player_profile("not a valid login"))["available"])

        asyncio.run(run())

    def test_collector_scans_sequentially_and_retries_the_first_missing_id(self):
        async def run():
            api = FakeApi({3276: fight_payload(3276)})
            module = await self.make_module(api, arena_start_fight_id=3275)

            # ID 3275 is not ready, so the existing 3276 must not be skipped.
            await module.collect_once()
            self.assertEqual([params["id"] for _, params in api.calls], [3275])
            self.assertEqual(module.meta_get("scan_cursor"), "3275")
            count = module.db.db.execute("SELECT COUNT(*) AS n FROM arena_fights").fetchone()
            self.assertEqual(count["n"], 0)

            # Once 3275 becomes available, the collector processes 3275 then 3276.
            api.responses[3275] = fight_payload(3275)
            await module.collect_once()
            self.assertEqual([params["id"] for _, params in api.calls], [3275, 3275, 3276, 3277])
            self.assertEqual(module.meta_get("scan_cursor"), "3277")
            count = module.db.db.execute("SELECT COUNT(*) AS n FROM arena_fights").fetchone()
            self.assertEqual(count["n"], 2)
            self.assertIsNotNone(await self.core.get_player("alice"))

            # A transient request error at 3277 also leaves the cursor unchanged.
            api.errors[3277] = RuntimeError("temporary transport failure")
            with self.assertRaises(RuntimeError):
                await module.collect_once()
            self.assertEqual(module.meta_get("scan_cursor"), "3277")

            # Retry 3277 after the transient error, without advancing over it.
            del api.errors[3277]
            api.responses[3277] = fight_payload(3277)
            await module.collect_once()
            self.assertEqual(module.meta_get("scan_cursor"), "3278")
            count = module.db.db.execute("SELECT COUNT(*) AS n FROM arena_fights").fetchone()
            self.assertEqual(count["n"], 3)
            self.assertTrue(all(path == "/api/arena/fight" for path, _ in api.calls))

        asyncio.run(run())

    def test_collector_checks_all_sequential_ids_in_one_cycle_until_first_missing_id(self):
        async def run():
            start_id = 3275
            last_available_id = 3304  # 30 fights, deliberately more than the old batch cap.
            api = FakeApi({
                fight_id: fight_payload(fight_id)
                for fight_id in range(start_id, last_available_id + 1)
            })
            module = await self.make_module(api, arena_start_fight_id=start_id)

            await module.collect_once()

            requested_ids = [params["id"] for _, params in api.calls]
            self.assertEqual(requested_ids, list(range(start_id, last_available_id + 2)))
            self.assertEqual(module.meta_get("scan_cursor"), str(last_available_id + 1))
            count = module.db.db.execute("SELECT COUNT(*) AS n FROM arena_fights").fetchone()
            self.assertEqual(count["n"], last_available_id - start_id + 1)

        asyncio.run(run())

    def test_manual_cursor_update_can_take_effect_between_fights_in_one_scan(self):
        async def run():
            class BlockingApi(FakeApi):
                def __init__(self):
                    super().__init__({3275: fight_payload(3275)})
                    self.started = asyncio.Event()
                    self.release = asyncio.Event()

                async def get_json(self, path: str, params: dict | None = None):
                    if int((params or {})["id"]) == 3275:
                        self.started.set()
                        await self.release.wait()
                    return await super().get_json(path, params)

            api = BlockingApi()
            module = await self.make_module(api, arena_start_fight_id=3275)
            scan_task = asyncio.create_task(module.collect_once())
            await asyncio.wait_for(api.started.wait(), timeout=1)

            update_task = asyncio.create_task(module.set_scan_cursor(9000))
            await asyncio.sleep(0)
            self.assertFalse(update_task.done(), "cursor update must wait for the in-flight fight")

            api.release.set()
            updated = await asyncio.wait_for(update_task, timeout=1)
            await asyncio.wait_for(scan_task, timeout=1)

            self.assertEqual(updated["next_fight_id"], 9000)
            self.assertEqual(module.meta_get("scan_cursor"), "9000")
            self.assertEqual([params["id"] for _, params in api.calls], [3275, 9000])

        asyncio.run(run())

    def test_debug_cursor_can_be_changed_and_persisted(self):
        async def run():
            module = await self.make_module(FakeApi())
            state = await module.set_scan_cursor(4100)
            self.assertEqual(state["next_fight_id"], 4100)
            self.assertEqual(module.meta_get("scan_cursor"), "4100")
            await module.collect_once()
            self.assertEqual(module.meta_get("scan_cursor"), "4100")

        asyncio.run(run())



if __name__ == "__main__":
    unittest.main()
