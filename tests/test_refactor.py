"""Regression tests for defects fixed during the review/refactoring pass."""
from __future__ import annotations

import ast
import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from app.core.config import Settings
from app.core.database import CoreDatabase
from app.core.http_client import GameApiClient, GameApiError
from app.core.module import ModuleContext
from app.core.utils import bool_to_int, is_number, like_escape
from app.modules.auction.module import AuctionModule
from app.modules.mine.module import MineModule
from app.modules.quest import module as quest_module
from app.modules.quest.module import QuestModule

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def ctx(self, api=None):
        return ModuleContext(api=api, core_db=self.core, data_dir=self.root / "modules")


class UtilsTests(unittest.TestCase):
    def test_helpers(self):
        self.assertTrue(is_number(1) and is_number(1.5))
        self.assertFalse(is_number(True) or is_number("1") or is_number(None))
        self.assertEqual([bool_to_int(True), bool_to_int(False), bool_to_int(None), bool_to_int(1)], [1, 0, None, None])
        self.assertEqual(like_escape("a_b%c\\"), "a\\_b\\%c\\\\")


class MainEntrypointTests(unittest.TestCase):
    def test_python_main_py_actually_starts_the_server(self):
        # README tells users to run `python main.py`; without a __main__ block it exits silently.
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        guards = [n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.dump(n.test)]
        self.assertTrue(guards, "main.py must contain an `if __name__ == '__main__'` block")
        self.assertIn("uvicorn", ast.dump(guards[0]))


class ConfigTests(unittest.TestCase):
    def test_bad_numeric_env_has_readable_error(self):
        import os
        from app.core import config
        os.environ["WEB_PORT"] = "not-a-number"
        try:
            with self.assertRaises(ValueError) as ctx:
                config._env_int("WEB_PORT", 8088)
            self.assertIn("WEB_PORT", str(ctx.exception))
        finally:
            del os.environ["WEB_PORT"]

    def test_new_settings_are_validated(self):
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", snapshot_retention_days=-1)
        with self.assertRaises(ValueError):
            Settings(game_lsid="x", game_channel="c", sse_idle_timeout_seconds=1)


class PlayerSearchTests(Base):
    def test_cyrillic_display_names_are_found_case_insensitively(self):
        async def run():
            await self.core.add_players({"ivan01": "Иван Грозный", "mary": "Mary"}, "auction")
            found, total = await self.core.list_players("иван")
            self.assertEqual([p["login"] for p in found], ["ivan01"])
            self.assertEqual(total, 1)
            found, _ = await self.core.list_players("ГРОЗ")
            self.assertEqual([p["login"] for p in found], ["ivan01"])
            found, _ = await self.core.list_players("MARY")
            self.assertEqual([p["login"] for p in found], ["mary"])
        asyncio.run(run())

    def test_player_list_is_globally_alphabetical_before_pagination(self):
        async def run():
            await self.core.add_players({
                "yana": "Яна",
                "yozh": "Ёж",
                "zhanna": "Жанна",
                "eva": "Ева",
                "alisa2": "алиса",
                "alisa1": "Алиса",
            }, "auction")

            first_page, total = await self.core.list_players(limit=3, offset=0)
            second_page, _ = await self.core.list_players(limit=3, offset=3)
            ordered = [p["display_name"] for p in first_page + second_page]

            self.assertEqual(total, 6)
            self.assertEqual(ordered, ["Алиса", "алиса", "Ева", "Ёж", "Жанна", "Яна"])
        asyncio.run(run())

    def test_wildcards_typed_by_user_are_literal(self):
        async def run():
            await self.core.add_players({"alice": "Alice", "a_b": "A_B"}, "auction")
            found, _ = await self.core.list_players("%")
            self.assertEqual(found, [])
            found, _ = await self.core.list_players("a_b")
            self.assertEqual([p["login"] for p in found], ["a_b"])
        asyncio.run(run())

    def test_add_players_keeps_existing_display_name_when_none_given(self):
        async def run():
            await self.core.add_players({"bob": "Bob"}, "auction")
            await self.core.add_players({"bob"}, "mine")
            player = await self.core.get_player("bob")
            self.assertEqual(player["display_name"], "Bob")
            self.assertEqual({s["source"] for s in player["sources"]}, {"auction", "mine"})
        asyncio.run(run())


