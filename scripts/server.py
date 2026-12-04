#!/usr/bin/env python3
"""Serve the storage report with a guarded one-click delete API (macOS + Windows + Linux).

Starts on 127.0.0.1 + a random port + a random per-session token, serves the
interactive report, and exposes POST /action for the report's permitted actions.
Stop with Ctrl+C; the server also exits after 30 minutes of inactivity.

Usage:
    server.py <analysis.json>

SAFETY MODEL — read before changing:
- Allowlists: green `trash_paths` permit deletion or Trash; yellow `trash_paths`
  permit Trash only. Deletion targets must be inside HOME and cannot be protected
  data roots, Git workspaces, or their parent/child directories. Every component
  from HOME down to the leaf is checked for a symlink/junction: a link in the
  middle redirects the real target elsewhere, so `~/cache-link/notes.txt` where
  `cache-link -> ~/Documents` is refused even though the leaf is a plain file.
  The single exception is an approved `clear_contents` target whose own leaf is
  the link — then only that target's contents are cleared and the link is kept,
  and the redirect target may not be one of the user's data folders. Opening
  report-listed apps additionally permits the platform application directories.
- Bound to 127.0.0.1 only; every POST requires the session token; Host header
  must be 127.0.0.1 (blocks DNS-rebinding from a malicious page).
- Two modes: "trash" (Finder / gio / Recycle Bin, usually reversible — removable
  media and network locations may be deleted outright, which the report says) and
  "rm" (immediate, irreversible). The browser confirms each action before sending.
- Item flag "clear_contents": approved directory is emptied child-by-child and
  the directory itself is kept, so symlinks pointing at it (e.g. ~/.cache ->
  ~/.dev-cache/cache) never dangle. Without the flag a directory is removed
  whole (original behaviour).
"""
import json
import os
import secrets
import stat
from pathlib import Path
from urllib.parse import urlparse
import shutil
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "assets", "report_template.html")
HOME = os.path.realpath(os.path.expanduser("~"))
TOKEN = secrets.token_urlsafe(24)
LAST_ACTIVITY = time.monotonic()
STOP = False  # set by the page's pagehide beacon so closing the tab ends the loop
IDLE_TIMEOUT = 60  # seconds without a request before the server gives up
HEARTBEAT_MS = 20000  # the page pings /ping this often while it is open

DATA = {}
TPL = ""
RM_ALLOW = set()
TRASH_ALLOW = set()
OPEN_ALLOW = set()


CLEAR_CONTENTS = set()  # realpath'd dirs whose CONTENTS are cleared, dir kept


def expand(p):
    return os.path.realpath(os.path.expanduser(p))

def _long(p):
    """Windows: switch paths at/over MAX_PATH to the extended-length form.

    Without the `\\\\?\\` prefix os.path.exists() reports False for a long path
    and os.remove()/shutil.rmtree() fail with FileNotFoundError, which used to be
    swallowed as "already gone". UNC paths keep their form (prefixed UNC support
    is limited) so they fail loudly instead of silently.
    """
    if not sys.platform.startswith("win") or len(p) < 260 or p.startswith("\\\\?\\"):
        return p
    ap = os.path.abspath(p)
    if ap.startswith("\\\\"):
        return ap
    return "\\\\?\\" + ap

# User data folders: a clear_contents target may point at them, but emptying one
# is never a cache cleanup. Checked against the resolved target, not the link.
SENSITIVE_ROOTS = ("Documents", "Desktop", "Downloads", "Pictures", "Videos", "Music")


def is_sensitive_data(rp):
    """True when `rp` is one of the user's data folders or sits inside one."""
    for name in SENSITIVE_ROOTS:
        base = os.path.join(HOME, name)
        if rp == base or rp.startswith(base + os.sep):
            return True
    return False


def first_link_component(path):
    """First symlink/junction between HOME and `path` (inclusive), or None.

    `expand()` runs realpath, which silently resolves a link in the middle of a
    path: with `cache-link -> ~/Documents`, `~/cache-link/notes.txt` resolves to
    `~/Documents/notes.txt`, so checking only the leaf lets the delete hit the
    real file. Walking every component keeps the check on the path the report
    named. Components above HOME belong to the OS (`/Users` firmlinks, distro
    `/home` symlinks) and are deliberately not inspected.
    """
    home = os.path.normcase(os.path.abspath(HOME))
    cur = os.path.abspath(os.path.expanduser(path))
    while True:
        try:
            if os.path.lexists(_long(cur)) and is_link(_long(cur)):
                return cur
        except OSError:
            return cur  # cannot decide -> treat as a link and fail closed
        if os.path.normcase(cur) == home:
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _safe_json(data):
    """Serialize to JSON safe to embed inside an HTML <script> block.

    Escapes <, > and & so a value containing </script> cannot terminate the
    script element and inject markup. The backslash is built with chr(92)
    so the source never contains a literal backslash-u escape.
    """
    bs = chr(92)
    return (json.dumps(data, ensure_ascii=False)
            .replace("<", bs + "u003c")
            .replace(">", bs + "u003e")
            .replace("&", bs + "u0026"))



