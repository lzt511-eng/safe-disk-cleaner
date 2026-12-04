#!/usr/bin/env python3
"""Regression tests for the sol must-fix gaps fixed after the upstream sync.

Covers, with stdlib unittest only:
  - references/macos.md and references/linux.md no longer classify whole
    ~/.cargo / ~/.rustup / CoreSimulator directories as green (sol MUST 4).
  - macOS trash failure raises instead of falling back to a ~/.Trash move
    (sol MUST 6).
  - POST requires Content-Type: application/json and a matching local Origin
    when one is present (sol MUST 3 remainder).
  - JSON embedded in reports escapes <, > and & so a value containing
    </script> cannot break out of the script element, in both the served
    report and the static build_report path (sol MUST 2 remainder).

Tests never delete real user files and never run the server against the
real HOME: a temp dir is used as fake HOME and allowlisted paths point at
files that do not exist, so a successful trash POST is a no-op.
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "scripts")
sys.path.insert(0, SCRIPTS)

import server as srv  # noqa: E402
import build_report as br  # noqa: E402

ESC = chr(92)  # single backslash, built without a literal escape in source


def _green_rows(path):
    """Yield (directory cell, tier cell) for markdown table rows in `path`."""
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.startswith("| `"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 3:
                rows.append((cells[0], cells[2]))
    return rows


class ReferenceClassificationTests(unittest.TestCase):
    def test_macos_cargo_and_coresimulator_not_green(self):
        rows = _green_rows(os.path.join(REPO, "references", "macos.md"))
        self.assertTrue(rows, "no table rows parsed from macos.md")
        for directory, tier in rows:
            if tier.startswith("🟢"):
                self.assertNotIn("~/.cargo", directory,
                                 "whole ~/.cargo must not be green")
                self.assertNotIn("CoreSimulator", directory,
                                 "whole CoreSimulator must not be green")
        yellow = [d for d, t in rows if t.startswith("🟡")]
        self.assertTrue(any("~/.cargo/registry/cache" in d or
                            "registry/cache" in t for d, t in
                            [(d, t) for d, t in rows if t.startswith("🟡")]),
                        "macos.md should point at the cache subdir, not the whole dir")

    def test_linux_cargo_and_rustup_not_green(self):
        rows = _green_rows(os.path.join(REPO, "references", "linux.md"))
        self.assertTrue(rows, "no table rows parsed from linux.md")
        for directory, tier in rows:
            if tier.startswith("🟢"):
                self.assertNotIn("~/.cargo", directory,
                                 "whole ~/.cargo must not be green")
                self.assertNotIn("~/.rustup", directory,
                                 "whole ~/.rustup must not be green")


class TrashMacOSTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.victim = os.path.join(self.home, "victim.txt")
        with open(self.victim, "w", encoding="utf-8") as f:
            f.write("keep me")

    def tearDown(self):
        self.tmp.cleanup()

    def test_failure_raises_and_moves_nothing(self):
        with mock.patch("subprocess.run", return_value=SimpleNamespace(
                returncode=1, stderr="Finder denied")):
            with self.assertRaises(OSError):
                srv._trash_macos(self.victim)
        self.assertTrue(os.path.exists(self.victim),
                        "failed trash must not move the file")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".Trash")),
                         "no ~/.Trash fallback move may happen")

    def test_success_does_not_raise(self):
        with mock.patch("subprocess.run", return_value=SimpleNamespace(
                returncode=0, stderr="")):
            srv._trash_macos(self.victim)
        self.assertTrue(os.path.exists(self.victim))

    def test_no_trash_fallback_in_source(self):
        with open(os.path.join(SCRIPTS, "server.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("shutil.move(path, dest)", src)
        self.assertNotIn("basename(path.rstrip", src)


def _hostile_analysis(home, victim):
    return {
        "generated_at": "2026-01-01 00:00:00",
        "scan_seconds": 1.0,
        "system": {"os": "Linux test", "build": "1", "arch": "x86_64",
                   "user": "tester", "home": home, "filesystem": "ext4",
                   "disk_total": "约 100 GB", "disk_used": "约 50 GB",
                   "disk_free": "约 50 GB", "purgeable": "",
                   "disk_name": "/", "disks": [{"name": "/", "total": "约 100 GB",
                                                "used": "约 50 GB", "free": "约 50 GB"}]},
        "top5": [],
        "green": [{"name": "victim", "path": victim, "size_estimate": "约 1 GB",
                   "kill_processes": [], "trash_paths": [victim], "commands": []}],
        "yellow": [],
        "red": [],
        "denied": [],
        "summary": {"overview": "test",
                    "tier_stats": {"green": "约 1 GB", "yellow": "约 0 GB",
                                   "red": "约 0 GB"},
                    "priority": [], "long_term": []},
    }


class ServerHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self._orig_home = srv.HOME
        srv.HOME = self.home
        # Allowlisted path that does not exist: a successful trash POST is a
        # no-op for it, so the positive control deletes nothing.
        self.victim = os.path.join(self.home, "cache", "victim.txt")
        analysis = _hostile_analysis(self.home, self.victim)
        self.analysis_path = os.path.join(self.home, "analysis.json")
        with open(self.analysis_path, "w", encoding="utf-8") as f:
            json.dump(analysis, f, ensure_ascii=False)
        srv.DATA, srv.TPL, srv.RM_ALLOW, srv.TRASH_ALLOW, srv.OPEN_ALLOW = (
            srv.load(self.analysis_path))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        srv.HOME = self._orig_home
        self.tmp.cleanup()

    def _post(self, content_type="application/json", origin=None):
        body = json.dumps({"token": srv.TOKEN, "mode": "trash",
                           "paths": [self.victim]}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/action" % self.port, data=body, method="POST")
        if content_type is not None:
            req.add_header("Content-Type", content_type)
        if origin is not None:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def _get(self, path="/"):
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d%s" % (self.port, path),
                    timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def test_post_rejects_non_json_content_type(self):
        status, body = self._post(content_type="text/plain")
        self.assertEqual(status, 400)
        self.assertFalse(body.get("ok"))

    def test_post_rejects_missing_content_type(self):
        status, body = self._post(content_type=None)
        self.assertEqual(status, 400)
        self.assertFalse(body.get("ok"))

    def test_post_rejects_foreign_origin(self):
        status, body = self._post(origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertFalse(body.get("ok"))

    def test_post_rejects_wrong_port_origin(self):
        status, body = self._post(origin="http://127.0.0.1:1")
        self.assertEqual(status, 403)
        self.assertFalse(body.get("ok"))

    def test_post_accepts_valid_json_no_origin(self):
        status, body = self._post()
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    def test_post_accepts_matching_local_origin(self):
        status, body = self._post(
            origin="http://127.0.0.1:%d" % self.port)
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    def test_get_escapes_hostile_json(self):
        hostile = "</script><script>alert(1)</script> & > <"
        srv.DATA["green"][0]["name"] = hostile
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertNotIn("</script><script>alert", body)
        self.assertIn(ESC + "u003c/script" + ESC + "u003e", body)
        self.assertIn(ESC + "u0026", body)
        self.assertIn(ESC + "u003e", body)


class BuildReportEscapingTests(unittest.TestCase):
    def test_build_report_escapes_hostile_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.realpath(tmp)
            victim = os.path.join(home, "cache", "victim.txt")
            analysis = _hostile_analysis(home, victim)
            analysis["green"][0]["name"] = (
                "</script><script>alert(1)</script> & > <")
            src = os.path.join(home, "analysis.json")
            out = os.path.join(home, "report.html")
            with open(src, "w", encoding="utf-8") as f:
                json.dump(analysis, f, ensure_ascii=False)
            argv = sys.argv
            sys.argv = ["build_report.py", src, out]
            try:
                br.main()
            finally:
                sys.argv = argv
            with open(out, encoding="utf-8") as f:
                body = f.read()
            self.assertNotIn("</script><script>alert", body)
            self.assertIn(ESC + "u003c/script" + ESC + "u003e", body)
            self.assertIn(ESC + "u0026", body)
            self.assertIn(ESC + "u003e", body)


if __name__ == "__main__":
    unittest.main()
