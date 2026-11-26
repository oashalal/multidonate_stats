# Разработка и подключение нового модуля

Документ описывает полный цикл добавления источника: от новой папки до отдельного web-view и появления информации в профиле игрока.

## Встроенные метрики производительности

При запуске приложения базовый класс автоматически собирает фазы polling-цикла: ожидание HTTP, декодирование JSON, SQLite и оставшуюся Python-обработку. Эти измерения доступны только в закрытой debug-панели и хранятся в ограниченном кольцевом буфере памяти.

Event-driven модуль должен измерять короткие единицы фактической работы (например, обработку одного SSE-события), а не всё время жизни постоянного соединения. Не добавляйте дублирующие замеры SQL/HTTP вручную: они уже снимаются на уровне общего клиента и SQLite-соединений.

## 1. Контракт модуля

Модуль — Python-класс, наследующий `app.core.module.BaseModule`.
Минимальные элементы:

- `module_id`: стабильный ID папки/базы/API, латиница в lower-case;
- `display_name`: имя в интерфейсе;
- `description`: короткое описание источника;
- `interval_seconds`: период опроса для polling-модуля;
- `collect_once()`: один цикл read-only сбора;
- `player_logins(payload)`: извлечение известных login-полей, если стандартных ключей недостаточно;
- `on_initialize()`: дополнительные таблицы текущей базы;
- `player_profile(login)`: SQL-агрегация данных игрока для общего профиля;
- `view_model()`: унифицированная конфигурация собственного экрана; переопределять нужно только при необходимости.

В модуле доступны:

```python
self.ctx.api       # только get_json() и stream_sse() игрового API
self.ctx.twitch    # TwitchApiClient или None; только для модуля twitch (внешний API)
self.ctx.core_db  # общий реестр игроков и журнал циклов
self.db            # SQLite конкретного модуля
self.log           # logging.Logger с именем module.<module_id>
```

В текущем каркасе используется стандартный `sqlite3`: операции с БД синхронные и рассчитаны на короткие локальные запросы небольшого/среднего объёма. Поэтому в примерах ниже `execute()`, `fetchall()` и `commit()` **не** обёрнуты в `await`, даже если вызываются из `async`-метода модуля. Для тяжёлых пакетных расчётов вынесите их в thread pool или переведите реализацию БД на асинхронный драйвер.

## 2. Создание структуры

Пример нового модуля `fishing`:

```text
app/modules/fishing/
  __init__.py
  module.py
```

`__init__.py`:

```python
from .module import FishingModule

__all__ = ["FishingModule"]
```

## 3. Минимальная реализация polling-модуля

```python
from app.core.module import BaseModule

class FishingModule(BaseModule):
    module_id = "fishing"
    display_name = "Рыбалка"
    description = "Состояние рыбалки и публичная статистика."
    interval_seconds = 300

    async def collect_once(self) -> None:
        # Только endpoint, подтверждённый анализом клиентского кода/пробой.
        payload = await self.ctx.api.get_json("/api/confirmed-read-endpoint")
        await self.save_snapshot("/api/confirmed-read-endpoint", payload)
```

`save_snapshot()` автоматически:

1. сериализует JSON;
2. вычисляет SHA-256;
3. записывает новый вариант ответа или обновляет время/счётчик совпадающего (пропускается, если в .env задано `SNAPSHOTS_ENABLED=false`);
4. пытается извлечь `login`, `user_login`, `player_login`;
5. добавляет найденные логины в `core.players` и связывает с `fishing` в `core.player_sources`.

Модуль не должен зависеть от содержимого таблицы `snapshots`: при `SNAPSHOTS_ENABLED=false` она не пополняется. Не вызывайте `INSERT INTO snapshots` напрямую — используйте `save_snapshot()`, иначе выключатель будет обойдён.

Не следует записывать один и тот же snapshot несколько раз за один цикл. Нормализованные факты (например завершённые рыбалки) должны записываться в свои таблицы с уникальным ключом исходной записи.

