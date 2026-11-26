from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.core.http_client import GameApiError, GameApiNotFound

from app.core.utils import valid_login

router = APIRouter(prefix="/api")
log = logging.getLogger("web.api")


def _module_or_404(request: Request, module_id: str):
    module = request.app.state.module_registry.get(module_id)
    if not module:
        raise HTTPException(404, "Неизвестный модуль")
    return module


def _login_or_404(login: str) -> str:
    normalized = valid_login(login)
    if not normalized:
        raise HTTPException(404, "Игрок не найден")
    return normalized


def _guild_source_metrics(request: Request, module_id: str, logins: set[str]):
    """Read one compact per-login metric through its owning module, never by cross-DB JOIN."""
    source = request.app.state.module_registry.get(module_id)
    if source is None or not source.enabled:
        return None
    try:
        return source.guild_member_metrics(logins)
    except Exception as exc:  # noqa: BLE001 - one metric must not hide the ranking
        log.error("Рейтинг гильдий: источник %s недоступен (%s)", module_id, type(exc).__name__)
        return None


def _guild_source_latest_squads(request: Request, logins: set[str]):
    """Read unique latest public arena rosters through the arena module."""
    source = request.app.state.module_registry.get("arena")
    if source is None or not source.enabled:
        return None
    try:
        return source.guild_member_latest_squads(logins)
    except Exception as exc:  # noqa: BLE001 - the rest of the guild card remains useful
        log.error("Последние отряды гильдии: архив арены недоступен (%s)", type(exc).__name__)
        return None


def _guild_followers_total(twitch_metrics, members: list[str], roster_complete: bool | None):
    """Only report a total when both the roster and every member's Twitch value are known."""
    if twitch_metrics is None or roster_complete is not True:
        return None
    values = []
    for login in members:
        followers = twitch_metrics.get(login, {}).get("followers")
        if followers is None:
            return None
        values.append(max(0, int(followers)))
    return sum(values)


def _guild_ranking(request: Request, guild_module) -> dict[str, object]:
    """Combine public guild rosters with compact statistics owned by each source module."""
    groups = guild_module.ranking_memberships()
    logins = {login for guild in groups for login in guild["members"]}
    activity_now = datetime.now(timezone.utc)
    activity_7d = request.app.state.core_db.get_activity_windows_for_logins(
        logins,
        since=activity_now - timedelta(days=7),
        until=activity_now,
    )
    activity_24h = request.app.state.core_db.get_activity_windows_for_logins(
        logins,
        since=activity_now - timedelta(hours=24),
        until=activity_now,
    )
    auction_metrics = _guild_source_metrics(request, "auction", logins)
    mine_metrics = _guild_source_metrics(request, "mine", logins)
    chat_metrics = _guild_source_metrics(request, "chat", logins)
    twitch_metrics = _guild_source_metrics(request, "twitch", logins)
    arena_metrics = _guild_source_metrics(request, "arena", logins)

    def member_sum(metrics, members: list[str], key: str):
        if metrics is None:
            return None
        return sum(int(metrics.get(login, {}).get(key, 0) or 0) for login in members)

    items = []
    for guild in groups:
        members = guild["members"]
        known_levels = [
            metrics["player_level"]
            for login in members
            if mine_metrics is not None
            and (metrics := mine_metrics.get(login))
            and metrics.get("player_level") is not None
        ]
        known_arena_ratings = [
            int(metrics["arena_rating"])
            for login in members
            if arena_metrics is not None
            and (metrics := arena_metrics.get(login))
            and metrics.get("arena_rating") is not None
        ]
        official_count = guild.get("member_count")
        items.append({
            "guild_id": guild["guild_id"],
            "name": guild["name"],
            "tag": guild["tag"],
            "guild_level": guild["guild_level"],
            "guild_xp": guild["guild_xp"],
            "member_count": int(official_count) if official_count is not None else len(members),
            "known_member_count": len(members),
            "is_listed": guild["is_listed"],
            "roster_complete": guild["roster_complete"],
            "activity_windows_7d": sum(activity_7d.get(login, 0) for login in members),
            "activity_windows_24h": sum(activity_24h.get(login, 0) for login in members),
            # Backwards-compatible alias: activity_windows now means the last 7 days.
            "activity_windows": sum(activity_7d.get(login, 0) for login in members),
            "active_lots": member_sum(auction_metrics, members, "active_lots"),
            "mine_cells": member_sum(mine_metrics, members, "mine_cells"),
            "chat_messages": member_sum(chat_metrics, members, "chat_messages"),
            "total_player_levels": sum(known_levels) if known_levels else None,
            "average_player_level": (
                round(sum(known_levels) / len(known_levels), 2) if known_levels else None
            ),
            "players_with_level": len(known_levels),
            "arena_rating_total": sum(known_arena_ratings) if known_arena_ratings else None,
            "players_with_arena_rating": len(known_arena_ratings),
            "hero_power_total": guild.get("hero_power_total"),
            "players_with_hero_power": int(guild.get("players_with_hero_power") or 0),
            "followers_total": _guild_followers_total(
                twitch_metrics, members, guild["roster_complete"]
            ),
        })
    return {
        "items": items,
        "sources": {
            "activity": True,
            "auction": auction_metrics is not None,
            "mine": mine_metrics is not None,
            "chat": chat_metrics is not None,
            "twitch": twitch_metrics is not None,
            "arena": arena_metrics is not None,
        },
    }


