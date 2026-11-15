from __future__ import annotations

import logging
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query, Request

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


def _guild_ranking(request: Request, guild_module) -> dict[str, object]:
    """Combine compact per-login aggregates through module-owned read interfaces."""
    groups = guild_module.ranking_memberships()
    logins = {login for guild in groups for login in guild["members"]}
    core_activity = request.app.state.core_db.get_activity_windows_for_logins(logins)
    registry = request.app.state.module_registry

    def source_metrics(module_id: str):
        source = registry.get(module_id)
        if source is None or not source.enabled:
            return None
        try:
            return source.guild_member_metrics(logins)
        except Exception as exc:  # noqa: BLE001 - one metric must not hide the ranking
            log.error("Рейтинг гильдий: источник %s недоступен (%s)", module_id, type(exc).__name__)
            return None

    auction_metrics = source_metrics("auction")
    mine_metrics = source_metrics("mine")
    chat_metrics = source_metrics("chat")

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
        items.append({
            "guild_id": guild["guild_id"],
            "name": guild["name"],
            "tag": guild["tag"],
            "guild_level": guild["guild_level"],
            "guild_xp": guild["guild_xp"],
            "member_count": len(members),
            "activity_windows": sum(core_activity.get(login, 0) for login in members),
            "active_lots": member_sum(auction_metrics, members, "active_lots"),
            "mine_cells": member_sum(mine_metrics, members, "mine_cells"),
            "chat_messages": member_sum(chat_metrics, members, "chat_messages"),
            "total_player_levels": sum(known_levels) if known_levels else None,
            "players_with_level": len(known_levels),
        })
    return {
        "items": items,
        "sources": {
            "activity": True,
            "auction": auction_metrics is not None,
            "mine": mine_metrics is not None,
            "chat": chat_metrics is not None,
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


@router.get("/modules/{module_id}/normalized")
async def module_normalized(
    request: Request,
    module_id: str,
    limit: int = Query(30, ge=1, le=2000),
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