## 4. Регистрация

Реестр автоматически обнаруживает подпакеты `app/modules/*/` через `pkgutil`. В `app/modules/fishing/__init__.py` экспортируйте класс и назначьте его переменной `MODULE_CLASS`:

```python
from .module import FishingModule

MODULE_CLASS = FishingModule
__all__ = ["FishingModule", "MODULE_CLASS"]
```

Никакие импорты и списки в `main.py` менять не нужно. Добавьте только ID в `.env`:

```dotenv
ENABLED_MODULES=auction,city,mine,quest
```

После перезапуска создастся файл `data/modules/fishing.sqlite3`, появится пункт меню и общий endpoint `/api/modules/fishing/...`. Пакет без `MODULE_CLASS` будет пропущен с предупреждением в журнале.

## 5. Создание собственной схемы SQLite

Общие таблицы `snapshots` и `events` уже созданы до вызова `on_initialize()`. Собственную схему создавайте через ту же соединённую БД:

```python
async def on_initialize(self) -> None:
    self.db.db.executescript("""
        CREATE TABLE IF NOT EXISTS catches (
            catch_id TEXT PRIMARY KEY,
            login TEXT NOT NULL COLLATE NOCASE,
            caught_at TEXT,
            species TEXT,
            payload_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_catches_login_time
            ON catches(login, caught_at DESC);
    """)
    self.db.db.commit()
```

Сохраняйте оригинальный JSON записи в `payload_json`, но дублируйте ключевые поля в отдельные колонки для поиска, фильтрации и агрегации. Для времени используйте UTC ISO-8601. Денежные величины храните как целые числа в минимальных единицах игры, если это подтверждено схемой ответа.

## 6. Дедупликация и транзакции

Для факта с серверным ID:

```python
self.db.db.execute(
    """INSERT INTO catches(catch_id, login, caught_at, species, payload_json)
       VALUES(?, ?, ?, ?, ?)
       ON CONFLICT(catch_id) DO UPDATE SET
         payload_json=excluded.payload_json""",
    (catch_id, login.lower(), caught_at, species, json_dumps(item)),
)
self.db.db.commit()
```

Не создавайте уникальность только по времени: у нескольких событий может быть одинаковая временная метка. При отсутствии ID используйте стабильный hash от неизменяемых полей события, а не весь объект, если в нём меняются временные/динамические значения.

## 7. Извлечение игроков

Стандартный extractor ищет только ключи `login`, `user_login`, `player_login`. Это намеренно строго: нельзя принимать произвольное `name` за игровой логин.

Если источник использует нестандартный, но подтверждённый идентификатор, переопределите:

```python
from app.core.utils import valid_login

def player_logins(self, payload):
    found = super().player_logins(payload)
    if isinstance(payload, dict):
        for row in payload.get("players", []):
            if isinstance(row, dict):
                login = valid_login(row.get("l"))  # только если поле `l` подтверждено
                if login:
                    found.add(login)
    return found
```

Для каждого известного игрока по возможности сохраняйте display name в собственной таблице фактов. Для обновления общей таблицы используйте `await self.ctx.core_db.add_players({login: display_name, ...}, self.module_id)` — один вызов на цикл (одна транзакция); для одного игрока подходит `upsert_player(login, self.module_id, display_name)`.

`add_players()` автоматически регистрирует обнаружение игрока и создаёт запись типа `observation`. Не используйте это как признак онлайна. Если модуль получает подтверждённое публичное действие с серверной временной меткой (например, сообщение чата), передайте точные пары `(login, timestamp)` в `await self.ctx.core_db.record_player_activity(rows, self.module_id, kind="interaction")`. Не записывайте взаимодействие по времени получения ответа, если в источнике есть более точная временная метка.

### Метки миграций

Однократные миграции и очистки привязывайте к меткам в таблице `<module_id>_meta` через `BaseModule`:

```python
if self.meta_migrate("privacy_schema", "3"):   # True ровно один раз для базы
    db.execute("DELETE FROM snapshots WHERE endpoint='/api/my'")
```

