from __future__ import annotations

import json

from app.core.config import settings
from app.core.module import BaseModule


class ArenaModule(BaseModule):
    module_id = "arena"
    display_name = "Арена"
    description = "Статистика боёв появится, когда общий раздел арены снова станет доступен."
    interval_seconds = 300

    def __init__(self, ctx):
        super().__init__(ctx)
        self.interval_seconds = settings.arena_interval_seconds

    async def on_initialize(self) -> None:
        db = self.db.db
        if self.meta_migrate("privacy_schema", "2"):
            # Earlier drafts may have persisted the session-specific `mine` list.
            db.execute("DELETE FROM snapshots WHERE endpoint LIKE '/api/arena%'")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def collect_once(self) -> None:
        raw = await self.ctx.api.get_json("/api/arena")
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            return
        # The endpoint currently returns 403 in the supplied capture. Until its
        # public schema is confirmed, retain only generic availability flags.
        public = {key: raw[key] for key in ("closed",) if key in raw}
        await self.save_snapshot("/api/arena", public)

    async def normalized_view(self, limit: int = 30) -> dict:
        row = self.db.db.execute(
            "SELECT payload_json,last_seen_at FROM snapshots WHERE endpoint='/api/arena' ORDER BY last_seen_at DESC LIMIT 1"
        ).fetchone()
        if not row:
            return {"kind": "arena", "available": False}
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            payload = {}
        return {
            "kind": "arena",
            "available": True,
            "closed": payload.get("closed"),
            "updated_at": row["last_seen_at"],
        }

    async def player_profile(self, login: str) -> dict:
        return {"available": False, "stats": {}, "observations": [], "events": []}


MODULE_CLASS = ArenaModule
