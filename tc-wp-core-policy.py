#!/usr/bin/env python3
"""Choose a supported stable WordPress core release offered by WP-CLI.

Never infer a version from a webpage or install prerelease/nightly packages.
The caller already holds tc-wp-maintenance.lock and owns the rollback snapshot.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

STABLE = re.compile(r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?$")


def version_tuple(version):
    if not isinstance(version, str) or not STABLE.fullmatch(version):
        raise ValueError("Invalid stable WordPress version: {!r}".format(version))
    components = tuple(int(part) for part in version.split("."))
    return components + (0,) * (3 - len(components))


def branch(version):
    version_tuple(version)
    return ".".join(version.split(".")[:2])


def choose_target(current, available):
    """Choose newest stable, strictly newer core release from the official API."""
    installed = version_tuple(current)
    if not isinstance(available, list):
        raise ValueError("Expected WP-CLI core check-update JSON array")
    candidates = []
    for item in available:
        if not isinstance(item, dict):
            continue
        version = item.get("version")
        if not isinstance(version, str) or not STABLE.fullmatch(version):
            # Reject RC, beta, nightly and other pre-release strings.
            continue
        if item.get("update_type") not in ("major", "minor"):
            continue
        package_url = item.get("package_url", "")
        if not isinstance(package_url, str):
            continue
        url = urlparse(package_url)
        if url.scheme != "https" or url.hostname != "downloads.wordpress.org":
            # Never trust a third-party package URL in automatic production runs.
            continue
        if version_tuple(version) > installed:
            candidates.append(version)
    return max(candidates, key=version_tuple) if candidates else ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", required=True)
    parser.add_argument("--updates-json", required=True)
    args = parser.parse_args(argv)
    try:
        # Validate even when there are no candidates. Fail closed on bad WP state.
        version_tuple(args.installed)
        rows = json.loads(Path(args.updates_json).read_text(encoding="utf-8"))
        print(choose_target(args.installed, rows))
    except (ValueError, OSError) as exc:
        print("ERROR: WordPress release selection failed: {}".format(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
