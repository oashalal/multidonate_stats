from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.database import CoreDatabase
from app.core.module import BaseModule, ModuleContext


class CountingModule(BaseModule):
    module_id = "counting"
    display_name = "Counting"
    interval_seconds = 0

    def __init__(self, ctx, stop_after: int):
        super().__init__(ctx)
        self.stop_after = stop_after
        self.calls = 0

    async def collect_once(self) -> None:
        self.calls += 1
        if self.calls >= self.stop_after:
            self._stopping.set()


class FlakyCore(CoreDatabase):
    """Core database whose run bookkeeping fails on the first call(s)."""

    def __init__(self, *args, fail_add: int = 0, fail_finish: int = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_add = fail_add
        self.fail_finish = fail_finish

    async def add_run(self, *args, **kwargs):
        if self.fail_add > 0:
            self.fail_add -= 1
            raise sqlite3.OperationalError("database is locked")
        return await super().add_run(*args, **kwargs)

    async def finish_run(self, *args, **kwargs):
        if self.fail_finish > 0:
            self.fail_finish -= 1
            raise sqlite3.OperationalError("database is locked")
        return await super().finish_run(*args, **kwargs)


class RunLoopResilienceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _run(self, *, fail_add=0, fail_finish=0, stop_after=2):
        async def go():
            core = FlakyCore(
                self.root / "core.sqlite3", fail_add=fail_add, fail_finish=fail_finish,
            )
            await core.open()
            module = CountingModule(
                ModuleContext(api=None, core_db=core, data_dir=self.root / "modules"),
                stop_after=stop_after,
            )
            await module.initialize()
            try:
                # Keep the pause between cycles tiny so the test runs instantly.
                with patch("app.core.module.MIN_INTERVAL_SECONDS", 0.01):
                    await asyncio.wait_for(module.run_forever(), timeout=5)
            finally:
                await module.close()
                await core.close()
            return module

        return asyncio.run(go())

    def test_failed_run_start_bookkeeping_does_not_stop_the_collector(self):
        module = self._run(fail_add=1)
        self.assertEqual(module.calls, 2)
        self.assertIsNotNone(module.last_success_at)

    def test_failed_run_finish_bookkeeping_does_not_stop_the_collector(self):
        module = self._run(fail_finish=1)
        self.assertEqual(module.calls, 2)
        self.assertIsNotNone(module.last_success_at)


if __name__ == "__main__":
    unittest.main()
