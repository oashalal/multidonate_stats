"""Офлайн-обслуживание SQLite: безопасная очистка сырых снимков (таблица ``snapshots``).

Таблица ``snapshots`` создаётся базовым классом в каждой ``data/modules/<module_id>.sqlite3`` и
служит только для диагностики: из неё не строятся ни нормализованные данные, ни профили игроков.
Штатная суточная очистка (``ModuleDatabase.prune_snapshots``) удаляет строки по сроку хранения,
но не возвращает место файловой системе. Этот модуль добавляет явную, проверяемую процедуру
для оператора (CLI: ``tools/cleanup_snapshots.py``).

Гарантии безопасности:

* затрагивается только таблица ``snapshots`` в базах каталога ``modules``; ``core.sqlite3``,
  нормализованные таблицы, ``events`` и служебные ``<module_id>_meta`` не читаются и не меняются;
* без ``apply=True`` ничего не пишется (dry-run): открывается read-only соединение;
* перед удалением проверяются схема и целостность базы, при необходимости делается копия
  через SQLite backup API с повторной проверкой копии;
* удаление идёт короткими пакетами по ``id`` с верхней границей, зафиксированной в начале, —
  коллектор может писать параллельно, а строки, обновлённые им за это время, не удаляются;
* ``VACUUM`` выполняется только по явному подтверждению, что сервис остановлен;
* содержимое ``payload_json`` никогда не читается в отчёт и не попадает в сообщения об ошибках.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SNAPSHOT_REQUIRED_COLUMNS = frozenset(
    {"id", "endpoint", "first_seen_at", "last_seen_at", "seen_count", "payload_hash", "payload_json"}
)
DEFAULT_OLDER_THAN_DAYS = 30
DEFAULT_BATCH_SIZE = 2000
MAX_BATCH_SIZE = 20000
DEFAULT_BATCH_PAUSE_SECONDS = 0.05
BUSY_TIMEOUT_MS = 30_000
# Для VACUUM SQLite временно создаёт копию базы: требуем запас свободного места.
VACUUM_FREE_SPACE_FACTOR = 1.25
MAX_ENDPOINTS_IN_REPORT = 20
ENDPOINT_DISPLAY_LIMIT = 80


class SnapshotCleanupError(Exception):
    """Ошибка конфигурации или проверки; текст не содержит данных из снимков."""


@dataclass(frozen=True)
class SnapshotCleanupOptions:
    """Параметры очистки.

    ``older_than_days=None`` означает «все снимки». Число дней должно быть положительным:
    ноль в штатных настройках отключает очистку, и здесь тоже не трактуется как «удалить всё».
    """

    modules_dir: Path
    modules: tuple[str, ...] = ()
    older_than_days: int | None = DEFAULT_OLDER_THAN_DAYS
    endpoints: tuple[str, ...] = ()
    apply: bool = False
    backup_dir: Path | None = None
    vacuum: bool = False
    confirm_service_stopped: bool = False
    batch_size: int = DEFAULT_BATCH_SIZE
    batch_pause_seconds: float = DEFAULT_BATCH_PAUSE_SECONDS


@dataclass
class DatabaseReport:
    module_id: str
    path: Path
    status: str = "pending"  # dry-run | cleaned | skipped | error
    message: str = ""
    total_rows: int = 0
    matched_rows: int = 0
    matched_payload_bytes: int = 0
    deleted_rows: int = 0
    remaining_rows: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    backup_path: Path | None = None
    vacuumed: bool = False
    checkpoint_complete: bool | None = None
    matched_by_endpoint: dict[str, int] = field(default_factory=dict)


@dataclass
class CleanupReport:
    apply: bool
    cutoff: str | None
    databases: list[DatabaseReport] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.status != "error" for item in self.databases)

    @property
    def deleted_rows(self) -> int:
        return sum(item.deleted_rows for item in self.databases)

    @property
    def matched_rows(self) -> int:
        return sum(item.matched_rows for item in self.databases)


# --------------------------------------------------------------------------- проверка параметров


def validate_options(options: SnapshotCleanupOptions) -> None:
    if options.older_than_days is not None and options.older_than_days < 1:
        raise SnapshotCleanupError("older_than_days должен быть не меньше 1 (для всех снимков используйте режим «все»)")
    if not 1 <= options.batch_size <= MAX_BATCH_SIZE:
        raise SnapshotCleanupError(f"batch_size должен быть от 1 до {MAX_BATCH_SIZE}")
    if options.batch_pause_seconds < 0:
        raise SnapshotCleanupError("batch_pause_seconds не должен быть отрицательным")
    for module_id in options.modules:
        if not MODULE_ID_RE.fullmatch(module_id):
            raise SnapshotCleanupError(f"Некорректный идентификатор модуля: {module_id[:40]!r}")
    for endpoint in options.endpoints:
        if not endpoint or len(endpoint) > 200 or any(ord(char) < 32 for char in endpoint):
            raise SnapshotCleanupError("Некорректный endpoint в фильтре")
    if options.vacuum and not options.apply:
        raise SnapshotCleanupError("VACUUM возможен только вместе с реальным удалением (apply)")
    if options.vacuum and not options.confirm_service_stopped:
        raise SnapshotCleanupError(
            "VACUUM блокирует базу на время всей операции: остановите сервис и подтвердите это явно"
        )


def cutoff_timestamp(older_than_days: int, now: datetime | None = None) -> str:
    """Граница в том же формате, что пишет ``utc_now()`` (UTC ISO-8601 с миллисекундами)."""
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        raise SnapshotCleanupError("now должен содержать часовой пояс")
    return (reference.astimezone(timezone.utc) - timedelta(days=older_than_days)).isoformat(timespec="milliseconds")


# --------------------------------------------------------------------------- обнаружение баз


def discover_databases(modules_dir: Path, only: Iterable[str] = ()) -> list[tuple[str, Path]]:
    """Вернуть ``(module_id, path)`` для обычных файлов ``*.sqlite3`` каталога модулей.

    Символические ссылки и файлы с неожиданными именами пропускаются; ``core.sqlite3`` лежит
    уровнем выше и сюда не попадает. Запрошенный, но отсутствующий модуль — ошибка, а не тихий пропуск.
    """
    if not modules_dir.is_dir():
        raise SnapshotCleanupError(f"Каталог баз модулей не найден: {modules_dir}")
    found: dict[str, Path] = {}
    for path in sorted(modules_dir.glob("*.sqlite3")):
        if path.is_symlink() or not path.is_file():
            continue
        module_id = path.name[: -len(".sqlite3")]
        if MODULE_ID_RE.fullmatch(module_id):
            found[module_id] = path
    requested = sorted(set(only))
    if not requested:
        return sorted(found.items())
    missing = [module_id for module_id in requested if module_id not in found]
    if missing:
        raise SnapshotCleanupError("База модуля не найдена: " + ", ".join(missing))
    return [(module_id, found[module_id]) for module_id in requested]


def database_bytes(path: Path) -> int:
    """Физический размер базы вместе с ``-wal`` и ``-shm``."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += Path(f"{path}{suffix}").stat().st_size
        except FileNotFoundError:
            pass
    return total


