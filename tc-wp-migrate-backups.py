#!/usr/bin/env python3
"""Migrate legacy TC WordPress directory backups sequentially to .tar.gz.

Use --dry-run before real migration. Holds the updater's identical flock for
the entire migration. Never deletes an unverified source snapshot.
"""
import argparse
import fcntl
import importlib.util
import os
import sys
from pathlib import Path

ROOT = "/var/backups/tc-wordpress/maintenance"
LOCK = "/run/lock/tc-wp-maintenance.lock"


def load_archiver():
    spec = importlib.util.spec_from_file_location(
        "tc_wp_backup", Path(__file__).with_name("tc-wp-backup.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migrate(root, dry_run=False, margin_mib=64, archiver=None):
    archiver = archiver or load_archiver()
    root = archiver.snapshot_root(root)
    candidates = []
    for path in root.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            archiver.snapshot_id(path.name)
        except archiver.BackupError:
            continue
        candidates.append(path.name)
    successes = 0
    failed = 0
    for ident in sorted(candidates):
        print("{} snapshot {}".format("Checking" if dry_run else "Compressing", ident), flush=True)
        try:
            result = archiver.archive_snapshot(root, ident, dry_run=dry_run, margin_mib=margin_mib)
            print("{}: {}".format(ident, result["status"]), flush=True)
            successes += 1
        except (archiver.BackupError, OSError, Exception) as exc:
            failed += 1
            print("ERROR: {}: {}; original snapshot retained if complete.".format(ident, exc),
                  file=sys.stderr, flush=True)
            # Do not silently skip failed snapshots; investigate before continuing.
            break
    print("Migration: {} processed, {} failed (dry_run={})".format(successes, failed, dry_run))
    return 2 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--margin-mib", type=int, default=64)
    parser.add_argument("--lock-file", default=LOCK)
    args = parser.parse_args()
    if os.geteuid() != 0:
        print("ERROR: Run as root to preserve ACLs, ownership and SELinux.", file=sys.stderr)
        return 2
    if args.margin_mib < 0:
        print("ERROR: --margin-mib may not be negative.", file=sys.stderr)
        return 2
    fd = os.open(args.lock_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ERROR: WordPress maintenance/migration is already running.", file=sys.stderr)
            return 3
        return migrate(args.root, args.dry_run, args.margin_mib)
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
