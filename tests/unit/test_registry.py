from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.module import BaseModule, ModuleContext
from app.core.registry import ModuleRegistry
from main import build_modules


class DummyModule(BaseModule):
    module_id = "dummy"

    async def collect_once(self):
        return None


class ModuleRegistryTests(unittest.TestCase):
    def test_register_get_all_and_duplicate_guard(self):
        context = ModuleContext(api=object(), core_db=object(), data_dir=Path("."))
        registry = ModuleRegistry()
        module = DummyModule(context)
        registry.register(module)
        self.assertIs(registry.get("dummy"), module)
        self.assertEqual(registry.ids(), ["dummy"])
        self.assertEqual(list(registry.all()), [module])
        with self.assertRaises(ValueError):
            registry.register(DummyModule(context))

    def test_module_discovery_loads_each_declared_module_package(self):
        with tempfile.TemporaryDirectory() as directory:
            context = ModuleContext(api=object(), core_db=object(), data_dir=Path(directory))
            registry = build_modules(context)
            self.assertEqual(registry.ids(), ["arena", "auction", "chat", "city", "crafts", "guilds", "mine", "quest", "twitch"])
            self.assertTrue(all(module.ctx is context for module in registry.all()))


if __name__ == "__main__":
    unittest.main()
