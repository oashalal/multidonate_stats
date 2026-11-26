from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web.api import router


def test_player_fields_only_loads_requested_sources_and_fields():
    app = FastAPI()
    app.include_router(router)
    core = app.state.core_db = Mock()
    core.get_player = AsyncMock(return_value={"login": "alice", "display_name": "Alice"})
    core.get_player_activity = AsyncMock(return_value={"count": 2})
    mine = Mock(player_profile=AsyncMock(return_value={"available": True, "profile": {"level": 3, "other": 9}}))
    chat = Mock(player_profile=AsyncMock(return_value={"available": True}))
    app.state.module_registry = registry = Mock()
    registry.get.side_effect = {"mine": mine, "chat": chat}.get

    with TestClient(app) as client:
        response = client.get("/api/players/Alice/fields", params={"fields": "player.login,modules.mine.profile.level,modules.mine.missing"})
        assert response.status_code == 200
        assert response.json() == {"player": {"login": "alice"}, "modules": {"mine": {"profile": {"level": 3}}}}
        mine.player_profile.assert_awaited_once_with("alice")
        chat.player_profile.assert_not_awaited()
        core.get_player_activity.assert_not_awaited()
        registry.all.assert_not_called()

        response = client.get("/api/players/alice/fields", params={"fields": "activity.count"})
        assert response.json() == {"activity": {"count": 2}}
        core.get_player_activity.assert_awaited_once_with("alice")


def test_player_fields_validation_missing_player_and_module_errors():
    app = FastAPI()
    app.include_router(router)
    core = app.state.core_db = Mock()
    core.get_player = AsyncMock(return_value={"login": "alice"})
    core.get_player_activity = AsyncMock()
    broken = Mock(player_profile=AsyncMock(side_effect=RuntimeError("private detail")))
    app.state.module_registry = registry = Mock()
    registry.get.side_effect = {"mine": broken}.get

    with TestClient(app) as client:
        for fields in ("", "modules", "unknown.x", "player..login", ",".join(["player"] * 51)):
            assert client.get("/api/players/alice/fields", params={"fields": fields}).status_code in (400, 422)
        assert client.get("/api/players/alice/fields", params={"fields": "modules.unknown"}).status_code == 404
        core.get_player.assert_not_awaited()
        response = client.get("/api/players/alice/fields", params={"fields": "modules.mine"})
        assert response.json() == {"modules": {"mine": {"available": False, "error": True}}}
        core.get_player.return_value = None
        assert client.get("/api/players/missing/fields", params={"fields": "player.login"}).status_code == 404
        assert client.get("/api/players/bad%20login/fields", params={"fields": "player"}).status_code == 404
