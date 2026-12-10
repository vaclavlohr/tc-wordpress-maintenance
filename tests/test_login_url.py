#!/usr/bin/env python3
"""Verify protected WordPress login link discovery and mail rendering."""
import importlib.util
import os
import stat
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest import mock
import sys

ROOT = Path(__file__).resolve().parents[1]
HOST = "tc.pef.czu.cz"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WordPressLoginLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resolver = load("tc-wp-login-url.py", "wordpress_hidden_login_resolver")
        cls.mail = load("tc-wp-mail-report.py", "wordpress_hidden_login_mail")

    def test_detects_wps_hide_login_from_wp_options(self):
        def fake_wp(*args):
            if args == ("plugin", "is-active", "wps-hide-login"):
                return ""
            return {
                ("option", "get", "whl_page"): "sprava-testu-25",
                ("option", "get", "home"): "https://tc.pef.czu.cz",
                ("option", "get", "permalink_structure"): "/%postname%/",
            }.get(args)
        with mock.patch.object(self.resolver, "wp", side_effect=fake_wp):
            self.assertEqual(self.resolver.wps_hide_login_url(),
                             "https://tc.pef.czu.cz/sprava-testu-25/")

    def test_uses_home_url_and_query_urls_when_no_pretty_permalinks(self):
        def fake_wp(*args):
            if args == ("plugin", "is-active", "wps-hide-login"):
                return ""
            return {
                ("option", "get", "whl_page"): "prihlaseni-2026",
                ("option", "get", "home"): "https://tc.pef.czu.cz",
                ("option", "get", "permalink_structure"): "",
            }.get(args)
        with mock.patch.object(self.resolver, "wp", side_effect=fake_wp):
            self.assertEqual(self.resolver.wps_hide_login_url(),
                             "https://tc.pef.czu.cz/?prihlaseni-2026")

    def test_inactive_plugin_or_unavailable_configuration_yields_no_link(self):
        with mock.patch.object(self.resolver, "wp", return_value=None):
            self.assertIsNone(self.resolver.wps_hide_login_url())
        with mock.patch.object(self.resolver, "wp", side_effect=["", None]):
            self.assertIsNone(self.resolver.wps_hide_login_url())

    def test_does_not_guess_wp_admin_or_external_hosts(self):
        for url in (
            "https://tc.pef.czu.cz/wp-admin/",
            "https://tc.pef.czu.cz/wp-login.php",
            "https://tc.pef.czu.cz/wp/wp-login.php",
            "http://tc.pef.czu.cz/custom-login",
            "https://evil.example/login",
            "https://tc.pef.czu.cz.evil.example/login",
            "https://user:password@tc.pef.czu.cz/login",
            "javascript:alert(1)",
            "https://tc.pef.czu.cz/login#token",
            "https://tc.pef.czu.cz/login' onclick='attack",
        ):
            self.assertFalse(self.resolver.valid_url(url), url)
        self.assertTrue(self.resolver.valid_url("https://tc.pef.czu.cz/custom-login/"))

    def test_invalid_slug_never_produces_a_url(self):
        for slug in ("../wp-admin", "wp-admin", "wp-login.php", "a/b", "a b", "a?b"):
            def fake_wp(*args):
                if args == ("plugin", "is-active", "wps-hide-login"):
                    return ""
                if args == ("option", "get", "whl_page"):
                    return slug
                return "https://tc.pef.czu.cz"
            with mock.patch.object(self.resolver, "wp", side_effect=fake_wp):
                self.assertIsNone(self.resolver.wps_hide_login_url(), slug)

    def test_rejects_non_root_or_world_readable_private_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "login-url"
            file.write_text("https://tc.pef.czu.cz/custom-login/\n")
            file.chmod(0o644)
            with mock.patch.object(self.resolver, "wps_hide_login_url") as fallback:
                self.assertIsNone(self.resolver.resolve(file))
                fallback.assert_not_called()

    def test_private_explicit_configuration_takes_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "login-url"
            file.write_text("https://tc.pef.czu.cz/extra-private-login/\n")
            file.chmod(0o600)
            original_stat = self.resolver.Path.stat
            def pretend_root_owned(path, *args, **kwargs):
                result = original_stat(path, *args, **kwargs)
                if Path(path) == file:
                    return os.stat_result((
                        result.st_mode, result.st_ino, result.st_dev,
                        result.st_nlink, 0, result.st_gid, result.st_size,
                        result.st_atime, result.st_mtime, result.st_ctime
                    ))
                return result
            with mock.patch.object(self.resolver.Path, "stat", autospec=True,
                                   side_effect=pretend_root_owned), \
                 mock.patch.object(self.resolver, "wps_hide_login_url") as fallback:
                self.assertEqual(self.resolver.resolve(file),
                                 "https://tc.pef.czu.cz/extra-private-login/")
                fallback.assert_not_called()

    def test_private_runtime_file_is_mode_600(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "admin-login-url"
            self.resolver.save_private(dest, "https://tc.pef.czu.cz/custom-login/")
            self.assertEqual(dest.read_text(), "https://tc.pef.czu.cz/custom-login/")
            self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)

    def test_mail_contains_clickable_link_in_both_versions(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                self.mail.subprocess, "run") as sent:
            state = Path(tmp)
            address = "https://tc.pef.czu.cz/sprava-testu-25/"
            (state / "admin-login-url").write_text(address)
            with mock.patch.object(sys, "argv", ["report", "--mail-test", "--state", str(state)]):
                self.mail.main()
            message = BytesParser(policy=policy.default).parsebytes(
                sent.call_args.kwargs["input"]
            )
            html = message.get_body(preferencelist=("html",)).get_content()
            plain = message.get_body(preferencelist=("plain",)).get_content()
            self.assertIn("Přihlášení do administrace", html)
            self.assertIn("href='{}'".format(address), html)
            self.assertIn("Otevřít přihlašovací stránku WordPressu", html)
            self.assertIn("Přihlášení do administrace WordPressu: " + address, plain)

    def test_mail_omits_link_if_unknown_or_insecure(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                self.mail.subprocess, "run") as sent:
            state = Path(tmp)
            (state / "admin-login-url").write_text("https://evil.example/admin")
            with mock.patch.object(sys, "argv", ["report", "--mail-test", "--state", str(state)]):
                self.mail.main()
            message = BytesParser(policy=policy.default).parsebytes(
                sent.call_args.kwargs["input"]
            )
            html = message.get_body(preferencelist=("html",)).get_content()
            self.assertNotIn("evil.example", html)
            self.assertNotIn("Otevřít přihlašovací stránku WordPressu", html)
            self.assertNotIn("/wp-admin", html)

    def test_report_and_maintenance_do_not_hardcode_login_path(self):
        shell = (ROOT / "tc-wp-maintenance").read_text(encoding="utf-8")
        self.assertIn('python3 "$LOGIN_RESOLVER" --output "$STATE_DIR/admin-login-url"', shell)
        self.assertIn('python3 "$MAIL_REPORT" --mail-test --state "$TEST_STATE"', shell)
        self.assertNotIn("https://tc.pef.czu.cz/wp-admin", shell)


if __name__ == "__main__":
    unittest.main()