def load(src):
    with open(src, encoding="utf-8-sig") as f:
        data = json.load(f)
    with open(TEMPLATE, encoding="utf-8-sig") as f:
        tpl = f.read()
    # 三套白名单，权限从严到宽：
    #   rm    = 仅绿灯 trash_paths（可直接删的纯缓存）
    #   trash = 绿灯 + 橙灯 trash_paths（橙灯只准移废纸篓，不准直接删）
    #   open  = trash 全集 + 橙灯 path + 红灯 app_paths（仅"在文件管理器打开"，非破坏性）
    # clear_contents: 带该标志的条目，删除时只清目录内容、保留目录本身。
    rm_allow, trash_allow, open_allow = set(), set(), set()
    CLEAR_CONTENTS.clear()
    for it in data.get("green", []):
        clear = bool(it.get("clear_contents"))
        for p in (it.get("trash_paths") or []):
            rp = expand(p)
            rm_allow.add(rp); trash_allow.add(rp); open_allow.add(rp)
            if clear:
                CLEAR_CONTENTS.add(rp)
    for it in data.get("yellow", []):
        clear = bool(it.get("clear_contents"))
        for p in (it.get("trash_paths") or []):
            rp = expand(p)
            trash_allow.add(rp); open_allow.add(rp)
            if clear:
                CLEAR_CONTENTS.add(rp)
        if it.get("path"):
            rp = expand(it["path"])
            if os.path.exists(rp):
                open_allow.add(rp)
    # 红灯只允许"打开"（应用本体在 /Applications，删除让用户在访达里自己卸）
    for it in data.get("red", []):
        for p in (it.get("app_paths") or []):
            rp = expand(p)
            if os.path.exists(rp):
                open_allow.add(rp)
    return data, tpl, rm_allow, trash_allow, open_allow


def clear_contents(directory, action):
    """Apply `action` to every child of `directory`, keeping the directory.

    The directory may be referenced by symlinks (e.g. ~/.cache ->
    ~/.dev-cache/cache); removing it whole would leave them dangling. Children
    are enumerated with scandir (hidden files included) and each is passed to
    `action` unchanged — links stay links (never followed), matching
    hard_delete/move_to_trash semantics.
    """
    for entry in sorted(os.scandir(_long(directory)), key=lambda e: e.name):
        if not os.path.lexists(_long(entry.path)):
            continue
        action(entry.path)


def move_to_trash(path):
    if sys.platform == "darwin":
        _trash_macos(path)
    elif sys.platform.startswith("win"):
        _trash_windows(path)
    elif sys.platform.startswith("linux"):
        _trash_linux(path)
    else:
        raise OSError("移到废纸篓仅支持 macOS / Windows / Linux")


def _trash_macos(path):
    # osascript Finder delete -> macOS Trash, recoverable. First run may prompt
    # for Finder automation permission. Fail closed on failure: there is no
    # ~/.Trash fallback move -- a basename + second-resolution timestamp
    # destination can collide with an unrelated file and overwrite it, so a
    # failed trash raises instead of being silently marked cleaned.
    script = 'tell application "Finder" to delete (POSIX file %s as alias)' % json.dumps(path)
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise OSError((r.stderr or "Finder 移废纸篓失败").strip())


def _trash_windows(path):
    # Send to Recycle Bin via SHFileOperationW with FOF_ALLOWUNDO (stdlib ctypes).
    # CI cannot click the desktop Recycle Bin; verify that part on a real Windows machine.
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\x00\x00"  # double-null terminated list
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if op.fAnyOperationsAborted:
        raise OSError("回收站操作已取消，未完成")
    if rc != 0 and not (rc == 2 and not os.path.exists(path)):
        raise OSError("SHFileOperation failed (code %d)" % rc)


def _trash_linux(path):
    # gio trash -> XDG trash (~/.local/share/Trash), recoverable. Needs GIO
    # (GNOME and most desktops ship it); falls back to trash-cli's `trash`.
    if shutil.which("gio"):
        r = subprocess.run(["gio", "trash", path], capture_output=True, text=True)
        if r.returncode == 0:
            return
        err = (r.stderr or r.stdout or "").strip()
    elif shutil.which("trash"):
        r = subprocess.run(["trash", path], capture_output=True, text=True)
        if r.returncode == 0:
            return
        err = (r.stderr or "").strip()
    else:
        err = "未找到 gio 或 trash 命令"
    raise OSError(err or "gio trash 失败")


