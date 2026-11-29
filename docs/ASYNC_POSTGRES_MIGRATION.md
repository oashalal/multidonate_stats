# План: Docker, разделение на сервисы, асинхронный доступ к данным и PostgreSQL

Статус: **предложение**, ничего из описанного ещё не реализовано. Документ опирается на код
commit `884f6d3` (ветка `main`). Перед каждым этапом сверяйтесь с исходниками (AGENTS.md, п. 1).

Порядок этапов: **сначала** приложение упаковывается в Docker и делится на два сервиса —
сборщик (`collector`) и сайт (`web`) — ещё на SQLite. **Потом** доступ к БД становится
асинхронным, и только после этого SQLite заменяется на PostgreSQL (третьим контейнером).

## 1. Исходное состояние (что показал аудит кода)

| Наблюдение | Где | Последствие |
|---|---|---|
| Методы объявлены `async`, но внутри — синхронный `sqlite3` (`execute/fetchall/commit`) | `app/core/database.py`, все `app/modules/*/module.py` | Любой запрос к БД блокирует event loop: пока аукцион пишет пакет лотов, все HTTP-запросы сайта и остальные сборщики стоят. Это прямо признано в `docs/ARCHITECTURE.md` и `docs/MODULE_AUTHORING.md`. |
| Одно соединение на файл, `check_same_thread=False` | `ModuleDatabase.open`, `CoreDatabase.open` | Нет параллельного чтения даже там, где WAL его позволяет. |
| Синхронные маршруты `def guild_items / guild_heroes / guild_detail` | `app/web/api.py` | FastAPI выполняет их в threadpool, то есть **то же соединение** используется одновременно из потока и из event loop. Это гонка (риск `sqlite3.ProgrammingError: Recursive use of cursors` и чтения незакоммиченной транзакции сборщика). Исправить нужно сразу. |
| Сборщики стартуют в lifespan веб-приложения, `workers=1` | `main.py` | Сайт и сборщики делят один event loop и один процесс; масштабировать сайт воркерами нельзя. |
| Маршрут `/api/players/{login}/hero` делает **живой запрос к игре** через `GuildsModule.player_hero()` → `ctx.api.get_json` | `app/web/api.py`, `guilds/module.py:1098` | После разделения у сайта не будет `GAME_LSID` и `GameApiClient`; запрос нужно проксировать в сборщик, чтобы он шёл через общий лимит частоты. |
| Состояние в памяти процесса: `enabled/last_success_at/last_error/last_run_duration_ms` модулей (в т. ч. SSE-цикл quest), метрики циклов, HTTP-метрики, debug-сессии и счётчик неудачных входов | `BaseModule`, `quest/module.py`, `performance.py`, `diagnostics.py`, `debug.py` | При разделении это состояние нужно передать между процессами (этап 2). Других runtime-кэшей, которые читают view-методы, аудит не нашёл — перепроверить при реализации. |
| `initialize()` создаёт/мигрирует таблицы всех модулей при старте | `BaseModule.initialize`, `on_initialize` модулей | Миграции должен выполнять только сборщик; сайт открывает базы только на чтение. |
| `VACUUM` и `wal_checkpoint(TRUNCATE)` в модуле чата | `chat/module.py` | При читателях из другого процесса эти операции будут получать `SQLITE_BUSY`/ждать — учесть в этапе 2. |
| Запросы к игре намеренно сериализованы: `REQUEST_GAP_SECONDS=1.25`, `MAX_CONCURRENT_REQUESTS=1` | `GameApiClient` | **Ускорять сбор параллелизмом HTTP нельзя и не нужно** — это политика бережного read-only доступа. Выигрыш — в отзывчивости сайта и в том, что БД/CPU не задерживают чужие циклы. |
| Развёртывание: systemd-сервис + updater, который делает `git pull` и перезапуск | `deploy/*` | Заменяется на Docker Compose (этап 1). |

SQLite-специфика, которую придётся переписать при переходе на PostgreSQL (подсчёт по `app/` и `tools/`):