@router.get("/status")
async def status(request: Request):
    """Liveness plus a coarse collector health summary (no session or player data)."""
    modules = [await module.summary() for module in request.app.state.module_registry.all()]
    enabled = [m for m in modules if m["enabled"]]
    return {
        "ok": True,
        "modules": {
            "total": len(modules),
            "enabled": len(enabled),
            "with_issues": sum(1 for m in enabled if m["has_issue"]),
        },
    }


@router.get("/modules")
async def modules(request: Request):
    items = [await module.summary() for module in request.app.state.module_registry.all()]
    return {"items": items}


@router.get("/modules/{module_id}/view")
async def module_view(request: Request, module_id: str):
    return await _module_or_404(request, module_id).view_model()


@router.get("/modules/arena/players")
async def arena_players(
    request: Request,
    q: str = Query("", max_length=64),
    page: int = Query(1, ge=1, le=100_000),
    page_size: int = Query(25, ge=10, le=100),
    sort: str = Query("fights", max_length=32),
    direction: str = Query("desc", max_length=4),
    min_fights: int = Query(1, ge=1, le=100_000),
):
    """Return a paginated, sortable leaderboard of public ranked arena fights."""
    module = _module_or_404(request, "arena")
    return module.players_page(
        page=page,
        page_size=page_size,
        sort=sort,
        direction=direction,
        search=q,
        min_fights=min_fights,
    )


@router.get("/modules/{module_id}/normalized")
async def module_normalized(
    request: Request,
    module_id: str,
    limit: int = Query(30, ge=1, le=200),
    tz: str = Query("UTC", max_length=64),
):
    module = _module_or_404(request, module_id)
    if module_id in {"chat", "mine"}:
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(400, "Некорректный часовой пояс") from None
        return await module.normalized_view(limit, timezone_name=tz)
    data = await module.normalized_view(limit)
    if module_id == "guilds":
        data["ranking"] = _guild_ranking(request, module)
    return data


@router.get("/modules/guilds/items")
def guild_items(request: Request):
    """Return aggregated current equipment variants across active guild members."""
    module = _module_or_404(request, "guilds")
    if not getattr(module, "enabled", False):
        raise HTTPException(404, "Данные гильдий недоступны")
    return module.guild_items()


@router.get("/modules/guilds/heroes")
def guild_heroes(request: Request):
    """Return the current public hero table from the guilds module's saved state."""
    module = _module_or_404(request, "guilds")
    if not getattr(module, "enabled", False):
        raise HTTPException(404, "Данные гильдий недоступны")
    return module.guild_heroes()


