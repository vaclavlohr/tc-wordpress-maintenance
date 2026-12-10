#!/usr/bin/env python3
"""Regression tests for automatic WordPress stable/major core updates."""
import importlib.util
import json
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest import mock
import sys

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = "https://downloads.wordpress.org/release/wordpress-{}.zip"


def load(file, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def release(version, kind="major", url=None):
    return {"version": version, "update_type": kind,
            "package_url": url if url is not None else OFFICIAL.format(version)}


class CoreUpgradeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = load("tc-wp-core-policy.py", "wordpress_core_policy")

    def test_selects_7_2_from_7_1_5(self):
        rows = [release("7.1.6", "minor"), release("7.2", "major")]
        self.assertEqual(self.policy.choose_target("7.1.5", rows), "7.2")

    def test_picks_newest_stable_across_future_series(self):
        rows = [release("7.2.1", "minor"), release("7.3", "major"),
                release("7.2", "major")]
        self.assertEqual(self.policy.choose_target("7.2", rows), "7.3")

    def test_minor_updates_remain_supported(self):
        rows = [release("7.1.6", "minor")]
        self.assertEqual(self.policy.choose_target("7.1.5", rows), "7.1.6")
        self.assertEqual(self.policy.branch("7.1.5"), "7.1")
        self.assertEqual(self.policy.branch("7.1.6"), "7.1")

    def test_does_not_downgrade_or_reinstall(self):
        rows = [release("7.1.99", "minor"), release("7.2", "major")]
        self.assertEqual(self.policy.choose_target("7.2", rows), "")
        self.assertEqual(self.policy.choose_target("7.2.1", rows), "")

    def test_rejects_betas_rc_nightly_and_wrong_release_type(self):
        rows = [release("7.3-beta1", "major"), release("7.3-RC1", "major"),
                release("7.4-nightly", "major"), release("7.5", "dev")]
        self.assertEqual(self.policy.choose_target("7.2", rows), "")

    def test_rejects_unofficial_packages(self):
        rows = [release("7.4", "major", "https://example.com/wordpress-7.4.zip"),
                release("7.3", "major", "http://downloads.wordpress.org/wordpress.zip"),
                release("7.2.1", "minor")]
        self.assertEqual(self.policy.choose_target("7.2", rows), "7.2.1")

    def test_unordered_api_and_invalid_rows(self):
        rows = [{"garbage": 1}, "not-a-row", release("7.2", "major"),
                release("7.3.2", "minor"), release("7.3", "major"),
                release("7.1.9", "minor")]
        self.assertEqual(self.policy.choose_target("7.1.5", rows), "7.3.2")

    def test_invalid_installed_or_api_fails_closed(self):
        with self.assertRaises(ValueError):
            self.policy.choose_target("7.2-RC1", [release("7.2")])
        with self.assertRaises(ValueError):
            self.policy.choose_target("7.1.5", {"version": "7.2"})
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "updates.json"
            file.write_text("invalid json", encoding="utf-8")
            with mock.patch.object(sys, "argv", ["core-policy", "--installed", "7.1.5",
                                                "--updates-json", str(file)]):
                self.assertEqual(self.policy.main(), 2)

    def test_cli_selects_major_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "updates.json"
            file.write_text(json.dumps([release("7.2", "major")]), encoding="utf-8")
            with mock.patch.object(sys, "argv", ["core-policy", "--installed", "7.1.5",
                                                "--updates-json", str(file)]):
                with mock.patch("builtins.print") as print_mock:
                    self.assertEqual(self.policy.main(), 0)
                    print_mock.assert_called_once_with("7.2")

    def test_report_lists_major_update_in_check_mode(self):
        report = load("tc-wp-mail-report.py", "core_upgrade_mail")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(report.subprocess, "run") as send:
            state = Path(tmp)
            (state / "core-before").write_text("7.1.5")
            (state / "core-target").write_text("7.2")
            (state / "plugins-before.json").write_text("[]")
            (state / "themes-before.json").write_text("[]")
            with mock.patch.object(sys, "argv", ["mail", "--mode=--check", "--result=0",
                                                "--pending=1", "--state", str(state)]):
                report.main()
            message = BytesParser(policy=policy.default).parsebytes(send.call_args.kwargs["input"])
            rich = message.get_body(preferencelist=("html",)).get_content()
            plain = message.get_body(preferencelist=("plain",)).get_content()
            self.assertIn("7.1.5", rich)
            self.assertIn("7.2", rich)
            self.assertIn("WordPress", rich)
            self.assertIn("7.1.5 → 7.2", plain)

    def test_successful_major_mail_notes_manual_checks(self):
        report = load("tc-wp-mail-report.py", "core_update_success_mail")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(report.subprocess, "run") as send:
            state = Path(tmp)
            (state / "core-before").write_text("7.1.5")
            (state / "core-after").write_text("7.2")
            (state / "plugins-before.json").write_text("[]")
            (state / "plugins-after.json").write_text("[]")
            (state / "themes-before.json").write_text("[]")
            (state / "themes-after.json").write_text("[]")
            with mock.patch.object(sys, "argv", ["mail", "--mode=--run", "--result=0",
                                                "--updated=1", "--state", str(state)]):
                report.main()
            message = BytesParser(policy=policy.default).parsebytes(send.call_args.kwargs["input"])
            rich = message.get_body(preferencelist=("html",)).get_content()
            self.assertIn("7.1.5", rich)
            self.assertIn("7.2", rich)
            self.assertIn("Nová řada WordPressu", rich)
            self.assertIn("2FA", rich)

    def test_shell_major_core_update_is_under_backup_and_rollback(self):
        shell = (ROOT / "tc-wp-maintenance").read_text(encoding="utf-8")
        self.assertIn('CORE_COUNT="$(wp core check-update --format=count)"', shell)
        self.assertNotIn("wp core check-update --minor", shell)
        self.assertIn('wp core check-update --format=json', shell)
        self.assertIn('wp core update --version="$CORE_TARGET"', shell)
        self.assertIn('wp core update-db', shell)
        self.assertIn('wp core verify-checksums', shell)
        self.assertLess(shell.index('SNAP_READY=1\n\n'), shell.index('wp core update --version="$CORE_TARGET"'))
        self.assertLess(shell.index('wp core update-db'), shell.index('wp plugin update --all --exclude="$PLUGIN_EXCLUDE"', shell.index('wp core update-db')))
        self.assertLess(shell.index('wp core update-db'), shell.index('wp core verify-checksums'))
        self.assertLess(shell.index('rollback()'), shell.index('wp core update --version="$CORE_TARGET"'))
        self.assertIn('if (( rc != 0 && MUTATING == 1 )); then', shell)


if __name__ == "__main__":
    unittest.main()
