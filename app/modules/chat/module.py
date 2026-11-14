from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.module import BaseModule, ModuleContext
from app.core.http_client import GameApiError
from app.core.utils import activity_windows, utc_now, valid_login


ROOMS = ("city", "mine")
PROFILE_LIMIT = 10
MENTION_RE = re.compile(
    r"(?<!\S)@([a-z0-9_.-]{1,64})(?![a-z0-9_.-])",
    re.IGNORECASE,
)
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
MAX_WORD_LENGTH = 64
WORD_INDEX_VERSION = "3"
# Frequent Russian function words: prepositions, pronouns, conjunctions,
# particles and high-frequency adverbs/discourse fillers.
STOP_WORDS = frozenset("""
а абы ага аж ажно али алло аминь ан нет? 
без безо близ близко благодаря вопреки ввиду вместо вне внутрь вокруг возле
вниз вверху вверх вдоль взамен вместе вместо внутри вне вслед вследствие
вроде во возле вокруг вот в вблизи вглубь вдали везде где где-то да даже
для до другой другие другое другой других каждого каждый каким какие какой
какая какое каких как кому кого кем кем-то кое-кто когда куда куда-то который
которая которое которые которых которым которым-то которую которым-то
кто кто-то чей чья чьё чье чьи чьих чьим чью
из из-за из-под изо или именно им ими им-то иной иные иное иных
к ко как будто ква куда кудысь
меж между мимо может мол мол-де молча молчу мол
на над надо надобно назло накануне наподобие насчёт насчет не невзирая
недалеко несмотря ни нигде никак никого никому никем никогда никому
никуда ним ними нисколько но ну
о об обо около от ото откуда оттого отчего опять
перед передо по под подо подобно после позади помимо поперёк поперек
посредством потому поэтому при про прочь пусть ради
с согласно сквозь среди сравнительно сзади сколько столько так также
там туда тут туда-сюда тоже только точь-в-точь
у уж уже
хотя хоть
через чрез что чтобы чтоб
я меня мне мной мною
ты тебя тебе тобой тобою
он она оно они мы вы себя себе собой собою
его её ее ему ей им их ими них ним него неё нее ней нею
нас нам нами вас вам вами
мой моя моё мое мои моего моей моему моим моими моих мою
твой твоя твоё твое твои твоего твоей твоему твоим твоими твоих твою
свой своя своё свое свои своего своей своему своим своими своих свою
наш наша наше наши нашего нашей нашему нашим нашими наших нашу
ваш ваша ваше ваши вашего вашей вашему вашим вашими ваших вашу
этот эта это эти этого этой этому этим этими этих эту
тот та то те того той тому тем теми тех ту
такой такая такое такие такого такой такому таким такими таких такую
весь вся всё все всего всей всему всем всеми всех всю
сам сама само сами самого самой самому самим самими самих саму
самый самая самое самые самого самой самому самым самыми самых самую
каждый каждая каждое каждые каждого каждой каждому каждым каждыми каждых каждую
любой любая любое любые любого любой любому любым любыми любых любую
некоторый некоторая некоторое некоторые некоторого некоторой некоторому некоторым
некоторыми некоторых некоторую
иной иная иное иные иного иной иному иным иными иных иную
который которая которое которые которого которой которому которым которыми которых которую
какой какая какое какие какого какой какому каким какими каких какую
кто что чей чья чьё чье чьи чего чему чем чем-то
там тут здесь сюда туда оттуда отсюда всюду везде нигде
где куда откуда когда зачем почему отчего как так эдак этак
здесь теперь сейчас сегодня вчера завтра тогда потом раньше позже скоро
всегда никогда часто редко иногда обычно постоянно сразу опять снова вновь
уже ещё еще очень слишком довольно почти совсем совершенно абсолютно просто
вообще также тоже только даже лишь исключительно именно примерно около
возможно наверное наверняка конечно естественно обязательно вероятно
пожалуй типа вроде короче значит ладно ну вот ага угу
бы б ли же ведь уж же да нет не ни
и или либо но однако зато а также потому поэтому чтобы если когда пока
хоть хотя словно будто как будто
""".split())


