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

    def test_guild_hero_batch_size_is_validated(self):
        base = dict(game_lsid="x", game_channel="c")
        for value in (0, 201):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Settings(**base, guilds_hero_batch_size=value)
        config = Settings(**base, guilds_hero_batch_size=75)
        self.assertEqual(config.guilds_hero_batch_size, 75)

    def test_twitch_settings_are_validated_and_secret_is_hidden(self):
        base = dict(game_lsid="x", game_channel="c")
        for field, bad in (
            ("twitch_interval_seconds", 59), ("twitch_interval_seconds", 86401),
            ("twitch_followers_batch_size", 0), ("twitch_followers_batch_size", 201),
            ("twitch_followers_ttl_seconds", 299), ("twitch_followers_ttl_seconds", 604801),
            ("twitch_request_gap_seconds", 0.05),
        ):
            with self.subTest(field=field, value=bad):
                with self.assertRaises(ValueError):
                    Settings(**base, **{field: bad})
        config = Settings(
            **base, twitch_client_id="public-id", twitch_client_secret="very-secret",
            twitch_interval_seconds=120, twitch_followers_batch_size=10,
            twitch_followers_ttl_seconds=600, twitch_request_gap_seconds=0.2,
        )
        self.assertTrue(config.twitch_configured)
        self.assertNotIn("very-secret", repr(config))
        self.assertNotIn("public-id", repr(config))
        self.assertFalse(Settings(**base, twitch_client_id="id", twitch_client_secret="").twitch_configured)
        self.assertFalse(Settings(**base, twitch_client_id="", twitch_client_secret="s").twitch_configured)
        self.assertTrue(Settings(**base, twitch_client_id="id", twitch_app_token="t").twitch_configured)
        self.assertFalse(Settings(**base, twitch_client_id="", twitch_app_token="t").twitch_configured)
        from app.core.config import clean_token
        self.assertEqual([clean_token(v) for v in ("Bearer abc", " oauth:abc ", "abc", "")], ["abc", "abc", "abc", ""])

    def test_twitch_is_in_the_default_module_list(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ):
            os.environ.pop("ENABLED_MODULES", None)
            self.assertIn("twitch", Settings(game_lsid="x", game_channel="c").enabled_modules)

    def test_arena_settings_and_default_module_are_configurable(self):
        base = dict(game_lsid="x", game_channel="c")
        for field, bad in (
            ("arena_interval_seconds", 9), ("arena_interval_seconds", 86401),
            ("arena_start_fight_id", 0),
        ):
            with self.subTest(field=field, value=bad):
                with self.assertRaises(ValueError):
                    Settings(**base, **{field: bad})
        config = Settings(
            **base, game_origin="https://legiongame.gg",
            arena_interval_seconds=60, arena_start_fight_id=3250,
        )
        self.assertEqual(config.game_origin, "https://legiongame.gg")
        self.assertEqual(config.arena_start_fight_id, 3250)

    def test_arena_is_in_the_default_module_list(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ):
            os.environ.pop("ENABLED_MODULES", None)
            self.assertIn("arena", Settings(game_lsid="x", game_channel="c").enabled_modules)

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
