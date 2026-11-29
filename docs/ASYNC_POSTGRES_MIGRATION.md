# План: асинхронный доступ к данным, многопроцессная схема и PostgreSQL

Статус: **предложение**, ничего из описанного ещё не реализовано. Документ опирается на код
commit `884f6d3` (ветка `main`). Перед каждым этапом сверяйтесь с исходниками (AGENTS.md, п. 1).

## 1. Исходное состояние (что показал аудит кода)

| Наблюдение | Где | Последствие |
|---|---|---|
| Методы объявлены `async`, но внутри — синхронный `sqlite3` (`execute/fetchall/commit`) | `app/core/database.py`, все `app/modules/*/module.py` | Любой запрос к БД блокирует event loop: пока аукцион пишет пакет лотов, все HTTP-запросы сайта и остальные сборщики стоят. Это прямо признано в `docs/ARCHITECTURE.md` и `docs/MODULE_AUTHORING.md`. |
| Одно соединение на файл, `check_same_thread=False` | `ModuleDatabase.open`, `CoreDatabase.open` | Нет параллельного чтения даже там, где WAL его позволяет. |
| Синхронные маршруты `def guild_items / guild_heroes / guild_detail` | `app/web/api.py` | FastAPI выполняет их в threadpool, то есть **то же соединение** используется одновременно из потока и из event loop. Это гонка (риск `sqlite3.ProgrammingError: Recursive use of cursors` и чтения незакоммиченной транзакции сборщика). Исправить нужно независимо от миграции. |
| `asyncio.to_thread` используется только для `VACUUM` чата | `chat/module.py:740` | Остальная тяжёлая работа (агрегации, индекс слов) — в event loop. |
| Тяжёлые агрегации в Python поверх `fetchall()` | `CoreDatabase.get_activity_overview`, рейтинг гильдий, аналитика аукциона | CPU в event loop; при росте данных растут и P95 сайта, и задержки сборщиков. |
| 10 файлов БД: `core.sqlite3` + по одному на модуль, модули не читают чужие таблицы | README, «Архитектура» | Хорошо ложится на **схемы** PostgreSQL: `core`, `auction`, `chat`, … |
| Только один процесс (`workers=1`), потому что сборщики стартуют в lifespan веб-приложения | `main.py` | Сайт нельзя масштабировать воркерами, пока сборщики и веб в одном процессе. SQLite-файлы фактически привязывают всё к одному процессу. |
| Состояние в памяти процесса: `last_success_at/last_error` модулей, метрики производительности, HTTP-метрики, debug-сессии и счётчик неудачных входов | `BaseModule`, `performance.py`, `diagnostics.py`, `debug.py` | При разделении на процессы это состояние нужно вынести (см. этап 4). |
| Запросы к игре намеренно сериализованы: `REQUEST_GAP_SECONDS=1.25`, `MAX_CONCURRENT_REQUESTS=1` | `GameApiClient` | **Ускорять сбор параллелизмом HTTP нельзя и не нужно** — это политика бережного read-only доступа. Выигрыш асинхронности — в отзывчивости сайта и в том, что БД/CPU не задерживают чужие циклы. |

SQLite-специфика, которую придётся переписать (подсчёт по `app/` и `tools/`):

