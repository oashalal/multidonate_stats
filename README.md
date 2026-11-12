# Multidonate Stats

Read-only сборщик и веб-интерфейс общей статистики игрового мира [play.multidonate.ru](https://play.multidonate.ru). Backend: Python 3.11+, FastAPI и SQLite. Целевая серверная платформа — Ubuntu 24.04; приложение запускается одним процессом.

**Главный принцип:** cookie сборщика даёт технический доступ к игровым endpoint, но не превращает персональное состояние этой сессии в общую статистику. Сохраняются только проверенные общие данные. Игровые действия сервис не выполняет.

## Возможности и состояние модулей

| Раздел | Данные | Режим по умолчанию |
|---|---|---|
| Аукцион | Каталог, активные лоты, продавцы, история изменений и ценовые ряды | Включён, 120 с |
| Город | Общие городские позиции, города/округа, витрины и каталог товаров | Включён, 300 с |
| Шахта | Публичное состояние, этаж, рейтинг, вклад по клеткам, публичные карточки и графики копающих | Включён, 180 с |
| Поход | Общее состояние через SSE и история значимых изменений | Включён, постоянное SSE-соединение |
| Чаты | Публичные сообщения города/шахты, график, авторы и упоминания | Включён, 30 с; хранилище 128 MiB |
| Арена | Пока только ограниченная проверка доступности общего endpoint | Выключен |
| Ремёсла | Каркас модуля, игровых запросов пока нет | Выключен |

Список активных модулей задаёт ENABLED_MODULES. Интервалы и другие значения настраиваются через .env. Если на действующем сервере уже задан собственный список ENABLED_MODULES, добавьте в него `chat`, иначе новый модуль останется выключенным.

Особенности аукциона:
- поиск охватывает предметы, которые хотя бы один раз встречались на аукционе;
- профиль предмета показывает активные лоты, количество экземпляров, распределение улучшений и исторические срезы;
- средняя, минимальная и максимальная цены рассчитываются за одну штуку с учётом количества предметов в лоте;
- график отображает цены объявлений, а не подтверждённые цены продаж.

На вкладке шахты два графика повторяют компоновку чата: максимум одновременно копающих по дням за 30 дней и по часам за 24 часа. Точки берутся из нового ряда наблюдений публичного счётчика `hw` (в клиенте игры это «копают»). Раньше одинаковые ответы доски схлопывались в одну строку, поэтому старые базы не содержат этот ряд: график начинает заполняться после обновления и не переписывает уже сохранённые таблицы.

## Архитектура и хранение

Каждый игровой раздел — отдельный пакет в app/modules/<module_id>/, наследующий BaseModule. Реестр автоматически находит пакеты, экспортирующие MODULE_CLASS.

    Game API (GET / SSE)
            |
            v
    GameApiClient
      - cookie только в памяти
      - общий лимит частоты запросов
      - только GET и SSE
            |
            v
    ModuleRegistry
      +-- auction
      +-- city
      +-- mine
      +-- quest
      +-- chat
      +-- arena
      +-- crafts
            |
            +--> data/modules/<module_id>.sqlite3
            |
            +--> data/core.sqlite3
            |
            v
    FastAPI --> app/web/static/

- data/core.sqlite3 хранит общий реестр игроков, источники обнаружения, агрегированную историю активности и историю циклов модулей.
- data/modules/<module_id>.sqlite3 — отдельная база каждого модуля. Таблицы snapshots и events создаются базовым классом; модуль добавляет собственные нормализованные таблицы.
- SQLite работает в WAL-режиме. Модули не читают таблицы друг друга: общая связь между ними — через реестр игроков.
- Сырые snapshots служат для диагностики и по умолчанию удаляются после 30 дней. История чата ограничена отдельным физическим лимитом и очищается по принципу oldest-first.

Подробности: [Архитектура](docs/ARCHITECTURE.md), [нормализация и приватность](docs/DATA_NORMALIZATION.md), [карта игровых API](docs/API_SOURCE_MAP.md).

## Приватность и ограничения

- GAME_LSID используется только в HTTP Cookie заголовке. Значение не должно попадать в SQLite, frontend, логи, тестовые фикстуры или Git.
- Не вызываются личные GET /api/me и GET /api/journal?tab=auc.
- Запрещены игровые POST-команды и любые действия, меняющие состояние героя, мира или аккаунта.
- Для шахты используется пассивная публичная доска GET /api/mine/state?c=...; активная mine-сессия и параметры sid, v, f не используются.
- В городе исключаются поля, описывающие права/отношение текущего посетителя к городу. В походе удаляются данные текущего клиента и имена из списка ожидающих.
- Модуль чатов использует только GET публичной ленты комнат city/mine; DM, гильдейские, системные и event-сообщения исключаются. Упоминание не регистрирует упомянутого игрока.
- Каждый источник проходит отдельную проверку. Неизвестные поля по умолчанию отбрасываются; логин игрока извлекается только из подтверждённых полей.
- Если endpoint недоступен или схема не подтверждена, модуль сохраняет только безопасный минимум или остаётся выключенным.

Обязательные правила всех изменений описаны в [AGENTS.md](AGENTS.md).

## Быстрый локальный запуск

Требуется Python 3.11 или новее.

    git clone https://github.com/oashalal/multidonate_stats.git
    cd multidonate_stats
    python3 -m venv .venv
    . .venv/bin/activate
    python -m pip install -r requirements.txt
    cp .env.example .env

Заполните в .env:
- GAME_CHANNEL — ID канала;
- GAME_LSID — действующая cookie-сессия для GET/SSE;
- WEB_HOST=127.0.0.1;
- WEB_PORT=8080.

Затем запустите:

    python main.py

Откройте http://127.0.0.1:8080/. Не запускайте несколько Uvicorn workers: каждый worker создал бы собственные задачи сбора.

### Основные настройки

Полный список находится в [.env.example](.env.example).

| Переменная | Назначение / значение по умолчанию |
|---|---|
| GAME_ORIGIN | https://play.multidonate.ru |
| GAME_CHANNEL | Обязательный ID канала |
| GAME_LSID | Обязательная cookie-сессия; не коммитить |
| ENABLED_MODULES | auction,city,mine,quest,chat |
| REQUEST_GAP_SECONDS | 1.25 — общий минимальный интервал запросов |
| HTTP_TIMEOUT_SECONDS | 20 |
| MAX_CONCURRENT_REQUESTS | 1 |
| WEB_HOST / WEB_PORT | 0.0.0.0 / 80 в примере; для локального запуска замените |
| DATA_DIR / LOG_DIR | ./data / ./logs |
| SNAPSHOT_RETENTION_DAYS | 30; 0 отключает очистку сырых snapshots |
| SSE_IDLE_TIMEOUT_SECONDS | 300 |
| AUCTION_INTERVAL_SECONDS | 120 |
| CITY_INTERVAL_SECONDS | 300 |
| MINE_INTERVAL_SECONDS | 180 |
| ARENA_INTERVAL_SECONDS | 300 |
| CHAT_INTERVAL_SECONDS | 30 |
| CHAT_DB_MAX_BYTES | 134217728 (128 MiB, с WAL/SHM; oldest-first очистка) |

Не добавляйте рабочий .env в Git. На сервере ограничьте его права до 600.

## Веб-интерфейс и API

Публичный интерфейс содержит общий список и поиск игроков, профили с таймлайном обнаружений и очень приблизительной оценкой активности по публичным сообщениям, отдельные страницы модулей и специализированную страницу предметов аукциона.

| Метод и путь | Назначение |
|---|---|
| GET /api/status | Краткий статус приложения и модулей |
| GET /api/modules | Список зарегистрированных модулей |
| GET /api/modules/{module_id}/view | Модель представления модуля |
| GET /api/modules/{module_id}/normalized?limit=30 | Нормализованные данные, limit от 1 до 200 |
| GET /api/modules/{module_id}/players/{login} | Профиль игрока в одном модуле |
| GET /api/players?q=&limit=100&offset=0 | Поиск и постраничный список игроков |
| GET /api/players/{login} | Сводный профиль игрока |
| GET /api/modules/auction/items?q=&limit=20&rarity=&slot= | Поиск предметов аукциона с фильтрами редкости и типа |
| GET /api/modules/auction/items/{item_id}?history_limit=1000 | Текущая статистика и история предмета |

Границы query-параметров проверяет backend. Не используй маршрут по предположению: актуальный контракт задаётся в app/web/api.py.

### Закрытая debug-панель

Панель находится по адресу /debug, не показывается в обычной навигации и полностью отключена (HTTP 404), если DEBUG_PASSWORD не задан.

Она отображает:
- состояние модулей, последний цикл, длительность и ошибки;
- размеры SQLite-файлов, включая WAL/SHM, список таблиц и логический размер;
- последние строки файлов collector.log* с маскированием известных форматов секретов;
- HTTP-метрики по шаблонам маршрутов, статусам и времени ответа;
- фазы циклов сборщиков (HTTP, JSON, SQLite, Python), последние 100 циклов и задержки event loop;
- версию приложения, Git commit, PID, время запуска и uptime.

Для включения на сервере сгенерируйте длинный пароль:

    openssl rand -hex 24
    sudo nano /opt/multidonate-stats/.env
    sudo chmod 600 /opt/multidonate-stats/.env

Добавьте в .env:

    DEBUG_PASSWORD=<сгенерированный-пароль>
    DEBUG_SESSION_TTL_SECONDS=28800
    DEBUG_COOKIE_SECURE=false

После изменения конфигурации перезапустите сервис. Сессия выдаётся через HttpOnly/SameSite=Strict cookie; сервер хранит digest случайного токена в памяти. Сессии истекают и сбрасываются при перезапуске. После пяти неудачных попыток адрес временно блокируется.

**Не вводите пароль через открытый публичный HTTP.** Сначала ограничьте доступ firewall-ом или настройте HTTPS reverse proxy. После HTTPS установите DEBUG_COOKIE_SECURE=true; при HTTP оставьте false, иначе браузер не будет отправлять cookie. Из логов маскируются только известные форматы секретов: прикладной код всё равно не должен писать секреты в логи.

HTTP-метрики хранятся только в памяти текущего процесса, группируются по шаблонам маршрутов и не содержат query-параметры или тела запросов. Счётчики обнуляются после перезапуска.

## Тесты и CI

Установка dev-зависимостей:

    python -m pip install -r requirements.txt -r requirements-dev.txt

Локальная проверка:

    python -m compileall -q app main.py tests
    node --check app/web/static/app.js
    node --check app/web/static/auction-items.js
    node --check app/web/static/activity-chart-utils.js
    node --check app/web/static/debug.js
    node --test tests/frontend/*.test.js
    pytest -q --cov=app --cov=main --cov-report=term-missing

Тесты включают:
- unit-тесты frontend-вспомогательных функций на встроенном Node.js test runner (`tests/frontend/`);
- изолированные Python unit-тесты в tests/unit/;
- интеграционные и регрессионные тесты в tests/test_*.py с временными SQLite-базами и mock HTTP-ответами.

GitHub Actions workflow Tests запускается на push в main, pull request в main, вручную и как reusable workflow. Он выполняет компиляцию Python, проверку синтаксиса frontend JavaScript и весь pytest-набор. Минимальный порог покрытия — 70% (pyproject.toml).

Продвижение через Actions → Promote main to prod → Run workflow сначала запускает тот же Tests workflow для commit запуска. Ветка prod обновляется fast-forward только после успеха тестов и только тем же commit. Прямой push в prod технически может обойти workflow, пока администратор GitHub не включил Ruleset/branch protection. Поэтому рабочее правило проекта — не обновлять prod вручную.

## Развёртывание на Ubuntu

Сервис и автообновление управляются systemd. Сервер отслеживает origin/prod примерно раз в пять минут. Updater получает новый commit, обновляет зависимости, перезапускает сервис и проверяет health endpoint; при ошибке пытается вернуть предыдущий commit.

Полная инструкция, включая Deploy Key, права пользователей, firewall, debug-панель и команды управления: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

Основные команды на сервере:

    sudo systemctl status multidonate-stats
    sudo systemctl status multidonate-stats-update.timer
    sudo systemctl start multidonate-stats-update.service
    sudo journalctl -u multidonate-stats -f
    sudo journalctl -u multidonate-stats-update.service -n 100 --no-pager

**Важно:** откат кода не откатывает миграции SQLite. Перед релизами, меняющими схему или очищающими данные, сделайте резервную копию каталога data/.

## Структура репозитория

    .
    ├── AGENTS.md                 # обязательные правила работы
    ├── main.py                   # точка входа и FastAPI
    ├── app/
    │   ├── core/                 # конфигурация, HTTP-клиент, SQLite, BaseModule
    │   ├── modules/              # auction, city, mine, quest, chat, arena, crafts
    │   └── web/
    │       ├── api.py            # публичные API-маршруты
    │       ├── debug.py          # закрытая диагностика
    │       ├── diagnostics.py    # in-memory HTTP metrics
    │       └── static/           # HTML/CSS/JS frontend
    ├── deploy/                   # systemd и install/update scripts
    ├── docs/                     # архитектура, источники и инструкции
    ├── tests/
    │   ├── unit/
    │   ├── test_normalized_modules.py
    │   └── test_refactor.py
    ├── tools/                    # вспомогательные инструменты
    ├── requirements.txt
    ├── requirements-dev.txt
    └── pyproject.toml

## Документы

- [Правила работы с проектом](AGENTS.md)
- [Архитектура](docs/ARCHITECTURE.md)
- [Нормализация и приватность данных](docs/DATA_NORMALIZATION.md)
- [Карта подтверждённых игровых API](docs/API_SOURCE_MAP.md)
- [Создание нового модуля](docs/MODULE_AUTHORING.md)
- [Установка и обновление на сервере](docs/DEPLOYMENT.md)
- [План развития](docs/ROADMAP.md)
