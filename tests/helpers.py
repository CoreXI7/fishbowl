"""Shared test helpers (stdlib only): load a fresh copy of the app with its own environment, serve it on
127.0.0.1, and fake upstream services (qBittorrent, Seerr, Tautulli, any web app) that answer whatever a test wants.

Run all tests from the repo root:  python3 -m unittest discover -s tests
Temporary files go to $TMPDIR (set it to somewhere that isn't /tmp if your host watches /tmp)."""
import dataclasses
import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(ROOT, "app")
_n = [0]


def load_app(**env):
    """Import app/app.py as a new module with a fresh data folder and these environment variables.
    settings.py reads the environment at import, so it is re-imported too."""
    tmp = tempfile.mkdtemp(prefix="hd-test-")
    for d in ("data", "npm", "hw", "req"):
        os.makedirs(os.path.join(tmp, d))
    base = {"DATA_DIR": os.path.join(tmp, "data"), "NPM_DIR": os.path.join(tmp, "npm"), "TRUSTED_PROXY": "",
            "HW_FILE": os.path.join(tmp, "hw", "hw.json"), "REQ_DIR": os.path.join(tmp, "req"), "DEMO": "",
            "ORIGIN": "", "SETTINGS_UI": "1"}
    for k in ("QBIT_URL", "QBIT_USER", "QBIT_PASS", "SEERR_URL", "SEERR_KEY", "TAUTULLI_URL", "TAUTULLI_KEY",
              "TRANSMISSION_URL", "TRANSMISSION_USER", "TRANSMISSION_PASS", "SAB_URL", "SAB_KEY", "JELLYFIN_URL", "JELLYFIN_KEY", "HOME_IP", "CHECK_VIA_PROXY", "PROXY_SECRET", "USER_HEADER", "LISTEN", "AUTH"):
        os.environ.pop(k, None)
    os.environ.update({**base, **env})
    for m in ("settings", "demo", "auth", "signin_core", "signin_core.web", "signin_core.auth", "signin_core.verify",
              "signin_core.qrcodegen", "signin_conf"):
        sys.modules.pop(m, None)   # (the shared sign-in keeps its state in its own modules: fresh for every app)
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)
    _n[0] += 1
    spec = importlib.util.spec_from_file_location(f"app_under_test_{_n[0]}", os.path.join(APP_DIR, "app.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.TEST_TMP = tmp
    mod.network_count = lambda: 1   # (a container on one network; the host running the tests may have many)
    if "AUTH" not in env and not mod.DEMO:
        mod.AUTH = "proxy"   # tests of other things skip the sign-in (it has its own: test_auth.py, with AUTH set)
        mod.web.setup(dataclasses.replace(mod.CONFIG, auth="proxy"))
    return mod


def serve(handler, host="127.0.0.1"):
    """Run an HTTP handler class in a background thread. Returns (server, "http://127.0.0.1:port")."""
    srv = ThreadingHTTPServer((host, 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{host}:{srv.server_address[1]}"


def post_raw(url, data=b"", length=None, ctype="application/json"):
    """POST these bytes the way the dashboard's page does. length: the Content-Length to claim, whatever is sent.
    Returns (status, JSON answer); no answer within 10 seconds is a TimeoutError."""
    u = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        conn.request("POST", u.path, body=data, headers={"Content-Type": ctype, "Origin": f"http://{u.netloc}",
                                                         "Content-Length": str(len(data) if length is None else length)})
        r = conn.getresponse()
        return r.status, json.loads(r.read())
    finally:
        conn.close()


class HoldFirst:
    """Two at once, without luck: fn and lock, wrapped so the first caller of fn (which has read what it's about to change)
    is held there until a second one waits for the lock, or got to fn too (so nothing keeps them apart)."""
    def __init__(self, lock, fn):
        self._lock, self._fn, self.first, self.second = lock, fn, threading.Event(), threading.Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.second.set()
            self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()

    def fn(self, *args):
        out = self._fn(*args)
        if self.first.is_set():
            self.second.set()
        else:
            self.first.set()
            self.second.wait(10)
        return out

    def run(self, one, two):
        """Start the first call, the second once the first is held, and wait for both. (Two, not more: a third could
        find the lock taken by the second.)"""
        threads = [threading.Thread(target=c, daemon=True) for c in (one, two)]
        threads[0].start()
        if not self.first.wait(10):
            raise AssertionError("the first call never got to the held function")
        threads[1].start()
        [t.join(30) for t in threads]


class Upstream:
    """A fake web service. routes: path (without query) -> (status, headers dict, body bytes|str|dict|list).
    Every request is recorded in .hits as (method, full path, headers), and its body (bytes) in .bodies."""
    def __init__(self, routes=None):
        self.routes, self.hits, self.bodies = dict(routes or {}), [], []
        up = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self):
                up.hits.append((self.command, self.path, dict(self.headers)))
                n = int(self.headers.get("Content-Length") or 0)
                up.bodies.append(self.rfile.read(n) if n else b"")
                route = up.routes.get(self.path.split("?")[0])
                if callable(route):
                    route = route(self)
                    if route is None:
                        return
                status, headers, body = route or (404, {}, b"not found")
                if isinstance(body, (dict, list)):
                    body, headers = json.dumps(body).encode(), {"Content-Type": "application/json", **headers}
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = answer

        self.server, self.url = serve(H)
        self.server.handle_error = lambda *a: None     # a client hanging up mid-answer is expected in these tests

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def load_source(name, path):
    """Import a .py file as module `name` (what SourceFileLoader.load_module() did; Python 3.15 removed that)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod
