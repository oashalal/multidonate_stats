#!/usr/bin/env python3
"""Безопасная очистка сырых снимков (таблица snapshots) в базах модулей.

По умолчанию — dry-run: показывает, что будет удалено, и ничего не меняет. Для реального
удаления нужен ``--apply``; перед ним по умолчанию создаётся проверенная резервная копия.
Затрагиваются только ``data/modules/*.sqlite3``, и только таблица ``snapshots``.

Примеры:

    python tools/cleanup_snapshots.py                         # dry-run, старше 30 дней
    python tools/cleanup_snapshots.py --older-than-days 7 --apply
    python tools/cleanup_snapshots.py --modules mine,city --all --apply
    python tools/cleanup_snapshots.py --all --apply --vacuum --service-stopped

Подробности и порядок действий на сервере: docs/DEPLOYMENT.md.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.maintenance import (  # noqa: E402
    DEFAULT_BATCH_SIZE,
    DEFAULT_OLDER_THAN_DAYS,
    SnapshotCleanupError,
    SnapshotCleanupOptions,
    cleanup_snapshots,
    format_report,
)


def _default_data_dir() -> Path:
    """DATA_DIR из окружения или .env (читается только этот ключ, секреты не загружаются)."""
    value = os.environ.get("DATA_DIR")
    if not value:
        try:
            from dotenv import dotenv_values

            value = dotenv_values(ROOT / ".env").get("DATA_DIR")
        except ImportError:
            value = None
    path = Path(value or "./data").expanduser()
    return path if path.is_absolute() else (ROOT / path).resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Безопасная очистка сырых снимков (snapshots) в базах модулей. По умолчанию dry-run.",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Каталог данных (по умолчанию DATA_DIR или ./data)")
    parser.add_argument("--modules", default="", help="Идентификаторы модулей через запятую (по умолчанию все базы)")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--older-than-days", type=int, default=DEFAULT_OLDER_THAN_DAYS,
        help=f"Удалять снимки, не обновлявшиеся дольше N дней (по умолчанию {DEFAULT_OLDER_THAN_DAYS})",
    )
    scope.add_argument("--all", action="store_true", help="Удалить все снимки независимо от возраста")
    parser.add_argument(
        "--endpoint", action="append", default=[], metavar="PATH",
        help="Ограничить отбор точным значением endpoint (можно указать несколько раз)",
    )
    parser.add_argument("--apply", action="store_true", help="Выполнить удаление (без флага — только dry-run)")
    parser.add_argument("--backup-dir", type=Path, default=None, help="Каталог резервных копий (по умолчанию <data>/backups/...)")
    parser.add_argument("--no-backup", action="store_true", help="Не делать резервную копию перед удалением")
    parser.add_argument("--vacuum", action="store_true", help="После удаления уплотнить файл (VACUUM); требует --service-stopped")
    parser.add_argument(
        "--service-stopped", action="store_true",
        help="Подтверждение, что сервис multidonate-stats остановлен (нужно для --vacuum)",
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Размер пакета удаления")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.no_backup and args.backup_dir is not None:
        parser.error("--no-backup несовместим с --backup-dir")

    data_dir = (args.data_dir.expanduser() if args.data_dir else _default_data_dir()).resolve()
    backup_dir = None
    if args.apply and not args.no_backup:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_dir = args.backup_dir.expanduser() if args.backup_dir else data_dir / "backups" / f"snapshots-{stamp}"

    options = SnapshotCleanupOptions(
        modules_dir=data_dir / "modules",
        modules=tuple(part.strip().lower() for part in args.modules.split(",") if part.strip()),
        older_than_days=None if args.all else args.older_than_days,
        endpoints=tuple(args.endpoint),
        apply=args.apply,
        backup_dir=backup_dir,
        vacuum=args.vacuum,
        confirm_service_stopped=args.service_stopped,
        batch_size=args.batch_size,
    )
    try:
        report = cleanup_snapshots(options)
    except SnapshotCleanupError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2
    print(format_report(report))
    if not args.apply:
        print("Это dry-run. Для удаления добавьте --apply (перед ним будет создана резервная копия).")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
