#!/usr/bin/env python3
"""Retention: 10 snapshot IDs maximum, six calendar months maximum.

A matching directory and <ID>.tar.gz count as ONE backup. Non-snapshot
entries (including symlinks and temporary archives) are never touched.
Requires the same maintenance lock as migration; the updater holds it.
"""
import argparse
import calendar
import fcntl
import os
import subprocess
import tarfile
import datetime as dt
import json
import re
import shutil
import stat
import sys
from pathlib import Path

IDENT = re.compile(r"^(\d{8})-(\d{6})-(\d+)$")
MONTHS = 6
LIMIT = 10
MIB = 1024 ** 2


def months_ago(today, delta):
    ym = today.year * 12 + today.month - 1 - delta
    year, m0 = divmod(ym, 12)
    month = m0 + 1
    return dt.date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


def candidates(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Invalid backup root: {}".format(root))
    result = {}
    for item in root.iterdir():
        name = item.name
        is_archive = name.endswith(".tar.gz")
        key = name[:-7] if is_archive else name
        match = IDENT.fullmatch(key)
        if not match:
            continue
        try:
            created = dt.datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").date()
        except ValueError:
            continue
        mode = item.lstat().st_mode
        if not (stat.S_ISREG(mode) if is_archive else stat.S_ISDIR(mode)):
            continue
        if not is_archive:
            # Do not treat an unrelated timestamp-like directory as a backup.
            sql = item / "wordpress.sql"
            files = item / "files"
            if (sql.is_symlink() or files.is_symlink() or not sql.is_file()
                    or not files.is_dir() or sql.stat().st_size == 0):
                continue
        row = result.setdefault(key, {"created": created, "directory": None, "archive": None})
        row["archive" if is_archive else "directory"] = item
    return result


def prune(root, dry_run=False, today=None, protect=None):
    today = today or dt.date.today()
    snapshots = candidates(root)
    cutoff = months_ago(today, MONTHS)
    ordered = sorted(snapshots, reverse=True)
    retained = 0
    removed = 0
    for ident in ordered:
        row = snapshots[ident]
        expired = row["created"] < cutoff
        exceed = retained >= LIMIT
        if protect == ident:
            expired = exceed = False
        if expired or exceed:
            for path in (row["archive"], row["directory"]):
                if path is None:
                    continue
                # A timestamp-like name alone is not evidence that an archive
                # is ours. Verify the complete archive before deletion.
                if path.suffixes[-2:] == [".tar", ".gz"]:
                    from importlib.util import module_from_spec, spec_from_file_location
                    spec = spec_from_file_location("tc_wp_backup_verify",
                        Path(__file__).with_name("tc-wp-backup.py"))
                    archiver = module_from_spec(spec)
                    spec.loader.exec_module(archiver)
                    archiver.verify(path)
                print("Backup retention: {} {}".format("would remove" if dry_run else "remove", path))
                if not dry_run:
                    if path.is_symlink():
                        raise ValueError("Refusing to delete symlink: {}".format(path))
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
            removed += 1
        else:
            retained += 1
    return {"retained": retained, "removed": removed, "total_snapshot_ids": len(ordered),
            "cutoff": cutoff.isoformat(), "dry_run": dry_run}


def atomic_report(path, data):
    if not path:
        return
    from importlib.util import module_from_spec, spec_from_file_location
    helper = Path(__file__).with_name("tc-wp-backup.py")
    spec = spec_from_file_location("tc_wp_backup", helper)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.atomic_json(path, data)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report")
    p.add_argument("--protect", help="Snapshot ID which may not be pruned")
    p.add_argument("--lock-file", default="/run/lock/tc-wp-maintenance.lock")
    p.add_argument("--already-locked", action="store_true",
                   help="INTERNAL: calling maintenance process already holds the lock")
    args = p.parse_args(argv)
    lock_fd = None
    try:
        if not args.already_locked:
            lock_fd = os.open(args.lock_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("WordPress maintenance/migration is currently running")
        if args.protect and not IDENT.fullmatch(args.protect):
            raise ValueError("Invalid protected snapshot ID")
        result = prune(args.root, dry_run=args.dry_run, protect=args.protect)
        atomic_report(args.report, result)
        print("Backup retention: retained={} removed={} (max {}, not older than {})".format(
            result["retained"], result["removed"], LIMIT, result["cutoff"]))
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print("ERROR: Backup retention failed: {}".format(exc), file=sys.stderr)
        return 2
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
