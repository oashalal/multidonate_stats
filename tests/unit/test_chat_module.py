from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.core.http_client import GameApiError
from app.modules.chat.module import ChatModule
from app.web.api import router as public_router


class FakeApi:
    def __init__(self):
        self.responses = {"city": [], "mine": []}
        self.calls: list[str] = []

    async def get_json(self, path: str, params=None):
        self.calls.append(path)
        room = parse_qs(urlsplit(path).query).get("room", [""])[0]
        if self.responses[room]:
            response = self.responses[room].pop(0)
            if isinstance(response, BaseException):
                raise response
            return response
        return {"ok": True, "chat": [], "chatDel": [], "c": 0}


class ChatModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())
        self.api = FakeApi()
        self.module = ChatModule(
            ModuleContext(api=self.api, core_db=self.core, data_dir=self.root / "modules"),
            max_db_bytes=2 * 1024 * 1024,
        )
        asyncio.run(self.module.initialize())

    def tearDown(self):
        asyncio.run(self.module.close())
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def feed(self, room, messages=(), *, cursor=1, deleted=()):
        self.api.responses[room].append({
            "ok": True,
            "chat": list(messages),
            "chatDel": list(deleted),
            "c": cursor,
            "unexpected_private": "must not be stored",
        })

    def test_collects_only_public_allowlisted_messages_and_deduplicates_mentions(self):
        self.feed("city", [
            {"id": 1, "l": "alpha", "n": "Alpha", "t": "hello @beta and @BETA @unknown", "at": 1794268800000, "extra": "drop"},
            {"id": 2, "l": "beta", "n": "Beta", "t": "reply @alpha @beta", "at": 1794268860000},
            {"id": 3, "l": "gamma", "t": "event", "at": 1794268860000, "ev": True},
            {"id": 4, "l": "gamma", "t": "system", "at": 1794268860000, "sys": True},
            {"id": 5, "l": "gamma", "t": "direct", "at": 1794268860000, "k": "dm"},
            {"id": 6, "l": "gamma", "t": "guild", "at": 1794268860000, "tb": "gl"},
            {"id": 7, "l": "not valid!", "t": "invalid sender", "at": 1794268860000},
            {"id": 8, "l": "gamma", "t": "unknown category", "at": 1794268860000, "k": "unknown"},
        ])
        self.feed("mine", [
            {"id": "mine-1", "l": "delta", "n": "Delta", "t": "mine @alpha", "at": 1794268920000, "rm": "mine"}
        ], cursor=3)

        asyncio.run(self.module.collect_once())

        db = self.module.db.db
        rows = db.execute("SELECT room, message_id, sender_login, message_text FROM chat_messages ORDER BY message_id").fetchall()
        self.assertEqual([(r["room"], r["message_id"], r["sender_login"]) for r in rows], [
            ("city", "1", "alpha"), ("city", "2", "beta"), ("mine", "mine-1", "delta")
        ])
        mentions = db.execute(
            "SELECT target_login, COUNT(*) AS n FROM chat_mentions GROUP BY target_login ORDER BY target_login"
        ).fetchall()
        self.assertEqual([(r["target_login"], r["n"]) for r in mentions], [
            ("alpha", 2), ("beta", 1), ("unknown", 1)
        ])
        self.assertIsNotNone(asyncio.run(self.core.get_player("alpha")))
        self.assertIsNotNone(asyncio.run(self.core.get_player("beta")))
        self.assertIsNotNone(asyncio.run(self.core.get_player("delta")))
        chat_activity = asyncio.run(self.core.get_player_activity("alpha"))
        self.assertGreaterEqual(chat_activity["interaction_count"], 1)
        self.assertTrue(any(event["source"] == "chat" and event["kind"] == "interaction"
                            for event in chat_activity["events"]))
        self.assertIsNone(asyncio.run(self.core.get_player("unknown")))
        self.assertIsNone(asyncio.run(self.core.get_player("gamma")))

        saved = db.execute("SELECT * FROM chat_messages WHERE message_id='1'").fetchone()
        self.assertNotIn("extra", dict(saved).keys())
        table_names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("unexpected_private", table_names)

    def test_initialization_reconciles_legacy_duplicate_chat_activity(self):
        db = self.module.db.db
        db.execute(
            """
            INSERT INTO chat_messages(
                room, message_id, sender_login, display_name, message_text,
                message_kind, sent_at, received_at
            ) VALUES('city', 'legacy-1', 'alpha', 'Alpha', 'hello', 'general',
                     '2026-11-10T10:00:00.000+00:00', '2026-11-10T10:00:01.000+00:00')
            """
        )
        db.execute("DELETE FROM chat_meta WHERE key='activity_dedup_v1'")
        db.commit()
        asyncio.run(self.core.record_player_activity([
            ("alpha", "2026-11-10T10:00:00+00:00")
            for _ in range(25)
        ], "chat"))

        asyncio.run(self.module.on_initialize())

        activity = asyncio.run(self.core.get_player_activity("alpha"))
        self.assertEqual(activity["public_message_count"], 1)

    def test_repeated_feed_delivery_does_not_inflate_public_message_activity(self):
        message = {
            "id": "stable-message",
            "l": "alpha",
            "n": "Alpha",
            "t": "original text",
            "at": 1794268800000,
        }
        self.feed("city", [message], cursor=10)
        asyncio.run(self.module.collect_once())

        # The same message can be present again in a later feed response.
        self.feed("city", [{**message, "t": "corrected text"}], cursor=11)
        asyncio.run(self.module.collect_once())

        stored = self.module.db.db.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE room='city' AND message_id='stable-message'"
        ).fetchone()[0]
        activity = asyncio.run(self.core.get_player_activity("alpha"))

        self.assertEqual(stored, 1)
        self.assertEqual(activity["public_message_count"], 1)
        self.assertEqual(activity["interaction_count"], 1)
        updated = self.module.db.db.execute(
            "SELECT message_text FROM chat_messages WHERE room='city' AND message_id='stable-message'"
        ).fetchone()[0]
        self.assertEqual(updated, "corrected text")

    def test_cursor_is_used_for_incremental_get_and_deletions_remove_mentions(self):
        self.feed("city", [
            {"id": 11, "l": "alpha", "t": "hello @beta", "at": 1794268800000}
        ], cursor=45)
        asyncio.run(self.module.collect_once())
        self.feed("city", [], cursor=46, deleted=[11])
        asyncio.run(self.module.collect_once())

        self.assertTrue(any("?room=city&c=45" in path for path in self.api.calls))
        self.assertEqual(self.module.db.db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0], 0)
        self.assertEqual(self.module.db.db.execute("SELECT COUNT(*) FROM chat_mentions").fetchone()[0], 0)

    def test_single_room_failure_does_not_fail_other_public_room(self):
        self.api.responses["city"].append(
            GameApiError("/c/channel/api/chat/feed: HTTP 403; проверьте права доступа")
        )
        self.feed("mine", [
            {"id": "mine-ok", "l": "alpha", "t": "message from mine", "at": 1794268800000}
        ], cursor=2)

        asyncio.run(self.module.collect_once())

        rows = self.module.db.db.execute(
            "SELECT room, message_id FROM chat_messages"
        ).fetchall()
        self.assertEqual([(row["room"], row["message_id"]) for row in rows], [("mine", "mine-ok")])
        self.assertEqual(
            self.module.db.db.execute("SELECT cursor FROM chat_cursors WHERE room='mine'").fetchone()[0],
            2,
        )

    def test_cycle_error_contains_safe_causes_when_both_rooms_fail(self):
        self.api.responses["city"].append(GameApiError("/api/chat/feed: HTTP 403"))
        self.api.responses["mine"].append(GameApiError("/api/chat/feed: HTTP 429"))

        with self.assertRaisesRegex(GameApiError, r"city:.*403.*mine:.*429"):
            asyncio.run(self.module.collect_once())

    def test_word_tokenizer_normalizes_case_and_handles_cyrillic_and_punctuation(self):
        self.assertEqual(
            ChatModule._tokenize_words("ПРИВЕТ, привет! Ёлка 42 foo_bar"),
            ["привет", "привет", "ёлка", "foo", "bar"],
        )

    def test_word_index_counts_occurrences_by_room_and_exact_search_uses_index(self):
        rows = [
            ("city", "w1", "alpha", "Alpha", "Привет, мир! привет", "general", None, "2026-11-13T10:00:00+00:00"),
            ("mine", "w2", "beta", "Beta", "МИР и привет", "general", None, "2026-11-13T10:01:00+00:00"),
            ("city", "w3", "alpha", "Alpha", "привет мир", "general", None, "2026-11-13T10:02:00+00:00"),
        ]
        self.module.db.db.executemany(
            """INSERT INTO chat_messages(
                   room,message_id,sender_login,display_name,message_text,
                   message_kind,sent_at,received_at
               ) VALUES(?,?,?,?,?,?,?,?)""",
            rows,
        )
        self.module.db.db.commit()
        indexed_at = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
        self.module._rebuild_word_index(indexed_at)

        result = self.module.search_word("ПРИВЕТ!")
        self.assertEqual(result["word"], "привет")
        self.assertEqual(result["total_count"], 4)
        self.assertEqual(result["city_count"], 3)
        self.assertEqual(result["mine_count"], 1)
        self.assertEqual(result["message_count"], 3)
        self.assertTrue(result["found"])

        dashboard = asyncio.run(self.module.normalized_view(20))
        self.assertEqual(dashboard["word_index"]["indexed_at"], indexed_at.isoformat(timespec="milliseconds"))
        self.assertEqual(dashboard["word_index"]["unique_words"], 2)
        self.assertEqual(dashboard["top_words"][0]["word"], "привет")

    def test_tokenizer_excludes_prepositions_pronouns_particles_and_common_adverbs(self):
        text = "не в я на к у и он она мне это там тут уже очень просто игрок игроки"
        self.assertEqual(
            ChatModule._tokenize_words(text),
            ["игрок", "игроки"],
        )

    def test_stopword_search_is_reported_as_excluded_and_index_version_forces_rebuild(self):
        self.module.word_index_interval_seconds = 900
        start = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
        self.module._rebuild_word_index(start)
        self.assertFalse(self.module._maybe_rebuild_word_index(start + timedelta(seconds=10)))

        self.module.db.db.execute(
            "UPDATE chat_meta SET value='1' WHERE key='word_index_version'"
        )
        self.module.db.db.commit()
        self.assertTrue(self.module._maybe_rebuild_word_index(start + timedelta(seconds=11)))

        result = self.module.search_word("НЕ!")
        self.assertTrue(result["excluded"])
        self.assertFalse(result["found"])
        self.assertEqual(result["total_count"], 0)

    def test_word_index_rebuild_obeys_configured_interval(self):
        self.module.word_index_interval_seconds = 900
        start = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(self.module._maybe_rebuild_word_index(start))
        self.assertFalse(self.module._maybe_rebuild_word_index(start + timedelta(seconds=899)))
        self.assertTrue(self.module._maybe_rebuild_word_index(start + timedelta(seconds=900)))

    def test_word_search_api_reads_precomputed_counts_and_validates_single_word(self):
        self.module._rebuild_word_index(datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc))

        class Registry:
            def all(inner_self):
                return [self.module]

            def get(inner_self, module_id):
                return self.module if module_id == "chat" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        client = TestClient(app)
        try:
            with patch.object(self.module, "_rebuild_word_index", side_effect=AssertionError("request must not reindex")):
                response = client.get("/api/modules/chat/words?word=hello")
                invalid = client.get("/api/modules/chat/words?word=hello%20world")
        finally:
            client.close()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total_count"], 0)
        self.assertEqual(invalid.status_code, 400)

    def test_word_index_suggests_prefix_and_returns_latest_15_exact_word_messages(self):
        base = datetime(2026, 11, 13, 10, 0, tzinfo=timezone.utc)
        rows = [
            (
                "city", f"word-{index:02d}", f"player{index:02d}", f"Player {index:02d}",
                f"слово слово в сообщении {index}", "general",
                (base + timedelta(minutes=index)).isoformat(timespec="milliseconds"),
                (base + timedelta(minutes=index, seconds=1)).isoformat(timespec="milliseconds"),
            )
            for index in range(18)
        ]
        rows.append((
            "mine", "related-word", "other", "Other", "словесный пример", "general",
            (base + timedelta(minutes=30)).isoformat(timespec="milliseconds"),
            (base + timedelta(minutes=30, seconds=1)).isoformat(timespec="milliseconds"),
        ))
        self.module.db.db.executemany(
            """INSERT INTO chat_messages(
                   room,message_id,sender_login,display_name,message_text,
                   message_kind,sent_at,received_at
               ) VALUES(?,?,?,?,?,?,?,?)""",
            rows,
        )
        self.module.db.db.commit()
        self.module._rebuild_word_index(base + timedelta(hours=1))

        suggestions = self.module.suggest_words("СЛО")
        self.assertEqual(
            [item["word"] for item in suggestions["suggestions"]],
            ["слово", "словесный"],
        )
        result = self.module.search_word("СЛОВО!")
        self.assertEqual(result["total_count"], 36)
        self.assertEqual(result["message_count"], 18)
        self.assertEqual(len(result["messages"]), 15)
        self.assertEqual(result["messages"][0]["message_id"], "word-17")
        self.assertEqual(result["messages"][-1]["message_id"], "word-03")
        self.assertTrue(all("слово" in ChatModule._tokenize_words(row["message_text"]) for row in result["messages"]))
        self.assertNotIn("related-word", [row["message_id"] for row in result["messages"]])

    def test_word_suggestion_api_uses_the_existing_index(self):
        self.module.db.db.execute(
            """INSERT INTO chat_messages(
                   room,message_id,sender_login,display_name,message_text,
                   message_kind,sent_at,received_at
               ) VALUES('city','suggest-1','alpha','Alpha','приключение приключение привет','general',NULL,
                        '2026-11-13T10:00:00+00:00')"""
        )
        self.module.db.db.commit()
        self.module._rebuild_word_index()

        class Registry:
            def all(inner_self):
                return [self.module]

            def get(inner_self, module_id):
                return self.module if module_id == "chat" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        client = TestClient(app)
        try:
            with patch.object(self.module, "_rebuild_word_index", side_effect=AssertionError("request must not reindex")):
                response = client.get("/api/modules/chat/words/suggest?q=при")
                invalid = client.get("/api/modules/chat/words/suggest?q=при%20вет")
        finally:
            client.close()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["suggestions"][0]["word"], "приключение")
        self.assertEqual(invalid.status_code, 400)

    def test_hourly_timeline_contains_24_utc_buckets(self):
        now = datetime.now(timezone.utc)
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        first_hour = current_hour - timedelta(hours=23)
        rows = [
            ("city", "hour-first", "alpha", "Alpha", "first", "general",
             first_hour.isoformat(timespec="milliseconds"), now.isoformat(timespec="milliseconds")),
            ("mine", "hour-last", "beta", "Beta", "last", "general",
             current_hour.isoformat(timespec="milliseconds"), now.isoformat(timespec="milliseconds")),
        ]
        self.module.db.db.executemany(
            """
            INSERT INTO chat_messages(
                room, message_id, sender_login, display_name, message_text,
                message_kind, sent_at, received_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.module.db.db.commit()

        dashboard = asyncio.run(self.module.normalized_view(20))
        hourly = dashboard["hourly_timeline"]

        self.assertEqual(len(hourly), 24)
        self.assertEqual(hourly[0]["hour"], first_hour.isoformat(timespec="minutes"))
        self.assertEqual(hourly[-1]["hour"], current_hour.isoformat(timespec="minutes"))
        self.assertEqual(hourly[0]["messages"], 1)
        self.assertEqual(hourly[-1]["messages"], 1)

    def test_successful_feed_without_chat_field_is_treated_as_empty_delta(self):
        # When no new messages arrive, the game may omit the chat block entirely.
        self.api.responses["city"].append({"ok": True, "c": 15})
        self.api.responses["mine"].append({"ok": True, "c": 22})

        asyncio.run(self.module.collect_once())

        cursors = {
            row["room"]: row["cursor"]
            for row in self.module.db.db.execute("SELECT room, cursor FROM chat_cursors")
        }
        self.assertEqual(cursors, {"city": 15, "mine": 22})
        self.assertEqual(
            self.module.db.db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0],
            0,
        )

    def test_explicit_non_list_chat_field_is_still_rejected(self):
        self.api.responses["city"].append({"ok": True, "chat": None, "c": 1})
        self.api.responses["mine"].append({"ok": True, "chat": "not-a-list", "c": 1})

        with self.assertRaisesRegex(GameApiError, "неверный формат"):
            asyncio.run(self.module.collect_once())

    def test_dashboard_rankings_are_capped_at_ten_players(self):
        base_time = 1794268800000
        messages = [
            {
                "id": f"rank-{index}",
                "l": f"author{index:02d}",
                "n": f"Author {index:02d}",
                "t": f"hello @target{index:02d}",
                "at": base_time + index * 60_000,
            }
            for index in range(12)
        ]
        self.feed("city", messages, cursor=100)
        asyncio.run(self.module.collect_once())

        dashboard = asyncio.run(self.module.normalized_view(200))

        self.assertEqual(len(dashboard["top_senders"]), 10)
        self.assertEqual(len(dashboard["top_pinged"]), 10)

    def test_player_profile_returns_only_ten_latest_messages_and_pings(self):
        base_time = 1794268800000
        own_messages = [
            {
                "id": f"own-{index:02d}",
                "l": "alpha",
                "n": "Alpha",
                "t": f"own message {index:02d}",
                "at": base_time + index * 1000,
            }
            for index in range(12)
        ]
        incoming_pings = [
            {
                "id": f"ping-{index:02d}",
                "l": f"sender{index:02d}",
                "n": f"Sender {index:02d}",
                "t": f"@alpha ping {index:02d}",
                "at": base_time + (12 + index) * 1000,
            }
            for index in range(12)
        ]
        self.feed("city", own_messages + incoming_pings, cursor=100)
        asyncio.run(self.module.collect_once())

        profile = asyncio.run(self.module.player_profile("alpha"))

        self.assertEqual(len(profile["messages"]), 10)
        self.assertEqual(profile["messages"][0]["message_text"], "own message 11")
        self.assertEqual(profile["messages"][-1]["message_text"], "own message 02")
        self.assertEqual(len(profile["pings"]), 10)
        self.assertEqual(profile["pings"][0]["message_text"], "@alpha ping 11")
        self.assertEqual(profile["pings"][-1]["message_text"], "@alpha ping 02")

    def test_timelines_use_requested_local_timezone_for_day_and_hour_boundaries(self):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = cls(2026, 11, 11, 23, 15, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        rows = [
            ("city", "before-local-midnight", "alpha", "Alpha", "late", "general",
             "2026-11-11T21:30:00.000+00:00", "2026-11-11T23:15:00.000+00:00"),
            ("city", "after-local-midnight", "beta", "Beta", "early", "general",
             "2026-11-11T22:30:00.000+00:00", "2026-11-11T23:15:00.000+00:00"),
        ]
        self.module.db.db.executemany(
            """
            INSERT INTO chat_messages(
                room, message_id, sender_login, display_name, message_text,
                message_kind, sent_at, received_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.module.db.db.commit()

        with patch("app.modules.chat.module.datetime", FrozenDateTime):
            dashboard = asyncio.run(
                self.module.normalized_view(20, timezone_name="Europe/Vilnius")
            )

        days = {row["date"]: row["messages"] for row in dashboard["timeline"]}
        self.assertEqual(days["2026-11-11"], 1)
        self.assertEqual(days["2026-11-12"], 1)

        hours = {row["hour"]: row["messages"] for row in dashboard["hourly_timeline"]}
        self.assertEqual(hours["2026-11-11T23:00+02:00"], 1)
        self.assertEqual(hours["2026-11-12T00:00+02:00"], 1)

    def test_profile_and_dashboard_aggregate_messages_and_pings(self):
        self.feed("city", [
            {"id": 21, "l": "alpha", "n": "Alpha", "t": "hello @beta @unknown", "at": 1794268800000},
            {"id": 22, "l": "beta", "n": "Beta", "t": "hi @alpha", "at": 1794268860000},
            {"id": 23, "l": "alpha", "n": "Alpha", "t": "another message", "at": 1794268920000},
        ], cursor=70)
        asyncio.run(self.module.collect_once())

        profile = asyncio.run(self.module.player_profile("alpha"))
        self.assertTrue(profile["available"])
        self.assertEqual(profile["stats"], {"messages_sent": 2, "pings_received": 1, "pings_sent": 2})
        self.assertEqual(len(profile["messages"]), 2)
        self.assertEqual(profile["pings"][0]["sender_login"], "beta")

        dashboard = asyncio.run(self.module.normalized_view(20))
        self.assertEqual(dashboard["counts"], {"messages": 3, "senders": 2, "mentions": 3})
        self.assertEqual(dashboard["top_senders"][0]["sender_login"], "alpha")
        unknown_ping = next(item for item in dashboard["top_pinged"] if item["login"] == "unknown")
        self.assertFalse(unknown_ping["known_player"])
        self.assertEqual(len(dashboard["timeline"]), 30)
        self.assertGreater(dashboard["storage"]["limit_bytes"], 0)

    def test_chat_normalized_api_accepts_and_validates_timezone(self):
        class Registry:
            def all(inner_self):
                return [self.module]

            def get(inner_self, module_id):
                return self.module if module_id == "chat" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        client = TestClient(app)
        try:
            valid = client.get("/api/modules/chat/normalized?tz=Europe%2FVilnius")
            invalid = client.get("/api/modules/chat/normalized?tz=Not%2FAZone")
        finally:
            client.close()

        self.assertEqual(valid.status_code, 200)
        self.assertEqual(len(valid.json()["timeline"]), 30)
        self.assertEqual(invalid.status_code, 400)

    def test_public_player_api_exposes_chat_section_for_known_sender(self):
        self.feed("city", [
            {"id": 31, "l": "alpha", "n": "Alpha", "t": "message @beta", "at": 1794268800000}
        ])
        asyncio.run(self.module.collect_once())

        class Registry:
            def all(inner_self):
                return [self.module]

            def get(inner_self, module_id):
                return self.module if module_id == "chat" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        app.state.core_db = self.core
        client = TestClient(app)
        try:
            response = client.get("/api/players/alpha")
        finally:
            client.close()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["modules"]["chat"]["stats"]["messages_sent"], 1)

    def test_player_fields_api_selects_chat_data_from_real_databases(self):
        self.feed("city", [{"id": 31, "l": "alpha", "n": "Alpha", "t": "hello", "at": 1794268800000}])
        asyncio.run(self.module.collect_once())

        class Registry:
            def get(inner_self, module_id):
                return self.module if module_id == "chat" else None

        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = Registry()
        app.state.core_db = self.core
        with TestClient(app) as client:
            response = client.get("/api/players/alpha/fields", params={
                "fields": "player.login,modules.chat.stats.messages_sent"
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "player": {"login": "alpha"},
            "modules": {"chat": {"stats": {"messages_sent": 1}}},
        })

    def test_database_cap_prunes_oldest_rows_and_keeps_physical_file_bounded(self):
        long_text = "x" * 2500
        for room in ("city", "mine"):
            messages = [
                {"id": f"{room}-{index}", "l": f"player{index % 20}", "t": long_text, "at": 1794268800000 + index}
                for index in range(500)
            ]
            self.feed(room, messages, cursor=500)
        asyncio.run(self.module.collect_once())

        physical_size = self.module._database_bytes()
        self.assertLessEqual(physical_size, self.module.max_db_bytes)
        remaining = self.module.db.db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        self.assertGreater(remaining, 0)
        self.assertLess(remaining, 1000)


if __name__ == "__main__":
    unittest.main()
