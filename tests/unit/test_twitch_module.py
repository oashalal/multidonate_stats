from __future__ import annotations

import sqlite3
import string
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.core.registry import ModuleRegistry
from app.core.twitch_client import TwitchApiError
from app.core.utils import utc_now
from app.modules.twitch import module as twitch_module
from app.modules.twitch.module import TwitchModule
from app.web.api import router as public_router


def values(params, key):
    return [value for name, value in params if name == key]


class FakeTwitch:
    """Scripted stand-in for TwitchApiClient: records every call, never touches the network."""

    def __init__(self, users=None, followers=None, live=None):
        self.users = users if users is not None else {}
        self.followers = followers if followers is not None else {}
        self.live = live if live is not None else {}
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []
        self.failures: dict[str, Exception] = {}

    async def get_json(self, path, params=None):
        params = list(params or [])
        self.calls.append((path, params))
        failure = self.failures.get(path)
        if isinstance(failure, Exception):
            raise failure
        if path == "/users":
            rows = []
            for login in values(params, "login"):
                if login in self.users:
                    rows.append({
                        "id": self.users[login], "login": login, "display_name": login.title(),
                        "broadcaster_type": "partner" if login == "alice" else "",
                        "description": "private bio", "email": "leak@example.com",
                        "profile_image_url": "https://img.example/x.png", "view_count": 7,
                        "created_at": "2020-01-01T00:00:00Z",
                    })
            # Helix could also return a login that was not asked for: it must be ignored.
            rows.append({"id": "999", "login": "mallory", "display_name": "Mallory", "broadcaster_type": ""})
            return {"data": rows}
        if path == "/channels/followers":
            broadcaster_id = values(params, "broadcaster_id")[0]
            result = self.followers.get(broadcaster_id, 0)
            if isinstance(result, Exception):
                raise result
            if isinstance(result, dict):
                return result
            return {"total": result, "data": [{"user_id": "1", "user_login": "follower", "followed_at": "2024-01-01T00:00:00Z"}]}
        if path == "/streams":
            wanted = set(values(params, "user_login"))
            rows = [dict(item, user_login=login) for login, item in self.live.items() if login in wanted]
            rows.append({"user_login": "mallory", "type": "live", "viewer_count": 1000, "id": "1"})
            return {"data": rows, "pagination": {}}
        raise AssertionError(f"unexpected path {path}")


def live_item(viewers, title="Playing", game="Minecraft", **extra):
    return {
        "id": "5001", "type": "live", "title": title, "game_name": game, "viewer_count": viewers,
        "started_at": "2026-11-15T10:00:00Z", "language": "ru",
        "thumbnail_url": "https://img.example/thumb.jpg", "tags": ["secret-tag"], **extra,
    }


class TwitchModuleTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        await self.core.open()
        self.modules: list[TwitchModule] = []

    async def asyncTearDown(self):
        for module in self.modules:
            await module.close()
        await self.core.close()
        self.temp.cleanup()

    async def make_module(self, twitch, players=("alice", "bob", "carol")):
        await self.core.add_players({login: login.title() for login in players}, "chat")
        module = TwitchModule(ModuleContext(api=None, core_db=self.core, data_dir=self.root / "modules", twitch=twitch))
        await module.initialize()
        self.modules.append(module)
        return module

    def rows(self, module, sql="SELECT * FROM twitch_channels ORDER BY login"):
        return [dict(row) for row in module.db.db.execute(sql).fetchall()]

    def age_column(self, module, table, column, seconds, where="1=1"):
        old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="milliseconds")
        module.db.db.execute(f"UPDATE {table} SET {column}=? WHERE {where}", (old,))
        module.db.db.commit()


