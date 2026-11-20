from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import re
import sqlite3
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from app.core import maintenance
from app.core.database import ModuleDatabase
from app.core.maintenance import (
    CleanupReport,
    SnapshotCleanupError,
    SnapshotCleanupOptions,
    cleanup_snapshots,
    cutoff_timestamp,
    discover_databases,
    format_report,
    validate_options,
)
from app.core.utils import utc_now

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)
SECRET_MARKER = "PAYLOAD-MARKER-MUST-NOT-LEAK"


def iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat(timespec="milliseconds")


def make_database(path: Path, rows: list[tuple[str, float]], *, padding: int = 0) -> None:
    """Create a module database with the real base schema and (endpoint, age in days) snapshots."""

    async def create() -> None:
        db = ModuleDatabase(path.stem, path.parent)
        await db.open()
        for index, (endpoint, age) in enumerate(rows):
            await db.save_snapshot(endpoint, {"n": index, "pad": "x" * padding, "note": SECRET_MARKER})
            db.db.execute(
                "UPDATE snapshots SET first_seen_at=?, last_seen_at=? WHERE payload_hash=("
                "SELECT payload_hash FROM snapshots ORDER BY id DESC LIMIT 1)",
                (iso(age), iso(age)),
            )
        db.db.execute("CREATE TABLE normalized_facts (id INTEGER PRIMARY KEY, value TEXT)")
        db.db.execute("INSERT INTO normalized_facts(value) VALUES ('keep-me')")
        db.db.execute("CREATE TABLE IF NOT EXISTS demo_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.db.execute("INSERT INTO demo_meta VALUES ('marker', '1')")
        db.db.execute(
            "INSERT INTO events(event_type, event_key, received_at, payload_hash, payload_json) "
            "VALUES ('e', 'k', ?, 'h', '{}')",
            (iso(100),),
        )
        db.db.commit()
        await db.close()

    asyncio.run(create())


def query(path: Path, sql: str, params: tuple = ()) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return [tuple(row) for row in connection.execute(sql, params).fetchall()]
    finally:
        connection.close()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SnapshotCleanupTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "data"
        self.modules = self.data / "modules"
        self.modules.mkdir(parents=True)
        self.backups = Path(self.temp.name) / "backups"

    def options(self, **overrides) -> SnapshotCleanupOptions:
        values = {"modules_dir": self.modules, "backup_dir": self.backups, "batch_pause_seconds": 0.0}
        values.update(overrides)
        return SnapshotCleanupOptions(**values)

    def run_cleanup(self, **overrides) -> CleanupReport:
        return cleanup_snapshots(self.options(**overrides), now=NOW, sleep=lambda _seconds: None)


class DryRunTests(SnapshotCleanupTestCase):
    def test_dry_run_reports_but_never_writes(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90), ("/api/a", 40), ("/api/b", 5)])
        before = digest(path)

        report = self.run_cleanup(apply=False)

        item = report.databases[0]
        self.assertEqual(item.status, "dry-run")
        self.assertEqual((item.total_rows, item.matched_rows, item.remaining_rows), (3, 2, 1))
        self.assertEqual(item.matched_by_endpoint, {"/api/a": 2})
        self.assertGreater(item.matched_payload_bytes, 0)
        self.assertEqual(item.deleted_rows, 0)
        self.assertEqual(digest(path), before, "dry-run must not modify the database file")
        self.assertFalse(self.backups.exists(), "dry-run must not create backups")
        self.assertTrue(report.ok)

    def test_report_never_contains_snapshot_payload(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        report = self.run_cleanup(apply=True, older_than_days=None)
        self.assertNotIn(SECRET_MARKER, format_report(report))
        broken = self.modules / "broken.sqlite3"
        broken.write_bytes(SECRET_MARKER.encode() * 50)
        report = self.run_cleanup(apply=False)
        self.assertNotIn(SECRET_MARKER, format_report(report))


class ApplyTests(SnapshotCleanupTestCase):
    def test_deletes_only_expired_snapshots_and_keeps_everything_else(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90), ("/api/a", 31), ("/api/b", 29), ("/api/b", 1)])

        report = self.run_cleanup(apply=True)

        item = report.databases[0]
        self.assertEqual(item.status, "cleaned")
        self.assertEqual((item.matched_rows, item.deleted_rows, item.remaining_rows), (2, 2, 2))
        ages = query(path, "SELECT last_seen_at FROM snapshots ORDER BY id")
        self.assertEqual([row[0] for row in ages], [iso(29), iso(1)])
        # Non-snapshot data is never touched.
        self.assertEqual(query(path, "SELECT value FROM normalized_facts"), [("keep-me",)])
        self.assertEqual(query(path, "SELECT value FROM demo_meta WHERE key='marker'"), [("1",)])
        self.assertEqual(query(path, "SELECT COUNT(*) FROM events"), [(1,)])
        self.assertEqual(query(path, "PRAGMA quick_check"), [("ok",)])

    def test_all_mode_removes_every_snapshot(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90), ("/api/b", 0.01)])
        report = self.run_cleanup(apply=True, older_than_days=None)
        self.assertEqual(report.deleted_rows, 2)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(0,)])
        self.assertEqual(query(path, "SELECT COUNT(*) FROM normalized_facts"), [(1,)])

    def test_endpoint_filter_is_exact_and_parameterized(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90), ("/api/ab", 90), ("/api/b", 90)])
        report = self.run_cleanup(apply=True, older_than_days=None, endpoints=("/api/a",))
        self.assertEqual(report.deleted_rows, 1)
        remaining = {row[0] for row in query(path, "SELECT endpoint FROM snapshots")}
        self.assertEqual(remaining, {"/api/ab", "/api/b"})
        # SQL metacharacters in the filter are plain values.
        report = self.run_cleanup(apply=True, older_than_days=None, endpoints=("x' OR '1'='1",))
        self.assertEqual(report.deleted_rows, 0)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(2,)])

    def test_nothing_to_delete_is_a_noop_without_backup(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 1)])
        report = self.run_cleanup(apply=True)
        self.assertEqual(report.databases[0].status, "skipped")
        self.assertFalse(self.backups.exists())
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])

    def test_module_filter_limits_the_scope(self):
        make_database(self.modules / "one.sqlite3", [("/api/a", 90)])
        make_database(self.modules / "two.sqlite3", [("/api/a", 90)])
        report = self.run_cleanup(apply=True, modules=("two",))
        self.assertEqual([item.module_id for item in report.databases], ["two"])
        self.assertEqual(query(self.modules / "one.sqlite3", "SELECT COUNT(*) FROM snapshots"), [(1,)])
        self.assertEqual(query(self.modules / "two.sqlite3", "SELECT COUNT(*) FROM snapshots"), [(0,)])

    def test_core_database_outside_modules_is_never_touched(self):
        core = self.data / "core.sqlite3"
        connection = sqlite3.connect(core)
        connection.execute("CREATE TABLE snapshots (id INTEGER PRIMARY KEY, endpoint TEXT, last_seen_at TEXT)")
        connection.execute("INSERT INTO snapshots VALUES (1, '/x', '2000-01-01T00:00:00.000+00:00')")
        connection.commit()
        connection.close()
        before = digest(core)
        make_database(self.modules / "demo.sqlite3", [("/api/a", 90)])
        self.run_cleanup(apply=True, older_than_days=None)
        self.assertEqual(digest(core), before)

    def test_result_is_compatible_with_the_running_module_database(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        self.run_cleanup(apply=True, older_than_days=None)

        async def save_again() -> int:
            db = ModuleDatabase("demo", self.modules)
            await db.open()
            await db.save_snapshot("/api/a", {"n": 0, "pad": "", "note": SECRET_MARKER})
            count = (await db.counts())["snapshots"]
            await db.close()
            return count

        self.assertEqual(asyncio.run(save_again()), 1)


class BackupTests(SnapshotCleanupTestCase):
    def test_backup_is_verified_private_and_contains_removed_rows(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90), ("/api/a", 80), ("/api/b", 1)])

        report = self.run_cleanup(apply=True)

        backup = report.databases[0].backup_path
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.backups.stat().st_mode), 0o700)
        self.assertEqual(query(backup, "SELECT COUNT(*) FROM snapshots"), [(3,)])
        self.assertEqual(query(backup, "PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])

    def test_existing_backup_is_never_overwritten(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        self.backups.mkdir()
        existing = self.backups / "demo-20261120T120000Z.sqlite3"
        existing.write_bytes(b"precious")

        report = self.run_cleanup(apply=True)

        self.assertEqual(report.databases[0].status, "error")
        self.assertEqual(existing.read_bytes(), b"precious")
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)], "no deletion without a backup")

    def test_failed_backup_verification_aborts_before_any_deletion(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        with mock.patch.object(maintenance, "_full_check", return_value=False):
            report = self.run_cleanup(apply=True)
        item = report.databases[0]
        self.assertEqual(item.status, "error")
        self.assertIn("копия", item.message)
        self.assertEqual(list(self.backups.glob("*.sqlite3")), [], "unverified backup must be removed")
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])

    def test_no_backup_dir_means_no_backup(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        report = self.run_cleanup(apply=True, backup_dir=None)
        self.assertIsNone(report.databases[0].backup_path)
        self.assertEqual(report.deleted_rows, 1)

    def test_not_enough_free_space_aborts_before_any_write(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        with mock.patch.object(maintenance, "_free_bytes", return_value=0):
            report = self.run_cleanup(apply=True)
        self.assertEqual(report.databases[0].status, "error")
        self.assertIn("свободного места", report.databases[0].message)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])
        self.assertEqual(list(self.backups.glob("*.sqlite3")), [])


