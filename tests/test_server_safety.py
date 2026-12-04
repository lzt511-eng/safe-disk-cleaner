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
import shutil
import subprocess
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

    def test_no_whole_gradle_or_m2_is_green(self):
        """.gradle / .m2 hold config next to their caches on all three platforms."""
        for name in ("macos.md", "linux.md", "windows.md"):
            rows = _green_rows(os.path.join(REPO, "references", name))
            self.assertTrue(rows, "no table rows parsed from " + name)
            for directory, tier in rows:
                if not tier.startswith("🟢"):
                    continue
                flat = directory.replace("`", "")
                if ".gradle" in flat:
                    self.assertIn("caches", flat,
                                  name + ": whole ~/.gradle must not be green")
                if ".m2" in flat:
                    self.assertIn("repository", flat,
                                  name + ": whole ~/.m2 must not be green")

    def test_gradle_m2_cache_subdirs_are_yellow(self):
        for name in ("macos.md", "linux.md", "windows.md"):
            with open(os.path.join(REPO, "references", name), encoding="utf-8") as f:
                lines = f.read().splitlines()
            yellow = [ln for ln in lines if ln.startswith("| `") and "🟡" in ln]
            self.assertTrue(any(".gradle" in ln and "caches" in ln for ln in yellow),
                            name + " should point at .gradle/caches as 🟡")
            self.assertTrue(any(".m2" in ln and "repository" in ln for ln in yellow),
                            name + " should point at .m2/repository as 🟡")


class TrashMacOSTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self.victim = os.path.join(self.home, "victim.txt")
        with open(self.victim, "w", encoding="utf-8") as f:
            f.write("keep me")
        # Isolate HOME for real. _trash_macos must never be able to reach the
        # actual user's Trash, so both the env vars expanduser() reads and the
        # module-level HOME used by validate_path point at the temp dir.
        self._env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"] = self.home
        os.environ["USERPROFILE"] = self.home
        self._orig_home = srv.HOME
        srv.HOME = self.home

    def tearDown(self):
        srv.HOME = self._orig_home
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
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


def _analysis(home, green=(), yellow=(), red=()):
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
        "green": list(green),
        "yellow": list(yellow),
        "red": list(red),
        "denied": [],
        "summary": {"overview": "test",
                    "tier_stats": {"green": "约 1 GB", "yellow": "约 0 GB",
                                   "red": "约 0 GB"},
                    "priority": [], "long_term": []},
    }


def _hostile_analysis(home, victim):
    return _analysis(home, green=[{
        "name": "victim", "path": victim, "size_estimate": "约 1 GB",
        "kill_processes": [], "trash_paths": [victim], "commands": []}])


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

    def test_post_rejects_form_urlencoded_content_type(self):
        # urllib adds application/x-www-form-urlencoded itself when data= is
        # passed, so "no explicit type" is really the browser-simple-request
        # case — exactly what the server must refuse.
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