| Конструкция | Кол-во | Замена в PostgreSQL |
|---|---|---|
| `COLLATE NOCASE` | 88 | Логины уже нормализуются `valid_login()` в нижний регистр и ASCII → обычный `text` + `CHECK (login = lower(login))`. Для `display_name` — `lower()` + индекс по выражению либо `citext`. |
| `INTEGER PRIMARY KEY AUTOINCREMENT` | 25 | `bigint GENERATED ALWAYS AS IDENTITY` |
| `VACUUM`, `PRAGMA wal_checkpoint/page_count/page_size/journal_mode/synchronous/busy_timeout` | ~30 | Удалить; место и обслуживание — autovacuum, `pg_total_relation_size()`, `DROP PARTITION`. |
| `PRAGMA table_info`, `sqlite_master` | 13 | `information_schema.columns` / `to_regclass()`; ad-hoc миграции → версионные. |
| `julianday(...)`, `strftime(...)` | 10 | Сравнение `timestamptz` напрямую, `date_trunc`, `AT TIME ZONE`. |
| `INSERT OR IGNORE` | 7 | `INSERT … ON CONFLICT DO NOTHING` |
| `GROUP_CONCAT` | 2 | `string_agg` / `array_agg` |
| `create_function('ulower')`, `create_function('player_sort_key')` | 2 | `lower()` (Unicode-корректен в UTF-8 БД); сортировка с «Ё» — ICU-коллация `"ru-x-icu"`, проверить тестом на текущие ожидания `_player_sort_key`. |
| `cursor.lastrowid` | 2 | `RETURNING id` |
| Плейсхолдеры `?` | везде | `%s` (psycopg) |
| Время как ISO-строка `TEXT` (`utc_now()`) | все таблицы | `timestamptz` — главное ускорение для окон «24 ч / 30 дней» и графиков. |
| `payload_json TEXT` | snapshots, events, модульные таблицы | `jsonb` там, где по JSON фильтруют; `text`/`jsonb` для архивных снимков. |
| Лимит чата по размеру файла (`CHAT_DB_MAX_BYTES`, `stat().st_size`) | `chat/module.py` | `pg_total_relation_size()` по таблицам схемы `chat` либо ретенция через партиции. |

## 2. Целевая архитектура

### После этапа 2 (Docker, два сервиса, SQLite)

```
 Docker Compose (один хост)
 ┌──────────────────────────────────────┐   сеть backend (internal)  ┌───────────────────────────────┐
 │ collector  (1 реплика, всегда)       │◄───────────────────────────│ web  (uvicorn, N воркеров)    │
 │  python -m app.collector             │  GET /internal/health      │  uvicorn main:app             │
 │  GameApiClient (GET/SSE, общий gap)  │  GET /internal/metrics     │  /, /static, /api, /debug     │
 │  модули: run_forever(), миграции     │  GET /internal/hero/{login}│  без GAME_LSID                │
 │  внутренний HTTP :8081 (не публ.)    │                            │  публикует :80 (или за Caddy) │
 └──────────────┬───────────────────────┘                            └──────────────┬────────────────┘
                │ запись (rw)                                         чтение (mode=ro) │
                ▼                                                                     ▼
          /opt/multidonate-stats/data  (bind mount: core.sqlite3, modules/*.sqlite3, WAL)
          /opt/multidonate-stats/logs  (collector.log*, web.log*)
```

### После этапа 4 (PostgreSQL)

```
 collector ──rw (роль multidonate)──►  postgres:16 (контейнер, сеть backend, том pgdata)  ◄──ro (роль multidonate_ro)── web
```

Ключевые решения:

1. **Один образ — две роли.** Один `Dockerfile`, одна сборка; роль задаётся командой контейнера.
   Для локальной разработки и тестов сохраняется режим «всё в одном процессе»
   (`APP_ROLE=all`, как сейчас `python main.py`).
2. **Сборщик — строго одна реплика.** Две реплики дублировали бы запросы к игре. В compose —
   без `deploy.replicas`, плюс файловая блокировка (`flock` на `data/collector.lock`) при старте
   как защита от случайного второго экземпляра.
3. **Только сборщик пишет в БД.** Сайт открывает SQLite через URI `file:...?mode=ro` (на этапе 4 —
   роль PostgreSQL только на чтение). Сайт не применяет миграции.
4. **Секрет `GAME_LSID` есть только у сборщика** — через Docker secret (файл в `/run/secrets`),
   а не через переменную окружения, чтобы он не был виден в `docker inspect`.