class ConcurrencyAndBatchTests(SnapshotCleanupTestCase):
    def test_deletes_in_batches_and_pauses_between_them(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)] * 1 + [(f"/api/{i}", 90) for i in range(6)])
        pauses: list[float] = []
        report = cleanup_snapshots(
            self.options(apply=True, older_than_days=None, batch_size=3, batch_pause_seconds=0.5),
            now=NOW,
            sleep=pauses.append,
        )
        self.assertEqual(report.deleted_rows, 7)
        self.assertEqual(pauses, [0.5, 0.5], "7 rows in batches of 3 -> pauses after two full batches")
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(0,)])

    def test_rows_written_by_the_collector_during_cleanup_are_kept(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [(f"/api/{i}", 90) for i in range(4)])
        inserted: list[int] = []

        def collector_writes(_seconds: float) -> None:
            if inserted:
                return
            connection = sqlite3.connect(path, timeout=30)
            connection.execute(
                "INSERT INTO snapshots(endpoint, first_seen_at, last_seen_at, payload_hash, payload_json) "
                "VALUES ('/api/new', ?, ?, 'fresh', '{}')",
                (utc_now(), utc_now()),
            )
            connection.commit()
            connection.close()
            inserted.append(1)

        report = cleanup_snapshots(
            self.options(apply=True, older_than_days=None, batch_size=2, batch_pause_seconds=0.1),
            now=NOW,
            sleep=collector_writes,
        )
        self.assertTrue(report.ok, report.databases[0].message)
        self.assertEqual(report.deleted_rows, 4)
        self.assertEqual(query(path, "SELECT endpoint FROM snapshots"), [("/api/new",)])

    def test_row_refreshed_during_cleanup_is_not_deleted(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/keep", 90), ("/api/gone-1", 90), ("/api/gone-2", 90), ("/api/gone-3", 90)])
        refreshed: list[int] = []

        def collector_refreshes(_seconds: float) -> None:
            if refreshed:
                return
            connection = sqlite3.connect(path, timeout=30)
            connection.execute(
                "UPDATE snapshots SET last_seen_at=?, seen_count=seen_count+1 WHERE endpoint='/api/gone-3'",
                (utc_now(),),
            )
            connection.commit()
            connection.close()
            refreshed.append(1)

        report = cleanup_snapshots(
            self.options(apply=True, batch_size=2, batch_pause_seconds=0.1), now=NOW, sleep=collector_refreshes
        )
        self.assertTrue(report.ok, report.databases[0].message)
        self.assertEqual(query(path, "SELECT endpoint FROM snapshots"), [("/api/gone-3",)])

    def test_failure_in_the_middle_rolls_back_the_current_batch_only(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [(f"/api/{i}", 90) for i in range(4)])

        def blocker(_seconds: float) -> None:
            raise sqlite3.OperationalError("database is locked")

        report = cleanup_snapshots(
            self.options(apply=True, older_than_days=None, batch_size=2, batch_pause_seconds=0.1),
            now=NOW,
            sleep=blocker,
        )
        item = report.databases[0]
        self.assertEqual(item.status, "error")
        self.assertIn("SQLite", item.message)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(2,)], "the committed batch stays, the rest is intact")
        self.assertEqual(query(path, "PRAGMA quick_check"), [("ok",)])