def _serve(home):
    """Start the real handler on 127.0.0.1 with `home` as HOME."""
    srv.HOME = home
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _load(home, green=(), yellow=()):
    path = os.path.join(home, "analysis.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_analysis(home, green=green, yellow=yellow), f, ensure_ascii=False)
    srv.DATA, srv.TPL, srv.RM_ALLOW, srv.TRASH_ALLOW, srv.OPEN_ALLOW = srv.load(path)


def _post_action(port, paths, mode):
    body = json.dumps({"token": srv.TOKEN, "mode": mode,
                       "paths": list(paths)}).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:%d/action" % port, data=body,
                                 method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class LinkAncestorTests(unittest.TestCase):
    """sol MUST-fix: a link in the MIDDLE of the path must not be followed.

    `~/docs-link -> ~/Documents`, report lists green `~/docs-link/notes.txt`:
    realpath resolves it to `~/Documents/notes.txt`, so a leaf-only link check
    would delete the real document. Every component from HOME down is checked.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self.docs = os.path.join(self.home, "Documents")
        os.makedirs(self.docs)
        self.doc = os.path.join(self.docs, "notes.txt")
        with open(self.doc, "w", encoding="utf-8") as f:
            f.write("irreplaceable")
        self.cache_target = os.path.join(self.home, ".dev-cache", "cache")
        os.makedirs(self.cache_target)
        with open(os.path.join(self.cache_target, "a.bin"), "w", encoding="utf-8") as f:
            f.write("cache")
        self.link = os.path.join(self.home, "cache-link")
        self.doc_link = os.path.join(self.home, "docs-link")
        try:
            os.symlink(self.cache_target, self.link, target_is_directory=True)
            os.symlink(self.docs, self.doc_link, target_is_directory=True)
        except (OSError, NotImplementedError):
            # Windows without the symlink privilege: junctions need none.
            ok = True
            for src, dst in ((self.link, self.cache_target),
                             (self.doc_link, self.docs)):
                r = subprocess.run(["cmd", "/c", "mklink", "/J", src, dst],
                                   capture_output=True)
                ok = ok and r.returncode == 0
            if not ok:
                self.tmp.cleanup()
                self.skipTest("neither symlinks nor junctions are available")
        self._orig_home = srv.HOME
        self.httpd = _serve(self.home)
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        srv.HOME = self._orig_home
        self.tmp.cleanup()

    def test_link_in_middle_is_refused(self):
        via_link = os.path.join(self.doc_link, "notes.txt")
        _load(self.home, green=[{"name": "notes", "path": via_link,
                                 "size_estimate": "约 1 GB",
                                 "trash_paths": [via_link]}])
        status, body = _post_action(self.port, [via_link], "rm")
        self.assertEqual(status, 403, body)
        self.assertTrue(os.path.exists(self.doc), "the real document must survive")

    def test_clear_contents_target_may_be_the_link_itself(self):
        _load(self.home, green=[{"name": "cache", "path": "~/.cache",
                                 "size_estimate": "约 1 GB",
                                 "trash_paths": [self.link],
                                 "clear_contents": True}])
        status, body = _post_action(self.port, [self.link], "trash")
        # A platform without a trash command may fail the action (500); what is
        # asserted here is that validation no longer refuses the link outright.
        self.assertNotEqual(status, 403, body)
        self.assertTrue(os.path.islink(self.link) or os.path.exists(self.link),
                        "the link itself must not be removed")

    def test_clear_contents_link_into_data_folder_is_refused(self):
        _load(self.home, green=[{"name": "cache", "path": "~/docs-link",
                                 "size_estimate": "约 1 GB",
                                 "trash_paths": [self.doc_link],
                                 "clear_contents": True}])
        status, body = _post_action(self.port, [self.doc_link], "trash")
        self.assertEqual(status, 403, body)
        self.assertTrue(os.path.exists(self.doc))


@unittest.skipUnless(sys.platform.startswith("win"),
                     "MAX_PATH semantics are Windows-specific")
class LongPathTests(unittest.TestCase):
    """Regression: a >MAX_PATH target was reported deleted while still on disk."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = os.path.realpath(self.tmp.name)
        deep = os.path.join(self.home,
                            *["longname_padding_segment_%02d" % i for i in range(8)])
        os.makedirs("\\\\?\\" + deep)
        self.victim = os.path.join(deep, "cache.bin")
        with open("\\\\?\\" + self.victim, "wb") as f:
            f.write(b"x" * 64)
        self._orig_home = srv.HOME
        self.httpd = _serve(self.home)
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        srv.HOME = self._orig_home
        # The fixture is longer than MAX_PATH: plain rmtree cannot walk it, so
        # remove it through the extended-length API before tempfile cleans up.
        try:
            shutil.rmtree("\\\\?\\" + self.tmp.name)
        except OSError:
            pass
        self.tmp.cleanup()

    def _exists(self):
        return os.path.exists("\\\\?\\" + self.victim)

    def test_long_path_rm_is_not_a_fake_success(self):
        self.assertGreaterEqual(len(self.victim), 260,
                                "fixture must exceed MAX_PATH")
        _load(self.home, green=[{"name": "long", "path": self.victim,
                                 "size_estimate": "约 1 GB",
                                 "trash_paths": [self.victim]}])
        status, body = _post_action(self.port, [self.victim], "rm")
        if status == 200:
            self.assertFalse(self._exists(),
                             "reported deleted but still on disk: %r" % (body,))
        else:
            self.assertEqual(status, 500, body)
            self.assertTrue(self._exists(), "a failed delete must not remove it")


class ByeTests(unittest.TestCase):
    """Closing the report page must end the loop instead of holding the port.

    The page sends a beacon to /bye on `pagehide`; without a matching token any
    other page in the same browser could stop the service, so the token stays.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self._orig_home = srv.HOME
        self.httpd = _serve(self.home)
        self.port = self.httpd.server_address[1]
        srv.STOP = False

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        srv.HOME = self._orig_home
        srv.STOP = False
        self.tmp.cleanup()

    def _bye(self, token):
        body = json.dumps({"token": token}).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:%d/bye" % self.port,
                                     data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_bye_requires_the_session_token(self):
        status, body = self._bye("not-the-token")
        self.assertEqual(status, 403, body)
        self.assertFalse(srv.STOP, "a bogus token must not stop the service")

    def test_bye_stops_the_loop(self):
        status, body = self._bye(srv.TOKEN)
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("bye"))
        self.assertTrue(srv.STOP)

    def test_template_beacons_on_pagehide(self):
        with open(os.path.join(REPO, "assets", "report_template.html"), encoding="utf-8") as f:
            tpl = f.read()
        self.assertIn("pagehide", tpl)
        self.assertIn("sendBeacon", tpl)
        self.assertIn("'/bye'", tpl)

    def test_template_heartbeats_while_open(self):
        # A 60 s idle timeout only works if the open page keeps touching it.
        with open(os.path.join(REPO, "assets", "report_template.html"), encoding="utf-8") as f:
            tpl = f.read()
        self.assertIn("'/ping'", tpl)
        self.assertIn("setInterval", tpl)

    def test_ping_refreshes_last_activity(self):
        import time as _t
        old = _t.monotonic() - 100
        srv.LAST_ACTIVITY = old
        with urllib.request.urlopen("http://127.0.0.1:%d/ping" % self.port, timeout=10) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read()), {"ok": True})
        self.assertGreater(srv.LAST_ACTIVITY, old)

    def test_idle_timeout_is_short(self):
        self.assertEqual(srv.IDLE_TIMEOUT, 60)


if __name__ == "__main__":
    unittest.main()