class CollectionTests(TwitchModuleTestCase):
    async def test_full_cycle_stores_only_whitelisted_fields_for_requested_logins(self):
        twitch = FakeTwitch(
            users={"alice": "101", "bob": "102"},
            followers={"101": 1234, "102": 0},
            live={"alice": live_item(57)},
        )
        module = await self.make_module(twitch)
        await module.collect_once()

        channels = {row["login"]: row for row in self.rows(module)}
        self.assertEqual(channels["alice"]["status"], "found")
        self.assertEqual(channels["alice"]["twitch_id"], "101")
        self.assertEqual(channels["alice"]["broadcaster_type"], "partner")
        self.assertEqual(channels["alice"]["followers"], 1234)
        self.assertEqual(channels["bob"]["followers"], 0)
        self.assertEqual(channels["carol"]["status"], "missing")
        self.assertNotIn("mallory", channels)

        live = self.rows(module, "SELECT * FROM twitch_streams")
        self.assertEqual([row["login"] for row in live], ["alice"])
        self.assertEqual((live[0]["viewer_count"], live[0]["game_name"], live[0]["language"]), (57, "Minecraft", "ru"))

        # Everything outside the whitelist (bio, e-mail, images, tags, thumbnails) never reaches SQLite.
        dump = "\n".join(module.db.db.iterdump())
        for forbidden in ("private bio", "leak@example.com", "img.example", "secret-tag", "mallory", "Mallory"):
            self.assertNotIn(forbidden, dump)

        # Request shapes: repeated login keys, followers by numeric id with first=1, streams with first=100.
        by_path = {path: params for path, params in twitch.calls}
        self.assertEqual(sorted(values(by_path["/users"], "login")), ["alice", "bob", "carol"])
        self.assertEqual(values(by_path["/streams"], "first"), ["100"])
        self.assertEqual(sorted(values(by_path["/streams"], "user_login")), ["alice", "bob"])
        follower_calls = [params for path, params in twitch.calls if path == "/channels/followers"]
        self.assertEqual(sorted(values(p, "broadcaster_id")[0] for p in follower_calls), ["101", "102"])
        self.assertTrue(all(values(p, "first") == ["1"] for p in follower_calls))

    async def test_only_possible_twitch_logins_are_sent_to_twitch(self):
        twitch = FakeTwitch(users={"alice": "101", "zed_1": "103"})
        players = ("alice", "bob.smith", "dash-name", "x" * 26, "Zed_1", "a" * 25)
        module = await self.make_module(twitch, players=players)
        await module.collect_once()
        sent = values([call for call in twitch.calls if call[0] == "/users"][0][1], "login")
        self.assertEqual(sorted(sent), sorted(["alice", "zed_1", "a" * 25]))
        self.assertEqual(
            {row["login"] for row in self.rows(module)}, {"alice", "zed_1", "a" * 25},
        )

    async def test_users_are_resolved_in_batches_of_100_without_alphabetical_bias(self):
        # More logins than the 500-per-cycle budget, spread across the full alphabet.
        players = [f"{letter}player_{index:04d}" for letter in string.ascii_lowercase for index in range(30)]
        twitch = FakeTwitch(users={})
        module = await self.make_module(twitch, players=players)
        await module.collect_once()
        user_calls = [params for path, params in twitch.calls if path == "/users"]
        self.assertEqual(len(user_calls), twitch_module.USERS_BATCHES_PER_CYCLE)
        self.assertTrue(all(len(values(params, "login")) <= 100 for params in user_calls))
        first_cycle_logins = [login for params in user_calls for login in values(params, "login")]
        self.assertEqual(len(first_cycle_logins), 500)
        self.assertEqual(len(set(first_cycle_logins)), 500)
        # Before the fix, the alphabetically sorted LIMIT repeatedly favored early letters.
        self.assertEqual({login[0] for login in first_cycle_logins}, set(string.ascii_lowercase))
        statuses = [row["status"] for row in self.rows(module, "SELECT status FROM twitch_channels")]
        self.assertEqual(statuses.count("pending"), 280)
        await module.collect_once()
        self.assertEqual(
            self.rows(module, "SELECT COUNT(*) AS n FROM twitch_channels WHERE status='pending'")[0]["n"], 0,
        )

    async def test_missing_logins_are_rechecked_only_after_a_week(self):
        twitch = FakeTwitch(users={})
        module = await self.make_module(twitch, players=("alice",))
        await module.collect_once()
        await module.collect_once()
        self.assertEqual(len([c for c in twitch.calls if c[0] == "/users"]), 1)

        twitch.users["alice"] = "101"
        self.age_column(module, "twitch_channels", "checked_at", 8 * 24 * 3600)
        await module.collect_once()
        self.assertEqual(self.rows(module)[0]["status"], "found")

    async def test_followers_are_refreshed_oldest_first_within_batch_and_ttl(self):
        twitch = FakeTwitch(
            users={"alice": "101", "bob": "102", "carol": "103"},
            followers={"101": 10, "102": 20, "103": 30},
        )
        module = await self.make_module(twitch)
        module.followers_batch_size = 2
        await module.collect_once()
        checked = {row["login"]: row["followers"] for row in self.rows(module)}
        self.assertEqual(sum(value is not None for value in checked.values()), 2)

        await module.collect_once()
        self.assertEqual({r["login"]: r["followers"] for r in self.rows(module)}, {"alice": 10, "bob": 20, "carol": 30})
        calls_after_full_pass = len([c for c in twitch.calls if c[0] == "/channels/followers"])
        self.assertEqual(calls_after_full_pass, 3)

        await module.collect_once()  # everything is still fresh
        self.assertEqual(len([c for c in twitch.calls if c[0] == "/channels/followers"]), 3)

        twitch.followers["101"] = 11
        self.age_column(module, "twitch_channels", "followers_checked_at", module.followers_ttl_seconds + 60, "login='alice'")
        await module.collect_once()
        self.assertEqual({r["login"]: r["followers"] for r in self.rows(module)}["alice"], 11)

    async def test_unexpected_followers_schema_is_not_stored_and_does_not_block_streams(self):
        for bad in ({"data": []}, {"total": True}, {"total": -1}, {"total": "12"}, {"total": 1.5}, []):
            with self.subTest(bad=bad):
                twitch = FakeTwitch(users={"alice": "101"}, followers={"101": bad}, live={"alice": live_item(5)})
                with tempfile.TemporaryDirectory() as directory:
                    core = CoreDatabase(Path(directory) / "core.sqlite3")
                    await core.open()
                    await core.add_players({"alice": "Alice"}, "chat")
                    module = TwitchModule(ModuleContext(api=None, core_db=core, data_dir=Path(directory) / "m", twitch=twitch))
                    await module.initialize()
                    try:
                        with self.assertRaises(TwitchApiError):
                            await module.collect_once()
                        self.assertIsNone(module.db.db.execute("SELECT followers FROM twitch_channels").fetchone()["followers"])
                        # The independent streams phase still ran and its snapshot was saved.
                        self.assertEqual(module.db.db.execute("SELECT COUNT(*) FROM twitch_streams").fetchone()[0], 1)
                    finally:
                        await module.close()
                        await core.close()

    async def test_a_channel_rejected_with_400_or_404_does_not_block_the_queue(self):
        twitch = FakeTwitch(
            users={"alice": "101", "bob": "102"},
            followers={"101": TwitchApiError("/channels/followers: HTTP 400", 400), "102": 42},
        )
        module = await self.make_module(twitch, players=("alice", "bob"))
        await module.collect_once()
        rows = {row["login"]: row for row in self.rows(module)}
        self.assertIsNone(rows["alice"]["followers"])
        self.assertIsNotNone(rows["alice"]["followers_checked_at"])  # skipped until the next TTL window
        self.assertEqual(rows["bob"]["followers"], 42)

    async def test_rate_limit_or_auth_error_aborts_the_rest_of_the_cycle(self):
        for status in (429, 401, 503):
            with self.subTest(status=status):
                twitch = FakeTwitch(users={"alice": "101"})
                twitch.failures["/users"] = TwitchApiError(f"/users: HTTP {status}", status)
                with tempfile.TemporaryDirectory() as directory:
                    core = CoreDatabase(Path(directory) / "core.sqlite3")
                    await core.open()
                    await core.add_players({"alice": "Alice"}, "chat")
                    module = TwitchModule(ModuleContext(api=None, core_db=core, data_dir=Path(directory) / "m", twitch=twitch))
                    await module.initialize()
                    try:
                        with self.assertRaises(TwitchApiError) as caught:
                            await module.collect_once()
                        self.assertEqual(caught.exception.status_code, status)
                        self.assertEqual([path for path, _ in twitch.calls], ["/users"])
                    finally:
                        await module.close()
                        await core.close()

    async def test_other_errors_do_not_stop_independent_phases_but_are_reported(self):
        twitch = FakeTwitch(users={"alice": "101"}, followers={"101": 5}, live={"alice": live_item(3)})
        twitch.failures["/channels/followers"] = TwitchApiError("/channels/followers: HTTP 500", 500)
        module = await self.make_module(twitch, players=("alice",))
        with self.assertRaises(TwitchApiError):
            await module.collect_once()
        self.assertEqual(self.rows(module, "SELECT COUNT(*) AS n FROM twitch_streams")[0]["n"], 1)

    async def test_live_snapshot_is_replaced_atomically_and_old_one_survives_failures(self):
        twitch = FakeTwitch(users={"alice": "101", "bob": "102"}, live={"alice": live_item(10), "bob": live_item(20)})
        module = await self.make_module(twitch, players=("alice", "bob"))
        await module.collect_once()
        self.assertEqual({r["login"] for r in self.rows(module, "SELECT login FROM twitch_streams")}, {"alice", "bob"})

        twitch.live = {"bob": live_item(25)}
        await module.collect_once()
        self.assertEqual(
            {r["login"]: r["viewer_count"] for r in self.rows(module, "SELECT login, viewer_count FROM twitch_streams")},
            {"bob": 25},
        )

        twitch.failures["/streams"] = TwitchApiError("/streams: HTTP 500", 500)
        with self.assertRaises(TwitchApiError):
            await module.collect_once()
        self.assertEqual(
            {r["login"]: r["viewer_count"] for r in self.rows(module, "SELECT login, viewer_count FROM twitch_streams")},
            {"bob": 25},
        )

    async def test_streams_are_requested_in_chunks_of_100_and_non_live_or_invalid_rows_are_dropped(self):
        players = [f"streamer{index:03d}" for index in range(130)]
        users = {login: str(1000 + index) for index, login in enumerate(players)}
        live = {
            "streamer000": live_item(5),
            "streamer120": live_item(9),
            "streamer001": dict(live_item(50), type=""),
            "streamer002": live_item(-4),
            "streamer003": live_item("many"),
            "streamer004": live_item(True),
        }
        twitch = FakeTwitch(users=users, live=live)
        module = await self.make_module(twitch, players=players)
        module.followers_batch_size = 1
        await module.collect_once()  # users (2 batches) and streams for all 130 found channels
        stream_calls = [params for path, params in twitch.calls if path == "/streams"]
        self.assertEqual([len(values(p, "user_login")) for p in stream_calls], [100, 30])
        self.assertEqual(
            sorted(r["login"] for r in self.rows(module, "SELECT login FROM twitch_streams")),
            ["streamer000", "streamer120"],
        )

    async def test_title_is_clipped_and_bad_optional_fields_become_null(self):
        weird = live_item(5, title="  A\n\tvery   spaced  " + "x" * 400, game="G" * 300)
        weird.update({"started_at": "not-a-date", "language": "l" * 40, "id": "not-numeric"})
        twitch = FakeTwitch(users={"alice": "101"}, live={"alice": weird})
        module = await self.make_module(twitch, players=("alice",))
        await module.collect_once()
        row = self.rows(module, "SELECT * FROM twitch_streams")[0]
        self.assertLessEqual(len(row["title"]), twitch_module.MAX_TITLE_LENGTH)
        self.assertTrue(row["title"].startswith("A very spaced"))
        self.assertEqual(len(row["game_name"]), twitch_module.MAX_GAME_LENGTH)
        self.assertIsNone(row["started_at"])
        self.assertIsNone(row["language"])
        self.assertIsNone(row["stream_id"])

    async def test_disappearing_account_clears_followers_and_live_data(self):
        twitch = FakeTwitch(users={"alice": "101"}, followers={"101": 9}, live={"alice": live_item(4)})
        module = await self.make_module(twitch, players=("alice",))
        await module.collect_once()
        module.db.db.execute("UPDATE twitch_channels SET status='missing', checked_at=?", (_old(),))
        module.db.db.commit()
        twitch.users.clear()
        await module.collect_once()
        row = self.rows(module)[0]
        self.assertEqual((row["status"], row["followers"], row["twitch_id"]), ("missing", None, None))
        self.assertEqual(self.rows(module, "SELECT COUNT(*) AS n FROM twitch_streams")[0]["n"], 0)

    def test_whitelist_helpers_drop_unrequested_and_malformed_rows(self):
        users = TwitchModule._whitelist_users(
            {"data": [
                {"id": "1", "login": "Alice", "display_name": "  Alice  ", "broadcaster_type": "bogus", "email": "x@y.z"},
                {"id": "2", "login": "mallory"},
                {"id": "not-digits", "login": "alice2"},
                {"id": "4", "login": None},
                "junk",
            ]},
            {"alice", "alice2"},
        )
        self.assertEqual(users, {"alice": {"twitch_id": "1", "display_name": "Alice", "broadcaster_type": ""}})
        streams = TwitchModule._whitelist_streams(
            {"data": [
                dict(live_item(7), user_login="Alice"),
                dict(live_item(8), user_login="mallory"),
                "junk",
            ]},
            {"alice"},
        )
        self.assertEqual(set(streams), {"alice"})
        self.assertEqual(set(streams["alice"]), {"stream_id", "title", "game_name", "viewer_count", "started_at", "language"})
        for broken in (None, [], {"data": None}, {"data": {}}, {"error": "x"}):
            with self.assertRaises(TwitchApiError):
                TwitchModule._whitelist_users(broken, set())
            with self.assertRaises(TwitchApiError):
                TwitchModule._whitelist_streams(broken, set())

    async def test_unconfigured_module_is_idle_and_reports_disabled(self):
        module = await self.make_module(None)
        module.enabled = True
        await module.collect_once()
        self.assertEqual(self.rows(module, "SELECT COUNT(*) AS n FROM twitch_channels")[0]["n"], 0)
        summary = await module.summary()
        self.assertFalse(summary["configured"])
        self.assertFalse(summary["enabled"])
        self.assertIsNone(summary["last_success_at"])
        view = await module.normalized_view(10)
        self.assertFalse(view["configured"])
        self.assertEqual((view["live"], view["top"]), ([], []))

    async def test_module_does_not_create_players_or_snapshots(self):
        twitch = FakeTwitch(users={"alice": "101"}, followers={"101": 3}, live={"alice": live_item(1)})
        module = await self.make_module(twitch, players=("alice",))
        before = [row["login"] for row in self.core.db.execute("SELECT login FROM players")]
        await module.collect_once()
        after = [row["login"] for row in self.core.db.execute("SELECT login FROM players")]
        self.assertEqual(before, after)
        self.assertEqual(
            [row["source"] for row in self.core.db.execute("SELECT source FROM player_sources")], ["chat"],
        )
        self.assertEqual(module.db.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 0)
        self.assertEqual(module.db.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    async def test_schema_creation_is_repeatable_and_keeps_existing_data(self):
        twitch = FakeTwitch(users={"alice": "101"}, followers={"101": 3})
        module = await self.make_module(twitch, players=("alice",))
        await module.collect_once()
        await module.on_initialize()
        await module.on_initialize()
        self.assertEqual(self.rows(module)[0]["followers"], 3)
        # An unexpected /users schema is an error, not a reason to mark everyone missing.
        bad = FakeTwitch()
        bad.users = {}
        original = bad.get_json

        async def broken(path, params=None):
            if path == "/users":
                return {"error": "oops"}
            return await original(path, params)

        bad.get_json = broken
        module.ctx.twitch = bad
        module.db.db.execute("INSERT INTO twitch_channels(login) VALUES('dave')")
        module.db.db.commit()
        with self.assertRaises(TwitchApiError):
            await module.collect_once()
        statuses = {r["login"]: r["status"] for r in self.rows(module)}
        self.assertEqual(statuses["dave"], "pending")


def _old() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="milliseconds")