5. **Многопоточность — точечно.** Параллелизм сайта — воркеры uvicorn (процессы). Python-потоки
   не ускоряют CPU из-за GIL; для CPU-задач сборщика (индекс слов чата, тяжёлые агрегаты) —
   `ProcessPoolExecutor` с 1–2 воркерами. Free-threaded CPython 3.13t в прод не берём.
6. **Драйвер PostgreSQL — psycopg 3 + psycopg_pool**: `%s` механически заменяет `?`, есть async и
   sync API (sync нужен `tools/`, `maintenance.py`, тестам), `dict_row` повторяет `sqlite3.Row`,
   `COPY` для переноса данных. ORM не вводим.

## 3. Этапы

Каждый этап — отдельный PR (или серия), проходит CI, выкатывается через `prod` и может
работать в проде самостоятельно.

### Этап 0. Базовая линия и срочные исправления (1–2 дня)

- [ ] Снять метрики из `/debug` на проде за сутки: P50/P95 event loop lag, время маршрутов
      (`/api/activity`, `/api/players`, `/api/modules/guilds/*`, `/api/modules/auction/items*`),
      длительность и доля SQLite в циклах модулей; размеры файлов БД. Это критерий успеха этапов.
- [ ] Нагрузочный сценарий (k6 или locust, `tools/loadtest/`) по тем же маршрутам — против
      локальной копии данных, не против прода и не на рабочих `data/`.
- [ ] Исправить гонку: `guild_items`, `guild_heroes`, `guild_detail` сделать `async def`.
      Тест на параллельные запросы этих маршрутов во время цикла сборщика.
- [ ] Ответы через `orjson` (`ORJSONResponse` по умолчанию).

### Этап 1. Контейнеризация без изменения поведения (3–5 дней)

Цель: тот же единый процесс, но в Docker. Отделяет риск «новый способ деплоя» от риска
«новая архитектура».

