import sqlite3
from types import SimpleNamespace

from app.modules.arena.module import ArenaModule


def make_module():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE arena_fights (
            fight_id INTEGER PRIMARY KEY,
            is_test INTEGER NOT NULL DEFAULT 0,
            is_bot INTEGER NOT NULL DEFAULT 0,
            atk_rating_delta INTEGER,
            def_rating_delta INTEGER
        );
        CREATE TABLE arena_fight_sides (
            fight_id INTEGER NOT NULL,
            side TEXT NOT NULL,
            won INTEGER
        );
        CREATE TABLE arena_participants (
            fight_id INTEGER NOT NULL,
            side TEXT NOT NULL,
            login TEXT,
            display_name TEXT,
            role TEXT,
            damage_dealt REAL,
            damage_received REAL,
            healing_done REAL,
            kills INTEGER,
            deaths INTEGER,
            max_hp REAL,
            starting_hp REAL
        );
    """)
    for fight_id in range(1, 9):
        alpha_won = fight_id % 2 == 1
        connection.execute(
            "INSERT INTO arena_fights VALUES(?,?,?,?,?)",
            (fight_id, 0, 0, 12 if alpha_won else -8, -8 if alpha_won else 12),
        )
        connection.executemany(
            "INSERT INTO arena_fight_sides VALUES(?,?,?)",
            [(fight_id, "atk", int(alpha_won)), (fight_id, "def", int(not alpha_won))],
        )
        connection.executemany(
            "INSERT INTO arena_participants VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (fight_id, "atk", "alpha", "Alpha", "mage", 100 + fight_id, 40, 5, 1, 0, 800, 700),
                (fight_id, "def", "beta", "Beta", "warrior", 50, 100 + fight_id, 0, 0, 1, 1000, 900),
            ],
        )
    # These records must never enter the public rankings or records.
    connection.execute("INSERT INTO arena_fights VALUES(?,?,?,?,?)", (9, 1, 0, 1000, -1000))
    connection.execute("INSERT INTO arena_fight_sides VALUES(?,?,?)", (9, "atk", 1))
    connection.execute(
        "INSERT INTO arena_participants VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (9, "atk", "test_only", "Test Only", "mage", 99999, 0, 0, 99, 0, 999, 999),
    )
    connection.execute("INSERT INTO arena_fights VALUES(?,?,?,?,?)", (10, 0, 1, 1000, -1000))
    connection.execute("INSERT INTO arena_fight_sides VALUES(?,?,?)", (10, "atk", 1))
    connection.execute(
        "INSERT INTO arena_participants VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (10, "atk", "bot_only", "Bot Only", "mage", 99999, 0, 0, 99, 0, 999, 999),
    )
    module = ArenaModule.__new__(ArenaModule)
    module.db = SimpleNamespace(db=connection)
    module.ctx = SimpleNamespace(performance_metrics=None)
    return module


def test_leaderboard_sorts_and_paginates_all_players():
    module = make_module()
    page_one = module.players_page(page=1, page_size=1, sort="damage_dealt", direction="desc")
    page_two = module.players_page(page=2, page_size=1, sort="damage_dealt", direction="desc")
    assert page_one["total"] == 2
    assert page_one["items"][0]["login"] == "alpha"
    assert page_two["items"][0]["login"] == "beta"
    assert page_one["pages"] == 2
    assert page_one["items"][0]["attack_fights"] == 8
    assert page_one["items"][0]["defense_fights"] == 0
    assert page_two["items"][0]["attack_fights"] == 0
    assert page_two["items"][0]["defense_fights"] == 8


def test_minimum_fights_filter_is_applied_before_pagination():
    module = make_module()
    below_threshold = module.players_page(search="alpha", min_fights=9, page_size=10)
    at_threshold = module.players_page(search="alpha", min_fights=8, page_size=10)

    assert below_threshold["total"] == 0
    assert below_threshold["items"] == []
    assert below_threshold["min_fights"] == 9
    assert at_threshold["total"] == 1
    assert at_threshold["items"][0]["login"] == "alpha"


def test_leaderboard_search_is_parameterized_and_excludes_test_and_bot_fights():
    module = make_module()
    result = module.players_page(search="alp", page_size=10)
    assert result["total"] == 1
    assert result["items"][0]["login"] == "alpha"
    assert module.players_page(search="test_only")["total"] == 0
    assert module.players_page(search="bot_only")["total"] == 0
    # SQL-looking text is treated as search text rather than executable SQL.
    module.players_page(search="%' OR 1=1 --")
    assert module.db.db.execute("SELECT COUNT(*) FROM arena_fights").fetchone()[0] == 10


def test_sort_field_is_restricted_to_the_server_whitelist():
    module = make_module()
    result = module.players_page(sort="fights DESC; DROP TABLE arena_fights")
    assert result["sort"] == "fights"
    assert module.db.db.execute("SELECT COUNT(*) FROM arena_fights").fetchone()[0] == 10


def test_records_include_eight_categories_and_require_a_minimum_sample_for_win_rate():
    module = make_module()
    records = module._player_records()
    assert set(records) == {
        "fights", "wins", "win_rate", "damage_dealt", "max_damage",
        "healing_done", "kills", "rating_delta",
    }
    assert records["win_rate"]
    assert all(row["fights"] >= 5 for row in records["win_rate"])
    assert all(row["login"] not in {"test_only", "bot_only"} for rows in records.values() for row in rows)


def test_usefulness_score_is_cohort_relative_weighted_and_sortable():
    module = make_module()

    strongest = module.players_page(sort="usefulness", direction="desc", page=1, page_size=1)
    second = module.players_page(sort="usefulness", direction="desc", page=2, page_size=1)

    assert strongest["total"] == 2
    assert strongest["items"][0]["login"] == "alpha"
    assert second["items"][0]["login"] == "beta"
    assert 0 <= strongest["items"][0]["usefulness"] <= 100
    assert 0 <= second["items"][0]["usefulness"] <= 100
    assert strongest["items"][0]["usefulness"] > second["items"][0]["usefulness"]
    assert sum(component["weight"] for component in strongest["usefulness_formula"]) == 100
    assert any(component["label"] == "Полученный урон" and not component["higher_is_better"]
               for component in strongest["usefulness_formula"])

    # Score is calculated over the filtered cohort, not over the current page.
    all_players = module.players_page(sort="login", page=1, page_size=10)
    alpha_score = next(row["usefulness"] for row in all_players["items"] if row["login"] == "alpha")
    alpha_only = module.players_page(search="alpha", sort="usefulness", page_size=10)
    assert alpha_only["items"][0]["usefulness"] == 50.0
    assert alpha_score == strongest["items"][0]["usefulness"]


def test_public_api_route_delegates_to_arena_leaderboard():
    import asyncio

    from app.web.api import arena_players

    module = make_module()

    class Registry:
        @staticmethod
        def get(module_id):
            return module if module_id == "arena" else None

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(module_registry=Registry()))
    )
    response = asyncio.run(
        arena_players(request, q="alpha", page=1, page_size=10, sort="damage_dealt", direction="desc", min_fights=5)
    )
    assert response["total"] == 1
    assert response["items"][0]["login"] == "alpha"
    assert response["sort"] == "damage_dealt"
    assert response["min_fights"] == 5

def test_player_profile_uses_latest_public_level_and_counts_attack_and_defence():
    import asyncio

    module = make_module()
    db = module.db.db
    for column, definition in (
        ("at_ms", "INTEGER DEFAULT 0"),
        ("at_utc", "TEXT"),
        ("kind", "TEXT"),
        ("atk_name", "TEXT"),
        ("def_name", "TEXT"),
        ("winner", "TEXT"),
        ("rounds", "INTEGER"),
        ("why", "TEXT"),
        ("atk_hp", "REAL"),
        ("def_hp", "REAL"),
    ):
        db.execute(f"ALTER TABLE arena_fights ADD COLUMN {column} {definition}")
    for column, definition in (
        ("level", "INTEGER"),
        ("line", "INTEGER"),
        ("final_fell", "INTEGER"),
        ("gear_json", "TEXT"),
        ("look_json", "TEXT"),
        ("hits", "INTEGER DEFAULT 0"),
        ("hits_landed", "INTEGER DEFAULT 0"),
        ("critical_hits", "INTEGER DEFAULT 0"),
        ("dodges", "INTEGER DEFAULT 0"),
        ("turns", "INTEGER DEFAULT 0"),
        ("action_count", "INTEGER DEFAULT 0"),
        ("ability_count", "INTEGER DEFAULT 0"),
        ("revives_given", "INTEGER DEFAULT 0"),
        ("phoenix_count", "INTEGER DEFAULT 0"),
        ("skeletons_summoned", "INTEGER DEFAULT 0"),
        ("healing_received", "REAL DEFAULT 0"),
    ):
        db.execute(f"ALTER TABLE arena_participants ADD COLUMN {column} {definition}")
    db.execute("""
        CREATE TABLE arena_participant_actions (
            fight_id INTEGER, unit_key TEXT, login TEXT, event_type TEXT,
            action_code TEXT, action_name TEXT, uses INTEGER, damage REAL, healing REAL
        )
    """)
    db.execute("UPDATE arena_fights SET at_ms=fight_id * 1000")
    db.execute("UPDATE arena_participants SET level=CASE WHEN login='alpha' THEN fight_id + 4 ELSE fight_id + 2 END")
    db.execute("UPDATE arena_participants SET line=2 WHERE fight_id=8 AND login='alpha'")
    db.execute(
        """INSERT INTO arena_participants (
               fight_id,side,login,display_name,role,damage_dealt,damage_received,
               healing_done,kills,deaths,max_hp,starting_hp,level,line
           ) VALUES (8,'atk','ally','Ally','priest',20,10,50,0,0,700,700,8,1)"""
    )

    profile = asyncio.run(module.player_profile("alpha"))

    assert profile["available"] is True
    assert profile["stats"]["level"] == 12
    assert profile["stats"]["attack_fights"] == 8
    assert profile["stats"]["defense_fights"] == 0

    latest_team = profile["latest_team"]
    assert latest_team["fight_id"] == 8
    assert latest_team["side"] == "atk"
    assert latest_team["result"] == "loss"
    assert [member["login"] for member in latest_team["members"]] == ["ally", "alpha"]
    assert latest_team["members"][0]["role"] == "priest"
    assert latest_team["members"][1]["is_current"] is True
    assert "beta" not in [member["login"] for member in latest_team["members"]]