`meta_get()` и `meta_set()` читают и пишут произвольные служебные значения (например, курсор очереди). Имя таблицы `<module_id>_meta` менять нельзя: в уже развёрнутых базах там лежат метки прошлых версий.

### Поиск по логину

Не ищите логин в сыром JSON через `LIKE '%"s":"login"%'`: символ `_` в логине работает как подстановка и захватывает чужие записи. Храните логин в отдельной индексируемой колонке и сравнивайте на равенство (пример — `auction_lot_observations.seller_login`).

## 8. Подготовка данных профиля игрока

Базовый `player_profile()` по умолчанию ничего не ищет в сырых JSON и возвращает `available: false`. Это сделано намеренно: неизвестный ответ может содержать поля текущей сессии сборщика. Переопределяйте профиль только при наличии подтверждённой общей схемы и делайте SQL-агрегацию по логину. Сейчас это реализовано для публичных продавцов аукциона и публичных данных шахты; город и поход не приписывают события отдельным игрокам.

Переопределите метод:

```python
async def player_profile(self, login: str) -> dict:
    cur = self.db.db.execute(
        """SELECT caught_at, species, payload_json
           FROM catches WHERE login=? COLLATE NOCASE
           ORDER BY caught_at DESC LIMIT 100""",
        (login,),
    )
    rows = cur.fetchall()
    return {
        "available": bool(rows),
        "catches": [dict(row) for row in rows],
        "stats": {"total": len(rows)},
    }
```

`GET /api/players/{login}` автоматически вызывает `player_profile()` у всех зарегистрированных модулей, поэтому дополнительная маршрутизация не нужна. `GET /api/modules/{id}/normalized` возвращает нормализованный обзор модуля; переопределите `normalized_view(limit)` для своего SQL-представления.

## 9. Собственный web-view

По умолчанию каждый модуль использует общий экран наблюдений. Backend уже предоставляет:

- `/api/modules/{id}/view`;
- `/api/modules/{id}/normalized` — нормализованные данные модуля (limit: 1–200);
- `/api/modules/{id}/players/{login}`.

Для единообразия `view_model()` должен возвращать поля `id`, `title`, `description` и `summary`. Если у модуля появится сложный специализированный экран (например графики цен), добавьте endpoint в `app/web/api.py` и отдельный frontend renderer, сохранив общие навигацию, статус сбора, оформление ошибок и переходы к профилям игроков.

Не передавайте в web JSON целиком секреты, cookie, заголовки запросов или конфигурацию сервера.

## 10. Event-driven/SSE модуль

Для источников с потоком событий переопределяйте `run_forever()`, как это сделано в `QuestModule`:

```python
async def run_forever(self):
    while not self._stopping.is_set():
        try:
            async for event in self.ctx.api.stream_sse("/api/example-live"):
                if event.get("event") != "confirmed_event_name":
                    continue
                payload = json.loads(event["data"])
                event_key = event.get("id") or stable_key(payload)
                await self.save_event("confirmed_event_name", event_key, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary of external stream
            # Exception text/traceback may contain URL, query string or body.
            self.log.warning("SSE connection failed: %s", type(exc).__name__)
            await asyncio.sleep(5)
```

Не запускайте одновременно SSE и быстрый polling того же набора данных без доказанной необходимости. Для переподключения используйте backoff и дедупликацию по ID события.

## 11. Ошибки, логи и тестирование

- Любое исключение из `collect_once()` записывается в `collection_runs` и `logs/collector.log`; scheduler продолжает работу со следующего интервала.
- Ожидаемые ошибки одного под-объекта (например один бой недоступен) можно перехватывать локально, чтобы сохранить остальные данные цикла.
- Не логируйте `GAME_LSID`, заголовки `Cookie` или полные URL, если query содержит личные данные.
- Сначала используйте `tools/probe_endpoints.py` и проверяйте response status/schema.
- До включения нового модуля протестируйте его на небольшом наборе запросов, с интервалом не ниже нескольких минут.
- Добавьте unit/integration/regression-тесты, использующие временную SQLite и mock HTTP.
- Выполните команды из раздела тестирования в корневом AGENTS.md, включая pytest с coverage (минимум 70%).

