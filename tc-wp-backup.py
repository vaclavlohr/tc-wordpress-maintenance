#!/usr/bin/env python3
"""Crash-safe GNU tar/gzip snapshots for TC PEF WordPress (AlmaLinux 9).

The live updater retains its directory snapshot until rollback is complete.
Only then may this module archive it. Nothing is deleted without a verified,
complete archive. Standalone restore always extracts into an empty staging area.
"""
import argparse
import datetime as dt
import fcntl
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

IDENT = re.compile(r"^(\d{8})-(\d{6})-(\d+)$")
ARCHIVE_ENDING = ".tar.gz"
TAR_OPTS = ("--acls", "--xattrs", "--xattrs-include=*", "--selinux")
MIB = 1024 * 1024
SHARED_LOCK = "/run/lock/tc-wp-maintenance.lock"


class BackupError(RuntimeError):
    pass


def snapshot_id(name):
    match = IDENT.fullmatch(name)
    if not match:
        raise BackupError("Invalid snapshot ID: {}".format(name))
    try:
        dt.datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
    except ValueError as exc:
        raise BackupError("Invalid snapshot date: {}".format(name)) from exc
    return name


def snapshot_root(root):
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise BackupError("Backup root must be an existing real directory: {}".format(root))
    return root


def source_directory(root, name):
    snapshot_id(name)
    path = root / name
    if path.is_symlink() or not path.is_dir():
        raise BackupError("Snapshot is not a real directory: {}".format(path))
    return path