def is_link(path):
    st = os.lstat(path)
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in (0xA0000003, 0xA000000C)


def validate_path(path, mode, allow):
    raw = os.path.abspath(os.path.expanduser(path))
    rp = expand(path)
    if rp not in allow:
        raise ValueError("路径不在白名单：" + path)
    roots = [HOME]
    if mode == "open":
        if sys.platform == "darwin":
            roots.append("/Applications")
        elif sys.platform.startswith("win"):
            roots.extend(os.path.realpath(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ)
    if not any(rp == base or rp.startswith(base + os.sep) for base in roots):
        raise ValueError("路径越界：" + path)
    if mode != "open":
        protected = {HOME, os.path.join(HOME, "Library"), os.path.join(HOME, "AppData")}
        if rp in protected:
            raise ValueError("不能清理主目录或数据根目录：" + path)
        # A link anywhere on the named path redirects the delete elsewhere; only
        # an approved clear_contents target may itself be the link (its contents
        # are cleared and the link survives), and never into a data folder.
        link = first_link_component(raw)
        if link is not None:
            leaf_is_link = os.path.normcase(link) == os.path.normcase(raw)
            if not (leaf_is_link and rp in CLEAR_CONTENTS and not is_sensitive_data(rp)):
                raise ValueError("路径经过链接或 junction，拒绝清理：" + path)
        # A git checkout/worktree is not disposable cache, including its children.
        if any((parent / ".git").exists() or parent.name == ".git" for parent in (Path(rp), *Path(rp).parents)):
            raise ValueError("项目或工作区请使用项目自身的清理流程：" + path)
        def fail(error):
            raise error
        if os.path.isdir(rp):
            for base, dirs, files in os.walk(rp, followlinks=False, onerror=fail):
                if ".git" in dirs or ".git" in files:
                    raise ValueError("目录包含项目或工作区：" + path)
                dirs[:] = [d for d in dirs if not is_link(os.path.join(base, d))]
    return rp


def hard_delete(path):
    path = _long(path)
    def readonly_retry(func, target, exc_info):
        if not isinstance(exc_info[1], PermissionError):
            raise exc_info[1]
        if is_link(target):
            raise exc_info[1]
        os.chmod(target, os.stat(target).st_mode | stat.S_IWUSR)
        func(target)
    if os.path.isdir(path) and not is_link(path):
        # Go caches contain read-only directories; unlink requires a writable parent.
        def fail(error):
            raise error
        for base, dirs, files in os.walk(path, followlinks=False, onerror=fail):
            os.chmod(base, os.stat(base).st_mode | stat.S_IRWXU)
            dirs[:] = [d for d in dirs if not is_link(os.path.join(base, d))]
        shutil.rmtree(path, onerror=readonly_retry)
    else:
        try:
            os.remove(path)
        except PermissionError:
            readonly_retry(os.remove, path, sys.exc_info())


def open_in_file_manager(path):
    # 非破坏性：在访达 / 资源管理器里打开该位置，方便用户自己审查删除
    target = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform == "darwin":
        # .app 是 bundle，对它用 open 会"启动应用"而非显示；必须用 open -R 在访达里选中。
        if target.rstrip("/").endswith(".app"):
            r = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r.returncode != 0:
                raise OSError((r.stderr or "open -R 失败").strip())
            return
        # 普通文件夹：先试直接打开看内容；沙盒容器（如微信）open 会报 -10814，
        # 退回 open -R 在父目录里选中它。两者都失败才算错。
        r = subprocess.run(["open", target], capture_output=True, text=True)
        if r.returncode != 0:
            r2 = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r2.returncode != 0:
                raise OSError((r.stderr or r2.stderr or "open 失败").strip())
    elif sys.platform.startswith("win"):
        subprocess.run(["explorer", target])  # explorer 退出码不可靠，不据此判成败
    elif sys.platform.startswith("linux"):
        r = subprocess.run(["xdg-open", target], capture_output=True, text=True)
        if r.returncode != 0:
            raise OSError((r.stderr or "xdg-open 失败").strip())
    else:
        raise OSError("打开文件夹仅支持 macOS / Windows / Linux")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def valid_host(self):
        global LAST_ACTIVITY
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self._send(403, json.dumps({"ok": False, "error": "host 不被允许"}))
            return False
        LAST_ACTIVITY = time.monotonic()
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        if self.path == "/ping":
            # Heartbeat from the open report page: keeps a short idle timeout
            # from cutting the session while the user is still reading.
            self._send(200, json.dumps({"ok": True}))
        elif self.path in ("/", "/index.html"):
            blob = _safe_json(DATA)
            cfg = json.dumps({"token": TOKEN, "endpoint": "/action"})
            html = TPL.replace("__REPORT_DATA__", blob).replace("__DELETE_CONFIG__", cfg)
            self._send(200, html, "text/html; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain")

    def _bye(self):
        """Shutdown request from the report page's `pagehide` beacon.

        Closing the tab must end the server right away instead of leaving it
        bound to a port for the full 30-minute idle window. The session token is
        still required, so an unrelated page in the same browser cannot stop the
        service; nothing is deleted or moved by this endpoint.
        """
        global STOP
        if not self.valid_host():
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            req = {}
        if not isinstance(req, dict) or req.get("token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "token 校验失败"}))
            return
        STOP = True
        self._send(200, json.dumps({"ok": True, "bye": True}))

    def do_POST(self):
        if self.path == "/bye":
            self._bye()
            return
        if self.path != "/action":
            self._send(404, json.dumps({"ok": False, "error": "not found"}))
            return
        if not self.valid_host():
            return
        # A cross-origin page must not be able to POST a simple (non-JSON)
        # request that skips the CORS preflight: require the JSON content
        # type the report page itself sends, and require a matching local
        # Origin when one is present.
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send(400, json.dumps({"ok": False, "error": "Content-Type 必须是 application/json"}))
            return
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            try:
                o = urlparse(origin)
                port = self.server.server_address[1]
                if (o.scheme != "http" or o.hostname not in ("127.0.0.1", "localhost")
                        or o.port != port):
                    raise ValueError("bad origin")
            except (ValueError, TypeError):
                self._send(403, json.dumps({"ok": False, "error": "Origin 不被允许"}))
                return
        try:
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "请求格式错误"}))
            return
        if not isinstance(req, dict):
            self._send(400, json.dumps({"ok": False, "error": "请求必须是对象"}))
            return
        if req.get("token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "token 校验失败"}))
            return
        mode = req.get("mode")
        allow = {"rm": RM_ALLOW, "trash": TRASH_ALLOW, "open": OPEN_ALLOW}.get(mode)
        if allow is None:
            self._send(400, json.dumps({"ok": False, "error": "未知操作"}))
            return
        paths = req.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            self._send(400, json.dumps({"ok": False, "error": "paths 必须是非空路径数组"}))
            return
        try:
            resolved = [validate_path(p, mode, allow) for p in paths]
        except (ValueError, OSError) as e:
            self._send(403, json.dumps({"ok": False, "error": str(e)}))
            return
        done = []
        for p, rp in zip(paths, resolved):
            try:
                if mode == "open":
                    open_in_file_manager(rp)
                elif not os.path.lexists(_long(rp)):
                    # Use lexists + the extended-length form: plain exists() says
                    # False for a >MAX_PATH path, which used to report a fake
                    # success while the file stayed on disk.
                    pass
                elif mode == "trash":
                    if rp in CLEAR_CONTENTS and os.path.isdir(rp):
                        clear_contents(rp, move_to_trash)
                    else:
                        move_to_trash(rp)
                else:
                    if rp in CLEAR_CONTENTS and os.path.isdir(rp):
                        clear_contents(rp, hard_delete)
                    else:
                        hard_delete(rp)
                done.append(p)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e), "done": done}))
                return
        self._send(200, json.dumps({"ok": True, "done": done}))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    global DATA, TPL, RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW, STOP
    STOP = False
    DATA, TPL, RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW = load(sys.argv[1])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    print("报告服务已启动：" + url, flush=True)
    print("绿灯可删 %d 项 | 橙灯可移废纸篓/打开文件夹 %d 项 | 页面上点" % (len(RM_ALLOW), len(TRASH_ALLOW) - len(RM_ALLOW)))
    print("关掉报告页会立即退出；页面开着时每 %.0f 秒心跳一次，%.0f 秒无请求自动退出。"
          % (HEARTBEAT_MS / 1000.0, IDLE_TIMEOUT), flush=True)
    webbrowser.open(url)
    srv.timeout = 1
    try:
        while not STOP and time.monotonic() - LAST_ACTIVITY < IDLE_TIMEOUT:
            srv.handle_request()
        if STOP:
            time.sleep(0.2)  # let the beacon response flush before closing the socket
            print("报告页已关闭，服务已停止。", flush=True)
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