| Конструкция | Кол-во | Замена в PostgreSQL |
|---|---|---|
| `COLLATE NOCASE` | 88 | Логины уже нормализуются `valid_login()` в нижний регистр и ASCII → обычный `text` + `CHECK (login = lower(login))`. Для `display_name` — `lower()` + индекс по выражению либо `citext`. |
| `INTEGER PRIMARY KEY AUTOINCREMENT` | 25 | `bigint GENERATED ALWAYS AS IDENTITY` |
| `VACUUM`, `PRAGMA wal_checkpoint/page_count/page_size/journal_mode/synchronous/busy_timeout` | ~30 | Удалить; место и обслуживание — autovacuum, `pg_total_relation_size()`, `DROP PARTITION`. |
| `PRAGMA table_info`, `sqlite_master` | 13 | `information_schema.columns` / `to_regclass()`; ad-hoc миграции → версионные (этап 2). |
| `julianday(...)`, `strftime(...)` | 10 | Сравнение `timestamptz` напрямую, `date_trunc`, `AT TIME ZONE`. |
| `INSERT OR IGNORE` | 7 | `INSERT … ON CONFLICT DO NOTHING` |
| `GROUP_CONCAT` | 2 | `string_agg` / `array_agg` |
| `create_function('ulower')`, `create_function('player_sort_key')` | 2 | `lower()` (Unicode-корректен в UTF-8 БД); сортировка с «Ё» — ICU-коллация `"ru-x-icu"` (`ORDER BY display_name COLLATE "ru-x-icu"`), проверить тестом на текущие ожидания `_player_sort_key`. |
| `cursor.lastrowid` | 2 | `RETURNING id` |
| Плейсхолдеры `?` | везде | `%s` (psycopg) или `$1` (asyncpg) — см. выбор драйвера. |
| Время как ISO-строка `TEXT` (`utc_now()`) | все таблицы | `timestamptz`. Это главное ускорение для окон «24 ч / 30 дней» и графиков. |
| `payload_json TEXT` | snapshots, events, модульные таблицы | `jsonb` там, где по JSON фильтруют; `text`/`jsonb` для чисто архивных снимков. |
| Лимит чата по размеру файла (`CHAT_DB_MAX_BYTES`, `stat().st_size`) | `chat/module.py` | `pg_total_relation_size()` по таблицам схемы `chat` либо (лучше) ретенция по времени/числу строк через партиции. |

## 2. Целевая архитектура

```
                 ┌────────────────────────── PostgreSQL 16 ───────────────────────────┐
                 │  schema core | auction | city | mine | quest | chat | guilds | ... │
                 └───────────▲───────────────────────────────▲────────────────────────┘
                             │ psycopg AsyncConnectionPool    │ пул только на чтение (роль ro)
   ┌─────────────────────────┴──────────┐        ┌────────────┴──────────────────────────┐
   │ multidonate-collector (1 процесс)  │        │ multidonate-web (uvicorn, N воркеров) │
   │  GameApiClient (GET/SSE, gap)      │        │  FastAPI, статика, /api, /debug        │
   │  модули: run_forever()             │        │  без сборщиков, без cookie GAME_LSID   │
   │  ProcessPool для CPU-задач         │        │  кэш тяжёлых view (TTL / matview)      │
   └────────────────────────────────────┘        └───────────────────────────────────────┘
```

Ключевые решения:

1. **Драйвер — psycopg 3 + psycopg_pool** (рекомендация). Плюсы для этого проекта: плейсхолдер `%s`
   механически заменяет `?`; есть и async, и sync API (sync нужен `tools/`, `maintenance.py`,
   тестам); `dict_row` повторяет поведение `sqlite3.Row`; `COPY` для переноса данных.
   Альтернатива — asyncpg (быстрее на массовом чтении), но только `$n`, нет sync-режима, больше
   ручной работы. ORM (SQLAlchemy) не вводим: код написан на сыром SQL, ORM удвоил бы объём
   переписывания без выигрыша.
2. **Одна БД, схема на модуль.** Сохраняется инвариант «модули не читают таблицы друг друга»:
   у каждого модуля `search_path = <module_id>`, межмодульная связь — только через `core`.
   Отдельная роль БД на модуль не обязательна; достаточно ревью и теста, что SQL модуля не
   содержит чужих схем.
3. **Разделение процессов**: сборщик — строго один экземпляр (иначе дублирование запросов к
   игре), веб — несколько воркеров. Веб-процессу не передаётся `GAME_LSID` вовсе.
4. **Многопоточность — только точечно.** Python-потоки не ускоряют CPU из-за GIL; для
   CPU-задач (индекс слов чата, тяжёлые агрегаты, если их нельзя перенести в SQL) —
   `ProcessPoolExecutor` с 1–2 воркерами. Free-threaded CPython 3.13t в прод не берём.