- [ ] `Dockerfile` (multi-stage): `python:3.11-slim` (версия как в CI), зависимости в
      отдельном слое, непривилегированный пользователь с фиксированным UID/GID (например,
      `10001`), `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, `HEALTHCHECK` на `/api/status`.
      В образ не попадают `.env`, `data/`, `logs/`, `.git` (`.dockerignore`). Git commit для
      debug-панели передаётся build-arg-ом (`APP_GIT_COMMIT`), т. к. `.git` в образе нет.
- [ ] `compose.yaml` с одним сервисом `app`: bind mount `/opt/multidonate-stats/data` и `logs`,
      `ports: "80:8080"` (вместо `CAP_NET_BIND_SERVICE`), `restart: unless-stopped`,
      `stop_grace_period: 30s` (корректное закрытие SQLite), лимиты памяти, ротация логов
      драйвера `json-file` (`max-size`, `max-file`).
- [ ] Секреты: поддержать в `config.py` чтение `GAME_LSID_FILE`, `TWITCH_CLIENT_SECRET_FILE`,
      `DEBUG_PASSWORD_FILE` (значение из файла имеет приоритет); в compose — `secrets:` из файлов
      с правами `600`. Несекретные настройки — `env_file: .env`.
- [ ] Сборка образа в CI: в `promote-prod.yml` после тестов — `docker build` и push в GHCR
      с тегом = SHA коммита и подвижным тегом `prod`. Smoke-тест образа в CI:
      `ENABLED_MODULES=` (без сборщиков и без cookie), ожидание healthcheck.
      Альтернатива без реестра — сборка на сервере из checkout (проще, но дольше и требует
      build-инструментов на сервере).
- [ ] Updater: systemd-timer остаётся, но вместо `git pull` + перезапуска делает
      `docker compose pull && docker compose up -d`, ждёт `healthy`, при неудаче возвращает
      предыдущий тег образа (тег хранится в `.env` как `IMAGE_TAG`). Перед релизом со сменой
      схемы — копия `data/` (как сейчас требует README).
- [ ] Перевод сервера: установить `docker-ce` и `docker-compose-plugin` из репозитория Docker
      (Ubuntu 24.04), `chown -R 10001:10001 data logs`, остановить и отключить старый
      `multidonate-stats.service`, поднять compose. Откат — обратно включить systemd-сервис
      (данные совместимы, схема не менялась).
- [ ] Документация: `docs/DEPLOYMENT.md` (новый раздел Docker, старый — как путь отката до
      завершения перехода), `deploy/install.sh`.

### Этап 2. Разделение на сервисы `collector` и `web` на SQLite (1–2 недели)

Главный выигрыш этапа: запись и CPU сборщиков больше не блокируют event loop сайта —
они в другом процессе/контейнере. Сайт можно запускать несколькими воркерами.

**Роли и точки входа**

- [ ] `app/collector.py` (`python -m app.collector`): текущий lifespan без FastAPI-маршрутов
      сайта — открытие баз, `initialize()` (миграции), `run_forever()` модулей, `GameApiClient`,
      Twitch-клиент; обработка `SIGTERM` (отмена задач, закрытие баз), `flock` от второго экземпляра.
- [ ] Внутренний HTTP сборщика (маленькое FastAPI-приложение на `:8081`, слушает только сеть
      `backend`, порт не публикуется): `GET /internal/health`, `GET /internal/metrics` (метрики
      циклов и event loop из `CollectorPerformanceMetrics`), `GET /internal/hero/{login}`
      (вызов `GuildsModule.player_hero()` через общий `GameApiClient`). Защита: доступ только из
      сети `backend` + общий токен `INTERNAL_API_TOKEN` (Docker secret) в заголовке.
- [ ] `main:app` в роли `web`: регистрирует модули для view/профилей, но вызывает новый
      `open_readonly()` вместо `initialize()`, не создаёт `GameApiClient`/`TwitchApiClient`,
      не запускает `run_forever()`. Режим `APP_ROLE=all` (локально/тесты) работает как сейчас.
- [ ] Разделить `BaseModule.initialize()` на `migrate()` (только сборщик) и `open_readonly()`
      (только сайт); `ModuleDatabase/CoreDatabase.open(readonly=True)` → URI `mode=ro`,
      `PRAGMA query_only=ON`, `busy_timeout`. Если база ещё не создана — модуль в вебе помечается
      недоступным, а не падает.

**Межпроцессное состояние**

- [ ] Статус модулей (`enabled`, `last_success_at`, `last_error`, `last_run_duration_ms`) →
      новая таблица `module_status` в `core.sqlite3`: сборщик обновляет её в начале/конце цикла
      (и из SSE-цикла quest), `summary()` в вебе читает оттуда. Можно опереться на существующие
      `add_run/finish_run`.
- [ ] `/api/players/{login}/hero` в вебе → прокси на `collector:/internal/hero/{login}` через
      `httpx.AsyncClient` с таймаутом; ошибки отображаются в те же 404/503, что сейчас;
      `Cache-Control: no-store` сохраняется. `tid` по-прежнему не сохраняется нигде.
- [ ] Debug-панель: метрики сборщика — из `/internal/metrics`; HTTP-метрики сайта — по воркерам.
      Чтобы суммировать воркеры, каждый воркер раз в 15 с пишет свою сводку в отдельный файл
      `data/web_state.sqlite3` (единственная база, в которую пишет веб; ключ — `pid`), панель
      агрегирует. Логи: каждый сервис пишет свой файл (`collector.log*`, `web.log*`) в общий
      том `logs`; маскирование секретов остаётся.
- [ ] Debug-сессии при нескольких воркерах: заменить серверный словарь на подписанный
      stateless-токен (HMAC с ключом из `DEBUG_PASSWORD`, срок жизни внутри токена,
      HttpOnly/SameSite=Strict как сейчас); счётчик неудачных входов — в `web_state.sqlite3`
      (общий для воркеров). Сброс сессий при перезапуске сохраняется ротацией ключа
      (случайная соль в `web_state` при старте сервиса).

**SQLite между двумя контейнерами**

- [ ] Только bind mount/локальный том на том же хосте (WAL требует общей памяти через `-shm`;
      сетевые ФС и Docker Desktop на macOS для прода не годятся). Одинаковый UID в обоих контейнерах.
- [ ] Том данных в `web` монтируется **rw**, но базы открываются `mode=ro`: читателю WAL нужен
      доступ к `-shm`, а `:ro`-монтирование ломает чтение WAL-баз.
- [ ] `VACUUM` чата: держит эксклюзивную блокировку, читатели сайта будут ждать. Перенести
      лимит размера на oldest-first удаление без регулярного `VACUUM` (оставить
      `incremental_vacuum` при `auto_vacuum=INCREMENTAL` или редкий `VACUUM` в ночное окно) и
      выставить сайту `busy_timeout` ≥ 5 с.
- [ ] Короткие транзакции чтения в вебе (не держать курсоры между `await`), чтобы не мешать
      checkpoint-у WAL.

**Compose**

- [ ] Сервисы `collector` и `web` из одного образа; сети `backend` (`internal: true`) и
      `egress` (выход в интернет — только у `collector`); `web.depends_on.collector:
      condition: service_healthy`; healthcheck сборщика — `/internal/health`.
- [ ] Секреты по сервисам: `game_lsid`, `twitch_client_secret` — только `collector`;
      `debug_password` — только `web`; `internal_api_token` — обоим.
- [ ] `web`: `uvicorn main:app --workers 2` (далее по числу ядер), `--proxy-headers` если за
      прокси. Опционально сервис `caddy`/`nginx` перед `web`: HTTPS (закрывает требование
      README не вводить пароль debug по HTTP), отдача `/static` без Python, `limit_req` на `/api/debug/login`.
- [ ] Updater перезапускает оба сервиса и проверяет health обоих.
- [ ] Тесты: веб в роли `web` не запускает сборщики и не открывает базы на запись; прокси героя;
      агрегация статусов; режим `APP_ROLE=all` — регрессия существующего набора.
- [ ] Обновить README («запускается одним процессом», «не запускайте несколько workers» больше
      не верны), `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `AGENTS.md` (сайт не делает
      запросов к игре напрямую — только через сборщик).