class AuctionProfileTests(Base):
    LOTS = [
        {"id": "1", "s": "a_b", "sn": "A_B", "i": "sword", "n": 1, "p": 10},
        {"id": "2", "s": "axb", "sn": "AXB", "i": "shield", "n": 1, "p": 20},
    ]

    def test_underscore_in_login_does_not_pull_other_sellers_lots(self):
        async def run():
            auction = AuctionModule(self.ctx())
            await auction.initialize()
            await auction._ingest_auction(auction._shared_payload({"ok": True, "lots": self.LOTS}))
            profile = await auction.player_profile("a_b")
            self.assertEqual([h["lot_id"] for h in profile["history"]], ["1"])
            self.assertEqual([l["lot_id"] for l in profile["lots"]], ["1"])
            await auction.close()
        asyncio.run(run())

    def test_legacy_observations_get_seller_backfilled(self):
        async def run():
            ctx = self.ctx()
            auction = AuctionModule(ctx)
            await auction.initialize()
            db = auction.db.db
            # Simulate a database created before the seller_login column existed.
            db.execute("DROP INDEX IF EXISTS idx_auction_lot_obs_seller")
            db.execute("ALTER TABLE auction_lot_observations DROP COLUMN seller_login")
            db.execute(
                "INSERT INTO auction_lot_observations(lot_id,payload_hash,first_seen_at,last_seen_at,seen_count,payload_json) "
                "VALUES('9','h','t','t',1,?)", (json.dumps({"id": "9", "s": "oldseller", "i": "x", "p": 5}),))
            db.commit()
            await auction.close()
            again = AuctionModule(ctx)
            await again.initialize()
            row = again.db.db.execute("SELECT seller_login FROM auction_lot_observations WHERE lot_id='9'").fetchone()
            self.assertEqual(row[0], "oldseller")
            await again.close()
        asyncio.run(run())

    def test_price_points_expose_documented_aliases(self):
        async def run():
            auction = AuctionModule(self.ctx())
            await auction.initialize()
            await auction._ingest_auction({"hist": {"sword": [[120, 3, 0, 1700000000000]]}})
            point = (await auction.normalized_view(5))["price_points"][0]
            self.assertEqual((point["price"], point["enhancement"]), (120, 3))
            await auction.close()
        asyncio.run(run())


class MineLeaderboardTests(Base):
    def test_current_board_does_not_mix_in_players_who_dropped_out(self):
        async def run():
            mine = MineModule(self.ctx())
            await mine.initialize()

            def board(*rows):
                return {"seed": "s", "n": 5, "top": [list(r) for r in rows]}

            # Force both snapshots into the same clock millisecond. The
            # current board must still exclude Carol and the older Alice/Bob rows.
            fixed_now = "2026-11-11T17:00:00.000+00:00"
            with patch("app.modules.mine.module.utc_now", return_value=fixed_now):
                await mine._save_floor(board(("alice", 100), ("bob", 90), ("carol", 80)), {})
                # Next cycle: bob moved up, carol fell out of the list entirely.
                await mine._save_floor(board(("bob", 150), ("alice", 100)), {})
            view = await mine.normalized_view(10)
            self.assertEqual([(r["place"], r["login"]) for r in view["leaderboard"]], [(1, "bob"), (2, "alice")])
            await mine.close()
        asyncio.run(run())

    def test_unchanged_board_is_still_current(self):
        async def run():
            mine = MineModule(self.ctx())
            await mine.initialize()
            floor = {"seed": "s", "n": 1, "top": [["alice", 5], ["bob", 4]]}
            await mine._save_floor(floor, {})
            await asyncio.sleep(0.01)
            await mine._save_floor(floor, {})
            view = await mine.normalized_view(10)
            self.assertEqual([r["login"] for r in view["leaderboard"]], ["alice", "bob"])
            await mine.close()
        asyncio.run(run())

    def test_public_payload_drops_non_scalar_values_in_known_keys(self):
        data = {"here": {"x": 1}, "hw": 3, "st": {"n": 1, "hist": [{"floor": {"a": 1}, "players": 2, "top": []}]}}
        clean = MineModule._public_payload(data)
        self.assertNotIn("here", clean)
        self.assertEqual(clean["hw"], 3)
        self.assertEqual(clean["st"]["hist"], [{"players": 2, "top": []}])