## 3. Этапы

Каждый этап — отдельный PR (или серия), проходит CI, выкатывается через `prod` и может
работать в проде самостоятельно. Порядок выбран так, чтобы самая объёмная правка кода
(асинхронный доступ к БД) не совпадала по времени со сменой СУБД.

### Этап 0. Базовая линия и срочные исправления (1–2 дня)

- [ ] Снять метрики из `/debug` на проде за сутки: P50/P95 event loop lag, время маршрутов
      (`/api/activity`, `/api/players`, `/api/modules/guilds/*`, `/api/modules/auction/items*`),
      длительность и доля SQLite в циклах модулей; размеры файлов БД. Сохранить в PR-описании —
      это критерий успеха всех этапов.
- [ ] Добавить нагрузочный сценарий (k6 или locust, в `tools/loadtest/`) по тем же маршрутам,
      запуск против локальной копии данных (не против прода и не на рабочих `data/`).
- [ ] Исправить гонку: `guild_items`, `guild_heroes`, `guild_detail` сделать `async def`
      (временно они так же блокируют loop, как остальные, но перестают делить соединение
      с потоком threadpool). Тест на параллельные запросы этих маршрутов во время цикла сборщика.
- [ ] Ответы через `orjson` (`ORJSONResponse` по умолчанию) — дешёвое ускорение сериализации
      крупных JSON (таблица героев, история предмета).

### Этап 1. Асинхронный слой доступа к данным поверх SQLite (1–2 недели)

Цель: убрать блокировки event loop **не меняя СУБД** и одновременно подготовить код к PostgreSQL.

- [ ] Новый интерфейс `app/core/db/` (протокол `AsyncDatabase`):
      `fetch_all(sql, params)`, `fetch_one`, `fetch_val`, `execute`, `execute_many`,
      `async with db.transaction():`. Реализация `SqliteBackend`:
      - **один выделенный поток-писатель** на файл (`ThreadPoolExecutor(max_workers=1)`), все
        записи и транзакции идут через него — семантика SQLite сохраняется;
      - **пул читателей** (2–4 соединения `mode=ro`, WAL) для веб-запросов;
      - `TimedCursor`/`TimedConnection` заменяются измерением внутри бэкенда (метрика `db_ms`
        продолжает работать в debug-панели; учитывать время ожидания очереди отдельно — `db_wait_ms`).
- [ ] Перевести `ModuleDatabase`, `CoreDatabase`, `BaseModule.meta_*` на интерфейс.
- [ ] Перевести модули по одному (порядок — от простых к сложным, чтобы отладить шаблон):
      `quest (12 вызовов) → twitch (19) → city (24) → mine (32) → arena (31) → guilds (41) →
      chat (50) → auction (92)`. Каждая замена: `self.db.db.execute(...).fetchall()` →
      `await self.db.fetch_all(...)`; многошаговые записи — в `async with transaction()`.
- [ ] Синхронные помощники, вызываемые из API (`guild_member_metrics`,
      `get_activity_windows_for_logins`, `ranking_memberships`, `list_logins`) сделать async;
      в `_guild_ranking` и `player_profile` собирать модули через `asyncio.gather`.
- [ ] Индекс слов чата и другие CPU-тяжёлые расчёты — в `ProcessPoolExecutor`
      (вход/выход — простые списки, без соединений с БД).
- [ ] Обновить `docs/MODULE_AUTHORING.md`: «все обращения к БД — через `await self.db.*`».
- [ ] Тест-страж: запрет прямого `sqlite3`/`.db.db.` в `app/modules/` (grep-тест в pytest).

Критерий: P95 event loop lag на проде < 20 мс во время циклов аукциона и гильдий; маршруты
сайта не замедляются во время сбора.

### Этап 2. Схема PostgreSQL и двухбэкендная работа (1–2 недели)