Критерий: P95 маршрутов сайта не растёт во время циклов аукциона и гильдий; event loop lag
веба < 20 мс независимо от сборщиков.

### Этап 3. Асинхронный слой доступа к данным поверх SQLite (1–2 недели)

После разделения блокировки остаются внутри каждого процесса: в сборщике модули мешают друг
другу, в вебе тяжёлый запрос блокирует свой воркер. Этап готовит код и к PostgreSQL.

- [ ] Интерфейс `app/core/db/` (протокол `AsyncDatabase`): `fetch_all`, `fetch_one`, `fetch_val`,
      `execute`, `execute_many`, `async with db.transaction():`. Реализация `SqliteBackend`:
      - в сборщике — один поток-писатель на файл (`ThreadPoolExecutor(max_workers=1)`), все
        записи и транзакции через него;
      - в вебе — пул из 2–4 read-only соединений в потоках;
      - `TimedCursor/TimedConnection` заменяются измерением внутри бэкенда (`db_ms` остаётся в
        debug-панели, ожидание очереди — отдельно `db_wait_ms`).
- [ ] Перевести `ModuleDatabase`, `CoreDatabase`, `BaseModule.meta_*`, затем модули по одному:
      `quest (12 вызовов) → twitch (19) → city (24) → mine (32) → arena (31) → guilds (41) →
      chat (50) → auction (92)`. `self.db.db.execute(...).fetchall()` → `await self.db.fetch_all(...)`;
      многошаговые записи — в `async with transaction()`.
- [ ] Синхронные помощники, вызываемые из API (`guild_member_metrics`,
      `get_activity_windows_for_logins`, `ranking_memberships`, `list_logins`), сделать async;
      в `_guild_ranking` и `player_profile` собирать модули через `asyncio.gather`.
- [ ] Индекс слов чата и другие CPU-тяжёлые расчёты сборщика — в `ProcessPoolExecutor`.
- [ ] Обновить `docs/MODULE_AUTHORING.md`; тест-страж против прямого `sqlite3`/`.db.db.` в `app/modules/`.

### Этап 4. PostgreSQL вместо SQLite (2–3 недели, включая переключение)

**Схема и код**

- [ ] Зависимости `psycopg[binary,pool]>=3.2`; настройки `DATABASE_URL` (пусто → SQLite),
      `DB_POOL_MIN/MAX`, `DB_STATEMENT_TIMEOUT_MS`. Пароль — Docker secret (`DATABASE_PASSWORD_FILE`),
      маскирование в логах; не выводить в `/api/status` и `/debug`.