@router.get("/modules/guilds/{guild_id}")
def guild_detail(request: Request, guild_id: str):
    """Return a saved public guild card and full known roster, enriched with Twitch totals."""
    if not guild_id or len(guild_id) > 128:
        raise HTTPException(404, "Гильдия не найдена")
    module = _module_or_404(request, "guilds")
    profile = module.guild_profile(guild_id)
    if profile is None:
        raise HTTPException(404, "Гильдия не найдена")

    members = profile["members"]
    logins = {str(member["login"]).casefold() for member in members}
    twitch_metrics = _guild_source_metrics(request, "twitch", logins)
    arena_metrics = _guild_source_metrics(request, "arena", logins)
    latest_squads = _guild_source_latest_squads(request, logins)
    activity_now = datetime.now(timezone.utc)
    activity_7d = request.app.state.core_db.get_activity_windows_for_logins(
        logins,
        since=activity_now - timedelta(days=7),
        until=activity_now,
    )
    activity_24h = request.app.state.core_db.get_activity_windows_for_logins(
        logins,
        since=activity_now - timedelta(hours=24),
        until=activity_now,
    )
    for member in members:
        login = str(member["login"]).casefold()
        member["followers"] = (
            twitch_metrics.get(login, {}).get("followers")
            if twitch_metrics is not None else None
        )
        member["activity_windows_7d"] = int(activity_7d.get(login, 0))
        member["activity_windows_24h"] = int(activity_24h.get(login, 0))
        # Keep the previous response field as an alias for the weekly value.
        member["activity_windows"] = member["activity_windows_7d"]
        arena_member = arena_metrics.get(login, {}) if arena_metrics is not None else {}
        member["arena_rating"] = arena_member.get("arena_rating")
        member["arena_rating_at_ms"] = arena_member.get("arena_rating_at_ms")

    # Weekly activity is the primary order, with daily activity as the secondary
    # signal. Role and login keep the ordering deterministic on a full tie.
    role_order = {"leader": 0, "lead": 1, "officer": 2}
    members.sort(key=lambda member: (
        -int(member.get("activity_windows_7d") or 0),
        -int(member.get("activity_windows_24h") or 0),
        role_order.get(str(member.get("role") or ""), 3),
        str(member.get("login") or "").casefold(),
    ))
    profile["followers_total"] = _guild_followers_total(
        twitch_metrics, list(logins), profile["guild"]["roster_complete"]
    )
    profile["sources"] = {
        "twitch": twitch_metrics is not None,
        "activity": True,
        "arena": arena_metrics is not None,
    }
    profile["latest_squads"] = latest_squads
    return profile


@router.get("/modules/chat/words")
async def chat_word_search(
    request: Request,
    word: str = Query(..., min_length=1, max_length=128),
):
    module = _module_or_404(request, "chat")
    try:
        return module.search_word(word)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/modules/chat/words/suggest")
