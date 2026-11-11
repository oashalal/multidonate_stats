#!/usr/bin/env python3
"""Снять примеры только общедоступных игровых данных (GET/SSE, без игровых действий).

Cookie используется только в оперативной памяти для авторизации транспорта.
Личные endpoint'ы и персональные поля ответов намеренно не сохраняются.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

ENDPOINTS = {
    "auction": ("/api/auction", None),
    "city_pos": ("/api/city/pos", None),
    "city_towns": ("/api/city/towns", None),
    "city_stock": ("/api/city/stock", None),
    "mine_state": ("/api/mine/state", {"c": os.getenv("MINE_CONTEXT", "home")}),
    "arena": ("/api/arena", None),
}
MINE_ROOT_FIELDS = {
    "c", "here", "hw", "hm", "hg", "nm", "dist", "bi",
    "dg", "gem", "fx", "open", "st", "lk",
}
MINE_FLOOR_FIELDS = {
    "id", "name", "seed", "n", "week", "fl", "dug", "front",
    "dg", "top", "hist", "rec", "working", "danger", "biome", "gem",
    "deep", "done", "special", "exit", "entry",
}
MINE_CARD_FIELDS = {"n", "lv", "pk", "lk", "g", "aw", "gh"}


def safe_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", name)


def valid_login(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if re.fullmatch(r"[a-z0-9_.-]{1,64}", value) and not value.startswith("~") else None


def sanitize_mine(payload):
    if not isinstance(payload, dict):
        return payload
    result = {key: value for key, value in payload.items() if key in MINE_ROOT_FIELDS}
    floor = result.get("st")
    if isinstance(floor, dict):
        clean = {key: value for key, value in floor.items() if key in MINE_FLOOR_FIELDS}
        if isinstance(clean.get("dg"), dict):
            clean["dg"] = {
                str(cell): [login for raw in values if (login := valid_login(raw))]
                for cell, values in clean["dg"].items() if isinstance(values, list)
            }
        if isinstance(clean.get("top"), list):
            rows = []
            for row in clean["top"]:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    login = valid_login(row[0])
                    if login:
                        rows.append([login, row[1]])
                elif isinstance(row, dict):
                    login = valid_login(row.get("l"))
                    if login:
                        rows.append({"l": login, "u": row.get("u")})
            clean["top"] = rows
        if isinstance(clean.get("hist"), list):
            hist = []
            for week in clean["hist"]:
                if not isinstance(week, dict):
                    continue
                item = {k: week[k] for k in ("floor", "players") if k in week}
                if isinstance(week.get("top"), list):
                    item["top"] = []
                    for row in week["top"]:
                        if isinstance(row, dict):
                            login = valid_login(row.get("l"))
                            if login:
                                item["top"].append({"l": login, "u": row.get("u")})
                        elif isinstance(row, (list, tuple)) and len(row) >= 2:
                            login = valid_login(row[0])
                            if login:
                                item["top"].append([login, row[1]])
                hist.append(item)
            clean["hist"] = hist
        result["st"] = clean
    else:
        result.pop("st", None)
    if isinstance(result.get("lk"), dict):
        cards = {}
        for raw_login, card in result["lk"].items():
            if not isinstance(card, dict):
                continue
            login = valid_login(card.get("n")) or valid_login(raw_login)
            if login:
                cards[login] = {k: card[k] for k in MINE_CARD_FIELDS if k in card}
                cards[login]["n"] = login
        result["lk"] = cards
    else:
        result.pop("lk", None)
    return result


def sanitize_auction(payload):
    if not isinstance(payload, dict):
        return payload
    result = {}
    item_fields = {"name", "slot", "rarity", "stats", "role", "base", "gear", "look"}
    if isinstance(payload.get("items"), dict):
        result["items"] = {str(i): {k: v[k] for k in item_fields if k in v}
                           for i, v in payload["items"].items() if isinstance(v, dict)}
    lot_fields = {"id", "s", "sn", "i", "n", "en", "p", "at", "u", "st"}
    if isinstance(payload.get("lots"), list):
        result["lots"] = []
        for row in payload["lots"]:
            if not isinstance(row, dict) or row.get("id") is None:
                continue
            clean = {k: row[k] for k in lot_fields if k in row and k != "s"}
            seller = valid_login(row.get("s"))
            if seller:
                clean["s"] = seller
            result["lots"].append(clean)
    if isinstance(payload.get("hist"), dict):
        result["hist"] = {str(i): [[point[j] if j < len(point) and isinstance(point[j], (int, float)) and not isinstance(point[j], bool) else None
                                    for j in range(min(4, len(point)))]
                                   for point in points if isinstance(point, list)]
                          for i, points in payload["hist"].items() if isinstance(points, list)}
    if isinstance(payload.get("vals"), dict):
        result["vals"] = {str(i): v for i, v in payload["vals"].items()
                           if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if isinstance(payload.get("cfg"), dict):
        allowed = {"on", "pub", "feePct", "feeMin", "com", "maxPrice", "maxLots", "hours", "bonus"}
        result["cfg"] = {k: payload["cfg"][k] for k in allowed if k in payload["cfg"]}
    return result


def sanitize_city_pos(payload):
    if not isinstance(payload, dict):
        return payload
    pos = payload.get("pos") if isinstance(payload.get("pos"), dict) else {}
    safe = {}
    for key, value in pos.items():
        if isinstance(key, str) and key and len(key) <= 80 and isinstance(value, list) and len(value) >= 3:
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value[:3]):
                safe[key] = value[:3]
    return {"pos": safe}


def sanitize_city_stock(payload):
    if not isinstance(payload, dict):
        return payload
    item_fields = {"id", "name", "slot", "rarity", "price", "rank", "rankMin", "rankId", "look", "stats", "effect", "drink", "role", "gear", "coins", "desc", "stand", "standName", "sale", "off", "priceText", "mat", "out"}
    array_sections = ("shelf1", "shelf2", "case", "mats", "amulets", "booths", "potions", "food")
    stand_sections = ("top", "mid", "case")
    def items(values):
        if not isinstance(values, list):
            return None
        return [{k: x[k] for k in item_fields if k in x}
                for x in values if isinstance(x, dict) and x.get("id") is not None]
    result = {}
    for store_key, store in payload.items():
        if store_key == "ok" or not isinstance(store, dict):
            continue
        clean = {k: store[k] for k in ("place", "title", "split") if k in store}
        for section in array_sections:
            value = items(store.get(section))
            if value is not None:
                clean[section] = value
        if isinstance(store.get("stands"), list):
            clean["stands"] = []
            for stand in store["stands"]:
                if not isinstance(stand, dict):
                    continue
                obj = {k: stand[k] for k in ("key", "name") if k in stand}
                for section in stand_sections:
                    value = items(stand.get(section))
                    if value is not None:
                        obj[section] = value
                clean["stands"].append(obj)
        if any(k in clean for k in array_sections) or "stands" in clean:
            result[str(store_key)] = clean
    return result


def sanitize_payload(name, payload):
    if name == "auction":
        return sanitize_auction(payload)
    if name == "city_pos":
        return sanitize_city_pos(payload)
    if name == "city_stock":
        return sanitize_city_stock(payload)
    if name == "mine_state":
        return sanitize_mine(payload)
    if name == "city_towns" and isinstance(payload, dict):
        # home and access fields (own/k/why) describe the authenticated visitor.
        result = {k: payload[k] for k in ("live", "fair", "fw") if k in payload}
        if isinstance(payload.get("list"), list):
            allowed = {"id", "nm", "name", "nw", "dg"}
            result["list"] = [{k: row[k] for k in allowed if k in row}
                              for row in payload["list"] if isinstance(row, dict)]
        return result
    if name == "arena" and isinstance(payload, dict):
        # API schema is not yet available. Keep only public availability flags.
        return {k: payload[k] for k in ("closed",) if k in payload}
    return payload


def sanitize_quest_event(payload):
    if not isinstance(payload, dict):
        return {}
    late = payload.get("late")
    result = {"late_count": len(late) if isinstance(late, list) else 0}
    if isinstance(payload.get("on"), bool):
        result["on"] = payload["on"]
    if isinstance(payload.get("dl"), (int, float)) and not isinstance(payload.get("dl"), bool):
        result["delay"] = payload["dl"]
    if isinstance(payload.get("now"), (int, float)):
        result["now"] = payload["now"]
    return result


async def capture_quest_sse(origin: str, channel: str, lsid: str, seconds: int):
    events = []
    error = None
    headers = {
        "Cookie": f"lsid={lsid}",
        "Accept": "text/event-stream",
        "Cache-Control": "no-cache",
        "User-Agent": "MultidonateStatsProbe/0.2 (read-only)",
    }
    deadline = asyncio.get_running_loop().time() + seconds
    try:
        async with httpx.AsyncClient(base_url=origin, headers=headers, timeout=None, follow_redirects=False) as client:
            async with client.stream("GET", f"/c/{channel}/api/live") as response:
                if response.status_code >= 300:
                    raise RuntimeError(f"SSE HTTP {response.status_code}")
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    raise RuntimeError("Сервер не вернул поток событий")
                event_name, event_id, data_lines = "message", "", []
                lines = response.aiter_lines()
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    try:
                        line = await asyncio.wait_for(lines.__anext__(), timeout=remaining)
                    except (asyncio.TimeoutError, StopAsyncIteration):
                        break
                    if line == "":
                        if event_name == "q" and data_lines:
                            try:
                                raw = json.loads("\n".join(data_lines))
                            except ValueError:
                                raw = {}
                            events.append({"event": "q", "payload": sanitize_quest_event(raw)})
                        event_name, event_id, data_lines = "message", "", []
                    elif not line.startswith(":"):
                        field, _, value = line.partition(":")
                        value = value[1:] if value.startswith(" ") else value
                        if field == "event":
                            event_name = value
                        elif field == "id":
                            event_id = value
                        elif field == "data":
                            data_lines.append(value)
    except Exception as exc:  # noqa: BLE001
        error = type(exc).__name__
    return events, error


def main() -> int:
    parser = argparse.ArgumentParser(description="Снять примеры общих API Multidonate (только GET/SSE)")
    parser.add_argument("--only", nargs="*", help="Источники: " + ", ".join(ENDPOINTS))
    parser.add_argument("--sse-seconds", type=int, default=0, help="Слушать общие события похода")
    parser.add_argument("--gap", type=float, default=float(os.getenv("REQUEST_GAP_SECONDS", "1.25")))
    parser.add_argument("--output", default="tools/samples", help="Каталог сохранения примеров")
    args = parser.parse_args()

    origin = os.getenv("GAME_ORIGIN", "https://play.multidonate.ru").rstrip("/")
    channel = os.getenv("GAME_CHANNEL", "").strip()
    lsid = os.getenv("GAME_LSID", "").strip()
    if not channel or not lsid:
        print("Заполните GAME_CHANNEL и GAME_LSID в .env.", file=sys.stderr)
        return 2

    output = (ROOT / args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    selected = args.only or list(ENDPOINTS)
    if any(name not in ENDPOINTS for name in selected):
        parser.error("Неизвестный источник в --only")
    client = httpx.Client(
        base_url=origin,
        headers={"Cookie": f"lsid={lsid}", "Accept": "application/json", "User-Agent": "MultidonateStatsProbe/0.2 (read-only)"},
        timeout=25,
        follow_redirects=False,
    )
    run_info = {
        "origin": origin,
        "channel": channel,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "note": "Только общие поля; личные endpoint'ы и поля исключены. Cookie в файлы не записывается.",
        "results": {},
    }
    last = 0.0

    def get_json(name: str, path: str, params):
        nonlocal last
        delay = args.gap - (time.monotonic() - last)
        if delay > 0:
            time.sleep(delay)
        try:
            last = time.monotonic()
            response = client.get(f"/c/{channel}{path}", params=params)
            metadata = {
                "status": response.status_code,
                "endpoint": path,
                "headers": {k: response.headers.get(k) for k in ("content-type", "date") if response.headers.get(k)},
            }
            try:
                raw = response.json()
                safe = sanitize_payload(name, raw)
                result = {**metadata, "json": safe}
            except ValueError:
                result = {**metadata, "text": "Ответ не является JSON; тело не сохранялось."}
            filename = safe_name(name) + ".json"
            (output / filename).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            run_info["results"][name] = {"status": response.status_code, "file": filename}
            print(f"{name}: HTTP {response.status_code} -> {output / filename}")
            return result.get("json")
        except Exception as exc:  # noqa: BLE001
            run_info["results"][name] = {"error": type(exc).__name__}
            print(f"{name}: ERROR {type(exc).__name__}", file=sys.stderr)
            return None

    try:
        for name in selected:
            path, params = ENDPOINTS[name]
            get_json(name, path, params)
        if args.sse_seconds > 0:
            print(f"Подключение к общим событиям похода на {args.sse_seconds} сек…")
            events, error = asyncio.run(capture_quest_sse(origin, channel, lsid, args.sse_seconds))
            (output / "quest_sse_events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
            run_info["results"]["sse"] = {"events_q": len(events), "file": "quest_sse_events.json"}
            if error:
                run_info["results"]["sse"]["error"] = error
    finally:
        client.close()

    (output / "probe_manifest.json").write_text(json.dumps(run_info, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Готово. Сохранены только общие поля и примеры; личные данные не записывались.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
