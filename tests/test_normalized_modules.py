from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.auction.module import AuctionModule
from app.modules.city.module import CityModule
from app.modules.mine.module import MineModule


class FakeApi:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def get_json(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if callable(self.responses):
            return self.responses(path, dict(params or {}))
        return self.responses[path]


class NormalizedModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def context(self, responses):
        api = FakeApi(responses)
        return ModuleContext(api=api, core_db=self.core, data_dir=self.root / "modules"), api

    def test_auction_normalizes_only_public_listings_and_prices(self):
        async def run():
            await self.core.upsert_player("journal_only", "auction")
            ctx, _ = self.context({})
            auction = AuctionModule(ctx)
            await auction.initialize()
            self.assertIsNone(await self.core.get_player("journal_only"))
            raw_auction = {
                "ok": True,
                "items": {"gladius": {"name": "Test sword", "slot": "weapon", "rarity": "common", "stats": {"atk": 8}, "private_note": "drop"}},
                "lots": [{"id": "lot-1", "s": "seller01", "sn": "Seller", "i": "gladius", "n": 2, "p": 100, "at": 1000, "u": 2000, "en": 3, "st": {"atk": 10}, "owner_token": "drop"}],
                "hist": {"gladius": [[90, 0, 1, 1700000000000]]},
                "vals": {"gladius": 88},
                "cfg": {"on": True, "pub": False, "feePct": 10, "feeMin": 5, "com": 2, "maxPrice": 5000, "maxLots": 10, "hours": [1, 2, 3], "bonus": [0, 1]},
                "me": {"login": "collector_only"}, "mine": ["collector_only"],
            }
            public_auction = auction._shared_payload(raw_auction)
            self.assertNotIn("ok", public_auction)
            self.assertNotIn("v", public_auction)
            self.assertNotIn("me", public_auction)
            self.assertNotIn("mine", public_auction)
            self.assertNotIn("private_note", public_auction["items"]["gladius"])
            self.assertNotIn("owner_token", public_auction["lots"][0])
            await auction._ingest_auction(public_auction)
            view = await auction.normalized_view(20)
            profile = await auction.player_profile("seller01")
            self.assertEqual(view["counts"]["catalog_items"], 1)
            self.assertEqual(view["counts"]["active_lots"], 1)
            self.assertEqual(view["counts"]["price_points"], 1)
            self.assertTrue(view["config"]["enabled"])
            self.assertEqual(profile["lots"][0]["lot_id"], "lot-1")
            self.assertEqual(profile["stats"]["active_lots"], 1)

            item_profile = await auction.item_profile("gladius")
            self.assertTrue(item_profile["available"])
            self.assertEqual(item_profile["current"]["lot_count"], 1)
            self.assertEqual(item_profile["current"]["average_price"], 50)
            self.assertEqual(item_profile["current"]["min_price"], 50)
            self.assertEqual(item_profile["current"]["max_price"], 50)
            self.assertEqual(item_profile["current"]["total_quantity"], 2)
            self.assertEqual(item_profile["enhancement_distribution"], [{"enhancement": 3, "lot_count": 1}])
            self.assertTrue(item_profile["has_enhancement"])
            self.assertEqual(len(item_profile["history"]), 1)
            self.assertEqual(item_profile["history"][0]["active_lots"], 1)
            self.assertEqual(item_profile["history"][0]["average_price"], 50)
            self.assertEqual(item_profile["history"][0]["average_enhancement"], 3)
            initial_search = await auction.search_items("TEST SW")
            self.assertEqual(initial_search["items"][0]["item_id"], "gladius")
            self.assertEqual(initial_search["items"][0]["enhancement_prices"], [{
                "enhancement": 3,
                "active_lots": 1,
                "total_quantity": 2,
                "average_price": 50.0,
                "min_price": 50.0,
                "max_price": 50.0,
            }])
            filtered = await auction.search_items("", 20, "common", "weapon")
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["items"][0]["item_id"], "gladius")
            self.assertEqual(filtered["filters"]["rarities"], ["common"])
            self.assertEqual(filtered["filters"]["slots"], ["weapon"])
            self.assertEqual((await auction.search_items("", 20, "rare", "weapon"))["total"], 0)
            self.assertEqual((await auction.search_items("", 20, "common", "armor"))["total"], 0)

            # Unchanged polling does not add duplicate chart points.
            await auction._ingest_auction(public_auction)
            self.assertEqual(len((await auction.item_profile("gladius"))["history"]), 1)

            # The average is weighted by item quantity, not by the number of lots.
            with_second_lot = json.loads(json.dumps(public_auction))
            with_second_lot["lots"].append({
                "id": "lot-2", "s": "seller02", "sn": "Seller 2", "i": "gladius",
                "n": 1, "p": 30, "at": 1001, "u": 2001, "en": 1,
            })
            await auction._ingest_auction(with_second_lot)
            weighted = await auction.item_profile("gladius")
            self.assertEqual(weighted["current"]["lot_count"], 2)
            self.assertEqual(weighted["current"]["total_quantity"], 3)
            self.assertAlmostEqual(weighted["current"]["average_price"], 130 / 3, places=2)
            self.assertEqual(weighted["current"]["min_price"], 30)
            self.assertEqual(weighted["current"]["max_price"], 50)
            self.assertEqual(weighted["history"][-1]["average_price"], round(130 / 3, 2))
            self.assertEqual(weighted["history"][-1]["average_enhancement"], 2)
            weighted_search = await auction.search_items("gladius")
            weighted_prices = {
                row["enhancement"]: row["average_price"]
                for row in weighted_search["items"][0]["enhancement_prices"]
            }
            self.assertEqual(weighted_prices, {1: 30.0, 3: 50.0})

            changed = json.loads(json.dumps(with_second_lot))
            changed["lots"][0]["p"] = 150
            changed["lots"][0]["en"] = 5
            await auction._ingest_auction(changed)
            changed_profile = await auction.item_profile("gladius")
            self.assertAlmostEqual(changed_profile["current"]["average_price"], 60, places=2)
            self.assertEqual(changed_profile["history"][-1]["average_enhancement"], 3)
            changed_prices = {
                row["enhancement"]: row["average_price"]
                for row in (await auction.search_items("gladius"))["items"][0]["enhancement_prices"]
            }
            self.assertEqual(changed_prices, {1: 30.0, 5: 75.0})
            self.assertEqual(len(changed_profile["history"]), 3)

            # When the listing disappears, the current state becomes zero and the chart records it.
            # A single empty answer is treated as transient; the second one is accepted.
            await auction._ingest_auction({"lots": []})
            self.assertEqual((await auction.item_profile("gladius"))["current"]["lot_count"], 2)
            await auction._ingest_auction({"lots": []})
            ended = await auction.item_profile("gladius")
            self.assertEqual(ended["current"]["lot_count"], 0)
            self.assertTrue(ended["has_enhancement"])
            self.assertIsNone(ended["history"][-1]["average_enhancement"])
            self.assertEqual(ended["history"][-1]["active_lots"], 0)
            self.assertEqual(len(ended["history"]), 4)

            self.assertIsNotNone(await self.core.get_player("seller01"))
            # This module no longer creates or retains account-scoped journal tables.
            tables = {r["name"] for r in auction.db.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("auction_journal", tables)
            await auction.close()
        asyncio.run(run())

    def test_auction_player_profile_returns_all_current_lots_over_100(self):
        async def run():
            ctx, _ = self.context({})
            auction = AuctionModule(ctx)
            await auction.initialize()
            try:
                lots = [
                    {
                        "id": f"bulk-lot-{index}",
                        "s": "bulk_seller",
                        "sn": "Bulk Seller",
                        "i": "bulk_sword",
                        "n": 1,
                        "p": 100 + index,
                        "en": 0,
                    }
                    for index in range(150)
                ]
                await auction._ingest_auction({"lots": lots})

                profile = await auction.player_profile("bulk_seller")
                self.assertTrue(profile["available"])
                self.assertEqual(len(profile["lots"]), 150)
                self.assertEqual(profile["stats"]["known_lots"], 150)
                self.assertEqual(profile["stats"]["active_lots"], 150)
                self.assertIsNone(profile["stats"]["estimated_net_revenue"])
                self.assertFalse((await auction.normalized_view())["theoretical_revenue"]["available"])
                self.assertEqual(len({lot["lot_id"] for lot in profile["lots"]}), 150)

                # This is a separate, intentionally bounded stream of lot revisions,
                # not a cap on the seller's current listings.
                self.assertEqual(len(profile["history"]), 100)
                self.assertEqual(profile["stats"]["lot_observations"], 100)
            finally:
                await auction.close()

        asyncio.run(run())

    def test_auction_player_profile_estimates_net_revenue_after_sale_commission(self):
        async def run():
            ctx, _ = self.context({})
            auction = AuctionModule(ctx)
            await auction.initialize()
            try:
                seller_lots = [
                    {"id": "income-a", "s": "seller_income", "i": "sword", "n": 2, "p": 120},
                    {"id": "income-b", "s": "seller_income", "i": "sword", "n": 3, "p": 75},
                    {"id": "income-c", "s": "seller_income", "i": "sword", "n": 1},
                    {"id": "income-d", "s": "seller_income", "i": "sword", "n": 4, "p": 49},
                    {"id": "income-e", "s": "seller_income", "i": "sword", "n": 5, "p": 49},
                ]
                other_seller_lot = {"id": "income-other", "s": "other_seller", "i": "sword", "n": 8, "p": 900}
                await auction._ingest_auction({
                    "cfg": {"com": 2},
                    "lots": seller_lots + [other_seller_lot],
                })

                # B-E disappear. Each price is the price of the whole lot.
                await auction._ingest_auction({"lots": [seller_lots[0], other_seller_lot]})
                partial = await auction.player_profile("seller_income")
                self.assertEqual(partial["stats"]["disappeared_lots"], 4)
                self.assertEqual(partial["stats"]["priced_disappeared_lots"], 3)
                self.assertEqual(partial["stats"]["estimated_gross_revenue"], 173)
                self.assertEqual(partial["stats"]["sales_commission_percent"], 2)
                self.assertEqual(partial["stats"]["estimated_sales_commission"], 1)
                self.assertEqual(partial["stats"]["estimated_net_revenue"], 172)
                partial_item = partial["trade_items"][0]
                self.assertEqual(partial_item["item_id"], "sword")
                self.assertEqual(partial_item["active_quantity"], 2)
                self.assertEqual(partial_item["disappeared_quantity"], 13)
                self.assertEqual(partial_item["gross_proceeds"], 173)
                self.assertEqual(partial_item["priced_disappeared_lots"], 3)
                self.assertEqual(partial_item["unpriced_disappeared_lots"], 1)
                self.assertFalse(partial_item["pricing_complete"])

                # A then disappears too; commission is rounded down for each lot separately.
                await auction._ingest_auction({"lots": [other_seller_lot]})
                complete = await auction.player_profile("seller_income")
                self.assertEqual(complete["stats"]["disappeared_lots"], 5)
                self.assertEqual(complete["stats"]["priced_disappeared_lots"], 4)
                self.assertEqual(complete["stats"]["estimated_gross_revenue"], 293)
                self.assertEqual(complete["stats"]["estimated_sales_commission"], 3)
                self.assertEqual(complete["stats"]["estimated_net_revenue"], 290)
                complete_item = complete["trade_items"][0]
                self.assertEqual(complete_item["active_quantity"], 0)
                self.assertEqual(complete_item["disappeared_quantity"], 15)
                self.assertEqual(complete_item["gross_proceeds"], 293)
                self.assertEqual(complete_item["unpriced_disappeared_lots"], 1)
                self.assertFalse(complete_item["pricing_complete"])
            finally:
                await auction.close()

        asyncio.run(run())

    def test_auction_theoretical_revenue_ranking_uses_only_active_lots_and_net_commission(self):
        async def run():
            ctx, _ = self.context({})
            auction = AuctionModule(ctx)
            await auction.initialize()
            try:
                await auction._ingest_auction({
                    "cfg": {"com": 2},
                    "lots": [
                        {"id": "alpha-a", "s": "seller_alpha", "sn": "Alpha", "i": "sword", "n": 2, "p": 120},
                        {"id": "alpha-b", "s": "seller_alpha", "sn": "Alpha", "i": "sword", "n": 5, "p": 49},
                        {"id": "beta-a", "s": "seller_beta", "sn": "Beta", "i": "sword", "n": 8, "p": 150},
                        {"id": "gamma-a", "s": "seller_gamma", "sn": "Gamma", "i": "sword", "n": 1},
                    ],
                })
                view = await auction.normalized_view()
                ranking = view["theoretical_revenue"]
                self.assertTrue(ranking["available"])
                self.assertEqual(ranking["commission_percent"], 2)
                self.assertEqual(
                    [player["seller_login"] for player in ranking["players"]],
                    ["seller_alpha", "seller_beta"],
                )
                alpha = ranking["players"][0]
                self.assertEqual(alpha["active_lots"], 2)
                self.assertEqual(alpha["priced_lots"], 2)
                self.assertEqual(alpha["gross_revenue"], 169)
                self.assertEqual(alpha["sales_commission"], 2)
                self.assertEqual(alpha["net_revenue"], 167)

                # Once the seller's listings disappear, they no longer count as potential sales.
                await auction._ingest_auction({
                    "lots": [{"id": "beta-a", "s": "seller_beta", "sn": "Beta", "i": "sword", "n": 8, "p": 150}],
                })
                updated = await auction.normalized_view()
                self.assertEqual(
                    [player["seller_login"] for player in updated["theoretical_revenue"]["players"]],
                    ["seller_beta"],
                )
            finally:
                await auction.close()

        asyncio.run(run())

    def test_city_flattens_store_items_and_location_snapshots(self):
        async def run():
            await self.core.upsert_player("visitor_only", "city")
            ctx, _ = self.context({})
            city = CityModule(ctx)
            await city.initialize()
            self.assertIsNone(await self.core.get_player("visitor_only"))
            await city._ingest_position({"ok": True, "now": 1, "pos": {"fairc": [10, 20, 30]}})
            towns = {"ok": True, "list": [{"id": "town-a", "name": "Town A", "own": True, "k": 1, "why": "party", "dg": 2}], "live": True, "here": None, "fair": 5, "fw": "v1", "home": {"id": "home-1", "k": 2, "own": 1}}
            public_towns = city._shared_towns_payload(towns)
            await city.save_snapshot("/api/city/towns", public_towns)
            await city._ingest_towns(public_towns)
            raw_stock = {
                "ok": True,
                "forge": {"ok": True, "place": "forge", "split": True, "account_owner": "collector_only",
                           "stands": [{"key": "mage", "name": "Mage", "private": "drop", "top": [{"id": "staff", "name": "Staff", "slot": "weapon", "rarity": "common", "price": 100, "coins": 10, "role": "mage", "stats": {"mag": 5}, "desc": "Description", "standName": "Mage stand", "drink": False, "private_note": "drop"}]}]},
                "rows": {"potions": [{"id": "potion", "name": "Potion", "slot": "consumable", "price": 5}]},
                "private": {"login": "collector_only"},
            }
            public_stock = city._shared_stock_payload(raw_stock)
            self.assertNotIn("ok", public_stock)
            self.assertNotIn("private", public_stock)
            self.assertNotIn("account_owner", public_stock["forge"])
            self.assertNotIn("private_note", public_stock["forge"]["stands"][0]["top"][0])
            await city._ingest_stock(public_stock)
            view = await city.normalized_view(20)
            self.assertEqual(view["counts"]["catalog_items"], 2)
            self.assertEqual(view["counts"]["position_samples"], 1)
            self.assertEqual(view["counts"]["world_samples"], 1)
            self.assertEqual({x["item_id"] for x in view["items"]}, {"staff", "potion"})
            saved_towns = json.loads(city.db.db.execute("SELECT payload_json FROM snapshots WHERE endpoint='/api/city/towns'").fetchone()[0])
            self.assertNotIn("home", saved_towns)
            self.assertNotIn("own", saved_towns["list"][0])
            self.assertNotIn("why", saved_towns["list"][0])
            self.assertNotIn("city_home_observations", {r["name"] for r in city.db.db.execute("SELECT name FROM sqlite_master WHERE type='table'")})
            # Restart must preserve the new shared-world history.
            await city.close()
            city = CityModule(ctx)
            await city.initialize()
            self.assertEqual((await city.normalized_view(20))["counts"]["world_samples"], 1)
            await city.close()
        asyncio.run(run())

    def test_mine_filters_collector_personal_fields_and_collects_public_players(self):
        async def run():
            mine_payload = {
                "ok": True, "c": "home", "n": 12, "here": 187, "hw": 96, "hm": 30, "hg": 17,
                "same": 1, "nm": "Шахта Города", "dist": "Ярмарочный Край", "bi": "meadow",
                "dg": 1, "gem": "topaz", "fx": {"m2": 1, "b": 1}, "open": ["home"],
                "me": {"at": 24, "login": "collector_only", "bag": {"c": 10}},
                "news": {"at": 123, "p": {"limestone": 1}},
                "crafts": {"mine": {"lv": 13, "xp": 2171}},
                "pkx": {"lv": 2, "ob": {"cap": 10}},
                "st": {
                    "seed": "seed-1", "n": 13, "v": 22, "week": 328,
                    "biome": "meadow", "danger": 1, "gem": "topaz", "working": 2,
                    "dug": "1100",
                    "fl": {"v3": 1, "w": 7, "h": 12, "c": [[0, "rock", 1, None, 0, -1, -1]], "private": "drop"},
                    "dg": {"1": ["alice", "bob"], "2": ["bob"]},
                    "top": [["alice", 869], ["bob", 250]],
                    "hist": [{"floor": 12, "players": 2, "top": [{"l": "alice", "u": 123}]}],
                    "rec": 14,
                },
                "lk": {
                    "alice": {"n": "alice", "lv": 7, "pk": 1, "g": {"w": "censer", "secret": "drop"}, "lk": {"eyes": "void", "session": "drop"}, "aw": [{"id": "pioneer", "private": "drop"}], "secret": "not-allowed"},
                    "~opaque-id": {"lv": 4, "g": {"w": "staff"}},
                },
            }
            card_payload = {"ok": True, "c": "home", "lk": {
                "alice": {"n": "alice", "lv": 7, "pk": 3, "g": {"w": "censer"}, "lk": {"eyes": "void"}},
                "bob": {"n": "bob", "lv": 5, "g": {"w": "bow"}, "lk": {"hat": "legion"}},
            }}

            def responder(path, params):
                self.assertEqual(path, "/api/mine/state")
                self.assertNotIn("sid", params)
                self.assertNotIn("v", params)
                self.assertNotIn("f", params)
                return card_payload if "lk" in params else mine_payload

            ctx, api = self.context(responder)
            mine = MineModule(ctx)
            await mine.initialize()
            await mine.collect_once()
            view = await mine.normalized_view(20)
            profile = await mine.player_profile("alice")
            self.assertEqual(view["global"]["players_here"], 187)
            self.assertEqual(view["global"]["players_walking"], 17)
            self.assertEqual(len(view["digging_timeline"]), 30)
            self.assertEqual(len(view["digging_hourly_timeline"]), 24)
            self.assertIn(96, [point["diggers"] for point in view["digging_timeline"]])
            self.assertEqual(
                mine.db.db.execute("SELECT COUNT(*) FROM mine_activity_samples").fetchone()[0],
                1,
            )
            alice_row = next(row for row in view["players"] if row["login"] == "alice")
            self.assertEqual(alice_row["pickaxe_level"], 3)
            self.assertEqual(view["floor"]["floor_number"], 13)
            self.assertEqual(view["leaderboard"][0]["login"], "alice")
            self.assertTrue(profile["available"])
            self.assertEqual(profile["stats"]["known_mine_cells"], 1)
            self.assertIsNotNone(await self.core.get_player("alice"))
            self.assertIsNotNone(await self.core.get_player("bob"))
            self.assertIsNone(await self.core.get_player("collector_only"))
            self.assertNotIn("~opaque-id", {r[0] for r in mine.db.db.execute("SELECT login FROM mine_player_profiles")})
            self.assertEqual(profile["profile"]["pickaxe_level"], 3)
            safe_root = mine._public_payload(mine_payload)
            self.assertNotIn("ok", safe_root)
            self.assertNotIn("n", safe_root)
            self.assertNotIn("fx", safe_root)
            self.assertNotIn("open", safe_root)
            self.assertNotIn("nm", safe_root)
            self.assertNotIn("dist", safe_root)
            self.assertNotIn("bi", safe_root)
            self.assertNotIn("dg", safe_root)
            self.assertNotIn("gem", safe_root)
            self.assertNotIn("v", safe_root["st"])
            self.assertNotIn("private", safe_root["st"]["fl"])
            self.assertNotIn("payload_json", view["global"])
            self.assertNotIn("data", view["floor"])
            self.assertNotIn("floor_key", profile["contributions"][0])
            payloads = [json.loads(r[0]) for r in mine.db.db.execute("SELECT payload_json FROM snapshots")]
            self.assertTrue(payloads)
            for payload in payloads:
                self.assertNotIn("me", payload)
                self.assertNotIn("news", payload)
                self.assertNotIn("crafts", payload)
                self.assertNotIn("pkx", payload)
                card = (payload.get("lk") or {}).get("alice")
                if card:
                    self.assertNotIn("secret", card)
                    self.assertNotIn("secret", card.get("g", {}))
                    self.assertNotIn("session", card.get("lk", {}))
                    self.assertNotIn("private", card.get("aw", [{}])[0] if card.get("aw") else {})
            await mine.close()
        asyncio.run(run())

    def test_mine_player_card_batches_rotate_fairly(self):
        logins = [f"player{i:03d}" for i in range(135)]
        first, cursor = MineModule._card_batch(logins, 0, 60)
        second, cursor = MineModule._card_batch(logins, cursor, 60)
        third, cursor = MineModule._card_batch(logins, cursor, 60)
        self.assertEqual((len(first), len(second), len(third)), (60, 60, 15))
        self.assertEqual(len(set(first + second + third)), 135)
        self.assertEqual(cursor, 0)
        self.assertEqual(MineModule._card_batch([], 99), ([], 0))

    def test_quest_sse_normalizes_shared_state_and_filters_viewer_fields(self):
        from app.modules.quest.module import QuestModule

        async def run():
            await self.core.upsert_player("late_only", "quest")
            ctx, _ = self.context({})
            quest = QuestModule(ctx)
            await quest.initialize()
            self.assertIsNone(await self.core.get_player("late_only"))

            await quest._handle_event({"data": json.dumps({
                "on": True, "k": "battle", "t": "Бой", "ter": "Лес",
                "n": 9, "at": 1794350378394, "dl": 4,
                "late": ["alice", "collector_only"], "party": "in",
                "b": {"title": "Скелет-воин", "round": 2, "me": 0,
                      "form": [["collector_only", "mage", "R"]],
                      "hp": 42, "foes": [[0, "skeleton", True, 72, "f1"]]},
                "login": "collector_only", "secret": "x",
            })})
            view = await quest.normalized_view()
            self.assertTrue(view["state"]["active"])
            self.assertEqual(view["state"]["event_type"], "battle")
            self.assertEqual(view["state"]["participant_count"], 9)
            self.assertEqual(view["state"]["event_at_ms"], 1794350378394)
            self.assertEqual(view["state"]["row"]["b"]["title"], "Скелет-воин")
            self.assertNotIn("me", view["state"]["row"]["b"])
            self.assertNotIn("hp", view["state"]["row"]["b"])
            self.assertNotIn("late", view["state"]["row"])
            self.assertNotIn("login", view["state"]["row"])
            self.assertNotIn("secret", view["state"]["row"])
            self.assertIsNone(await self.core.get_player("collector_only"))
            self.assertFalse((await quest.player_profile("collector_only"))["available"])

            await quest._handle_event({"data": json.dumps({"on": False, "now": 1794350380000})})
            await quest._handle_event({"data": json.dumps({"on": False, "now": 1794350385000})})
            idle_view = await quest.normalized_view()
            self.assertFalse(idle_view["state"]["active"])
            self.assertEqual(idle_view["counts"]["state_changes"], 1)
            await quest.close()
        asyncio.run(run())

    def test_legacy_collector_account_data_is_removed_from_core_database(self):
        # Seed the previous prototype's account-specific rows, then reopen via
        # CoreDatabase to ensure they are purged before the web application starts.
        path = self.root / "legacy.sqlite3"
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE players(login TEXT PRIMARY KEY, display_name TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL);
            CREATE TABLE player_sources(login TEXT, source TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, PRIMARY KEY(login,source));
            CREATE TABLE collection_runs(id INTEGER PRIMARY KEY AUTOINCREMENT,module TEXT,started_at TEXT,finished_at TEXT,status TEXT,message TEXT);
            CREATE TABLE identity_snapshots(id INTEGER);
            INSERT INTO players VALUES('collector_only','Collector','t0','t1');
            INSERT INTO player_sources VALUES('collector_only','account','t0','t1');
            INSERT INTO collection_runs(module,started_at,status) VALUES('account','t0','ok');
            INSERT INTO identity_snapshots VALUES(1);
        """)
        db.close()
        async def run():
            core = CoreDatabase(path)
            await core.open()
            names = {r["name"] for r in core.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("identity_snapshots", names)
            self.assertEqual(core.db.execute("SELECT COUNT(*) FROM player_sources WHERE source='account'").fetchone()[0], 0)
            self.assertEqual(core.db.execute("SELECT COUNT(*) FROM players").fetchone()[0], 0)
            self.assertEqual(core.db.execute("SELECT COUNT(*) FROM collection_runs WHERE module='account'").fetchone()[0], 0)
            await core.close()
        asyncio.run(run())

    def test_mine_v3_database_is_purged_when_privacy_schema_moves_to_v4(self):
        from app.modules.mine.module import MineModule

        async def run():
            ctx, _ = self.context({})
            await self.core.upsert_player("collector_only", "mine")
            old = MineModule(ctx)
            await old.initialize()
            now = "2026-11-11T00:00:00+00:00"
            await old.save_snapshot("/api/mine/state", {"fx": {"m2": 1}, "open": ["home"]})
            old.db.db.execute(
                "INSERT INTO mine_meta(key,value) VALUES('privacy_schema','3') "
                "ON CONFLICT(key) DO UPDATE SET value='3'"
            )
            old.db.db.execute(
                "INSERT INTO mine_global_observations(context,observed_at,payload_hash,payload_json) VALUES(?,?,?,?)",
                ("home", now, "old-hash", json.dumps({"fx": {"m2": 1}})),
            )
            old.db.db.execute(
                "INSERT INTO mine_player_profiles(login,public_json,first_seen_at,last_seen_at) VALUES(?,?,?,?)",
                ("collector_only", json.dumps({"fx": {"m2": 1}}), now, now),
            )
            old.db.db.commit()
            await old.close()

            current = MineModule(ctx)
            await current.initialize()
            marker = current.db.db.execute("SELECT value FROM mine_meta WHERE key='privacy_schema'").fetchone()[0]
            self.assertEqual(marker, "4")
            self.assertEqual(current.db.db.execute("SELECT COUNT(*) FROM snapshots WHERE endpoint='/api/mine/state'").fetchone()[0], 0)
            self.assertEqual(current.db.db.execute("SELECT COUNT(*) FROM mine_global_observations").fetchone()[0], 0)
            self.assertEqual(current.db.db.execute("SELECT COUNT(*) FROM mine_player_profiles").fetchone()[0], 0)
            self.assertIsNone(await self.core.get_player("collector_only"))
            await current.close()

        asyncio.run(run())

    def test_transport_keeps_session_cookie_out_of_repr_and_log_paths(self):
        from app.core.config import Settings
        from app.core.http_client import GameApiClient

        cfg = Settings(game_lsid="do-not-print-this", game_channel="test-channel")
        self.assertNotIn("do-not-print-this", repr(cfg))
        self.assertEqual(GameApiClient._safe_path("/c/test/api/mine/state?sid=secret&lk=alice,bob"), "/c/test/api/mine/state")
        self.assertFalse(hasattr(GameApiClient, "post"))



if __name__ == "__main__":
    unittest.main()
