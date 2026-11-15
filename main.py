from __future__ import annotations

import asyncio
import importlib
import logging
import pkgutil
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import ROOT_DIR, settings
from app.core.database import CoreDatabase
from app.core.http_client import GameApiClient
from app.core.logging_config import configure_logging
from app.core.module import ModuleContext
from app.core.performance import CollectorPerformanceMetrics
from app.core.registry import ModuleRegistry
from app.core.twitch_client import TwitchApiClient
import app.modules as modules_package
from app.web.api import router as api_router
from app.web.debug import router as debug_router
from app.web.diagnostics import RequestMetrics, route_metric_template

log = logging.getLogger("main")


def build_modules(ctx: ModuleContext) -> ModuleRegistry:
    """Discover every app.modules.<package> that exports MODULE_CLASS."""
    registry = ModuleRegistry()
    for info in sorted(pkgutil.iter_modules(modules_package.__path__), key=lambda item: item.name):
        if not info.ispkg or info.name.startswith("_"):
            continue
        package = importlib.import_module(f"{modules_package.__name__}.{info.name}")
        module_class = getattr(package, "MODULE_CLASS", None)
        if module_class is None:
            log.warning("Пакет модуля %s пропущен: не экспортирует MODULE_CLASS", info.name)
            continue
        registry.register(module_class(ctx))
    return registry


def remove_legacy_account_database() -> None:
    """Delete the account-specific database created by an earlier prototype.

    It contains /api/me responses from one collector session and is not valid
    shared-player statistics. SQLite sidecar files are removed as well.
    """
    for suffix in ("", "-wal", "-shm", "-journal"):
        legacy = settings.modules_dir / f"account.sqlite3{suffix}"
        if legacy.exists():
            try:
                legacy.unlink()
                log.warning("Удалён старый файл персональной статистики: %s", legacy.name)
            except OSError as exc:
                raise RuntimeError(f"Не удалось удалить старую персональную базу {legacy.name}: {exc}") from exc


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(settings.log_dir, settings.log_level)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.modules_dir.mkdir(parents=True, exist_ok=True)
    remove_legacy_account_database()

    performance_metrics = CollectorPerformanceMetrics()
    core_db = CoreDatabase(settings.core_db_path, performance_metrics=performance_metrics)
    await core_db.open()
    api = GameApiClient(settings, performance_metrics=performance_metrics)
    # Внешний Twitch API нужен только модулю twitch; без ключей клиент не создаётся.
    twitch = TwitchApiClient(settings, performance_metrics=performance_metrics) if settings.twitch_configured else None
    ctx = ModuleContext(
        api=api,
        core_db=core_db,
        data_dir=settings.modules_dir,
        performance_metrics=performance_metrics,
        twitch=twitch,
    )
    registry = build_modules(ctx)
    app.state.core_db = core_db
    app.state.api_client = api
    app.state.module_registry = registry
    app.state.performance_metrics = performance_metrics
    app.state.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    tasks: list[asyncio.Task] = []
    try:
        tasks.append(asyncio.create_task(performance_metrics.monitor_event_loop(), name="diagnostics:event-loop"))
        for module in registry.all():
            await module.initialize()
            module.enabled = module.module_id in settings.enabled_modules
            if module.enabled:
                log.info("Модуль включён: %s", module.module_id)
                tasks.append(asyncio.create_task(module.run_forever(), name=f"module:{module.module_id}"))
            else:
                log.info("Модуль выключен: %s", module.module_id)

        unknown = settings.enabled_modules - set(registry.ids())
        if unknown:
            log.warning("ENABLED_MODULES содержит неизвестные модули: %s", ", ".join(sorted(unknown)))
        log.info("Сборщик запущен для канала %s", settings.game_channel)

        yield
    finally:
        # Reached on normal shutdown and when a module fails to initialise: never
        # leave collector tasks or open SQLite files behind.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for module in registry.all():
            await module.close()
        await api.close()
        if twitch is not None:
            await twitch.close()
        await core_db.close()
        log.info("Сборщик остановлен")


app = FastAPI(
    title="Multidonate Stats Collector",
    version="0.3.0",
    description="Общая read-only статистика Multidonate без профиля аккаунта сборщика.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=ROOT_DIR / "app" / "web" / "static"), name="static")
app.state.request_metrics = RequestMetrics()


@app.middleware("http")
async def collect_request_metrics(request: Request, call_next):
    path = request.url.path
    if path == "/debug" or path.startswith("/api/debug/") or path in {"/static/debug.js", "/static/debug.css"}:
        return await call_next(request)
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        # Revalidate HTML and frontend assets on every navigation/request so
        # browsers do not keep serving stale files after a deployment.
        if path == "/" or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response
    finally:
        route = request.scope.get("route")
        route_template = route_metric_template(route)
        app.state.request_metrics.record(
            request.method,
            route_template,
            status_code,
            (time.perf_counter() - started) * 1000,
        )


app.include_router(api_router)
app.include_router(debug_router)

@app.get("/")
async def index():
    return FileResponse(ROOT_DIR / "app" / "web" / "static" / "index.html")


if __name__ == "__main__":
    import uvicorn

    # One process only: every worker would start its own set of collectors.
    uvicorn.run("main:app", host=settings.web_host, port=settings.web_port, workers=1)
