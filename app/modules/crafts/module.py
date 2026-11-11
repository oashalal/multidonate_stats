from __future__ import annotations

from app.core.module import BaseModule


class CraftsModule(BaseModule):
    module_id = "crafts"
    display_name = "Ремёсла"
    description = "Статистика ремёсел появится позже."
    interval_seconds = 3600

    async def collect_once(self) -> None:
        # Intentionally no game requests until a read-only endpoint is confirmed.
        return