- [ ] `PostgresBackend` с тем же интерфейсом: `AsyncConnectionPool`, `dict_row`,
      `search_path = <module_id>` на модуль, `statement_timeout`. Одна БД, **схема на модуль**
      (`core`, `auction`, `chat`, …) — сохраняет инвариант «модули не читают чужие таблицы».
- [ ] Версионные миграции вместо `CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` + `*_meta`:
      `app/modules/<id>/migrations/NNNN_*.sql`, таблица `core.schema_migrations`, применение
      сборщиком под `pg_advisory_lock`. Веб только проверяет версию.
- [ ] DDL: `timestamptz` для `*_at`, `bigint identity`, `jsonb` для фильтруемого JSON, явные
      `NOT NULL/CHECK`, FK внутри схемы; `pg_trgm` + GIN для поиска игроков (`ILIKE` с тем же
      `like_escape()`).
- [ ] На время перехода диалектные различия — только в тех запросах, что реально различаются
      (julianday, upsert-ы, GROUP_CONCAT), без общего «переводчика» SQL.
- [ ] Debug-панель: размеры по `pg_total_relation_size`, таблицы из `information_schema`,
      `pg_stat_database`, топ запросов из `pg_stat_statements`. Лимит чата — по размеру таблиц схемы `chat`.
- [ ] CI: матрица `backend: [sqlite, postgres]`, service-контейнер `postgres:16`; временная БД
      на сессию, `TRUNCATE` между тестами. Контрактные тесты одинаковых ответов `/api/*` на обоих бэкендах.

**Compose**

- [ ] Сервис `postgres:16` (официальный образ): именованный том `pgdata`, только сеть `backend`,
      порт не публикуется, `healthcheck: pg_isready`, пароль через `POSTGRES_PASSWORD_FILE`;
      init-скрипт создаёт роли `multidonate` (владелец схем, для `collector`) и `multidonate_ro`
      (только `SELECT`, для `web`). `collector.depends_on.postgres: service_healthy`.
- [ ] Тюнинг — через `command: postgres -c ...` или смонтированный `postgresql.conf`, под RAM
      сервера: `shared_buffers` ≈ 25 % выделенной памяти, `effective_cache_size` ≈ 50–75 %,
      `work_mem` 16–32 MB, `maintenance_work_mem` 256 MB, `random_page_cost=1.1`,
      `wal_compression=on`, `shared_preload_libraries=pg_stat_statements`, `shm_size` контейнера ≥ 256 MB.
- [ ] Бэкапы: systemd-timer на хосте с `docker compose exec -T postgres pg_dump -Fc` и ротацией
      N копий; updater делает дамп перед релизом с новыми миграциями. Проверить восстановление.
- [ ] Пулы: `web workers × DB_POOL_MAX + пул collector` < `max_connections` с запасом; PgBouncer не нужен.

**Перенос данных и переключение**

- [ ] `tools/migrate_sqlite_to_postgres.py` (запускается одноразовым контейнером
      `docker compose run --rm collector python tools/...`): dry-run по умолчанию,
      `PRAGMA integrity_check`, `COPY` с конвертацией ISO-строк в `timestamptz` и JSON в `jsonb`,
      `setval` для identity, сверка числа строк и контрольных сумм; отчёт без содержимого
      `payload_json`; опция `--skip-snapshots`.
- [ ] Порядок: `docker compose stop collector web` → копия `data/` → миграция → сверка →
      `DATABASE_URL` → `up -d` → health → наблюдение сутки. Откат — убрать `DATABASE_URL` и
      поднять на сохранённых SQLite-файлах (данные за период работы на PG теряются — принять явно
      или дописать обратный экспорт). SQLite-бэкенд держать 1–2 недели как путь отката.

### Этап 5. Производительность запросов в PostgreSQL (первая итерация ~1–2 недели, далее постоянно)

- [ ] По `pg_stat_statements` и `EXPLAIN (ANALYZE, BUFFERS)` — топ-10 запросов по суммарному времени.
- [ ] Python-агрегации → SQL: окна активности (`date_trunc`, `generate_series`, `AT TIME ZONE`),
      медианы аукциона (`percentile_cont`), рейтинги (window functions), топ подорожавших за 7 дней.