def archive_file(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not path.name.endswith(ARCHIVE_ENDING):
        raise BackupError("Not a regular .tar.gz archive: {}".format(path))
    snapshot_id(path.name[:-len(ARCHIVE_ENDING)])
    return path


def disk_bytes(path):
    """Actual blocks used, counting hard-linked inodes only once."""
    seen = set()
    total = 0
    stack = [Path(path)]
    while stack:
        item = stack.pop()
        st = item.lstat()
        key = (st.st_dev, st.st_ino)
        if key in seen:
            continue
        seen.add(key)
        total += st.st_blocks * 512
        if stat.S_ISDIR(st.st_mode):
            stack.extend(item.iterdir())
    return total


def source_members(root, ident):
    """Exact set of source member paths, without following any symlinks."""
    directory = source_directory(root, ident)
    found = {ident}
    stack = [(directory, ident)]
    while stack:
        node, prefix = stack.pop()
        for child in node.iterdir():
            path = prefix + "/" + child.name
            found.add(path)
            if stat.S_ISDIR(child.lstat().st_mode):
                stack.append((child, path))
    return found


def run(cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def verify(path, root=None, compare=False):
    """Decompress every byte, validate members and optionally compare original."""
    path = archive_file(path)
    ident = snapshot_id(path.name[:-len(ARCHIVE_ENDING)])
    run(["gzip", "-t", str(path)], stdout=subprocess.DEVNULL)
    names = []
    symlinks = set()
    hardlinks = []
    # tarfile only inspects the archive; GNU tar compares data and metadata below.
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = member.name.rstrip("/")
            if not name or posixpath.normpath(name) != name or name.startswith("/"):
                raise BackupError("Unsafe member path: {}".format(member.name))
            if name != ident and not name.startswith(ident + "/"):
                raise BackupError("Archive contains an unrelated member: {}".format(name))
            if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
                raise BackupError("Unexpected special archive member: {}".format(name))
            names.append(name)
            if member.issym():
                symlinks.add(name)
            if member.islnk():
                hardlinks.append(member.linkname.rstrip("/"))
    if not names or names[0] != ident or len(names) != len(set(names)):
        raise BackupError("Archive has missing root or duplicate paths")
    archive_paths = set(names)
    for name in names:
        parent = posixpath.dirname(name)
        while parent and parent != ".":
            if parent in symlinks:
                raise BackupError("Archive member would traverse a symbolic-link directory: {}".format(name))
            parent = posixpath.dirname(parent)
    for target in hardlinks:
        if target not in archive_paths:
            raise BackupError("Hard link points outside the archive: {}".format(target))
    if compare:
        if root is None:
            raise BackupError("Source root required for a full comparison")
        root = snapshot_root(root)
        if archive_paths != source_members(root, ident):
            missing = len(source_members(root, ident) - archive_paths)
            extra = len(archive_paths - source_members(root, ident))
            raise BackupError("Archive/source member mismatch (missing={}, extra={})".format(missing, extra))
        run(["tar", "--compare", "--gzip", *TAR_OPTS, "--file", str(path),
             "--directory", str(root)], stdout=subprocess.DEVNULL)
    return len(names)


def atomic_json(path, data):
    if not path:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name("." + path.name + ".part." + str(os.getpid()))
    try:
        with part.open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, path)
    finally:
        if part.exists():
            part.unlink()


def archive_snapshot(root, ident, report_path=None, dry_run=False, margin_mib=64):
    root = snapshot_root(root)
    ident = snapshot_id(ident)
    source = root / ident
    final = root / (ident + ARCHIVE_ENDING)
    report = {"snapshot": ident, "status": "not_started", "original_mib": None,
              "archive_mib": None, "saved_mib": None, "saving_percent": None,
              "archive": str(final), "error": None}
    part = root / ("." + ident + ".tar.gz.part." + str(os.getpid()))
    try:
        if final.exists() or final.is_symlink():
            # A final name is never overwritten; a verified final archive is durable.
            verify(final)
            if source.is_dir() and not source.is_symlink():
                # This also handles a crash during directory deletion: the
                # committed archive was fully checked before being named final.
                # No automatic deletion here when the source differs; fail closed.
                verify(final, root, compare=True)
                if not dry_run:
                    shutil.rmtree(source)
            report["status"] = "already_archived"
            report["archive_mib"] = round(final.stat().st_size / MIB, 2)
            return report
        source_directory(root, ident)
        if not (source / "files").is_dir() or not (source / "wordpress.sql").is_file():
            raise BackupError("Incomplete snapshot: files/ or wordpress.sql missing")
        source_bytes = disk_bytes(source)
        report["original_mib"] = round(source_bytes / MIB, 2)
        free = shutil.disk_usage(root).free
        required = source_bytes + margin_mib * MIB
        if free < required:
            raise BackupError("Insufficient free disk space: {:.1f} MiB; require {:.1f} MiB".format(
                free / MIB, required / MIB))
        if dry_run:
            report["status"] = "dry_run"
            return report
        # Exclusive destination; never overwrite another run's temporary file.
        fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        try:
            run(["ionice", "-c", "3", "nice", "-n", "15", "tar", "--create", "--gzip",
                 "--format=posix", "--numeric-owner", *TAR_OPTS,
                 "--file", str(part), "--directory", str(root), ident],
                stdout=subprocess.DEVNULL)
            # Fully verify compressed bytes, entries, file contents and metadata.
            verify_temporary(part, ident, root)
            with part.open("rb") as file:
                os.fsync(file.fileno())
            if final.exists() or final.is_symlink():
                raise BackupError("Final archive appeared during compression; refusing overwrite")
            os.replace(part, final)
            # Flush directory entry before unlinking the original snapshot.
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if part.exists():
                part.unlink()
        # Revalidate the final name (including symlinks/hardlinks and metadata)
        # immediately before deleting the original. A failed check keeps source.
        verify(final, root=root, compare=True)
        report["archive_mib"] = round(final.stat().st_size / MIB, 2)
        report["saved_mib"] = round((source_bytes - disk_bytes(final)) / MIB, 2)
        report["saving_percent"] = round(
            100 * (source_bytes - disk_bytes(final)) / source_bytes, 1
        ) if source_bytes else 0
        # Remove original only after archive verification and durable final rename.
        shutil.rmtree(source)
        report["status"] = "compressed"
        return report
    except BaseException as exc:
        # If final was already committed, the archive is not discarded.
        # An interrupted directory deletion may have left an incomplete source.
        report["status"] = "archived_cleanup_failed" if final.is_file() and not final.is_symlink() else "failed"
        report["error"] = "{}: {}".format(type(exc).__name__, exc)
        raise
    finally:
        atomic_json(report_path, report)


def verify_temporary(path, ident, root):
    """A temporary file has a nonstandard name; verify using a read-only alias."""
    # Do not use another hard link: just allow the expected identity explicitly.
    return verify_as(path, ident, root)


def verify_as(path, ident, root):
    """Verify an unpublished archive with the same checks as a final archive."""
    # The archive is named *.part.*: hold a hard link with a validated archive name
    # only in an isolated temporary directory on the same filesystem.
    # Rather than creating an alias, temporarily adjust the verifier's name
    # check via a private scanner which is independent of the filename.
    path = Path(path)
    run(["gzip", "-t", str(path)], stdout=subprocess.DEVNULL)
    all_names = []
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            name = member.name.rstrip("/")
            if (not name or posixpath.normpath(name) != name or
                    (name != ident and not name.startswith(ident + "/"))):
                raise BackupError("Unexpected or unsafe archive member: {}".format(name))
            if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
                raise BackupError("Unsupported special file: {}".format(name))
            all_names.append(name)
    if len(all_names) != len(set(all_names)) or set(all_names) != source_members(root, ident):
        raise BackupError("Archive does not contain exactly the original file tree")
    # GNU tar compares all regular file contents and recorded POSIX metadata.
    run(["tar", "--compare", "--gzip", *TAR_OPTS, "--file", str(path),
         "--directory", str(root)], stdout=subprocess.DEVNULL)
    return len(all_names)


def storage_stats(root):
    root = snapshot_root(root)
    used = disk_bytes(root)
    vfs = shutil.disk_usage("/")
    return {"total_mib": round(used / MIB, 2),
            "root_used_percent": round(100 * vfs.used / vfs.total, 1) if vfs.total else 0,
            "root_available_gib": round(vfs.free / (1024 ** 3), 2)}


def restore_archive(path, target):
    path = archive_file(path)
    target = Path(target)
    if not target.is_absolute() or target.is_symlink() or target.exists():
        raise BackupError("Restore destination must be a new absolute directory: {}".format(target))
    verify(path)
    if not target.parent.is_dir() or target.parent.is_symlink():
        raise BackupError("Restore parent must exist and must not be a symlink")
    target.mkdir(mode=0o700)
    try:
        run(["tar", "--extract", "--gzip", *TAR_OPTS, "--same-owner",
             "--same-permissions", "--numeric-owner", "--file", str(path),
             "--directory", str(target)])
        ident = snapshot_id(path.name[:-len(ARCHIVE_ENDING)])
        if not (target / ident / "files").is_dir() or not (target / ident / "wordpress.sql").is_file():
            raise BackupError("Restored snapshot is incomplete")
    except BaseException:
        print("WARNING: Partial restore retained for inspection: {}".format(target), file=sys.stderr)
        raise
    print("Restored snapshot to {}".format(target / ident))


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    sp = p.add_subparsers(dest="action", required=True)
    compress = sp.add_parser("compress")
    compress.add_argument("--root", required=True)
    compress.add_argument("--snapshot", required=True)
    compress.add_argument("--report")
    compress.add_argument("--dry-run", action="store_true")
    compress.add_argument("--margin-mib", type=int, default=64)
    compress.add_argument("--already-locked", action="store_true",
                          help="INTERNAL: caller already holds tc-wp-maintenance.lock")
    verify_cmd = sp.add_parser("verify")
    verify_cmd.add_argument("--archive", required=True)
    verify_cmd.add_argument("--root")
    verify_all = sp.add_parser("verify-all")
    verify_all.add_argument("--root", required=True)
    restore = sp.add_parser("restore")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--destination", required=True)
    stats_cmd = sp.add_parser("stats")
    stats_cmd.add_argument("--root", required=True)
    stats_cmd.add_argument("--report")
    a = p.parse_args()
    lock_fd = None
    try:
        # Keep verification and extraction safe from concurrent automatic pruning.
        if a.action in ("compress", "verify", "verify-all", "restore") and not (
                a.action == "compress" and a.already_locked):
            lock_fd = os.open(SHARED_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BackupError("WordPress maintenance/migration is currently running") from exc
        if a.action in ("compress", "restore") and os.geteuid() != 0:
            raise BackupError("Use root for compression/restore to preserve owners, ACLs and SELinux")
        if a.action == "compress":
            result = archive_snapshot(a.root, a.snapshot, a.report, a.dry_run, a.margin_mib)
            print(json.dumps(result, ensure_ascii=False))
        elif a.action == "verify":
            path = archive_file(a.archive)
            number = verify(path, root=a.root, compare=bool(a.root))
            print("Verified {} members in {}".format(number, path))
        elif a.action == "verify-all":
            root = snapshot_root(a.root)
            count = 0
            for path in sorted(root.iterdir()):
                if path.name.endswith(ARCHIVE_ENDING) and not path.is_symlink():
                    if not IDENT.fullmatch(path.name[:-len(ARCHIVE_ENDING)]):
                        continue
                    verify(path)
                    count += 1
                    print("OK {}".format(path.name))
            print("Verified {} archives".format(count))
        elif a.action == "restore":
            restore_archive(a.archive, a.destination)
        elif a.action == "stats":
            result = storage_stats(a.root)
            atomic_json(a.report, result)
            print(json.dumps(result, ensure_ascii=False))
    except (BackupError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print("ERROR: {}".format(exc), file=sys.stderr)
        return 2
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