class SnapshotRetentionTests(Base):
    def test_old_snapshots_are_pruned_and_recent_kept(self):
        async def run():
            auction = AuctionModule(self.ctx())
            await auction.initialize()
            await auction.db.save_snapshot("/api/auction", {"a": 1})
            await auction.db.save_snapshot("/api/auction", {"a": 2})
            old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="milliseconds")
            auction.db.db.execute("UPDATE snapshots SET last_seen_at=? WHERE payload_json LIKE '%1%'", (old,))
            auction.db.db.commit()
            self.assertEqual(await auction.db.prune_snapshots(0), 0)
            self.assertEqual(await auction.db.prune_snapshots(30), 1)
            self.assertEqual((await auction.db.counts())["snapshots"], 1)
            await auction.close()
        asyncio.run(run())


class MetaMigrationTests(Base):
    def test_marker_triggers_cleanup_exactly_once_and_keeps_legacy_table_name(self):
        async def run():
            mod = AuctionModule(self.ctx())
            await mod.initialize()
            self.assertEqual(mod.meta_get("privacy_schema"), "2")
            self.assertFalse(mod.meta_migrate("privacy_schema", "2"))
            self.assertTrue(mod.meta_migrate("custom", "1"))
            self.assertFalse(mod.meta_migrate("custom", "1"))
            row = mod.db.db.execute("SELECT value FROM auction_meta WHERE key='privacy_schema'").fetchone()
            self.assertEqual(row[0], "2")
            await mod.close()
        asyncio.run(run())


class FakeStreamApi:
    """Scripted SSE source: each item is a list of events, or an Exception to raise."""

    def __init__(self, script):
        self.script = list(script)

    async def stream_sse(self, path):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):  # lets a test move the fake clock while a connection is "open"
            step = step()
        for event in step:
            yield event


class QuestStreamTests(Base):
    def run_quest(self, script, clock=None):
        async def run():
            quest = QuestModule(self.ctx(FakeStreamApi(script)))
            await quest.initialize()
            delays = []

            async def fake_sleep(seconds):
                delays.append(seconds)
                if not quest.ctx.api.script:
                    quest._stopping.set()

            quest._sleep = fake_sleep
            await quest.run_forever()
            view = await quest.normalized_view()
            await quest.close()
            return delays, view
        return asyncio.run(run())

    def test_backoff_grows_on_failures(self):
        err = GameApiError("x")
        delays, _ = self.run_quest([err, err, err, err])
        self.assertEqual(delays, [3, 6, 12, 24])

    def test_backoff_resets_after_stable_connection(self):
        err = GameApiError("x")
        clock = {"t": 0.0}

        def long_connection():
            clock["t"] += quest_module.STABLE_CONNECTION_SECONDS + 1  # connection stayed open long enough
            return [{"event": "q", "data": json.dumps({"on": True, "now": 1})}]

        original = quest_module.time.monotonic
        quest_module.time.monotonic = lambda: clock["t"]
        try:
            delays, _ = self.run_quest([err, err, long_connection, err])
        finally:
            quest_module.time.monotonic = original
        # failures grow 3, 6; the long connection resets the backoff, so the pause is 3 again
        self.assertEqual(delays, [3, 6, 3, 6])

    def test_busy_event_pauses_for_a_long_time_and_is_not_stored(self):
        delays, view = self.run_quest([[{"event": "busy", "data": ""}]])
        self.assertEqual(delays, [quest_module.BUSY_PAUSE_SECONDS])
        self.assertFalse(view["state"]["active"])
        self.assertEqual(view["counts"]["state_changes"], 0)

    def test_quest_events_are_normalized_and_other_event_types_ignored(self):
        at = 1794350378394
        events = [
            {"event": "me", "data": json.dumps({"login": "collector_only"})},
            {"event": "q", "data": json.dumps({
                "on": True, "k": "map", "t": "Развилка", "ter": "Старый лес",
                "n": 18, "at": at, "dl": 4,
                "late": ["collector_only"], "party": "in", "cm": True,
                "vote": {"id": 9001, "title": "Куда идём?", "my": 2,
                         "opts": [[1, "north", "Северная тропа", 4]]},
            })},
            {"event": "q", "data": "not json"},
        ]
        _, view = self.run_quest([events])
        self.assertTrue(view["state"]["active"])
        self.assertEqual(view["state"]["event_type"], "map")
        self.assertEqual(view["state"]["title"], "Развилка")
        self.assertEqual(view["state"]["participant_count"], 18)
        self.assertEqual(view["state"]["event_at_ms"], at)
        self.assertEqual(view["state"]["delay_seconds"], 4)
        self.assertEqual(view["state"]["row"]["vote"]["opts"], [[1, "north", "Северная тропа", 4]])
        self.assertNotIn("my", view["state"]["row"]["vote"])
        self.assertNotIn("late", view["state"]["row"])
        self.assertNotIn("party", view["state"]["row"])
        self.assertNotIn("cm", view["state"]["row"])
        self.assertEqual(view["counts"]["state_changes"], 1)

    def test_quest_idle_and_unchanged_heartbeats_do_not_grow_history(self):
        active = {
            "on": True, "k": "travel", "t": "В пути", "ter": "Лес",
            "n": 10, "at": 1794350378394, "dl": 2,
            "travel": {"from": "A", "to": "B"},
        }
        same_state_new_clock = {**active, "at": 1794350380000, "dl": 1}
        idle = {"on": False, "now": 1794350385000}
        events = [
            {"event": "q", "data": json.dumps(active)},
            {"event": "q", "data": json.dumps(same_state_new_clock)},
            {"event": "q", "data": json.dumps(idle)},
            {"event": "q", "data": json.dumps(idle)},
            {"event": "q", "data": json.dumps(idle)},
        ]
        _, view = self.run_quest([events])
        self.assertFalse(view["state"]["active"])
        self.assertEqual(view["counts"]["state_changes"], 1)
        self.assertEqual(len(view["history"]), 1)
        self.assertEqual(view["history"][0]["row"]["travel"], {"from": "A", "to": "B"})


