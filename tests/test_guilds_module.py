from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.modules.guilds.module import GuildsModule


class FakeApi:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    async def get_json(self, path, params=None):
        params = dict(params or {})
        self.calls.append((path, params))
        return self.responder(path, params)


class GuildsModuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = CoreDatabase(self.root / "core.sqlite3")
        asyncio.run(self.core.open())

    def tearDown(self):
        asyncio.run(self.core.close())
        self.temp.cleanup()

    def context(self, responder):
        api = FakeApi(responder)
        return ModuleContext(api=api, core_db=self.core, data_dir=self.root / "modules"), api

    def test_collects_only_shared_guild_and_contract_fields(self):
        index = {
            "ok": True, "limit": 90,
            "guilds": [{
                "id": 10, "name": "Wolves", "tag": "WLF", "emblem": "e2",
                "level": 8, "count": 2, "free": 88, "open": True,
                "action": "join", "invited": True, "applied": True,
                "login": "not_a_member",
            }],
            "mine": {"member": {"guild": 10, "login": "collector_only"}},
            "mod": {"login": "moderator_only"},
        }
        detail = {
            "ok": True,
            "guild": {
                "id": 10, "name": "Wolves", "tag": "WLF", "emblem": "e2",
                "level": 8, "xp": 12345, "count": 2, "limit": 90,
                "open": True, "descr": "Public guild", "secret": "drop",
            },
            "members": [
                {"login": "alice", "name": "Alice", "role": "leader", "joinedAt": 1700000000000,
                 "tid": "internal-1", "pending": True, "mutedUntil": 999, "mutedWhy": "secret"},
                {"login": "bob", "name": "Bob", "role": "officer", "joinedAt": 1700000001000,
                 "tid": "internal-2", "mutedWhy": "secret"},
            ],
            "me": {"login": "collector_only", "role": "leader", "can": {"kick": True}},
            "requests": [{"login": "applicant_only"}],
            "levels": {"steps": [1, 2, 3]},
        }
        board = {
            "ok": True, "battleAt": 1800000000000, "closeAt": 1800003600000, "closed": False,
            "guild": {"canTake": True, "login": "collector_only"},
            "rules": {"min": 3, "minLevel": 5, "joinHours": 24, "secret": "drop"},
            "contracts": [{
                "cid": "contract-1", "kind": "hunt", "title": "Охота", "name": "Волк",
                "place": "Лес", "desc": "Общий контракт", "battleAt": 1800000000000,
                "enemy": "npc", "taken": 4, "mine": True,
                "win": {"xp": 100, "coins": 200, "gxp": 50, "secret": 1},
                "lose": {"xp": 10, "coins": 20}, "private": "drop",
            }],
        }

        def responder(path, params):
            if path == "/api/guilds":
                return index
            if path == "/api/guilds/war/board":
                return board
            if path == "/api/guilds/guild":
                self.assertEqual(params, {"id": "10"})
                return detail
            raise AssertionError(f"Unexpected endpoint: {path}")

        async def run():
            ctx, api = self.context(responder)
            module = GuildsModule(ctx)
            await module.initialize()
            await module.collect_once()
            view = await module.normalized_view(20)

            self.assertEqual(view["counts"]["guilds"], 1)
            self.assertEqual(view["counts"]["active_memberships"], 2)
            self.assertEqual(view["guilds"][0]["name"], "Wolves")
            self.assertEqual(view["war_board"]["contracts"][0]["contract_id"], "contract-1")
            guild_card = module.guild_profile("10")
            self.assertEqual(guild_card["guild"]["name"], "Wolves")
            self.assertTrue(guild_card["guild"]["roster_complete"])
            self.assertEqual(
                [member["login"] for member in guild_card["members"]], ["alice", "bob"]
            )
            self.assertEqual(guild_card["members"][0]["display_name"], "Alice")
            self.assertNotIn("tid", json.dumps(guild_card))
            self.assertIsNone(module.guild_profile("missing"))
            profile = await module.player_profile("alice")
            self.assertTrue(profile["available"])
            self.assertEqual(profile["stats"]["active_guilds"], 1)
            self.assertIsNotNone(await self.core.get_player("alice"))
            self.assertIsNotNone(await self.core.get_player("bob"))
            self.assertIsNone(await self.core.get_player("collector_only"))
            self.assertIsNone(await self.core.get_player("not_a_member"))
            self.assertEqual(
                self.core.db.execute("SELECT COUNT(*) FROM player_activity WHERE source='guilds'").fetchone()[0],
                0,
            )
            self.assertEqual({p for p, _ in api.calls}, {
                "/api/guilds", "/api/guilds/war/board", "/api/guilds/guild",
            })
            self.assertFalse(any("citymon" in p for p, _ in api.calls))

            snapshots = [json.loads(r[0]) for r in module.db.db.execute(
                "SELECT payload_json FROM snapshots"
            ).fetchall()]
            encoded = json.dumps(snapshots, ensure_ascii=False)
            for forbidden in (
                "mine", "mod", "action", "invited", "applied", "me", "requests",
                "pending", "mutedUntil", "mutedWhy", "tid", "secret", "canTake", "private",
            ):
                self.assertNotIn(f'"{forbidden}"', encoded)
            await module.close()

        asyncio.run(run())

    def test_detail_cursor_advances_between_poll_cycles(self):
        guild_rows = [
            {"id": guild_id, "name": f"Guild {guild_id}", "count": 0}
            for guild_id in range(1, 6)
        ]
        detail_ids = []

        def responder(path, params):
            if path == "/api/guilds":
                return {"ok": True, "guilds": guild_rows}
            if path == "/api/guilds/war/board":
                return {"ok": True, "contracts": []}
            if path == "/api/guilds/guild":
                guild_id = int(params["id"])
                detail_ids.append(guild_id)
                return {
                    "ok": True,
                    "guild": {"id": guild_id, "name": f"Guild {guild_id}", "count": 0},
                    "members": [],
                }
            raise AssertionError(f"Unexpected endpoint: {path}")

        async def run():
            ctx, _ = self.context(responder)
            module = GuildsModule(ctx)
            module.detail_batch_size = 2
            await module.initialize()

            # Three cycles must visit all five guilds (1,2 -> 3,4 -> 5,1).
            for _ in range(3):
                await module.collect_once()

            self.assertEqual(set(detail_ids), {1, 2, 3, 4, 5})
            self.assertEqual(detail_ids[:4], [1, 2, 3, 4])
            self.assertEqual(module.meta_get("detail_cursor"), "1")
            self.assertEqual(
                module.db.db.execute(
                    "SELECT COUNT(*) FROM guild_observations"
                ).fetchone()[0],
                5,
            )
            await module.close()

        asyncio.run(run())

    def test_incomplete_roster_does_not_infer_departure(self):
        async def run():
            ctx, _ = self.context(lambda *_: {})
            module = GuildsModule(ctx)
            await module.initialize()
            full = {
                "ok": True, "guild": {"id": 7, "name": "Guild", "count": 2, "limit": 90},
                "members": [{"login": "alice", "role": "leader"}, {"login": "bob", "role": "member"}],
            }
            await module._ingest_detail("7", full)
            partial = {
                "ok": True, "guild": {"id": 7, "name": "Guild", "count": 2, "limit": 90},
                "members": [{"login": "alice", "role": "leader"}],
                "me": {"login": "collector_only"},
            }
            await module._ingest_detail("7", partial)
            bob = module.db.db.execute(
                "SELECT active FROM guild_memberships WHERE guild_id='7' AND login='bob'"
            ).fetchone()
            self.assertEqual(bob["active"], 1)

            final = {
                "ok": True, "guild": {"id": 7, "name": "Guild", "count": 1, "limit": 90},
                "members": [{"login": "alice", "role": "leader"}],
            }
            await module._ingest_detail("7", final)
            bob = module.db.db.execute(
                "SELECT active FROM guild_memberships WHERE guild_id='7' AND login='bob'"
            ).fetchone()
            event = module.db.db.execute(
                "SELECT event_type FROM guild_member_events WHERE login='bob' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(bob["active"], 0)
            self.assertEqual(event["event_type"], "missing_from_roster")
            await module.close()

        asyncio.run(run())

    def test_player_profile_matches_exact_login(self):
        async def run():
            ctx, _ = self.context(lambda *_: {})
            module = GuildsModule(ctx)
            await module.initialize()
            await module._ingest_detail("1", {
                "ok": True, "guild": {"id": 1, "name": "One", "count": 1},
                "members": [{"login": "a_b", "name": "A B", "role": "member"}],
            })
            await module._ingest_detail("2", {
                "ok": True, "guild": {"id": 2, "name": "Two", "count": 1},
                "members": [{"login": "axb", "name": "AXB", "role": "member"}],
            })
            own = await module.player_profile("a_b")
            other = await module.player_profile("axb")
            self.assertEqual([r["guild_id"] for r in own["memberships"]], ["1"])
            self.assertEqual([r["guild_id"] for r in other["memberships"]], ["2"])
            await module.close()

        asyncio.run(run())



    def test_periodic_hero_refresh_stores_only_current_items_and_groups_by_enhancement(self):
        detail = {
            "ok": True,
            "guild": {"id": 10, "name": "Wolves", "count": 2},
            "members": [
                {"login": "alice", "name": "Alice", "role": "member", "tid": 1001},
                {"login": "bob", "name": "Bob", "role": "member", "tid": 1002},
            ],
        }

        def hero_payload(login, tid, enhancement):
            return {
                "ok": True, "tid": tid, "private": "must_not_persist",
                "hero": {
                    "name": login, "role": "legionary", "roleName": "Легионер",
                    "level": 12, "power": 500,
                    "st": {"hp": 200, "atk": 50, "mag": 1, "def": 25},
                    "items": [{
                        "id": "sword_01",
                        "name": f"Меч героя +{enhancement}",
                        "baseName": "Меч героя",
                        "slot": "weapon", "rarity": "epic", "en": enhancement,
                        "stats": {"atk": 20 + enhancement, "crit": 3},
                    }],
                },
            }

        responses = {
            "1001": hero_payload("alice", 1001, 2),
            "1002": hero_payload("bob", 1002, 3),
        }

        def responder(path, params):
            if path == "/api/guilds/guild":
                self.assertEqual(params, {"id": "10"})
                return detail
            if path == "/api/guilds/hero":
                return responses[params["tid"]]
            raise AssertionError(f"Unexpected endpoint: {path}")

        async def run():
            ctx, api = self.context(responder)
            module = GuildsModule(ctx)
            module.hero_batch_size = 1
            await module.initialize()
            await module._ingest_detail("10", detail)

            first = await module.refresh_member_heroes()
            second = await module.refresh_member_heroes()
            self.assertEqual((first["updated"], second["updated"]), (1, 1))
            self.assertEqual(first["total"], 2)
            self.assertEqual(
                [path for path, _ in api.calls],
                ["/api/guilds/guild", "/api/guilds/hero",
                 "/api/guilds/guild", "/api/guilds/hero"],
            )

            saved = module.db.db.execute(
                "SELECT login,payload_json FROM guild_hero_states ORDER BY login"
            ).fetchall()
            self.assertEqual([row["login"] for row in saved], ["alice", "bob"])
            self.assertNotIn("1001", json.dumps([dict(row) for row in saved]))
            self.assertNotIn("1002", json.dumps([dict(row) for row in saved]))
            self.assertNotIn("must_not_persist", json.dumps([dict(row) for row in saved]))

            listing = module.guild_items()
            self.assertEqual(listing["counts"]["players"], 2)
            self.assertEqual(listing["counts"]["instances"], 2)
            self.assertEqual(
                {(item["enhancement"], item["quantity"]) for item in listing["items"]},
                {(2, 1), (3, 1)},
            )
            self.assertEqual(
                {item["name"] for item in listing["items"]}, {"Меч героя"}
            )

            # A later response replaces Alice's state rather than adding history.
            updated_hero = {
                "name": "alice", "role": "legionary", "level": 13, "power": 520,
                "items": [{
                    "id": "sword_01", "name": "Меч героя +3", "baseName": "Меч героя",
                    "slot": "weapon", "rarity": "epic", "en": 3,
                    "stats": {"atk": 23, "crit": 3},
                }],
            }
            module._store_hero_state("10", "alice", "Alice", updated_hero)
            listing = module.guild_items()
            self.assertEqual(listing["counts"]["instances"], 2)
            self.assertEqual(
                {(item["enhancement"], item["quantity"]) for item in listing["items"]},
                {(3, 2)},
            )
            current_items = module.db.db.execute(
                "SELECT COUNT(*) FROM guild_hero_items"
            ).fetchone()[0]
            self.assertEqual(current_items, 2)
            snapshots = module.db.db.execute(
                "SELECT COUNT(*) FROM snapshots WHERE endpoint='/api/guilds/hero'"
            ).fetchone()[0]
            self.assertEqual(snapshots, 0)
            await module.close()

        asyncio.run(run())

    def test_guild_hero_current_state_is_removed_when_guild_disappears_from_index(self):
        async def run():
            ctx, _ = self.context(lambda *_: {})
            module = GuildsModule(ctx)
            await module.initialize()
            await module._save_index({
                "ok": True, "guilds": [{"id": 10, "name": "Wolves", "count": 1}],
            })
            await module._ingest_detail("10", {
                "ok": True, "guild": {"id": 10, "name": "Wolves", "count": 1},
                "members": [{"login": "alice", "name": "Alice", "role": "member"}],
            })
            module._store_hero_state("10", "alice", "Alice", {
                "name": "alice", "level": 4, "power": 50,
                "items": [{
                    "id": "hat", "name": "Шапка +2", "baseName": "Шапка",
                    "slot": "helmet", "rarity": "rare", "en": 2, "stats": {"hp": 5},
                }],
            })
            self.assertEqual(
                module.db.db.execute("SELECT COUNT(*) FROM guild_hero_states").fetchone()[0], 1
            )
            self.assertEqual(
                module.db.db.execute("SELECT COUNT(*) FROM guild_hero_items").fetchone()[0], 1
            )

            await module._save_index({"ok": True, "guilds": []})
            self.assertEqual(
                module.db.db.execute("SELECT COUNT(*) FROM guild_hero_states").fetchone()[0], 0
            )
            self.assertEqual(
                module.db.db.execute("SELECT COUNT(*) FROM guild_hero_items").fetchone()[0], 0
            )
            await module.close()

        asyncio.run(run())

    def test_ranking_memberships_sums_current_hero_power_for_active_listed_members(self):
        async def run():
            ctx, _ = self.context(lambda *_: {})
            module = GuildsModule(ctx)
            await module.initialize()
            await module._save_index({
                "ok": True,
                "guilds": [
                    {"id": 10, "name": "Wolves", "count": 2},
                    {"id": 20, "name": "Ravens", "count": 1},
                ],
            })
            for guild_id, name, logins in (
                ("10", "Wolves", ("alice", "bob")),
                ("20", "Ravens", ("carol",)),
            ):
                await module._ingest_detail(guild_id, {
                    "ok": True,
                    "guild": {"id": int(guild_id), "name": name, "count": len(logins)},
                    "members": [
                        {"login": login, "name": login.title(), "role": "member"}
                        for login in logins
                    ],
                })
            for guild_id, login, power in (
                ("10", "alice", 1200), ("10", "bob", 900), ("20", "carol", 5000),
            ):
                module._store_hero_state(guild_id, login, login.title(), {
                    "name": login, "level": 10, "power": power,
                })

            # Inactive users and guilds absent from the current index must not contribute.
            module.db.db.execute(
                "UPDATE guild_memberships SET active=0 WHERE guild_id='10' AND login='bob'"
            )
            module.db.db.execute("UPDATE guilds SET is_listed=0 WHERE guild_id='20'")
            module.db.db.commit()

            ranking = {row["guild_id"]: row for row in module.ranking_memberships()}
            self.assertEqual(ranking["10"]["hero_power_total"], 1200)
            self.assertEqual(ranking["10"]["players_with_hero_power"], 1)
            self.assertIsNone(ranking["20"]["hero_power_total"])
            self.assertEqual(ranking["20"]["players_with_hero_power"], 0)
            await module.close()

        asyncio.run(run())

    def test_guild_heroes_returns_power_and_all_confirmed_stats_for_active_members(self):
        detail = {
            "ok": True,
            "guild": {"id": 10, "name": "Wolves", "count": 2},
            "members": [
                {"login": "alice", "name": "Alice", "role": "member", "tid": "1001"},
                {"login": "bob", "name": "Bob", "role": "member", "tid": "1002"},
            ],
        }

        def hero_payload(login, tid, power, stats, role, role_name):
            return {
                "ok": True,
                "tid": tid,
                "hero": {
                    "name": login, "role": role, "roleName": role_name,
                    "level": 12, "power": power,
                    "st": {**stats, "privateStat": 999},
                },
            }

        async def run():
            ctx, _ = self.context(lambda *_: {})
            module = GuildsModule(ctx)
            await module.initialize()
            await module._save_index({
                "ok": True,
                "guilds": [{"id": 10, "name": "Wolves", "count": 2}],
            })
            await module._ingest_detail("10", detail)

            for payload in (
                hero_payload("alice", "1001", 1200,
                             {"hp": 500, "atk": 70, "mag": 90, "def": 40},
                             "mage", "Маг"),
                hero_payload("bob", "1002", 900,
                             {"hp": 450, "atk": 80, "mag": 5, "def": 55},
                             "legionary", "Легионер"),
            ):
                login = payload["hero"]["name"]
                hero = module._hero_detail(payload, login, payload["tid"])
                self.assertIsNotNone(hero)
                module._store_hero_state("10", login, login.title(), hero)

            # A saved row without active membership must not appear in the public table.
            module._store_hero_state("10", "former_member", "Former", {
                "name": "former_member", "level": 10, "power": 5000,
                "st": {"hp": 999, "atk": 999, "mag": 999, "def": 999},
            })

            listing = module.guild_heroes()
            self.assertTrue(listing["available"])
            self.assertEqual(listing["counts"], {"heroes": 2, "players": 2, "guilds": 1})
            self.assertEqual([hero["login"] for hero in listing["heroes"]], ["alice", "bob"])
            self.assertEqual(listing["heroes"][0]["power"], 1200)
            self.assertEqual(listing["heroes"][0]["role_name"], "Маг")
            self.assertEqual(listing["heroes"][0]["stats"], {
                "hp": 500, "atk": 70, "mag": 90, "def": 40,
            })
            self.assertNotIn("privateStat", listing["heroes"][0]["stats"])
            self.assertNotIn("tid", json.dumps(listing))
            profile = module.guild_profile("10")
            self.assertEqual(profile["guild"]["hero_power_total"], 2100)
            self.assertEqual(profile["guild"]["players_with_hero_power"], 2)
            self.assertEqual(
                {member["login"]: member["hero_power"] for member in profile["members"]},
                {"alice": 1200, "bob": 900},
            )
            await module.close()

        asyncio.run(run())

    def test_player_hero_uses_transient_tid_and_filters_the_payload(self):
        detail = {
            "ok": True,
            "guild": {"id": 10, "name": "Wolves", "count": 1},
            "members": [{
                "login": "alice", "name": "Alice", "role": "member",
                "tid": 123456789, "pending": True,
            }],
            "me": {"login": "collector_only"},
        }
        hero_payload = {
            "ok": True, "tid": 123456789, "private": "drop",
            "hero": {
                "name": "alice", "role": "legionary", "roleName": "Легионер",
                "level": 8, "power": 321,
                "st": {"hp": 100, "atk": 20, "mag": 3, "def": 10, "secret": 999},
                "items": [{
                    "id": "test_sword", "name": "Клинок +2", "slot": "weapon",
                    "rarity": "rare", "en": 2, "baseName": "Клинок",
                    "stats": {"atk": 5, "crit": 2, "secret": 99},
                    "look": {"weapon": "sword", "secret": "drop"},
                }],
                "sk": {
                    "c": "legionary", "lv": 8,
                    "t": {"leg_a_edge": 2, "secret_node": 9},
                    "tree": {
                        "id": "legionary", "name": "Легионер", "color": "#d9534f",
                        "branches": [{
                            "id": "blade", "name": "Клинок", "icon": "⚔",
                            "nodes": [{
                                "id": "leg_a_edge", "name": "Закалка клинка",
                                "max": 5, "req": 0, "kind": "key", "secret": True,
                            }],
                        }],
                    },
                },
                "ab": {
                    "ab": {
                        "id": "leg_cry", "name": "Боевой клич", "icon": "📯",
                        "text": "Команда наносит больше урона", "br": "veteran",
                        "bi": 2, "secret": "drop",
                    },
                },
                "look": {
                    "eyes": "jack", "hat": "crown", "color": "#7b3fe4",
                    "blush": True, "acc": ["cape"], "secret": "drop",
                },
                "gear": {"w": "sword", "wr": "epic", "secret": "drop"},
                "unexpected": "drop",
            },
        }

        def responder(path, params):
            if path == "/api/guilds/guild":
                self.assertEqual(params, {"id": "10"})
                return detail
            if path == "/api/guilds/hero":
                self.assertEqual(params, {"tid": "123456789", "guild": "10"})
                return hero_payload
            raise AssertionError(f"Unexpected endpoint: {path}")

        async def run():
            ctx, api = self.context(responder)
            module = GuildsModule(ctx)
            await module.initialize()
            await module._ingest_detail("10", detail)
            result = await module.player_hero("alice")

            self.assertEqual(result["name"], "alice")
            self.assertEqual(result["power"], 321)
            self.assertEqual(result["st"], {"hp": 100, "atk": 20, "mag": 3, "def": 10})
            self.assertEqual(result["items"][0]["stats"], {"atk": 5, "crit": 2})
            self.assertEqual(result["sk"]["t"], {"leg_a_edge": 2})
            self.assertEqual(result["sk"]["tree"]["branches"][0]["nodes"][0]["kind"], "key")
            self.assertEqual(result["ab"]["ab"]["name"], "Боевой клич")
            encoded = json.dumps(result, ensure_ascii=False)
            for forbidden in ("123456789", "tid", "pending", "collector_only", "secret", "unexpected"):
                self.assertNotIn(forbidden, encoded)
            self.assertEqual([path for path, _ in api.calls], [
                "/api/guilds/guild", "/api/guilds/hero",
            ])

            module.db.db.execute(
                "UPDATE guild_memberships SET active=0 WHERE guild_id='10' AND login='alice'"
            )
            module.db.db.commit()
            api.calls.clear()
            self.assertIsNone(await module.player_hero("alice"))
            self.assertEqual(api.calls, [])
            await module.close()

        asyncio.run(run())

    def test_player_hero_requires_a_numeric_tid_from_the_live_roster(self):
        detail = {
            "ok": True,
            "guild": {"id": 10, "name": "Wolves", "count": 1},
            "members": [{"login": "alice", "role": "member", "tid": "internal-1"}],
        }

        async def run():
            ctx, api = self.context(lambda path, params: detail)
            module = GuildsModule(ctx)
            await module.initialize()
            await module._ingest_detail("10", detail)
            self.assertIsNone(await module.player_hero("alice"))
            self.assertEqual([path for path, _ in api.calls], ["/api/guilds/guild"])
            await module.close()

        asyncio.run(run())

if __name__ == "__main__":
    unittest.main()