class ChatModule(BaseModule):
    module_id = "chat"
    display_name = "Чаты"
    description = "Публичные сообщения городского чата и чата шахты, частотность слов и статистика упоминаний."
    interval_seconds = 30

    def __init__(self, ctx: ModuleContext, max_db_bytes: int | None = None):
        super().__init__(ctx)
        self.interval_seconds = settings.chat_interval_seconds
        self.max_db_bytes = int(max_db_bytes if max_db_bytes is not None else settings.chat_db_max_bytes)
        self.word_index_interval_seconds = settings.chat_word_index_interval_seconds
        if self.max_db_bytes < 64 * 1024:
            raise ValueError("Лимит базы чата должен быть не меньше 64 KiB")

    async def on_initialize(self) -> None:
        db = self.db.db
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                room TEXT NOT NULL CHECK(room IN ('city', 'mine')),
                message_id TEXT NOT NULL,
                sender_login TEXT NOT NULL COLLATE NOCASE,
                display_name TEXT,
                message_text TEXT NOT NULL,
                message_kind TEXT NOT NULL DEFAULT 'general'
                    CHECK(message_kind IN ('general', 'trade')),
                sent_at TEXT,
                received_at TEXT NOT NULL,
                PRIMARY KEY(room, message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_chat_messages_sender_time
                ON chat_messages(sender_login, sent_at DESC, received_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chat_messages_time
                ON chat_messages(sent_at DESC, received_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chat_messages_room_time
                ON chat_messages(room, sent_at DESC, received_at DESC);

            CREATE TABLE IF NOT EXISTS chat_mentions (
                room TEXT NOT NULL,
                message_id TEXT NOT NULL,
                target_login TEXT NOT NULL COLLATE NOCASE,
                sender_login TEXT NOT NULL COLLATE NOCASE,
                sent_at TEXT,
                PRIMARY KEY(room, message_id, target_login),
                FOREIGN KEY(room, message_id)
                    REFERENCES chat_messages(room, message_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chat_mentions_target_time
                ON chat_mentions(target_login, sent_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chat_mentions_sender_time
                ON chat_mentions(sender_login, sent_at DESC);

            CREATE TABLE IF NOT EXISTS chat_cursors (
                room TEXT PRIMARY KEY CHECK(room IN ('city', 'mine')),
                cursor INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_word_counts (
                word TEXT PRIMARY KEY COLLATE NOCASE,
                total_count INTEGER NOT NULL,
                city_count INTEGER NOT NULL,
                mine_count INTEGER NOT NULL,
                message_count INTEGER NOT NULL,
                recent_message_refs TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS idx_chat_word_counts_frequency
                ON chat_word_counts(total_count DESC, word COLLATE NOCASE);
            """
        )
        word_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(chat_word_counts)").fetchall()
        }
        if "recent_message_refs" not in word_columns:
            db.execute(
                "ALTER TABLE chat_word_counts ADD COLUMN recent_message_refs TEXT NOT NULL DEFAULT '[]'"
            )
        db.commit()

        # Repair the old activity projection once: previous versions counted every
        # repeated feed delivery, while chat_messages is deduplicated by room/message_id.
        reconciled = db.execute(
            "SELECT value FROM chat_meta WHERE key='activity_dedup_v1'"
        ).fetchone()
        if reconciled is None:
            messages = db.execute(
                "SELECT sender_login, COALESCE(sent_at, received_at) AS observed_at "
                "FROM chat_messages ORDER BY observed_at, room, message_id"
            ).fetchall()
            await self.ctx.core_db.add_players(
                {
                    row["sender_login"]: row["display_name"]
                    for row in db.execute(
                        "SELECT sender_login, MAX(display_name) AS display_name FROM chat_messages "
                        "GROUP BY sender_login"
                    ).fetchall()
                },
                self.module_id,
                record_activity=False,
            )
            await self.ctx.core_db.replace_player_activity(
                [(row["sender_login"], row["observed_at"]) for row in messages],
                self.module_id,
                kind="interaction",
            )
            db.execute(
                "INSERT INTO chat_meta(key, value) VALUES('activity_dedup_v1', '1')"
            )
            db.commit()

        await self._enforce_db_limit()

    @staticmethod
    def _message_id(value: Any) -> str | None:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        result = str(value).strip()
        return result[:128] if result and len(result) <= 128 else None

    @staticmethod
    def _timestamp(value: Any) -> str | None:
        try:
            if isinstance(value, bool):
                return None
            if isinstance(value, (int, float)):
                # site-chat.js formats the value with new Date(value): the feed uses milliseconds.
                if not 0 < float(value) < 4102444800000:
                    return None
                parsed = datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
            elif isinstance(value, str) and value.strip():
                raw = value.strip()
                if raw.endswith("Z"):
                    raw = raw[:-1] + "+00:00"
                parsed = datetime.fromisoformat(raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                parsed = parsed.astimezone(timezone.utc)
            else:
                return None
            return parsed.isoformat(timespec="milliseconds")
        except (OverflowError, OSError, TypeError, ValueError):
            return None

    @classmethod
    def _normalize_message(cls, room: str, message: Any) -> dict[str, Any] | None:
        """Project a public chat message onto an explicit, non-sensitive field allowlist."""
        if room not in ROOMS or not isinstance(message, dict):
            return None
        if message.get("sys") or message.get("ev") or message.get("to") or message.get("dm"):
            return None
        if message.get("k") not in (None, "", "tr"):
            return None
        tab = message.get("tb")
        if tab not in (None, "", "g", "tr", "mn"):
            return None
        if room == "city" and tab == "mn":
            return None
        if room == "mine" and tab in ("g", "tr"):
            return None
        tagged_room = message.get("rm")
        if tagged_room not in (None, "", room):
            return None

        message_id = cls._message_id(message.get("id"))
        sender = valid_login(message.get("l"))
        text = message.get("t")
        if not message_id or not sender or not isinstance(text, str):
            return None
        text = text.strip()
        if not text:
            return None

        display_name = message.get("n")
        if not isinstance(display_name, str):
            display_name = None
        else:
            display_name = display_name.strip()[:80] or None

        return {
            "room": room,
            "message_id": message_id,
            "sender_login": sender,
            "display_name": display_name,
            "message_text": text[:4000],
            "message_kind": "trade" if message.get("k") == "tr" or tab == "tr" else "general",
            "sent_at": cls._timestamp(message.get("at")),
        }

    @staticmethod
    def _mentions(text: str, sender_login: str) -> list[str]:
        found: set[str] = set()
        for match in MENTION_RE.finditer(text):
            target = valid_login(match.group(1))
            if target and target.casefold() != sender_login.casefold():
                found.add(target)
        return sorted(found)

    @staticmethod
    def _tokenize_words(text: str) -> list[str]:
        """Return normalized Unicode alphabetic tokens from a public message."""
        normalized = unicodedata.normalize("NFKC", text).casefold()
        return [
            token for token in WORD_RE.findall(normalized)
            if 0 < len(token) <= MAX_WORD_LENGTH and token not in STOP_WORDS
        ]

    @classmethod
    def _normalize_word_query(cls, value: str) -> str:
        """Normalize a single token, retaining stopwords for a helpful search response."""
        if not isinstance(value, str):
            raise ValueError("Нужно указать одно слово")
        normalized = unicodedata.normalize("NFKC", value).casefold()
        tokens = WORD_RE.findall(normalized)
        if len(tokens) != 1 or len(tokens[0]) > MAX_WORD_LENGTH:
            raise ValueError("Поиск поддерживает одно слово без пробелов")
        return tokens[0]

    def _rebuild_word_index(self, indexed_at: datetime | None = None) -> int:
        """Rebuild word counts and the latest-message references from stored public messages."""
        db = self.db.db
        now = indexed_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        indexed_at_text = now.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        aggregates: dict[str, list[int]] = {}
        recent_refs: dict[str, list[list[Any]]] = {}
        # The index keeps at most 15 message keys per word. Sorting here means
        # every word's references are already in newest-first order at build time.
        message_rows = db.execute(
            """SELECT room,message_id,message_text FROM chat_messages
               ORDER BY COALESCE(sent_at,received_at) DESC,received_at DESC,room,message_id"""
        )
        for row in message_rows:
            room_index = 1 if row["room"] == "city" else 2
            room_code = 0 if row["room"] == "city" else 1
            for word, occurrences in Counter(self._tokenize_words(row["message_text"])).items():
                values = aggregates.setdefault(word, [0, 0, 0, 0])
                values[0] += occurrences
                values[room_index] += occurrences
                values[3] += 1
                refs = recent_refs.setdefault(word, [])
                if len(refs) < 15:
                    # Compact representation: [0|1 for city|mine, message_id].
                    refs.append([room_code, str(row["message_id"])])
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("DELETE FROM chat_word_counts")
            db.executemany(
                """INSERT INTO chat_word_counts(
                       word,total_count,city_count,mine_count,message_count,recent_message_refs
                   ) VALUES(?,?,?,?,?,?)""",
                [
                    (
                        word, counts[0], counts[1], counts[2], counts[3],
                        json.dumps(recent_refs.get(word, []), ensure_ascii=False, separators=(",", ":")),
                    )
                    for word, counts in aggregates.items()
                ],
            )
            db.execute(
                """INSERT INTO chat_meta(key,value) VALUES('word_indexed_at',?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (indexed_at_text,),
            )
            db.execute(
                """INSERT INTO chat_meta(key,value) VALUES('word_index_version',?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (WORD_INDEX_VERSION,),
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        return len(aggregates)

    def _maybe_rebuild_word_index(self, now: datetime | None = None) -> bool:
        """Reindex only on the configured cadence; never from a web request."""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        version_row = self.db.db.execute(
            "SELECT value FROM chat_meta WHERE key='word_index_version'"
        ).fetchone()
        if version_row is None or version_row["value"] != WORD_INDEX_VERSION:
            self._rebuild_word_index(current)
            return True

        row = self.db.db.execute(
            "SELECT value FROM chat_meta WHERE key='word_indexed_at'"
        ).fetchone()
        if row:
            try:
                last_indexed = datetime.fromisoformat(str(row["value"]))
                if last_indexed.tzinfo is None:
                    last_indexed = last_indexed.replace(tzinfo=timezone.utc)
                age = (current - last_indexed.astimezone(timezone.utc)).total_seconds()
                if age < self.word_index_interval_seconds:
                    return False
            except (TypeError, ValueError, OverflowError):
                pass
        self._rebuild_word_index(current)
        return True

    def word_index_summary(self, limit: int = 30) -> dict[str, Any]:
        """Read the already-built index; this method never tokenizes messages."""
        db = self.db.db
        safe_limit = max(1, min(int(limit), 100))
        indexed = db.execute("SELECT value FROM chat_meta WHERE key='word_indexed_at'").fetchone()
        rows = db.execute(
            """SELECT word,total_count,city_count,mine_count,message_count
               FROM chat_word_counts
               ORDER BY total_count DESC,word COLLATE NOCASE
               LIMIT ?""",
            (safe_limit,),
        ).fetchall()
        unique_words = int(db.execute("SELECT COUNT(*) FROM chat_word_counts").fetchone()[0])
        return {
            "indexed_at": indexed["value"] if indexed else None,
            "interval_seconds": self.word_index_interval_seconds,
            "unique_words": unique_words,
            "top_words": [dict(row) for row in rows],
        }

    @classmethod
    def _normalize_word_prefix(cls, value: str) -> str:
        """Normalize a partial word used by the autocomplete endpoint."""
        if not isinstance(value, str):
            raise ValueError("Нужно указать начало слова")
        normalized = unicodedata.normalize("NFKC", value).casefold()
        tokens = WORD_RE.findall(normalized)
        if len(tokens) != 1 or len(tokens[0]) > MAX_WORD_LENGTH:
            raise ValueError("Для подсказок введите начало одного слова")
        return tokens[0]

    def suggest_words(self, value: str, limit: int = 10) -> dict[str, Any]:
        """Return prefix matches from the already-built word index."""
        prefix = self._normalize_word_prefix(value)
        safe_limit = max(1, min(int(limit), 20))
        indexed = self.db.db.execute(
            "SELECT value FROM chat_meta WHERE key='word_indexed_at'"
        ).fetchone()
        # All indexed tokens are casefolded. The upper bound keeps the query
        # within a prefix range and allows SQLite to use the word primary key.
        rows = self.db.db.execute(
            """SELECT word,total_count,city_count,mine_count,message_count
               FROM chat_word_counts
               WHERE word >= ? COLLATE NOCASE AND word < ? COLLATE NOCASE
               ORDER BY total_count DESC,word COLLATE NOCASE
               LIMIT ?""",
            (prefix, prefix + "\U0010ffff", safe_limit),
        ).fetchall()
        return {
            "prefix": prefix,
            "indexed_at": indexed["value"] if indexed else None,
            "suggestions": [dict(row) for row in rows],
        }

    def search_word(self, value: str) -> dict[str, Any]:
        """Return exact frequency and up to 15 latest matching public messages."""
        word = self._normalize_word_query(value)
        db = self.db.db
        indexed = db.execute(
            "SELECT value FROM chat_meta WHERE key='word_indexed_at'"
        ).fetchone()
        if word in STOP_WORDS:
            return {
                "word": word,
                "total_count": 0,
                "city_count": 0,
                "mine_count": 0,
                "message_count": 0,
                "found": False,
                "excluded": True,
                "messages": [],
                "reason": "Служебные слова исключены из статистики",
                "indexed_at": indexed["value"] if indexed else None,
            }
        row = db.execute(
            """SELECT word,total_count,city_count,mine_count,message_count,recent_message_refs
               FROM chat_word_counts WHERE word=? COLLATE NOCASE""",
            (word,),
        ).fetchone()
        values = dict(row) if row else {
            "word": word, "total_count": 0, "city_count": 0, "mine_count": 0, "message_count": 0,
        }
        refs: list[list[Any]] = []
        if row:
            try:
                parsed_refs = json.loads(row["recent_message_refs"] or "[]")
                if isinstance(parsed_refs, list):
                    refs = [
                        ref for ref in parsed_refs[:15]
                        if isinstance(ref, list) and len(ref) == 2 and ref[0] in (0, 1)
                    ]
            except (TypeError, ValueError, json.JSONDecodeError):
                refs = []

        messages_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        if refs:
            keys = [("city" if ref[0] == 0 else "mine", str(ref[1])) for ref in refs]
            clauses = " OR ".join("(room=? AND message_id=?)" for _ in keys)
            params = [part for key in keys for part in key]
            rows = db.execute(
                f"""SELECT room,message_id,sender_login,display_name,message_text,
                           message_kind,sent_at,received_at
                    FROM chat_messages WHERE {clauses}""",
                params,
            ).fetchall()
            messages_by_key = {
                (str(message["room"]), str(message["message_id"])): dict(message)
                for message in rows
            }
        ordered_messages = [
            messages_by_key[key]
            for key in [("city" if ref[0] == 0 else "mine", str(ref[1])) for ref in refs]
            if key in messages_by_key
        ]
        values.pop("recent_message_refs", None)
        return {
            **values,
            "found": bool(values["total_count"]),
            "messages": ordered_messages,
            "indexed_at": indexed["value"] if indexed else None,
        }

    @staticmethod
    def _cursor(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int) and value >= 0:
            return value
        if isinstance(value, float) and value.is_integer() and value >= 0:
            return int(value)
        if isinstance(value, str) and value.isdigit():
            return int(value)
        return None

    async def collect_once(self) -> None:
        errors: list[str] = []
        completed_rooms = 0
        for room in ROOMS:
            cursor_row = self.db.db.execute(
                "SELECT cursor FROM chat_cursors WHERE room=?", (room,)
            ).fetchone()
            cursor = int(cursor_row["cursor"]) if cursor_row else None
            path = f"/api/chat/feed?room={room}"
            if cursor is not None:
                path += f"&c={cursor}"

            try:
                payload = await self.ctx.api.get_json(path)
            except GameApiError as exc:
                reason = str(exc)
                errors.append(f"{room}: {reason}")
                self.log.warning("Не удалось получить публичную ленту %s: %s", room, reason)
                continue
            except Exception as exc:  # noqa: BLE001 - independent public room boundary
                reason = type(exc).__name__
                errors.append(f"{room}: {reason}")
                self.log.warning("Не удалось получить публичную ленту %s: %s", room, reason)
                continue

            if not isinstance(payload, dict):
                reason = "ответ не является объектом JSON"
                errors.append(f"{room}: {reason}")
                self.log.warning("Некорректный ответ публичной ленты %s: %s", room, reason)
                continue
            if payload.get("ok") is False:
                if payload.get("error") == "чат пока закрыт":
                    # Закрытая комната — ожидаемое состояние, а не ошибка сбора.
                    completed_rooms += 1
                    continue
                raw_reason = payload.get("error")
                reason = "ok=false"
                if isinstance(raw_reason, str):
                    candidate = raw_reason.strip()[:80]
                    if candidate and re.fullmatch(r"[\wА-Яа-яЁё .-]{1,80}", candidate):
                        reason = f"ok=false ({candidate})"
                errors.append(f"{room}: {reason}")
                self.log.warning("Публичная лента %s вернула %s", room, reason)
                continue

            # При отсутствии новых сообщений сервер может опустить поле chat
            # целиком. Успешный ответ без этого поля трактуем как пустую дельту.
            if "chat" not in payload:
                messages = []
            else:
                messages = payload["chat"]
                if not isinstance(messages, list):
                    reason = "поле chat имеет неверный формат"
                    errors.append(f"{room}: {reason}")
                    self.log.warning("Некорректный ответ публичной ленты %s: %s", room, reason)
                    continue

            completed_rooms += 1
            names: dict[str, str | None] = {}
            activity_observations: list[tuple[str, str]] = []
            db = self.db.db
            now = utc_now()
            for raw_message in messages:
                normalized = self._normalize_message(room, raw_message)
                if not normalized:
                    continue
                mentions = self._mentions(normalized["message_text"], normalized["sender_login"])
                inserted = db.execute(
                    """
                    INSERT OR IGNORE INTO chat_messages(
                        room, message_id, sender_login, display_name, message_text,
                        message_kind, sent_at, received_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        normalized["room"], normalized["message_id"], normalized["sender_login"],
                        normalized["display_name"], normalized["message_text"],
                        normalized["message_kind"], normalized["sent_at"], now,
                    ),
                ).rowcount == 1
                if not inserted:
                    # Keep metadata/text corrections for an existing message, but do
                    # not count another public interaction for a repeated feed delivery.
                    db.execute(
                        """
                        UPDATE chat_messages SET
                            sender_login=?, display_name=?, message_text=?,
                            message_kind=?, sent_at=?, received_at=?
                        WHERE room=? AND message_id=?
                        """,
                        (
                            normalized["sender_login"], normalized["display_name"],
                            normalized["message_text"], normalized["message_kind"],
                            normalized["sent_at"], now,
                            normalized["room"], normalized["message_id"],
                        ),
                    )
                db.execute(
                    "DELETE FROM chat_mentions WHERE room=? AND message_id=?",
                    (room, normalized["message_id"]),
                )
                db.executemany(
                    """
                    INSERT OR IGNORE INTO chat_mentions(
                        room, message_id, target_login, sender_login, sent_at
                    ) VALUES(?, ?, ?, ?, ?)
                    """,
                    [
                        (room, normalized["message_id"], target, normalized["sender_login"], normalized["sent_at"])
                        for target in mentions
                    ],
                )
                names[normalized["sender_login"]] = normalized["display_name"]
                if inserted:
                    activity_observations.append((normalized["sender_login"], normalized["sent_at"] or now))

            deletions = payload.get("chatDel", [])
            if isinstance(deletions, list):
                ids = [message_id for item in deletions if (message_id := self._message_id(item))]
                db.executemany(
                    "DELETE FROM chat_messages WHERE room=? AND message_id=?",
                    [(room, message_id) for message_id in ids],
                )

            next_cursor = self._cursor(payload.get("c"))
            if next_cursor is not None and (cursor is None or next_cursor > cursor):
                db.execute(
                    """
                    INSERT INTO chat_cursors(room, cursor, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(room) DO UPDATE SET
                        cursor=excluded.cursor, updated_at=excluded.updated_at
                    """,
                    (room, next_cursor, now),
                )
            db.commit()
            if names:
                await self.ctx.core_db.add_players(names, self.module_id, record_activity=False)
            if activity_observations:
                await self.ctx.core_db.record_player_activity(
                    activity_observations, self.module_id, kind="interaction"
                )
            await self._enforce_db_limit()

        # Word counts are refreshed on a fixed collector cadence, never by API reads.
        if completed_rooms > 0:
            self._maybe_rebuild_word_index()

        # Частичный сбой одной комнаты не должен блокировать сбор второй.
        # Модуль помечается ошибочным только если обе ленты не удалось прочитать.
        if errors and completed_rooms == 0:
            raise GameApiError(
                "Не удалось получить ни одну публичную ленту чата (" + "; ".join(errors) + ")"
            )

    def _database_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            file_path = Path(f"{self.db.path}{suffix}")
            try:
                total += file_path.stat().st_size
            except FileNotFoundError:
                pass
        return total

    @staticmethod
    def _vacuum_file(path: str) -> None:
        connection = sqlite3.connect(path, timeout=60)
        try:
            connection.execute("PRAGMA busy_timeout=60000")
            connection.execute("VACUUM")
        finally:
            connection.close()

    async def _enforce_db_limit(self) -> int:
        """Keep the physical SQLite footprint under the configured cap."""
        db = self.db.db
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        size = self._database_bytes()
        if size < self.max_db_bytes:
            return 0

        removed = 0
        target_size = int(self.max_db_bytes * 0.80)
        while size > target_size:
            total_rows = int(db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0])
            batch_size = max(100, min(10000, (total_rows + 3) // 4))
            rows = db.execute(
                """
                SELECT room, message_id FROM chat_messages
                ORDER BY COALESCE(sent_at, received_at) ASC, received_at ASC
                LIMIT ?
                """,
                (batch_size,),
            ).fetchall()
            if not rows:
                break
            keys = [(row["room"], row["message_id"]) for row in rows]
            db.executemany(
                "DELETE FROM chat_messages WHERE room=? AND message_id=?",
                keys,
            )
            db.commit()
            removed += len(keys)
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            await asyncio.to_thread(self._vacuum_file, str(self.db.path))
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            size = self._database_bytes()

        if size > self.max_db_bytes:
            raise RuntimeError("Не удалось уложить базу публичного чата в заданный лимит")
        if removed:
            self.log.warning(
                "Размер базы чата превысил лимит: удалено старых сообщений %s, размер %s байт",
                removed, size,
            )
        return removed

    @staticmethod
    def _count_time_buckets(
        db: sqlite3.Connection,
        buckets: list[tuple[str, datetime, datetime]],
    ) -> dict[str, int]:
        """Count rows in bounded time ranges; each UNION arm can use sent_at index."""
        if not buckets:
            return {}
        query = " UNION ALL ".join(
            """
            SELECT ? AS bucket, COUNT(*) AS messages
            FROM chat_messages
            WHERE sent_at >= ? AND sent_at < ?
            """.strip()
            for _ in buckets
        )
        params: list[str] = []
        for label, start, end in buckets:
            params.extend((
                label,
                start.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
                end.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
            ))
        rows = db.execute(query, params).fetchall()
        return {str(row["bucket"]): int(row["messages"]) for row in rows}

    async def normalized_view(
        self,
        limit: int = 30,
        timezone_name: str = "UTC",
    ) -> dict[str, Any]:
        # The browser supplies its IANA time zone so day boundaries and labels
        # use the same calendar. Stored timestamps remain normalized to UTC.
        safe_limit = max(1, min(int(limit), 10))
        db = self.db.db
        zone = ZoneInfo(timezone_name)
        now_local = datetime.now(zone)
        daily_buckets, hourly_buckets = activity_windows(now_local)
        by_day = self._count_time_buckets(db, daily_buckets)
        timeline = [
            {"date": label, "messages": by_day.get(label, 0)}
            for label, _, _ in daily_buckets
        ]
        by_hour = self._count_time_buckets(db, hourly_buckets)
        hourly_timeline = [
            {"hour": label, "messages": by_hour.get(label, 0)}
            for label, _, _ in hourly_buckets
        ]

        totals = db.execute(
            """
            SELECT COUNT(*) AS messages,
                   COUNT(DISTINCT sender_login) AS senders
            FROM chat_messages
            """
        ).fetchone()
        mention_total = db.execute("SELECT COUNT(*) FROM chat_mentions").fetchone()[0]

        top_senders = [
            dict(row) for row in db.execute(
                """
                SELECT sender_login,
                       COALESCE(
                           (SELECT current.display_name FROM chat_messages current
                            WHERE current.sender_login=message.sender_login
                            ORDER BY COALESCE(current.sent_at, current.received_at) DESC
                            LIMIT 1),
                           sender_login
                       ) AS display_name,
                       COUNT(*) AS message_count,
                       MAX(COALESCE(sent_at, received_at)) AS last_message_at
                FROM chat_messages message
                GROUP BY sender_login
                ORDER BY message_count DESC, sender_login COLLATE NOCASE
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        ]

        top_pinged = []
        ping_rows = db.execute(
            """
            SELECT target_login, COUNT(*) AS ping_count,
                   MAX(COALESCE(sent_at, '')) AS last_ping_at
            FROM chat_mentions
            GROUP BY target_login
            ORDER BY ping_count DESC, target_login COLLATE NOCASE
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
        for row in ping_rows:
            player = await self.ctx.core_db.get_player(row["target_login"])
            top_pinged.append({
                "login": row["target_login"],
                "display_name": player.get("display_name") if player else None,
                "known_player": bool(player),
                "ping_count": int(row["ping_count"]),
                "last_ping_at": row["last_ping_at"] or None,
            })

        recent = db.execute(
            """
            SELECT room, message_id, sender_login, display_name, message_text,
                   message_kind, sent_at, received_at
            FROM chat_messages
            ORDER BY COALESCE(sent_at, received_at) DESC, received_at DESC
            LIMIT 10
            """
        ).fetchall()
        word_index = self.word_index_summary(30)
        return {
            "kind": "chat",
            "counts": {
                "messages": int(totals["messages"]),
                "senders": int(totals["senders"]),
                "mentions": int(mention_total),
            },
            "storage": {
                "size_bytes": self._database_bytes(),
                "limit_bytes": self.max_db_bytes,
            },
            "timeline": timeline,
            "hourly_timeline": hourly_timeline,
            "top_senders": top_senders,
            "top_pinged": top_pinged,
            "word_index": {key: value for key, value in word_index.items() if key != "top_words"},
            "top_words": word_index["top_words"],
            "recent_messages": [dict(row) for row in recent],
        }

    def guild_member_metrics(self, logins: set[str]) -> dict[str, dict[str, int]]:
        """Count retained public chat messages sent by each supplied member."""
        normalized = sorted({
            login for raw in logins if (login := valid_login(raw))
        })
        result: dict[str, dict[str, int]] = {}
        batch_size = 400
        for offset in range(0, len(normalized), batch_size):
            batch = normalized[offset:offset + batch_size]
            placeholders = ",".join("?" for _ in batch)
            rows = self.db.db.execute(
                f"""
                SELECT sender_login AS login, COUNT(*) AS chat_messages
                FROM chat_messages
                WHERE sender_login IN ({placeholders})
                GROUP BY sender_login
                """,
                batch,
            ).fetchall()
            for row in rows:
                login = str(row["login"]).casefold()
                result[login] = {"chat_messages": int(row["chat_messages"] or 0)}
        return result

    async def player_profile(self, login: str) -> dict[str, Any]:
        normalized = valid_login(login)
        if not normalized:
            return {"available": False, "stats": {}, "messages": [], "pings": []}
        db = self.db.db
        message_count = int(db.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE sender_login=? COLLATE NOCASE",
            (normalized,),
        ).fetchone()[0])
        received_count = int(db.execute(
            "SELECT COUNT(*) FROM chat_mentions WHERE target_login=? COLLATE NOCASE",
            (normalized,),
        ).fetchone()[0])
        sent_count = int(db.execute(
            "SELECT COUNT(*) FROM chat_mentions WHERE sender_login=? COLLATE NOCASE",
            (normalized,),
        ).fetchone()[0])

        messages = db.execute(
            """
            SELECT room, message_id, message_text, message_kind, sent_at, received_at
            FROM chat_messages
            WHERE sender_login=? COLLATE NOCASE
            ORDER BY COALESCE(sent_at, received_at) DESC, received_at DESC
            LIMIT ?
            """,
            (normalized, PROFILE_LIMIT),
        ).fetchall()
        pings = db.execute(
            """
            SELECT mention.room, mention.message_id, mention.sender_login,
                   message.display_name AS sender_name, message.message_text,
                   message.message_kind, mention.sent_at, message.received_at
            FROM chat_mentions mention
            JOIN chat_messages message
              ON message.room=mention.room AND message.message_id=mention.message_id
            WHERE mention.target_login=? COLLATE NOCASE
            ORDER BY COALESCE(mention.sent_at, message.received_at) DESC,
                     message.received_at DESC
            LIMIT ?
            """,
            (normalized, PROFILE_LIMIT),
        ).fetchall()
        return {
            "available": bool(message_count or received_count or sent_count),
            "stats": {
                "messages_sent": message_count,
                "pings_received": received_count,
                "pings_sent": sent_count,
            },
            "messages": [dict(row) for row in messages],
            "pings": [dict(row) for row in pings],
        }


MODULE_CLASS = ChatModule
