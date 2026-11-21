from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.core.config import settings
from app.core.database import CoreDatabase
from app.core.module import ModuleContext
from app.core.utils import utc_now
from app.modules.auction.module import AuctionModule
from app.modules.chat.module import ChatModule
from app.modules.arena.module import ArenaModule
from app.modules.guilds.module import GuildsModule
from app.modules.mine.module import MineModule
from app.modules.twitch.module import TwitchModule
from app.web.api import _guild_ranking, guild_detail


class FakeRegistry:
    def __init__(self, modules):
        self.modules = modules

    def get(self, module_id):
        return self.modules.get(module_id)


class GuildRankingIntegrationTests(unittest.TestCase):
    def test_ranking_aggregates_member_metrics_without_cross_database_joins(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                core = CoreDatabase(root / "core.sqlite3")
                await core.open()
                context = ModuleContext(
                    api=None,
                    core_db=core,
                    data_dir=root / "modules",
                )
                modules = {
                    "guilds": GuildsModule(context),
                    "arena": ArenaModule(context),
                    "auction": AuctionModule(context),
                    "mine": MineModule(context),
                    "chat": ChatModule(context),
                    "twitch": TwitchModule(context),
                }
                try:
                    for module in modules.values():
                        await module.initialize()
                        module.enabled = True

                    activity_now = datetime.now(timezone.utc)
                    now = activity_now.isoformat(timespec="milliseconds")
                    await core.add_players(
                        ["alice", "bob", "carol"], "test", record_activity=False
                    )
                    await core.record_player_activity(
                        [
                            ("alice", (activity_now - timedelta(days=3)).isoformat(timespec="milliseconds")),
                            ("alice", (activity_now - timedelta(hours=2)).isoformat(timespec="milliseconds")),
                            ("bob", (activity_now - timedelta(hours=4)).isoformat(timespec="milliseconds")),
                            ("carol", (activity_now - timedelta(days=8)).isoformat(timespec="milliseconds")),
                        ],
                        "chat",
                        kind="interaction",
                    )
                    # Legacy passive seller observations stay stored but must not
                    # inflate either the weekly or daily guild activity totals.
                    await core.add_players(["alice", "bob"], "auction")

                    guild_db = modules["guilds"].db.db
                    for guild_id, name, level, xp in (
                        ("1", "Alpha", 8, 12000),
                        ("2", "Beta", 5, 6000),
                    ):
                        guild_db.execute(
                            """INSERT INTO guilds(
                                   guild_id,name,level,xp,member_count,is_listed,roster_complete,
                                   first_seen_at,last_seen_at
                               ) VALUES(?,?,?,?,2,1,1,?,?)""",
                            (guild_id, name, level, xp, now, now),
                        )
                    for guild_id, login in (
                        ("1", "alice"), ("1", "bob"),
                        ("2", "bob"), ("2", "carol"),
                    ):
                        guild_db.execute(
                            """INSERT INTO guild_memberships(
                                   guild_id,login,role,first_seen_at,last_seen_at,
                                   last_observed_at,active
                               ) VALUES(?,?, 'member',?,?,?,1)""",
                            (guild_id, login, now, now, now),
                        )
                    guild_db.commit()

                    twitch_db = modules["twitch"].db.db
                    twitch_db.executemany(
                        """INSERT INTO twitch_channels(login,status,followers)
                           VALUES(?,?,?)""",
                        [
                            ("alice", "found", 125),
                            ("bob", "missing", None),
                            ("carol", "pending", None),
                        ],
                    )
                    twitch_db.commit()

                    auction_db = modules["auction"].db.db
                    for lot_id, seller in (
                        ("a1", "alice"), ("a2", "alice"), ("b1", "bob"),
                    ):
                        auction_db.execute(
                            """INSERT INTO auction_lots_current(
                                   lot_id,seller_login,payload_json,first_seen_at,last_seen_at,
                                   seen_count,active
                               ) VALUES(?,?, '{}',?,?,1,1)""",
                            (lot_id, seller, now, now),
                        )
                    auction_db.commit()

                    mine_db = modules["mine"].db.db
                    for floor, cell, login in (
                        ("floor-a", "1", "alice"),
                        ("floor-a", "2", "alice"),
                        ("floor-a", "3", "bob"),
                        ("floor-b", "4", "carol"),
                    ):
                        mine_db.execute(
                            """INSERT INTO mine_cell_contributions(
                                   context,floor_key,cell_index,login,first_seen_at,last_seen_at
                               ) VALUES(?,?,?,?,?,?)""",
                            (settings.mine_context, floor, cell, login, now, now),
                        )
                    for login, level in (("alice", 8), ("carol", 10)):
                        mine_db.execute(
                            """INSERT INTO mine_player_profiles(
                                   login,level,public_json,first_seen_at,last_seen_at
                               ) VALUES(?,?, '{}',?,?)""",
                            (login, level, now, now),
                        )
                    mine_db.commit()

                    chat_db = modules["chat"].db.db
                    for message_id, sender in (
                        ("m1", "alice"), ("m2", "alice"), ("m3", "bob"),
                        ("m4", "carol"), ("m5", "carol"),
                    ):
                        chat_db.execute(
                            """INSERT INTO chat_messages(
                                   room,message_id,sender_login,message_text,received_at
                               ) VALUES('city',?,?, 'hello',?)""",
                            (message_id, sender, now),
                        )
                    chat_db.commit()

                    arena_db = modules["arena"].db.db
                    for fight_id, at_ms, is_test, is_bot in (
                        (100, 1000, 0, 0),
                        (101, 1100, 0, 0),
                        (102, 1300, 0, 0),
                        (103, 1500, 1, 0),
                        (104, 1600, 0, 1),
                        (105, 1400, 0, 0),
                    ):
                        arena_db.execute(
                            """INSERT INTO arena_fights(
                                   fight_id,kind,at_ms,is_test,is_bot,payload_json,received_at
                               ) VALUES(?, 'duel', ?, ?, ?, '{}', ?)""",
                            (fight_id, at_ms, is_test, is_bot, now),
                        )
                    for fight_id, side, login, rating_from, rating_delta in (
                        (100, "atk", "alice", 1000, 10),
                        (101, "def", "bob", 900, -15),
                        (102, "def", "alice", 1010, 25),
                        (103, "atk", "alice", 9000, 1000),
                        (104, "def", "bob", 8000, 1000),
                        (105, "atk", "carol", 700, None),
                    ):
                        arena_db.execute(
                            """INSERT INTO arena_fight_sides(
                                   fight_id,side,rating_from,rating_delta
                               ) VALUES(?,?,?,?)""",
                            (fight_id, side, rating_from, rating_delta),
                        )
                        arena_db.execute(
                            """INSERT INTO arena_participants(
                                   fight_id,unit_key,side,login,display_name
                               ) VALUES(?,?,?,?,?)""",
                            (fight_id, f"unit-{fight_id}", side, login, login.title()),
                        )
                    # Alice and Bob share their latest defending team. The card
                    # must show that team only once, not once per guild member.
                    arena_db.execute(
                        """INSERT INTO arena_participants(
                               fight_id,unit_key,side,login,display_name
                           ) VALUES(102,'unit-102-bob','def','bob','Bob')"""
                    )
                    arena_db.execute(
                        """INSERT INTO arena_participants(
                               fight_id,unit_key,side,login,display_name
                           ) VALUES(102,'unit-102-partner','def','partner','Partner')"""
                    )
                    arena_db.execute(
                        "UPDATE arena_fight_sides SET won=1 WHERE fight_id=102 AND side='def'"
                    )
                    arena_db.commit()

                    arena_ratings = modules["arena"].guild_member_metrics(
                        {"ALICE", "Bob", "carol", "unknown"}
                    )
                    self.assertEqual(arena_ratings["alice"]["arena_rating"], 1035)
                    self.assertEqual(arena_ratings["alice"]["arena_rating_at_ms"], 1300)
                    self.assertEqual(arena_ratings["bob"]["arena_rating"], 1035)
                    self.assertEqual(arena_ratings["bob"]["arena_rating_at_ms"], 1300)
                    self.assertIsNone(arena_ratings["carol"]["arena_rating"])
                    self.assertEqual(arena_ratings["carol"]["arena_rating_at_ms"], 1400)
                    self.assertNotIn("unknown", arena_ratings)

                    request = SimpleNamespace(
                        app=SimpleNamespace(
                            state=SimpleNamespace(
                                core_db=core,
                                module_registry=FakeRegistry(modules),
                            )
                        )
                    )
                    result = _guild_ranking(request, modules["guilds"])
                    rows = {row["guild_id"]: row for row in result["items"]}

                    self.assertEqual(result["sources"], {
                        "activity": True, "auction": True, "mine": True, "chat": True,
                        "twitch": True, "arena": True,
                    })
                    self.assertEqual(rows["1"]["activity_windows_7d"], 3)
                    self.assertEqual(rows["1"]["activity_windows_24h"], 2)
                    self.assertEqual(rows["1"]["activity_windows"], 3)
                    self.assertEqual(rows["1"]["active_lots"], 3)
                    self.assertEqual(rows["1"]["mine_cells"], 3)
                    self.assertEqual(rows["1"]["chat_messages"], 3)
                    self.assertEqual(rows["1"]["total_player_levels"], 8)
                    self.assertEqual(rows["1"]["players_with_level"], 1)
                    self.assertEqual(rows["1"]["arena_rating_total"], 2070)
                    self.assertEqual(rows["1"]["players_with_arena_rating"], 2)
                    self.assertEqual(rows["1"]["guild_level"], 8)
                    self.assertEqual(rows["1"]["guild_xp"], 12000)
                    self.assertEqual(rows["1"]["member_count"], 2)
                    self.assertEqual(rows["1"]["known_member_count"], 2)
                    self.assertEqual(rows["1"]["followers_total"], 125)

                    card = guild_detail(request, "1")
                    self.assertEqual(
                        [
                            (member["login"], member["activity_windows_7d"], member["activity_windows_24h"])
                            for member in card["members"]
                        ],
                        [("alice", 2, 1), ("bob", 1, 1)],
                    )
                    self.assertEqual(card["members"][0]["followers"], 125)
                    self.assertEqual(card["members"][1]["followers"], 0)
                    card_ratings = {
                        member["login"]: (member["arena_rating"], member["arena_rating_at_ms"])
                        for member in card["members"]
                    }
                    self.assertEqual(card_ratings["alice"], (1035, 1300))
                    self.assertEqual(card_ratings["bob"], (1035, 1300))
                    self.assertTrue(card["sources"]["arena"])

                    self.assertEqual(len(card["latest_squads"]), 1)
                    latest_squad = card["latest_squads"][0]
                    self.assertEqual(
                        (latest_squad["fight_id"], latest_squad["side"], latest_squad["result"]),
                        (102, "def", 1),
                    )
                    self.assertEqual(
                        [member["login"] for member in latest_squad["guild_members"]],
                        ["alice", "bob"],
                    )
                    self.assertEqual(
                        [member["display_name"] for member in latest_squad["guild_members"]],
                        ["Alice", "Bob"],
                    )
                    self.assertEqual(
                        [member["login"] for member in latest_squad["members"]],
                        ["alice", "bob", "partner"],
                    )
                    self.assertEqual(latest_squad["participant_count"], 3)

                    self.assertEqual(rows["2"]["activity_windows_7d"], 1)
                    self.assertEqual(rows["2"]["activity_windows_24h"], 1)
                    self.assertEqual(rows["2"]["activity_windows"], 1)
                    self.assertEqual(rows["2"]["active_lots"], 1)
                    self.assertEqual(rows["2"]["mine_cells"], 2)
                    self.assertEqual(rows["2"]["chat_messages"], 3)
                    self.assertEqual(rows["2"]["total_player_levels"], 10)
                    self.assertEqual(rows["2"]["players_with_level"], 1)
                    self.assertEqual(rows["2"]["arena_rating_total"], 1035)
                    self.assertEqual(rows["2"]["players_with_arena_rating"], 1)
                    # A still-pending Twitch lookup keeps the whole guild total unknown.
                    self.assertIsNone(rows["2"]["followers_total"])

                    modules["auction"].enabled = False
                    without_auction = _guild_ranking(request, modules["guilds"])
                    self.assertFalse(without_auction["sources"]["auction"])
                    self.assertIsNone(without_auction["items"][0]["active_lots"])
                    self.assertEqual(without_auction["items"][0]["followers_total"], 125)

                    modules["arena"].enabled = False
                    without_arena = _guild_ranking(request, modules["guilds"])
                    self.assertFalse(without_arena["sources"]["arena"])
                    self.assertIsNone(without_arena["items"][0]["arena_rating_total"])
                    self.assertEqual(without_arena["items"][0]["players_with_arena_rating"], 0)
                finally:
                    for module in reversed(list(modules.values())):
                        await module.close()
                    await core.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