# --------------------------------------------------------------------------- работа с SQLite


def _connect(path: Path, *, writable: bool) -> sqlite3.Connection:
    """Открыть существующую базу; ``mode=ro``/``mode=rw`` не позволяют создать новый файл."""
    uri = f"{path.resolve().as_uri()}?mode={'rw' if writable else 'ro'}"
    connection = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return connection


def _quick_check(connection: sqlite3.Connection) -> bool:
    rows = connection.execute("PRAGMA quick_check").fetchall()
    return len(rows) == 1 and str(rows[0][0]).lower() == "ok"


def _full_check(connection: sqlite3.Connection) -> bool:
    rows = connection.execute("PRAGMA integrity_check").fetchall()
    return len(rows) == 1 and str(rows[0][0]).lower() == "ok"


def _has_snapshot_schema(connection: sqlite3.Connection) -> bool | None:
    """None — таблицы нет; False — таблица с неожиданной схемой; True — ожидаемая схема."""
    row = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshots'").fetchone()
    if row is None:
        return None
    # PRAGMA table_info: (cid, name, type, notnull, dflt_value, pk) — по индексу, не зависит от row_factory.
    columns = {str(item[1]) for item in connection.execute("PRAGMA table_info(snapshots)")}
    return SNAPSHOT_REQUIRED_COLUMNS <= columns


