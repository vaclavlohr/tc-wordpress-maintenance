#!/usr/bin/env python3
"""Resolve TC PEF's custom WordPress sign-in URL without logging the secret.

Priority:
1. Optional root-only /etc/tc-wp-maintenance/login-url (full HTTPS URL).
2. Active WPS Hide Login plugin: WordPress option whl_page + home URL.

The URL is saved only to a root-private runtime state file for the e-mail
report, never to the public repository, CLI output or maintenance log.
There is intentionally NO /wp-admin or /wp-login.php fallback.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

HOST = "tc.pef.czu.cz"
CONFIG_PATH = Path("/etc/tc-wp-maintenance/login-url")
WP_ROOT = "/var/www/wp"
WP = "/usr/local/bin/wp"
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
FORBIDDEN = {"wp-admin", "wp-login", "wp-login.php"}


def valid_url(value):
    """Allow only an HTTPS URL on our expected site (no credentials/fragment)."""
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(ord(c) < 33 or ord(c) == 127 for c in value):
        return False
    try:
        parts = urlsplit(value)
        return (
            parts.scheme == "https"
            and parts.hostname == HOST
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
            and not parts.fragment
            and (parts.path not in ("", "/") or bool(parts.query))
            and parts.path.rstrip("/") not in ("/wp-admin", "/wp-login.php",
                                               "/wp/wp-login.php")
            and not parts.path.startswith("/wp-admin/")
        )
    except ValueError:
        return False


def wp(*args):
    command = [
        "runuser", "-u", "wpdeploy", "--", WP, "--no-color",
        "--path=" + WP_ROOT, "--skip-plugins", "--skip-themes", *args
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=12, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def wps_hide_login_url():
    # Do not use a stale whl_page option after the plugin was disabled.
    if wp("plugin", "is-active", "wps-hide-login") is None:
        return None
    slug = wp("option", "get", "whl_page")
    if not slug or not SLUG.fullmatch(slug) or slug.casefold() in FORBIDDEN:
        return None
    home = wp("option", "get", "home")
    if not home:
        return None
    try:
        base = urlsplit(home)
        if base.hostname != HOST or base.username or base.password or base.query or base.fragment:
            return None
        if base.scheme not in ("http", "https") or base.port not in (None, 443):
            return None
        # The WPS Hide Login setting is relative to home_url(), not the
        # WordPress installation path /wp.
        base_path = base.path.rstrip("/")
        permalink = wp("option", "get", "permalink_structure")
        if permalink is None:
            return None
        if permalink:
            path = base_path + "/" + quote(slug, safe="-_")
            url = urlunsplit(("https", HOST, path + "/", "", ""))
        else:
            url = urlunsplit(("https", HOST, base_path + "/", quote(slug, safe="-_"), ""))
        return url if valid_url(url) else None
    except ValueError:
        return None


def resolve(config=CONFIG_PATH):
    config = Path(config)
    if config.exists() or config.is_symlink():
        # A bad explicit configuration must fail closed rather than silently
        # choosing a possibly different endpoint.
        if config.is_symlink() or not config.is_file():
            return None
        try:
            info = config.stat()
            if info.st_uid != 0 or info.st_mode & 0o077:
                return None
            url = config.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return None
        return url if valid_url(url) else None
    return wps_hide_login_url()


def save_private(path, url):
    path = Path(path)
    if not path.parent.is_dir() or path.parent.is_symlink():
        raise OSError("Private runtime directory missing")
    descriptor, temporary = tempfile.mkstemp(prefix=".login-url-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(url or "")
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="Root-only runtime file")
    args = parser.parse_args(argv)
    try:
        save_private(args.output, resolve())
    except OSError:
        # Never print the URL (including via exception messages).
        print("WARNING: Could not prepare private admin-login link for email.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