## 12. Чек-лист перед подключением

- [ ] Endpoint подтверждён текущим исходником и реальным GET-пробником.
- [ ] Доказано, что запрос не начинает/не завершает игровую операцию.
- [ ] Интервал и число запросов за цикл минимальны.
- [ ] Raw ответ сохраняется до нормализации.
- [ ] Схема модуля имеет уникальные ключи и индексы.
- [ ] Игроки извлекаются только из подтверждённых login-полей.
- [ ] `player_profile(login)` возвращает только подтверждённые общие данные и использует SQL, а не полный скан сырых ответов.
- [ ] Перед `save_snapshot()` весь ответ проходит whitelist; неизвестные поля не сохраняются.
- [ ] Модуль не использует `/api/me`, личные журналы, данные `mine.sid` или признаки доступа текущего посетителя.
- [ ] Ошибки и недоступность не останавливают остальные модули.
- [ ] В web-view нет cookies, токенов и служебных заголовков.


## 13. Сбор публичных сообщений с ограниченным хранилищем

Чат — пример polling-модуля с курсором. Перед реализацией подтвердите GET-контракт по текущему клиенту и не копируйте действия из интерфейса: например, команда открытия подписки/отправки сообщения не нужна для пассивного чтения. Сохраняйте только allowlist полей, фильтруйте DM, системные и специальные записи, а первичный ключ делайте составным по комнате и серверному ID.

Упоминания следует нормализовать в отдельную таблицу с внешним ключом на сообщение. Так удаление исходного сообщения каскадно удаляет связанные упоминания. Не добавляйте цель упоминания в `core.players`: игрок регистрируется только по подтверждённому автору публичного сообщения либо по другому общему источнику.

Если для отдельной базы установлен физический лимит, измеряйте main/WAL/SHM, сначала выполняйте checkpoint, удаляйте старейшие нормализованные строки пакетами и уплотняйте SQLite после удаления. Лимит должен применяться после каждого цикла сбора и при инициализации, а тест должен проверять физический размер файлов, не только `COUNT(*)`.

## 14. Внешние (негровые) источники

Единственный пример — модуль `twitch`. Внешний источник получает собственный клиент в `ModuleContext` (не расширяйте `GameApiClient`: он принимает только `/api/...` игрового домена и несёт cookie `lsid`). Клиент обязан быть read-only, иметь белый список путей, держать секреты только в памяти и формировать ошибки без URL, параметров и тела ответа. Если ключи не заданы, модуль должен оставаться безопасно неактивным: `collect_once()` возвращается без запросов, а `summary()` сообщает `enabled=false`. Список игроков берите через `CoreDatabase.list_logins()`, не создавайте игроков из внешних данных и не записывайте в `core.sqlite3`. Описание контракта и неопределённостей добавьте в `docs/API_SOURCE_MAP.md`.

## 15. Межмодульные агрегаты для рейтинга гильдий

Если модуль владеет данными, которые нужно суммировать по участникам гильдий, реализуйте синхронный метод:

```python
def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int]]:
    # Read only this module's database; return compact per-login counters.
    return {}
```

Ключ результата — нормализованный логин. Модуль не читает SQLite других модулей и не делает межбазовые JOIN. При большом списке логинов разбивайте `IN (...)` на безопасные пакеты; возвращайте только подтверждённые счётчики. Базовая реализация возвращает пустое отображение. Web API координирует вызовы модулей и объединяет результат с составом гильдий и агрегатами `CoreDatabase`.

Метод вызывается при открытии нормализованного представления гильдий, а не в игровом polling-цикле. Он должен выполнять только короткие read-only SQL-выборки и не запускать дополнительные запросы к игровому API.
