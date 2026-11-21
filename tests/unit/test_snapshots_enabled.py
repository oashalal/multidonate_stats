"""SNAPSHOTS_ENABLED: полное отключение создания сырых snapshots."""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import config
from app.core.config import Settings
from app.core.database import CoreDatabase, ModuleDatabase
from app.core.module import BaseModule, ModuleContext


class DemoModule(BaseModule):
    module_id = "demo"
    display_name = "Demo"

    async def collect_once(self) -> None:  # pragma: no cover - не используется
        return None


def snapshot_count(database: ModuleDatabase) -> int:
    return int(database.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])


class SnapshotsEnabledConfigTests(unittest.TestCase):
    def test_enabled_by_default(self):
        self.assertTrue(Settings(game_lsid="x", game_channel="c").snapshots_enabled)

    def test_explicit_false_is_accepted(self):
        self.assertFalse(Settings(game_lsid="x", game_channel="c", snapshots_enabled=False).snapshots_enabled)

    def test_env_values_are_parsed(self):
        for raw, expected in (("true", True), ("1", True), ("off", False), ("false", False), ("NO", False)):
            with patch.dict(os.environ, {"SNAPSHOTS_ENABLED": raw}):
                self.assertIs(config._env_bool("SNAPSHOTS_ENABLED", True), expected, raw)

    def test_env_default_is_true_when_unset(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SNAPSHOTS_ENABLED", None)
            self.assertTrue(config._env_bool("SNAPSHOTS_ENABLED", True))

    def test_invalid_env_value_has_readable_error(self):
        with patch.dict(os.environ, {"SNAPSHOTS_ENABLED": "maybe"}):
            with self.assertRaises(ValueError) as error:
                config._env_bool("SNAPSHOTS_ENABLED", True)
        self.assertIn("SNAPSHOTS_ENABLED", str(error.exception))


class ModuleDatabaseSnapshotGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_snapshots_are_written_by_default(self):
        async def run():
            database = ModuleDatabase("demo", self.directory)
            await database.open()
            result = await database.save_snapshot("/api/x", {"a": 1})
            self.assertNotIn("skipped", result)
            self.assertEqual(snapshot_count(database), 1)
            await database.close()

        asyncio.run(run())

    def test_disabled_database_writes_no_snapshot_rows(self):
        async def run():
            database = ModuleDatabase("demo", self.directory, snapshots_enabled=False)
            await database.open()
            first = await database.save_snapshot("/api/x", {"a": 1})
            second = await database.save_snapshot("/api/y", {"b": 2})
            self.assertTrue(first["skipped"] and second["skipped"])
            self.assertEqual(snapshot_count(database), 0)
            self.assertEqual(await database.recent_snapshots(10), [])
            await database.close()

        asyncio.run(run())

    def test_disabled_database_still_stores_events_and_keeps_existing_snapshots(self):
        async def run():
            enabled = ModuleDatabase("demo", self.directory)
            await enabled.open()
            await enabled.save_snapshot("/api/old", {"old": True})
            await enabled.close()

            disabled = ModuleDatabase("demo", self.directory, snapshots_enabled=False)
            await disabled.open()
            self.assertTrue(await disabled.save_event("kind", "key-1", {"v": 1}))
            await disabled.save_snapshot("/api/new", {"new": True})
            self.assertEqual(snapshot_count(disabled), 1, "ранее сохранённый снимок не удаляется, новый не пишется")
            self.assertEqual((await disabled.counts())["events"], 1)
            await disabled.close()

        asyncio.run(run())


class BaseModuleSnapshotGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def module(self, enabled: bool) -> DemoModule:
        ctx = ModuleContext(api=None, core_db=self.core, data_dir=self.root / "modules")
        fake_settings = Settings(game_lsid="x", game_channel="c", snapshots_enabled=enabled)
        with patch("app.core.module.settings", fake_settings):
            return DemoModule(ctx)

    def test_disabled_module_skips_snapshot_but_still_registers_players(self):
        async def run():
            module = self.module(False)
            await module.initialize()
            await module.save_snapshot("/api/demo", {"login": "alice", "n": 1})
            self.assertEqual(snapshot_count(module.db), 0)
            self.assertIsNotNone(await self.core.get_player("alice"))
            await module.close()

        asyncio.run(run())

    def test_enabled_module_writes_snapshot_and_registers_players(self):
        async def run():
            module = self.module(True)
            await module.initialize()
            await module.save_snapshot("/api/demo", {"login": "bob", "n": 1})
            self.assertEqual(snapshot_count(module.db), 1)
            self.assertIsNotNone(await self.core.get_player("bob"))
            await module.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