async def chat_word_suggestions(
    request: Request,
    q: str = Query(..., min_length=1, max_length=128),
    limit: int = Query(10, ge=1, le=20),
):
    module = _module_or_404(request, "chat")
    try:
        return module.suggest_words(q, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/modules/auction/items")
async def auction_items(
    request: Request,
    q: str = Query("", max_length=80),
    limit: int = Query(20, ge=1, le=100),
    rarity: str = Query("", max_length=32),
    slot: str = Query("", max_length=32),
    sort: str = Query("activity", max_length=16),
    offset: int = Query(0, ge=0, le=100000),
):
    module = _module_or_404(request, "auction")
    return await module.search_items(q, limit, rarity, slot, sort, offset)


@router.get("/modules/auction/items/{item_id}")
async def auction_item_profile(
    request: Request,
    item_id: str,
    history_limit: int = Query(1000, ge=1, le=2000),
    enhancement: str | None = Query(None, max_length=16),
):
    module = _module_or_404(request, "auction")
    enhancement_key = None
    if enhancement is not None:
        if enhancement == "unknown":
            enhancement_key = "unknown"
        else:
            try:
                parsed_enhancement = int(enhancement)
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(400, "Некорректный уровень заточки") from None
            if parsed_enhancement < 0:
                raise HTTPException(400, "Некорректный уровень заточки")
            enhancement_key = str(parsed_enhancement)
    result = await module.item_profile(item_id, history_limit, enhancement_key)
    if not result.get("available"):
        raise HTTPException(404, "Предмет ещё не встречался на аукционе")
    return result


@router.get("/modules/{module_id}/players/{login}")
async def module_player(request: Request, module_id: str, login: str):
    module = _module_or_404(request, module_id)
    normalized = _login_or_404(login)
    return {"module": module_id, "login": normalized, **(await module.player_profile(normalized))}


@router.get("/activity")
async def activity_overview(
    request: Request,
    limit: int = Query(20, ge=1, le=50),
    tz: str = Query("UTC", max_length=64),
):
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(400, "Некорректный часовой пояс") from None
    return await request.app.state.core_db.get_activity_overview(limit=limit, timezone_name=tz)


@router.get("/players")
async def players(
    request: Request,
    q: str = Query("", max_length=64),
    limit: int = Query(100, ge=1, le=250),
    offset: int = Query(0, ge=0),
):
    items, total = await request.app.state.core_db.list_players(q, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}



@router.get("/players/{login}/hero")
async def player_hero(request: Request, login: str, response: Response):
    """Return live hero data only for a player currently present in a known guild roster."""
    normalized = _login_or_404(login)
    module = _module_or_404(request, "guilds")
    if not getattr(module, "enabled", False):
        raise HTTPException(404, "Данные гильдий недоступны")
    try:
        hero = await module.player_hero(normalized)
    except GameApiNotFound:
        raise HTTPException(404, "Герой не найден в актуальном составе гильдии") from None
    except GameApiError as exc:
        log.warning("Профиль героя недоступен (%s)", type(exc).__name__)
        raise HTTPException(503, "Игровой API временно не предоставил сведения о герое") from None
    if hero is None:
        raise HTTPException(404, "Герой доступен только участникам активной гильдии")
    response.headers["Cache-Control"] = "no-store"
    return {"hero": hero}


@router.get("/players/{login}/fields")
async def player_fields(request: Request, login: str, fields: str = Query(..., min_length=1, max_length=2048)):
    normalized = _login_or_404(login)
    paths = [field.split(".") for field in fields.split(",")]
    if len(paths) > 50 or any(
        len(path) > 8 or any(not part or not part.isascii() or not part.replace("_", "").isalnum() for part in path)
        or path[0] not in {"player", "activity", "modules"}
        or (path[0] == "modules" and len(path) < 2)
        for path in paths
    ):
        raise HTTPException(400, "Некорректный список полей")
    modules = {}
    for path in paths:
        if path[0] == "modules" and path[1] not in modules:
            modules[path[1]] = _module_or_404(request, path[1])

    player = await request.app.state.core_db.get_player(normalized)
    if not player:
        raise HTTPException(404, "Игрок пока не встречался ни в одном источнике")
    data = {"player": player, "modules": {}}
    if any(path[0] == "activity" for path in paths):
        data["activity"] = await request.app.state.core_db.get_player_activity(normalized)
    for module_id, module in modules.items():
        try:
            data["modules"][module_id] = await module.player_profile(normalized)
        except Exception as exc:  # noqa: BLE001 - match the full profile's error isolation
            log.error("Профиль игрока: раздел %s недоступен (%s)", module_id, type(exc).__name__)
            data["modules"][module_id] = {"available": False, "error": True}

    result = {}
    for path in paths:
        source = data
        for part in path:
            if not isinstance(source, dict) or part not in source:
                break
            source = source[part]
        else:
            target = result
            for part in path[:-1]:
                if part not in target:
                    target[part] = {}
                target = target[part]
            target[path[-1]] = source
    return result


@router.get("/players/{login}")
async def player_profile(request: Request, login: str):
    normalized = _login_or_404(login)
    player = await request.app.state.core_db.get_player(normalized)
    if not player:
        raise HTTPException(404, "Игрок пока не встречался ни в одном источнике")
    sections = {}
    for module in request.app.state.module_registry.all():
        try:
            sections[module.module_id] = await module.player_profile(normalized)
        except Exception as exc:  # noqa: BLE001 - one broken section must not hide the rest
            log.error("Профиль игрока: раздел %s недоступен (%s)", module.module_id, type(exc).__name__)
            sections[module.module_id] = {"available": False, "error": True}
    activity = await request.app.state.core_db.get_player_activity(normalized)
    return {"player": player, "modules": sections, "activity": activity}