- [ ] Тяжёлые сводки (рейтинг гильдий, обзор активности, аналитика рынка, сводная экипировка) —
      материализованные представления, которые **сборщик** обновляет
      `REFRESH MATERIALIZED VIEW CONCURRENTLY` после цикла; либо TTL-кэш в вебе на 15–60 с.
- [ ] Большие append-only таблицы (история лотов/цен, сообщения чата, бои арены,
      `core.player_activity`, `snapshots`) — партиции по месяцу; ретенция — `DROP/DETACH PARTITION`.
- [ ] Индексы под реальные фильтры, `BRIN` по времени, частичные индексы для активных записей.
- [ ] Массовые записи: `COPY` или `INSERT … SELECT FROM unnest(...)`; upsert-ы с
      `ON CONFLICT … DO UPDATE … WHERE` (не трогать неизменённые строки).
- [ ] Autovacuum для горячих таблиц; `idle_in_transaction_session_timeout`.
- [ ] Оценить `tsvector` + GIN для индекса слов чата — только при сохранении семантики точного вхождения.

### Этап 6. Очистка и документация

- [ ] Удалить `SqliteBackend`, `TimedCursor/TimedConnection`, SQLite-ветки SQL,
      `web_state.sqlite3` (перенести в схему `web` PostgreSQL), SQLite-вариант `maintenance.py` и
      `tools/cleanup_snapshots.py`; CI — только `postgres`; удалить systemd-unit старого сервиса.
- [ ] README, `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/MODULE_AUTHORING.md`, `AGENTS.md`
      (запрет рабочей БД в тестах распространить на PostgreSQL; секреты — включая пароль БД и
      `INTERNAL_API_TOKEN`).

## 4. Что не меняется

- Сборщик остаётся read-only: только GET/SSE через `GameApiClient`, общий `REQUEST_GAP_SECONDS`
  и `MAX_CONCURRENT_REQUESTS`. Разделение на сервисы не создаёт второго сборщика; живые запросы
  сайта (герой) идут через тот же клиент сборщика.
- `GAME_LSID` не попадает в БД, логи, ответы, образ Docker и окружение контейнера `web`.
- Правила нормализации и приватности, состав сохраняемых полей, API-контракт `/api/*`.

## 5. Риски

| Риск | Мера |
|---|---|
| SQLite из двух контейнеров: блокировки, `SQLITE_BUSY` при `VACUUM`/checkpoint | Пишет только сборщик, веб `mode=ro` + `busy_timeout`, отказ от регулярного `VACUUM`, только локальный том. |
| Второй экземпляр сборщика (ручной `docker compose run`, ошибка в compose) | `flock` на `data/collector.lock`, одна реплика в compose. |
| Утечка секрета через образ/`docker inspect`/логи | Docker secrets из файлов `600`, `.dockerignore`, маскирование, тест на отсутствие `GAME_LSID` в окружении `web`. |
| Отличия семантики SQLite/PostgreSQL (сортировка с «Ё», регистр, даты-строки vs `timestamptz`) | Контрактные тесты одинаковых ответов до переключения. |
| Объём правок в `auction` (92 SQL-вызова, ~1900 строк) | Переводить последним, отдельным PR. |
| Потеря данных при переносе | Dry-run, сверка, копия `data/` и `pg_dump`, SQLite-файлы как путь отката. |
| Память сервера (Docker + PostgreSQL + воркеры) | Лимиты памяти контейнеров, старт с 2 воркеров, умеренный `shared_buffers`. |

## 6. Ориентировочные сроки

| Этап | Оценка | Выкатывается отдельно |
|---|---|---|
| 0. Базовая линия и гонка в API | 1–2 дня | да |
| 1. Docker, один сервис | 3–5 дней | да |
| 2. Разделение `collector`/`web` на SQLite | 1–2 недели | да — основной выигрыш отзывчивости сайта |
| 3. Async-слой над SQLite | 1–2 недели | да |
| 4. PostgreSQL (схема, контейнер, перенос) | 2–3 недели | да |
| 5. Оптимизация запросов | 1–2 недели, далее постоянно | по частям |
| 6. Очистка и документация | 2–3 дня | да |

Итого ≈ 7–10 недель работы одного разработчика.