class VacuumTests(SnapshotCleanupTestCase):
    def test_vacuum_shrinks_the_file(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [(f"/api/{i}", 90) for i in range(60)], padding=20_000)

        report = self.run_cleanup(apply=True, older_than_days=None, vacuum=True, confirm_service_stopped=True)

        item = report.databases[0]
        self.assertEqual(item.status, "cleaned", item.message)
        self.assertTrue(item.vacuumed)
        self.assertLess(item.bytes_after, item.bytes_before // 2)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM normalized_facts"), [(1,)])

    def test_without_vacuum_the_file_is_not_compacted(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [(f"/api/{i}", 90) for i in range(60)], padding=20_000)
        report = self.run_cleanup(apply=True, older_than_days=None)
        self.assertFalse(report.databases[0].vacuumed)
        self.assertIn("не уменьшается без VACUUM", format_report(report))

    def test_vacuum_needs_free_space(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        with mock.patch.object(maintenance, "_free_bytes", side_effect=[10**12, 0]):
            report = self.run_cleanup(
                apply=True, older_than_days=None, vacuum=True, confirm_service_stopped=True
            )
        self.assertEqual(report.databases[0].status, "error")
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])


class SchemaAndErrorTests(SnapshotCleanupTestCase):
    def test_database_without_snapshots_table_is_skipped(self):
        path = self.modules / "plain.sqlite3"
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE other (id INTEGER)")
        connection.commit()
        connection.close()
        report = self.run_cleanup(apply=True)
        self.assertEqual(report.databases[0].status, "skipped")
        self.assertTrue(report.ok)

    def test_unexpected_snapshots_schema_is_refused(self):
        path = self.modules / "odd.sqlite3"
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE snapshots (id INTEGER PRIMARY KEY, payload TEXT)")
        connection.execute("INSERT INTO snapshots(payload) VALUES ('x')")
        connection.commit()
        connection.close()
        report = self.run_cleanup(apply=True, older_than_days=None)
        self.assertEqual(report.databases[0].status, "error")
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(1,)])

    def test_corrupt_database_is_reported_and_other_databases_still_processed(self):
        (self.modules / "aaa.sqlite3").write_bytes(b"this is not a sqlite database" * 100)
        make_database(self.modules / "zzz.sqlite3", [("/api/a", 90)])

        report = self.run_cleanup(apply=True)

        statuses = {item.module_id: item.status for item in report.databases}
        self.assertEqual(statuses, {"aaa": "error", "zzz": "cleaned"})
        self.assertFalse(report.ok)
        self.assertEqual(query(self.modules / "zzz.sqlite3", "SELECT COUNT(*) FROM snapshots"), [(0,)])

    def test_missing_file_is_not_created(self):
        target = self.modules / "ghost.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            maintenance._connect(target, writable=True)
        self.assertFalse(target.exists())