- [ ] Зависимости: `psycopg[binary,pool]>=3.2`. Настройки: `DATABASE_URL`
      (пусто → SQLite, как сейчас), `DB_POOL_MIN/MAX`, `DB_STATEMENT_TIMEOUT_MS`.
      Пароль в `DATABASE_URL` — секрет: добавить маскирование в `logging_config` и debug-логи,
      не выводить в `/api/status` и `/debug`.
- [ ] `PostgresBackend` с тем же интерфейсом: `AsyncConnectionPool`, `dict_row`,
      `SET search_path` на модуль, `statement_timeout`, prepared statements по умолчанию.
- [ ] Версионные миграции вместо `CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` + `*_meta`:
      `app/modules/<id>/migrations/0001_init.sql, 0002_…`, таблица `core.schema_migrations
      (module, version, applied_at)`, применение под `pg_advisory_lock` при старте сборщика.
      Веб-процесс миграции не применяет, только проверяет версию.
- [ ] DDL-правила: `timestamptz` для всех `*_at`; `bigint identity`; `jsonb` для фильтруемого
      JSON; явные `NOT NULL`/`CHECK`; FK внутри схемы модуля; индексы перенести 1:1, затем
      пересмотреть по `EXPLAIN` (этап 5).
- [ ] Поиск игроков: `pg_trgm` + GIN-индексы по `lower(login)` и `lower(display_name)`;
      `LIKE … ESCAPE` → `ILIKE` с тем же `like_escape()`.
- [ ] Диалектные различия держать в SQL самих модулей, а не в «переводчике» запросов:
      на время перехода — словарь `SQL = {"sqlite": …, "postgres": …}` только для тех
      немногих запросов, что реально различаются (julianday, upsert-ы, GROUP_CONCAT).
- [ ] CI: job-матрица `backend: [sqlite, postgres]`, сервис-контейнер `postgres:16`;
      фикстура создаёт временную БД/схему на тест-сессию и `TRUNCATE` между тестами.
      Рабочие данные в тестах не используются (AGENTS.md).
- [ ] Debug-панель: размеры — `pg_total_relation_size` по схемам, список таблиц из
      `information_schema`, вместо WAL/SHM — `pg_stat_database`, топ запросов из
      `pg_stat_statements` (если расширение включено).
- [ ] Лимит чата: `CHAT_DB_MAX_BYTES` считать по `pg_total_relation_size` таблиц схемы `chat`;
      oldest-first удаление пакетами по `id` (как сейчас), без `VACUUM FULL`.

### Этап 3. Перенос данных и переключение прода (2–3 дня, окно обслуживания ~30–60 мин)

- [ ] `tools/migrate_sqlite_to_postgres.py`: по умолчанию dry-run; для каждой базы — проверка
      `PRAGMA integrity_check`, перенос через `COPY` с конвертацией ISO-строк в `timestamptz`
      и `payload_json` в `jsonb`, выставление identity (`setval`), сверка числа строк и
      контрольных сумм ключевых колонок; отчёт без содержимого `payload_json` (как `maintenance.py`).
      Модули, для которых снимки выключены, переносят только нормализованные таблицы.
      Опция `--skip-snapshots` (сырые снимки — диагностические, их можно не переносить).
- [ ] Установка на Ubuntu 24.04: `postgresql-16`, роль `multidonate` (владелец схем) и
      `multidonate_ro` (только чтение для веба), `listen_addresses='localhost'`, peer/scram.
      Базовый тюнинг под объём RAM сервера: `shared_buffers` ≈ 25 % RAM,
      `effective_cache_size` ≈ 50–75 %, `work_mem` 16–32 MB, `maintenance_work_mem` 256 MB,
      `random_page_cost=1.1` (SSD), `wal_compression=on`, включить `pg_stat_statements`.
- [ ] Бэкапы до переключения: systemd-timer с `pg_dump -Fc` ежесуточно + хранение N копий;
      проверка восстановления на тестовой машине. Обновить `deploy/install.sh`, `update.sh`:
      updater перед применением релиза с новыми миграциями делает `pg_dump`
      (код откатывается, схема — нет; это уже отмечено в README и остаётся в силе).
