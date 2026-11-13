from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.mine.module import MineModule


class MineCardMergeTests(unittest.TestCase):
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

    def _save(self, cards):
        public = self.module._public_payload({"lk": cards})["lk"]
        asyncio.run(self.module._save_player_cards(public))

    def test_partial_card_keeps_previously_seen_gear_look_and_awards(self):
        self._save({
            "alice": {
                "n": "alice", "lv": 7, "pk": 2,
                "g": {"w": "censer"}, "lk": {"eyes": "void"},
                "aw": [{"id": "pioneer"}],
            },
        })
        # A later card that omits gear/look/awards must not erase what was seen before.
        self._save({"alice": {"n": "alice", "lv": 8}})

        profile = asyncio.run(self.module.player_profile("alice"))["profile"]
        self.assertEqual(profile["level"], 8)
        self.assertEqual(profile["pickaxe_level"], 2)
        self.assertEqual(profile["gear"], {"w": "censer"})
        self.assertEqual(profile["appearance"], {"eyes": "void"})
        self.assertEqual(profile["awards"], [{"id": "pioneer"}])

    def test_new_values_replace_old_ones_and_empty_awards_are_respected(self):
        self._save({
            "alice": {"n": "alice", "g": {"w": "censer"}, "aw": [{"id": "pioneer"}]},
        })
        self._save({
            "alice": {"n": "alice", "g": {"w": "bow"}, "aw": []},
        })

        profile = asyncio.run(self.module.player_profile("alice"))["profile"]
        self.assertEqual(profile["gear"], {"w": "bow"})
        self.assertEqual(profile["awards"], [])


if __name__ == "__main__":
    unittest.main()