def _where(cutoff: str | None, endpoints: tuple[str, ...], max_id: int) -> tuple[str, list[object]]:
    """Условие отбора. Значения всегда передаются параметрами, а не подставляются в SQL."""
    conditions = ["id <= ?"]
    params: list[object] = [max_id]
    if cutoff is not None:
        conditions.append("last_seen_at < ?")
        params.append(cutoff)
    if endpoints:
        conditions.append("endpoint IN (" + ",".join("?" for _ in endpoints) + ")")
        params.extend(endpoints)
    return " AND ".join(conditions), params


def _free_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


def _make_backup(connection: sqlite3.Connection, module_id: str, backup_dir: Path, stamp: str) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = backup_dir / f"{module_id}-{stamp}.sqlite3"
    if target.exists():
        raise SnapshotCleanupError("Файл резервной копии уже существует; существующие копии не перезаписываются")
    # Создаём файл заранее с правами 600: в копии есть общие данные, но она не должна быть читаемой всеми.
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    destination = sqlite3.connect(target, isolation_level=None)
    try:
        connection.backup(destination)
        if not _full_check(destination):
            raise SnapshotCleanupError("Резервная копия не прошла проверку целостности")
        if _has_snapshot_schema(destination) is not True:
            raise SnapshotCleanupError("В резервной копии нет ожидаемой таблицы snapshots")
    except Exception:
        destination.close()
        target.unlink(missing_ok=True)
        raise
    destination.close()
    return target


def _delete_in_batches(
    connection: sqlite3.Connection,
    where: str,
    params: list[object],
    batch_size: int,
    pause_seconds: float,
    sleep: Callable[[float], None],
) -> int:
    deleted = 0
    while True:
        connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = connection.execute(
                f"DELETE FROM snapshots WHERE id IN (SELECT id FROM snapshots WHERE {where} ORDER BY id LIMIT ?)",
                [*params, batch_size],
            )
            removed = max(cursor.rowcount, 0)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        deleted += removed
        if removed < batch_size:
            return deleted
        if pause_seconds:
            sleep(pause_seconds)  # даём коллектору возможность записать свои данные


def _vacuum(path: Path) -> None:
    connection = _connect(path, writable=True)
    try:
        connection.execute("VACUUM")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        connection.close()


# --------------------------------------------------------------------------- основная процедура