class ReadModelTests(TwitchModuleTestCase):
    async def seeded(self):
        users = {"alice": "101", "bob": "102", "carol": "103", "dave": "104"}
        twitch = FakeTwitch(
            users=users,
            followers={"101": 500, "102": 1500, "103": 0, "104": 500},
            live={"alice": live_item(40, title="Alice live"), "bob": live_item(90, title="Bob live")},
        )
        module = await self.make_module(twitch, players=tuple(users) + ("erin",))
        await module.collect_once()
        return module

    async def test_profile_shows_confirmed_channel_even_without_followers(self):
        module = await self.seeded()
        carol = await module.player_profile("carol")
        self.assertTrue(carol["available"])
        self.assertEqual(
            carol["channel"],
            {"login": "carol", "display_name": "Carol", "broadcaster_type": ""},
        )
        self.assertEqual(
            carol["stats"], {"followers": 0, "rank": None, "ranked_players": 3},
        )

        # A channel remains visible while its follower metric is awaiting collection.
        module.db.db.execute("UPDATE twitch_channels SET followers=NULL WHERE login='carol'")
        module.db.db.commit()
        carol_without_metric = await module.player_profile("carol")
        self.assertTrue(carol_without_metric["available"])
        self.assertIsNone(carol_without_metric["stats"]["followers"])
        self.assertIsNone(carol_without_metric["stats"]["rank"])

        for missing in ("erin", "nobody", "bad login!", "UPPER.dot", ""):
            self.assertFalse((await module.player_profile(missing))["available"])

        alice = await module.player_profile("Alice")
        self.assertTrue(alice["available"])
        self.assertEqual(alice["stats"], {"followers": 500, "rank": 2, "ranked_players": 3})
        self.assertEqual(alice["channel"], {"login": "alice", "display_name": "Alice", "broadcaster_type": "partner"})
        self.assertEqual(alice["live"]["viewer_count"], 40)
        self.assertEqual(alice["live"]["title"], "Alice live")

        bob = await module.player_profile("bob")
        self.assertEqual(bob["stats"]["rank"], 1)
        dave = await module.player_profile("dave")
        self.assertEqual(dave["stats"]["rank"], 2)  # tie with alice shares the place
        self.assertIsNone(dave["live"])

    async def test_view_orders_rows_clamps_limit_and_counts(self):
        module = await self.seeded()
        view = await module.normalized_view(100)
        self.assertEqual(view["kind"], "twitch")
        self.assertTrue(view["configured"])
        self.assertEqual(
            view["counts"], {"tracked": 5, "found": 4, "with_followers": 3, "pending": 0, "live": 2},
        )
        self.assertEqual([row["login"] for row in view["top"]], ["bob", "alice", "dave"])
        self.assertEqual([row["followers"] for row in view["top"]], [1500, 500, 500])
        self.assertEqual([row["live_viewers"] for row in view["top"]], [90, 40, None])
        self.assertEqual([row["login"] for row in view["live"]], ["bob", "alice"])
        self.assertEqual(view["live"][0]["title"], "Bob live")
        self.assertFalse(view["live_stale"])
        self.assertNotIn("twitch_id", str(view))

        self.assertEqual(len((await module.normalized_view(1))["top"]), 1)
        self.assertEqual(len((await module.normalized_view(0))["top"]), 1)
        self.assertEqual(len((await module.normalized_view(10_000))["top"]), 3)
        self.assertEqual(len((await module.normalized_view(2_000))["top"]), 3)

        module.db.db.execute("UPDATE twitch_channels SET followers=NULL WHERE login='alice'")
        module.db.db.commit()
        unknown_live = await module.normalized_view(100)
        self.assertIsNone(next(row for row in unknown_live["live"] if row["login"] == "alice")["followers"])

    async def test_stale_live_data_is_hidden(self):
        module = await self.seeded()
        stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="milliseconds")
        module.meta_set("streams_updated_at", stale)
        module.db.db.commit()
        view = await module.normalized_view(10)
        self.assertEqual(view["live"], [])
        self.assertTrue(view["live_stale"])
        self.assertEqual(view["live_updated_at"], stale)
        self.assertTrue(all(row["live_viewers"] is None for row in view["top"]))
        self.assertIsNone((await module.player_profile("alice"))["live"])

    async def test_empty_database_gives_empty_view(self):
        module = await self.make_module(FakeTwitch(), players=())
        view = await module.normalized_view(10)
        self.assertEqual(view["counts"], {"tracked": 0, "found": 0, "with_followers": 0, "pending": 0, "live": 0})
        self.assertEqual((view["top"], view["live"], view["live_updated_at"], view["live_stale"]), ([], [], None, False))

    async def test_public_api_exposes_the_tab_data_and_profile_section(self):
        module = await self.seeded()
        module.enabled = True
        registry = ModuleRegistry()
        registry.register(module)
        app = FastAPI()
        app.include_router(public_router)
        app.state.module_registry = registry
        app.state.core_db = self.core
        client = TestClient(app)
        try:
            tab = client.get("/api/modules/twitch/normalized?limit=2")
            profile = client.get("/api/players/alice")
            hidden = client.get("/api/players/carol")
            full_list = client.get("/api/modules/twitch/normalized?limit=1000")
            bad_limit = client.get("/api/modules/twitch/normalized?limit=2001")
            listing = client.get("/api/modules").json()
        finally:
            client.close()

        self.assertEqual(tab.status_code, 200)
        self.assertEqual([row["login"] for row in tab.json()["top"]], ["bob", "alice"])
        self.assertEqual(full_list.status_code, 200)
        self.assertEqual(len(full_list.json()["top"]), 3)
        self.assertEqual(bad_limit.status_code, 422)
        self.assertEqual(profile.status_code, 200)
        section = profile.json()["modules"]["twitch"]
        self.assertTrue(section["available"])
        self.assertEqual(section["stats"]["followers"], 500)
        self.assertTrue(hidden.json()["modules"]["twitch"]["available"])
        self.assertEqual(hidden.json()["modules"]["twitch"]["stats"]["followers"], 0)
        self.assertEqual(listing["items"][0]["id"], "twitch")
        self.assertTrue(listing["items"][0]["configured"])
        # Nothing sensitive or internal leaks into public responses.
        combined = tab.text + profile.text
        for forbidden in ("twitch_id", "101", "private bio", "leak@example.com", "client_secret", "Bearer"):
            self.assertNotIn(forbidden, combined)


class DatabaseFilesTests(TwitchModuleTestCase):
    async def test_database_is_the_modules_own_file(self):
        twitch = FakeTwitch(users={"alice": "101"})
        module = await self.make_module(twitch, players=("alice",))
        await module.collect_once()
        path = self.root / "modules" / "twitch.sqlite3"
        self.assertTrue(path.exists())
        with sqlite3.connect(path) as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"twitch_channels", "twitch_streams", "snapshots", "events"} <= tables)
        self.assertGreater(len(utc_now()), 10)


if __name__ == "__main__":
    unittest.main()