class DiscoveryAndValidationTests(SnapshotCleanupTestCase):
    def test_discovery_ignores_symlinks_sidecars_and_odd_names(self):
        make_database(self.modules / "demo.sqlite3", [("/api/a", 1)])
        (self.modules / "demo.sqlite3-wal").write_bytes(b"")
        (self.modules / "Bad-Name.sqlite3").write_bytes(b"")
        outside = Path(self.temp.name) / "outside.sqlite3"
        outside.write_bytes(b"")
        (self.modules / "linked.sqlite3").symlink_to(outside)
        (self.modules / "notes.txt").write_text("x")
        self.assertEqual([name for name, _path in discover_databases(self.modules)], ["demo"])

    def test_unknown_requested_module_is_an_error(self):
        make_database(self.modules / "demo.sqlite3", [("/api/a", 1)])
        with self.assertRaises(SnapshotCleanupError):
            discover_databases(self.modules, ["nope"])

    def test_missing_modules_directory_is_an_error(self):
        with self.assertRaises(SnapshotCleanupError):
            discover_databases(self.data / "absent")

    def test_option_validation(self):
        base = self.options()
        invalid = [
            {"older_than_days": 0},
            {"older_than_days": -5},
            {"batch_size": 0},
            {"batch_size": maintenance.MAX_BATCH_SIZE + 1},
            {"batch_pause_seconds": -1},
            {"modules": ("../core",)},
            {"modules": ("Demo",)},
            {"endpoints": ("",)},
            {"endpoints": ("a\nb",)},
            {"vacuum": True},  # not applied
            {"vacuum": True, "apply": True},  # service not confirmed stopped
        ]
        for override in invalid:
            with self.subTest(override=override), self.assertRaises(SnapshotCleanupError):
                validate_options(SnapshotCleanupOptions(**{**base.__dict__, **override}))
        validate_options(self.options(apply=True, vacuum=True, confirm_service_stopped=True))

    def test_cutoff_matches_the_format_used_by_the_collector(self):
        cutoff = cutoff_timestamp(30, NOW)
        self.assertEqual(cutoff, "2026-10-21T12:00:00.000+00:00")
        self.assertRegex(utc_now(), re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00$"))
        self.assertRegex(cutoff, re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00$"))
        with self.assertRaises(SnapshotCleanupError):
            cutoff_timestamp(1, datetime(2026, 1, 1))

    def test_selection_matches_the_built_in_daily_prune(self):
        """The CLI and ModuleDatabase.prune_snapshots must agree on what "expired" means."""
        path = self.modules / "demo.sqlite3"
        # Ages are relative to the real clock here because prune_snapshots uses it.
        real_now = datetime.now(timezone.utc)

        async def build_and_prune() -> int:
            db = ModuleDatabase("demo", self.modules)
            await db.open()
            for index, age in enumerate((90, 31, 29, 1)):
                stamp = (real_now - timedelta(days=age)).isoformat(timespec="milliseconds")
                await db.save_snapshot(f"/api/{index}", {"i": index})
                db.db.execute("UPDATE snapshots SET last_seen_at=? WHERE endpoint=?", (stamp, f"/api/{index}"))
            db.db.commit()
            removed = await db.prune_snapshots(30)
            await db.close()
            return removed

        pruned = asyncio.run(build_and_prune())
        # Re-create the same state for the CLI path.
        path.unlink()
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

        async def build_only() -> None:
            db = ModuleDatabase("demo", self.modules)
            await db.open()
            for index, age in enumerate((90, 31, 29, 1)):
                stamp = (real_now - timedelta(days=age)).isoformat(timespec="milliseconds")
                await db.save_snapshot(f"/api/{index}", {"i": index})
                db.db.execute("UPDATE snapshots SET last_seen_at=? WHERE endpoint=?", (stamp, f"/api/{index}"))
            db.db.commit()
            await db.close()

        asyncio.run(build_only())
        report = cleanup_snapshots(self.options(apply=False), now=real_now)
        self.assertEqual(report.databases[0].matched_rows, pruned)


def load_cli():
    spec = importlib.util.spec_from_file_location("cleanup_snapshots_cli", ROOT / "tools" / "cleanup_snapshots.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CommandLineTests(SnapshotCleanupTestCase):
    def setUp(self):
        super().setUp()
        self.cli = load_cli()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli.main(["--data-dir", str(self.data), *args])
        return code, out.getvalue(), err.getvalue()

    def test_default_run_is_a_dry_run(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        before = digest(path)
        code, out, _err = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("DRY-RUN", out)
        self.assertIn("--apply", out)
        self.assertEqual(digest(path), before)
        self.assertFalse((self.data / "backups").exists())

    def test_apply_creates_a_backup_in_the_default_location(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        code, out, _err = self.run_cli("--apply")
        self.assertEqual(code, 0, out)
        backups = list((self.data / "backups").glob("snapshots-*/demo-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(0,)])

    def test_no_backup_flag_skips_the_copy(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 90)])
        code, _out, _err = self.run_cli("--apply", "--no-backup")
        self.assertEqual(code, 0)
        self.assertFalse((self.data / "backups").exists())

    def test_vacuum_requires_service_confirmation(self):
        make_database(self.modules / "demo.sqlite3", [("/api/a", 90)])
        code, _out, err = self.run_cli("--apply", "--vacuum")
        self.assertEqual(code, 2)
        self.assertIn("сервис", err)
        code, _out, _err = self.run_cli("--apply", "--vacuum", "--service-stopped")
        self.assertEqual(code, 0)

    def test_unknown_module_and_bad_arguments_exit_with_usage_error(self):
        make_database(self.modules / "demo.sqlite3", [("/api/a", 90)])
        code, _out, err = self.run_cli("--modules", "ghost")
        self.assertEqual(code, 2)
        self.assertIn("ghost", err)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.run_cli("--all", "--older-than-days", "5")
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.run_cli("--apply", "--no-backup", "--backup-dir", str(self.backups))

    def test_exit_code_is_nonzero_when_a_database_fails(self):
        (self.modules / "bad.sqlite3").write_bytes(b"garbage" * 100)
        code, out, _err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("ЕСТЬ ОШИБКИ", out)

    def test_all_flag_removes_recent_snapshots_too(self):
        path = self.modules / "demo.sqlite3"
        make_database(path, [("/api/a", 0.01)])
        code, _out, _err = self.run_cli("--apply", "--all", "--no-backup")
        self.assertEqual(code, 0)
        self.assertEqual(query(path, "SELECT COUNT(*) FROM snapshots"), [(0,)])


if __name__ == "__main__":
    unittest.main()