def _clean_database(
    module_id: str,
    path: Path,
    options: SnapshotCleanupOptions,
    cutoff: str | None,
    stamp: str,
    sleep: Callable[[float], None],
) -> DatabaseReport:
    report = DatabaseReport(module_id=module_id, path=path, bytes_before=database_bytes(path))
    connection: sqlite3.Connection | None = None
    try:
        connection = _connect(path, writable=options.apply)
        if not _quick_check(connection):
            report.status, report.message = "error", "База не прошла проверку целостности; очистка отменена"
            return report
        schema = _has_snapshot_schema(connection)
        if schema is None:
            report.status, report.message = "skipped", "Таблицы snapshots нет"
            return report
        if schema is False:
            report.status, report.message = "error", "Таблица snapshots имеет неожиданную схему; очистка отменена"
            return report

        max_id = int(connection.execute("SELECT COALESCE(MAX(id), 0) FROM snapshots").fetchone()[0])
        report.total_rows = int(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])
        where, params = _where(cutoff, options.endpoints, max_id)
        row = connection.execute(
            f"SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(payload_json AS BLOB))), 0) FROM snapshots WHERE {where}",
            params,
        ).fetchone()
        report.matched_rows, report.matched_payload_bytes = int(row[0]), int(row[1])
        for item in connection.execute(
            f"SELECT endpoint, COUNT(*) AS n FROM snapshots WHERE {where} GROUP BY endpoint ORDER BY n DESC, endpoint LIMIT ?",
            [*params, MAX_ENDPOINTS_IN_REPORT],
        ):
            report.matched_by_endpoint[str(item["endpoint"])[:ENDPOINT_DISPLAY_LIMIT]] = int(item["n"])
        report.remaining_rows = report.total_rows - report.matched_rows

        if not options.apply:
            report.status = "dry-run"
            report.message = "Ничего не изменено (dry-run)"
            return report
        if report.matched_rows == 0:
            report.status, report.message = "skipped", "Подходящих снимков нет"
            report.bytes_after = report.bytes_before
            return report

        # Свободное место проверяется до первой записи, чтобы не остановиться на полпути.
        free = _free_bytes(path.parent)
        if options.backup_dir is not None:
            backup_dir = options.backup_dir.resolve()
            backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            if _free_bytes(backup_dir) < report.bytes_before * 1.1:
                raise SnapshotCleanupError("Недостаточно свободного места для резервной копии")
            report.backup_path = _make_backup(connection, module_id, backup_dir, stamp)
        if options.vacuum and free < report.bytes_before * VACUUM_FREE_SPACE_FACTOR:
            raise SnapshotCleanupError("Недостаточно свободного места для VACUUM")

        report.deleted_rows = _delete_in_batches(
            connection, where, params, options.batch_size, options.batch_pause_seconds, sleep
        )
        leftover = int(connection.execute(f"SELECT COUNT(*) FROM snapshots WHERE {where}", params).fetchone()[0])
        if leftover:
            raise SnapshotCleanupError("После удаления остались подходящие под условие снимки")
        report.remaining_rows = int(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        report.checkpoint_complete = int(checkpoint[0]) == 0
        if not _quick_check(connection):
            raise SnapshotCleanupError("База не прошла проверку целостности после очистки")
        connection.close()
        if options.vacuum:
            _vacuum(path)
            report.vacuumed = True
            check = _connect(path, writable=False)
            try:
                if not _quick_check(check):
                    raise SnapshotCleanupError("База не прошла проверку целостности после VACUUM")
            finally:
                check.close()
        report.status = "cleaned"
        report.message = "Снимки удалены"
        return report
    except SnapshotCleanupError as error:
        report.status, report.message = "error", str(error)
        return report
    except sqlite3.Error as error:
        # Текст ошибки SQLite не содержит данных строк, но ограничиваем его до класса и сообщения.
        report.status, report.message = "error", f"Ошибка SQLite: {type(error).__name__}: {str(error)[:160]}"
        return report
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        report.bytes_after = database_bytes(path)


def cleanup_snapshots(
    options: SnapshotCleanupOptions,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> CleanupReport:
    """Очистить сырые снимки в базах модулей. Ошибка одной базы не останавливает остальные."""
    validate_options(options)
    reference = now or datetime.now(timezone.utc)
    cutoff = None if options.older_than_days is None else cutoff_timestamp(options.older_than_days, reference)
    stamp = reference.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = CleanupReport(apply=options.apply, cutoff=cutoff)
    for module_id, path in discover_databases(options.modules_dir, options.modules):
        report.databases.append(_clean_database(module_id, path, options, cutoff, stamp, sleep))
    return report


# --------------------------------------------------------------------------- отчёт


def _size(value: int) -> str:
    amount = float(value)
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if amount < 1024 or unit == "ГиБ":
            return f"{amount:.0f} {unit}" if unit == "Б" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{value} Б"


def format_report(report: CleanupReport) -> str:
    """Текстовый отчёт: только счётчики и размеры, без содержимого снимков."""
    mode = "ПРИМЕНЕНИЕ" if report.apply else "DRY-RUN (изменений нет)"
    scope = "все снимки" if report.cutoff is None else f"снимки, не обновлявшиеся с {report.cutoff}"
    lines = [f"Очистка сырых снимков: {mode}; отбор: {scope}"]
    for item in report.databases:
        lines.append(f"- {item.module_id}: {item.status} — {item.message}")
        if item.status in {"dry-run", "cleaned", "skipped"} and item.total_rows:
            lines.append(
                f"    всего {item.total_rows}, подходит {item.matched_rows} "
                f"(~{_size(item.matched_payload_bytes)} данных), останется {item.remaining_rows}"
            )
        for endpoint, count in item.matched_by_endpoint.items():
            lines.append(f"    {endpoint}: {count}")
        if item.status == "cleaned":
            lines.append(
                f"    удалено {item.deleted_rows}; размер {_size(item.bytes_before)} → {_size(item.bytes_after)}"
                + ("; VACUUM выполнен" if item.vacuumed else "; файл не уменьшается без VACUUM")
            )
            if item.checkpoint_complete is False:
                lines.append("    WAL checkpoint выполнен не полностью (база используется другим процессом)")
        if item.backup_path is not None:
            lines.append(f"    резервная копия: {item.backup_path}")
    lines.append(
        f"Итого: подходит {report.matched_rows}, удалено {report.deleted_rows}; "
        + ("ошибок нет" if report.ok else "ЕСТЬ ОШИБКИ")
    )
    return "\n".join(lines)
