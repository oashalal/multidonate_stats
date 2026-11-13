from __future__ import annotations

import unittest

from app.core.config import Settings, _env_bool


class DebugSettingsTests(unittest.TestCase):
    def test_passwords_are_not_in_settings_repr(self):
        config = Settings(
            game_lsid="game-session-secret",
            game_channel="channel",
            debug_password="private-debug-password",
        )
        rendered = repr(config)
        self.assertNotIn("game-session-secret", rendered)
        self.assertNotIn("private-debug-password", rendered)

    def test_debug_session_ttl_is_validated(self):
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", debug_session_ttl_seconds=59)
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", debug_session_ttl_seconds=86401)

    def test_chat_storage_and_polling_settings_are_validated(self):
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", chat_interval_seconds=4)
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", chat_db_max_bytes=1024)
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", chat_word_index_interval_seconds=59)
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", chat_word_index_interval_seconds=604801)
        config = Settings(game_lsid="x", game_channel="c", chat_interval_seconds=15, chat_db_max_bytes=2 * 1024 * 1024, chat_word_index_interval_seconds=600)
        self.assertEqual(config.chat_interval_seconds, 15)
        self.assertEqual(config.chat_db_max_bytes, 2 * 1024 * 1024)
        self.assertEqual(config.chat_word_index_interval_seconds, 600)

    def test_boolean_environment_parser_accepts_explicit_values(self):
        self.assertTrue(_env_bool_from_value("yes"))
        self.assertFalse(_env_bool_from_value("off"))
        with self.assertRaises(ValueError):
            _env_bool_from_value("sometimes")


def _env_bool_from_value(value: str) -> bool:
    import os
    from unittest.mock import patch
    with patch.dict(os.environ, {"TEST_BOOL_VALUE": value}):
        return _env_bool("TEST_BOOL_VALUE")


if __name__ == "__main__":
    unittest.main()