- [ ] Порядок переключения: остановить сервис → бэкап `data/` → миграция → сверка →
      `DATABASE_URL` в `.env` → запуск → health-check → наблюдение сутки.
      Откат: убрать `DATABASE_URL`, запустить на сохранённых SQLite-файлах (данные за период
      работы на PG будут потеряны — принять явно или дописать обратный экспорт).
- [ ] SQLite-бэкенд оставить 1–2 недели как путь отката, затем удалить (этап 6).

### Этап 4. Разделение сборщика и веба, несколько воркеров (1 неделя)

Возможен только после этапа 3: общая БД снимает ограничение «один процесс».

- [ ] Две точки входа: `python -m app.collector` (lifespan с модулями и `GameApiClient`) и
      `main:app` (веб без запуска `run_forever`). Регистрация модулей в вебе — для view/профилей,
      но без `initialize()` с миграциями и без сетевого клиента игры.
- [ ] Вынести состояние из памяти:
      - `last_success_at / last_error / last_run_duration_ms` → таблица `core.module_status`
        (сборщик пишет в конце цикла; уже есть `add_run/finish_run` — можно строить на них);
      - метрики циклов сборщика → сборщик публикует сводку в `core.collector_metrics`
        (раз в 10–30 с, перезапись одной строки на модуль) или отдаёт её на `127.0.0.1` порту;
      - HTTP-метрики веба — агрегировать по воркерам (та же таблица, ключ `pid`) или
        принять «метрики одного воркера» с пометкой в панели;
      - debug-сессии и лимит неудачных входов → таблица `core.debug_sessions` (только digest
        токена, как сейчас) или единственный воркер для `/debug` через reverse proxy.
- [ ] systemd: `multidonate-collector.service` и `multidonate-web.service`
      (`After=postgresql.service`, `Requires=` для сборщика); `GAME_LSID` — только в
      окружении сборщика (отдельный `EnvironmentFile`). Updater перезапускает оба и проверяет
      health обоих. Обновить `deploy/*`, `docs/DEPLOYMENT.md`.
- [ ] Веб: `uvicorn --workers 2..4` (по числу ядер), перед ним nginx/caddy с HTTPS
      (заодно закрывает требование README про пароль debug-панели не по HTTP) и отдачей
      `/static` без Python.
- [ ] Ограничение пула: `workers × DB_POOL_MAX + пул сборщика` < `max_connections`
      (по умолчанию 100) с запасом; PgBouncer не нужен при таком масштабе.

### Этап 5. Производительность запросов в PostgreSQL (постоянно, первая итерация ~1–2 недели)

- [ ] По `pg_stat_statements` и `EXPLAIN (ANALYZE, BUFFERS)` взять топ-10 запросов по
      суммарному времени и переписать/проиндексировать.
- [ ] Перенести Python-агрегации в SQL: окна активности (`date_trunc`, `generate_series` для
      пустых корзин, `AT TIME ZONE` для `tz`), медианы аукциона (`percentile_cont`),
      рейтинги (`window functions`), топ подорожавших (`first_value/last_value` по окну 7 дней).
- [ ] Тяжёлые сводки, которые не обязаны быть «секунда в секунду» (рейтинг гильдий, обзор
      активности, аналитика рынка, сводная экипировка) — материализованные представления,
      которые **сборщик** обновляет `REFRESH MATERIALIZED VIEW CONCURRENTLY` после своего цикла;
      либо TTL-кэш в вебе на 15–60 с. Веб не должен считать их на каждый запрос.
- [ ] Большие append-only таблицы (история лотов/цен аукциона, сообщения чата, бои арены,
      `core.player_activity`, `snapshots`) — декларативные партиции по месяцу. Ретенция
      снимков и чата — `DROP`/`DETACH PARTITION` вместо `DELETE` (мгновенно, без раздувания).
- [ ] Индексы: составные под реальные фильтры (`(item_id, observed_at DESC)` и т. п.),
      `BRIN` по времени на больших партиционированных таблицах, частичные индексы для
      «активных» записей (`WHERE ended_at IS NULL`).
