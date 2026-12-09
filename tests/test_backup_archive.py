#!/usr/bin/env python3
"""Archive/restore/retention/migration fault-injection regression tests.

These tests use temporary directories only; never touch WordPress production.
"""
import contextlib
import datetime as dt
import fcntl
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SNAP = "20261208-043500-1234"


def load(file, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BackupArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for executable in ("tar", "gzip", "ionice", "nice"):
            if not shutil.which(executable):
                raise unittest.SkipTest("{} is not available".format(executable))
        cls.backup = load("tc-wp-backup.py", "backup_archive_tests")
        cls.retention = load("tc-wp-prune-backups.py", "retention_archive_tests")
        cls.migration = load("tc-wp-migrate-backups.py", "migration_archive_tests")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "backups"
        self.root.mkdir()
        self.snapshot = self.root / SNAP
        (self.snapshot / "files").mkdir(parents=True)
        (self.snapshot / "wordpress.sql").write_bytes(b"CREATE TABLE tc_wp_users;")
        (self.snapshot / "files" / "wp-config.php").write_bytes(b"<?php example content;")
        (self.snapshot / "files" / "unicode-český název.txt").write_text("žluťoučký kůň")
        original = self.snapshot / "files" / "wp-config.php"
        os.link(original, self.snapshot / "files" / "hardlink.php")
        os.symlink("wp-config.php", self.snapshot / "files" / "symlink.php")
        original.chmod(0o640)
        try:
            os.setxattr(original, "user.tc_test", b"stored")
            self.xattr = True
        except (OSError, AttributeError):
            self.xattr = False

    def compress(self, **kwargs):
        return self.backup.archive_snapshot(
            self.root, SNAP, margin_mib=0, **kwargs
        )

    def test_compress_verify_and_restore_links_metadata_and_db(self):
        expected_inodes = os.stat(self.snapshot / "files" / "wp-config.php").st_ino
        data = self.compress()
        self.assertEqual(data["status"], "compressed")
        self.assertFalse(self.snapshot.exists())
        archive = self.root / (SNAP + ".tar.gz")
        self.assertTrue(archive.exists())
        self.assertGreater(self.backup.verify(archive), 3)
        dest = Path(self.temp.name) / "restore"
        self.backup.restore_archive(archive, dest)
        restored = dest / SNAP / "files"
        self.assertEqual((dest / SNAP / "wordpress.sql").read_bytes(),
                         b"CREATE TABLE tc_wp_users;")
        self.assertEqual((restored / "wp-config.php").stat().st_mode & 0o777, 0o640)
        self.assertTrue((restored / "symlink.php").is_symlink())
        self.assertEqual(os.readlink(restored / "symlink.php"), "wp-config.php")
        self.assertEqual(os.stat(restored / "wp-config.php").st_ino,
                         os.stat(restored / "hardlink.php").st_ino)
        self.assertEqual((restored / "unicode-český název.txt").read_text(), "žluťoučký kůň")
        if self.xattr:
            self.assertEqual(os.getxattr(restored / "wp-config.php", "user.tc_test"), b"stored")
        self.assertGreaterEqual(expected_inodes, 0)

    def test_compress_fails_on_low_space_without_removing_source(self):
        du = shutil.disk_usage(self.root)
        fake = du._replace(free=0)
        with mock.patch.object(self.backup.shutil, "disk_usage", return_value=fake):
            with self.assertRaises(self.backup.BackupError):
                self.compress()
        self.assertTrue(self.snapshot.is_dir())
        self.assertFalse((self.root / (SNAP + ".tar.gz")).exists())

    def test_dry_run_never_creates_archive_or_deletes_original(self):
        result = self.compress(dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertTrue(self.snapshot.is_dir())
        self.assertEqual(list(self.root.glob("*.tar.gz")), [])

    def test_interrupted_compression_preserves_original_and_removes_part(self):
        original = self.backup.run
        def fail_tar(cmd, **kwargs):
            if "--create" in cmd:
                raise KeyboardInterrupt("simulated SIGINT")
            return original(cmd, **kwargs)
        with mock.patch.object(self.backup, "run", side_effect=fail_tar):
            with self.assertRaises(KeyboardInterrupt):
                self.compress()
        self.assertTrue(self.snapshot.exists())
        self.assertFalse(list(self.root.glob(".*.part.*")))
        self.assertFalse((self.root / (SNAP + ".tar.gz")).exists())

    def test_corrupted_archive_rejected_before_removing_source(self):
        good_archive = self.root / (SNAP + ".tar.gz")
        good_archive.write_bytes(b"invalid gzip data")
        with self.assertRaises(subprocess.CalledProcessError):
            self.compress()
        self.assertTrue(self.snapshot.is_dir())
        self.assertEqual(good_archive.read_bytes(), b"invalid gzip data")

    def test_incomplete_tar_is_rejected(self):
        self.compress()
        path = self.root / (SNAP + ".tar.gz")
        data = path.read_bytes()
        path.write_bytes(data[:max(1, len(data)//2)])
        with self.assertRaises(subprocess.CalledProcessError):
            self.backup.verify(path)
        destination = Path(self.temp.name) / "partial"
        with self.assertRaises(subprocess.CalledProcessError):
            self.backup.restore_archive(path, destination)
        self.assertFalse(destination.exists())

    def test_mismatch_prevents_unlinking_original(self):
        with mock.patch.object(self.backup, "verify_temporary",
                               side_effect=self.backup.BackupError("forced mismatch")):
            with self.assertRaises(self.backup.BackupError):
                self.compress()
        self.assertTrue(self.snapshot.is_dir())
        self.assertFalse(list(self.root.glob(".*.part.*")))

    def test_final_integrity_failure_preserves_source_even_after_rename(self):
        real_verify = self.backup.verify
        def fail_final(path, *args, **kwargs):
            if kwargs.get("compare"):
                raise self.backup.BackupError("simulated post-rename verification failure")
            return real_verify(path, *args, **kwargs)
        report = Path(self.temp.name) / "report.json"
        with mock.patch.object(self.backup, "verify", side_effect=fail_final):
            with self.assertRaises(self.backup.BackupError):
                self.compress(report_path=report)
        self.assertTrue(self.snapshot.is_dir())
        self.assertTrue((self.root / (SNAP + ".tar.gz")).is_file())
        self.assertEqual(json.loads(report.read_text())["status"], "archived_cleanup_failed")

    def test_unrelated_or_incomplete_archive_never_replaces_original(self):
        archive = self.root / (SNAP + ".tar.gz")
        subprocess.run(["tar", "-czf", str(archive), "-C", str(self.root),
                        SNAP + "/wordpress.sql"], check=True)
        with self.assertRaises(self.backup.BackupError):
            self.compress()
        self.assertTrue(self.snapshot.is_dir())
        self.assertTrue(archive.is_file())

    def test_email_includes_backup_metrics_and_warnings(self):
        mod = load("tc-wp-mail-report.py", "backup_mail_metrics")
        state = Path(self.temp.name) / "email-state"
        state.mkdir()
        (state / "backup-report.json").write_text(json.dumps({
            "status": "compressed", "original_mib": 440, "archive_mib": 100,
            "saved_mib": 340, "saving_percent": 77.3
        }))
        (state / "retention-report.json").write_text(json.dumps({
            "retained": 10, "removed": 2
        }))
        (state / "storage-report.json").write_text(json.dumps({
            "total_mib": 1030, "root_used_percent": 62,
            "root_available_gib": 18.5
        }))
        rich, plain = mod.backup_report(state)
        for expected in ("440 MiB", "100 MiB", "340 MiB", "77.3 %", "1030 MiB",
                         "62 %", "18.5 GiB", "Uchovávané zálohy", "Odstraněné zálohy"):
            self.assertIn(expected, rich)
            self.assertIn(expected, plain)
        (state / "backup-warnings.log").write_text("Simulated compression warning\n")
        rich, plain = mod.backup_report(state)
        self.assertIn("Simulated compression warning", rich)
        self.assertIn("Simulated compression warning", plain)

    def test_double_run_is_idempotent(self):
        self.compress()
        result = self.compress()
        self.assertEqual(result["status"], "already_archived")
        self.assertEqual(len(list(self.root.glob("*.tar.gz"))), 1)

    def test_restore_refuses_existing_destination(self):
        self.compress()
        archive = self.root / (SNAP + ".tar.gz")
        target = Path(self.temp.name) / "occupied"
        target.mkdir()
        (target / "do-not-touch").write_text("safe")
        with self.assertRaises(self.backup.BackupError):
            self.backup.restore_archive(archive, target)
        self.assertEqual((target / "do-not-touch").read_text(), "safe")

    def test_report_contains_sizes_and_savings(self):
        report = Path(self.temp.name) / "compression.json"
        result = self.compress(report_path=report)
        data = json.loads(report.read_text())
        self.assertEqual(data["status"], "compressed")
        self.assertIsInstance(data["original_mib"], float)
        self.assertIsInstance(data["archive_mib"], float)
        self.assertIn("saved_mib", result)

    def test_retention_deduplicates_directory_and_archive(self):
        (self.root / (SNAP + ".tar.gz")).write_bytes(b"temporary example")
        for i in range(10):
            item = self.root / "20261207-040000-{}".format(1000+i)
            (item / "files").mkdir(parents=True)
            (item / "wordpress.sql").write_text("SELECT 1;")
        (self.root / "unrelated.txt").write_text("keep")
        (self.root / "20261206-040000-1900").symlink_to(self.snapshot, target_is_directory=True)
        (self.root / ".20261209-001122-1.tar.gz.part.444").write_bytes(b"keep")
        result = self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        self.assertEqual(result["retained"], 10)
        self.assertEqual(result["removed"], 1)
        self.assertTrue((self.root / (SNAP + ".tar.gz")).exists())
        self.assertTrue(self.snapshot.is_dir())
        self.assertTrue((self.root / "unrelated.txt").exists())
        self.assertTrue((self.root / "20261206-040000-1900").is_symlink())
        self.assertTrue((self.root / ".20261209-001122-1.tar.gz.part.444").exists())

    def test_retention_removes_old_snapshot_formats(self):
        old = "20260101-040000-800"
        (self.root / old / "files").mkdir(parents=True)
        (self.root / old / "wordpress.sql").write_text("SELECT 1;")
        subprocess.run(["tar", "-czf", str(self.root / (old + ".tar.gz")),
                        "-C", str(self.root), old], check=True)
        result = self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        self.assertEqual(result["removed"], 1)
        self.assertFalse((self.root / old).exists())
        self.assertFalse((self.root / (old + ".tar.gz")).exists())
        self.assertTrue(self.snapshot.exists())

    def test_retention_dry_run_and_repeated_run(self):
        old = self.root / "20250101-040000-321"
        (old / "files").mkdir(parents=True)
        (old / "wordpress.sql").write_text("SELECT 1;")
        result = self.retention.prune(self.root, dry_run=True, today=dt.date(2026, 12, 9))
        self.assertEqual(result["removed"], 1)
        self.assertTrue(old.exists())
        self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        second = self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        self.assertEqual(second["removed"], 0)

    def test_retention_ignores_unrelated_timestamp_like_directory(self):
        innocent = self.root / "20250101-040000-999"
        innocent.mkdir()
        (innocent / "notes.txt").write_text("do not delete")
        result = self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        self.assertEqual(result["removed"], 0)
        self.assertEqual((innocent / "notes.txt").read_text(), "do not delete")

    def test_retention_does_not_remove_corrupt_expired_archive(self):
        damaged = self.root / "20250101-040000-999.tar.gz"
        damaged.write_bytes(b"not-a-gzip")
        with self.assertRaises(subprocess.CalledProcessError):
            self.retention.prune(self.root, today=dt.date(2026, 12, 9))
        self.assertTrue(damaged.is_file())

    def test_migration_sequential_repeat_and_dry_run(self):
        dry_result = self.migration.migrate(self.root, dry_run=True, margin_mib=0,
                                             archiver=self.backup)
        self.assertEqual(dry_result, 0)
        self.assertTrue(self.snapshot.is_dir())
        self.assertEqual(self.migration.migrate(self.root, margin_mib=0,
                                                archiver=self.backup), 0)
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(self.migration.migrate(self.root, margin_mib=0,
                                                archiver=self.backup), 0)
        self.assertEqual(len(list(self.root.glob("*.tar.gz"))), 1)

    def test_migration_lock_prevents_concurrent_maintenance(self):
        lock = Path(self.temp.name) / "updater.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with mock.patch.object(sys, "argv", ["migrate", "--root", str(self.root),
                                                 "--lock-file", str(lock)]), \
                 mock.patch.object(self.migration.os, "geteuid", return_value=0):
                self.assertEqual(self.migration.main(), 3)
        finally:
            os.close(fd)

    def test_shell_compresses_in_finish_after_rollback(self):
        shell = (ROOT / "tc-wp-maintenance").read_text(encoding="utf-8")
        self.assertGreater(shell.index('python3 "$BACKUP_TOOL" compress'),
                           shell.index('rollback()'))
        self.assertIn('if (( rc != 0 && MUTATING == 1 )); then', shell)
        self.assertIn('BACKUP_WARNING=1', shell)
        self.assertIn('--report "$STATE_DIR/storage-report.json"', shell)


if __name__ == "__main__":
    unittest.main()