def make_client(handler, **settings_kwargs):
    cfg = Settings(game_lsid="secret-cookie", game_channel="chan", request_gap_seconds=0.2, **settings_kwargs)
    client = GameApiClient(cfg)
    previous = client._client
    client._client = httpx.AsyncClient(
        base_url=cfg.game_origin, headers=previous.headers,
        transport=httpx.MockTransport(handler), follow_redirects=False,
    )
    return client


class HttpClientTests(unittest.TestCase):
    def call(self, handler, path="/api/auction", **kw):
        async def run():
            client = make_client(handler, **kw)
            try:
                return await client.get_json(path), client
            finally:
                await client.close()
        return asyncio.run(run())

    def test_success_and_channel_prefix(self):
        seen = {}

        def handler(request):
            seen["path"] = request.url.path
            seen["cookie"] = request.headers.get("cookie")
            return httpx.Response(200, json={"ok": True})

        data, _ = self.call(handler)
        self.assertEqual(data, {"ok": True})
        self.assertEqual(seen["path"], "/c/chan/api/auction")
        self.assertEqual(seen["cookie"], "lsid=secret-cookie")

    def test_redirect_is_reported_as_expired_session_without_leaking_url(self):
        with self.assertRaises(GameApiError) as ctx:
            self.call(lambda r: httpx.Response(302, headers={"location": "https://x/login?token=abc"}))
        self.assertIn("redirect", str(ctx.exception))
        self.assertNotIn("token", str(ctx.exception))
        self.assertNotIn("secret-cookie", str(ctx.exception))

    def test_non_json_body_is_a_clean_error(self):
        with self.assertRaises(GameApiError) as ctx:
            self.call(lambda r: httpx.Response(200, text="<html>oops</html>"))
        self.assertIn("не является JSON", str(ctx.exception))

    def test_429_starts_global_cooldown_honouring_retry_after(self):
        async def run():
            client = make_client(lambda r: httpx.Response(429, headers={"retry-after": "7"}))
            try:
                with self.assertRaises(GameApiError):
                    await client.get_json("/api/auction")
                remaining = client._cooldown_until - time.monotonic()
                self.assertTrue(5 < remaining <= 7, remaining)
            finally:
                await client.close()
        asyncio.run(run())

    def test_cooldown_is_capped(self):
        async def run():
            client = make_client(lambda r: httpx.Response(503, headers={"retry-after": "999999"}))
            try:
                with self.assertRaises(GameApiError):
                    await client.get_json("/api/auction")
                self.assertLessEqual(client._cooldown_until - time.monotonic(), 900)
            finally:
                await client.close()
        asyncio.run(run())

    def test_forbidden_mentions_access_not_body(self):
        with self.assertRaises(GameApiError) as ctx:
            self.call(lambda r: httpx.Response(403, text="session=abc"))
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertNotIn("session=abc", str(ctx.exception))

    def test_only_api_paths_are_allowed(self):
        with self.assertRaises(ValueError):
            self.call(lambda r: httpx.Response(200, json={}), path="/etc/passwd")
        with self.assertRaises(ValueError):
            self.call(lambda r: httpx.Response(200, json={}), path="/api/../me")


if __name__ == "__main__":
    unittest.main()