- [ ] Массовые записи сборщиков: `executemany` → `COPY` или `INSERT … SELECT FROM unnest(...)`
      одной транзакцией на цикл; upsert-ы — `ON CONFLICT … DO UPDATE … WHERE` (не трогать
      неизменённые строки, меньше мёртвых версий).
- [ ] Настройки autovacuum для «горячих» таблиц (`autovacuum_vacuum_scale_factor=0.02` и т. п.).
- [ ] Поиск по чату/индекс слов: оценить `tsvector` + GIN (с `russian`-конфигурацией и своим
      стоп-списком) вместо собственного индекса частот — только если сохраняется текущая
      семантика «точного вхождения слова».

### Этап 6. Очистка и документация

- [ ] Удалить `SqliteBackend`, `TimedCursor/TimedConnection`, SQLite-ветки в SQL,
      `app/core/maintenance.py` и `tools/cleanup_snapshots.py` в SQLite-виде (заменить на
      ретенцию партиций), матрицу CI оставить только `postgres`.
- [ ] Обновить README (бэкенд «FastAPI и PostgreSQL», запуск двух процессов, новые переменные),
      `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/MODULE_AUTHORING.md` (шаблон модуля с
      миграциями и async-доступом), `AGENTS.md` (правило «не используй в тестах рабочую БД»
      распространить на PostgreSQL; секреты — включая `DATABASE_URL`).

## 4. Что не меняется

- Сборщик остаётся read-only: только GET/SSE через `GameApiClient`, общий `REQUEST_GAP_SECONDS`
  и `MAX_CONCURRENT_REQUESTS`. Разделение процессов не создаёт второго сборщика.
- `GAME_LSID` не попадает в БД, логи, ответы и теперь — даже в окружение веб-процесса.
- Правила нормализации и приватности, состав сохраняемых полей, API-контракт `/api/*`
  (ответы должны совпасть; добавить контрактные тесты «SQLite vs PostgreSQL» на этапе 2).

## 5. Риски

| Риск | Мера |
|---|---|
| Тонкие различия семантики (сортировка с «Ё», регистр, NULL в `GROUP BY`, сравнение строковых дат с `timestamptz`) | Контрактные тесты одинаковых ответов на обоих бэкендах до переключения. |
| Объём правок в `auction` (92 SQL-вызова, ~1900 строк) | Переводить последним, отдельным PR, с покрытием существующими тестами `test_auction_*`. |
| Потеря данных при переносе | Dry-run, сверка строк и сумм, бэкап `data/` и `pg_dump`, сохранение SQLite-файлов для отката. |
| Рост потребления памяти сервера (PostgreSQL + несколько воркеров) | Начать с 2 воркеров, умеренный `shared_buffers`, мониторить. |
| Пулы исчерпывают `max_connections` | Формула из этапа 4, `statement_timeout`, метрика ожидания пула в debug. |
| Длинные транзакции сборщика блокируют autovacuum | Транзакция — на пакет, а не на весь цикл; `idle_in_transaction_session_timeout`. |

## 6. Ориентировочные сроки

| Этап | Оценка | Можно выкатывать отдельно |
|---|---|---|
| 0. Базовая линия и гонка в API | 1–2 дня | да |
| 1. Async-слой над SQLite | 1–2 недели | да — основной выигрыш отзывчивости |
| 2. Схема PG, двухбэкендный CI | 1–2 недели | да (по умолчанию SQLite) |
| 3. Перенос данных, переключение | 2–3 дня | да |
| 4. Разделение процессов | ~1 неделя | да |
| 5. Оптимизация запросов | 1–2 недели, далее постоянно | по частям |
| 6. Очистка и документация | 2–3 дня | да |

Итого ≈ 5–8 недель работы одного разработчика. Если нужен быстрый эффект, этапы 0–1 дают
основную часть выигрыша в отзывчивости сайта ещё до появления PostgreSQL.
