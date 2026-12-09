"""Tests for the second-machine ("peer") path (SPEC-monitoring.md, 'Second machine').

Written from the spec, not from the code: the peer's numbers arrive as a JSON file that the
dash's own host writes (peer/peer-pull.py), and the app bounds them before the page shows them.

Run from the repo root:  python3 -m unittest discover -s tests
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
for _d in (_HERE, os.path.dirname(_HERE)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from helpers import load_app  # noqa: E402  (the path has to be set up first)

BASE = os.path.expanduser("~/.local/share/claude-sbx")


def find_peer_pull():
    """Where peer/peer-pull.py is: in the repo root, next to the app folder."""
    import helpers
    roots = [os.path.dirname(helpers.APP_DIR), helpers.ROOT, os.getcwd()]
    d = _HERE
    while True:
        roots.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    for r in roots:
        p = os.path.join(r, "peer", "peer-pull.py")
        if os.path.exists(p):
            return p
    return os.path.join(roots[0], "peer", "peer-pull.py")


PEER_PULL = find_peer_pull()
REPO = os.path.dirname(os.path.dirname(PEER_PULL))

PEER_CPU = {"model": "Peer CPU", "short": "peer", "pct": 12.5, "user": 8.0, "system": 3.0,
            "iowait": 0.5, "threads": [{"use": 1.0, "mhz": 4000, "group": 0, "core": 0, "smt": False}],
            "temps": [{"label": "CPU", "c": 50.0, "warn": 80, "crit": 90}],
            "power_w": 40.0, "power_limit_w": None, "load": [1.0, 1.1, 1.2],
            "nthreads": 16, "psi_some10": 0.2, "mem_total": 1000, "mem_avail": 500}
PEER_GPU = {"name": "Peer GPU", "util": 10, "mem_util": 5, "enc": 0, "dec": 0, "sessions": 0,
            "mem_used": 100, "mem_total": 8192, "temp": 40, "fan": 30, "power": 20.0,
            "power_limit": 105, "clk_gr": 1000, "clk_gr_max": 1708, "clk_mem": 3802,
            "clk_mem_max": 3802, "pstate": 0, "throttle_bits": 1}
PEER_TOP = [{"name": "proc", "kind": "process", "cpu": 2.5}]


def peer_payload(name="peerbox", local_name="dashbox", at=None, cpu=None, gpu=None, top=None):
    """The file peer/peer-pull.py writes: name, local_name, at and the probe's data."""
    cpu = PEER_CPU if cpu is None else cpu
    gpu = PEER_GPU if gpu is None else gpu
    top = PEER_TOP if top is None else top
    data = {"cpu": cpu, "gpu": gpu, "top": top}
    return {"name": name, "local_name": local_name,
            "at": time.time() if at is None else at,
            "cpu": cpu, "gpu": gpu, "top": top,
            "data": dict(data, name=name)}


class PeerBase(unittest.TestCase):
    """A fresh app and a fresh temp folder; the peer's file is pointed at it."""

    def setUp(self):
        os.makedirs(BASE, exist_ok=True)
        self.tmp = tempfile.mkdtemp(dir=BASE)
        self.app = load_app()
        self.peer_path = os.path.join(self.tmp, "peer-monitor.json")
        self.app.PEER_FILE = self.peer_path

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_peer(self, payload=None, raw=None):
        with open(self.peer_path, "w") as f:
            if raw is not None:
                f.write(raw)
            else:
                json.dump(peer_payload() if payload is None else payload, f)

    def peer(self):
        return self.app.monitor_peer()


class MonitorPeer(PeerBase):
    """app.monitor_peer(): the peer's numbers, checked and bounded."""

    def test_01_missing_file(self):
        self.assertFalse(os.path.exists(self.peer_path))
        self.assertIsNone(self.peer())

    def test_02_fresh_file(self):
        self.write_peer()
        d = self.peer()
        self.assertIsNotNone(d)
        for k in ("cpu", "gpu", "top", "name"):
            self.assertIn(k, d)
        self.assertIsNotNone(d["cpu"])
        self.assertIsNotNone(d["gpu"])
        self.assertIsInstance(d["top"], list)
        self.assertTrue(d["name"])

    def test_03_old_file_is_offline(self):
        self.write_peer(peer_payload(at=time.time() - 30))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertTrue(d["offline"])
        self.assertTrue(d["name"])

    def test_04_future_file_is_offline(self):
        self.write_peer(peer_payload(at=time.time() + 60))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertTrue(d["offline"])

    def test_05_huge_file(self):
        raw = '{"name": "x", "data": {"pad": "' + "a" * (600 * 1024) + '"}}'
        self.write_peer(raw=raw)
        self.assertIsNone(self.peer())

    def test_06_symlink(self):
        good = os.path.join(self.tmp, "good.json")
        with open(good, "w") as f:
            json.dump(peer_payload(), f)
        os.symlink(good, self.peer_path)
        self.assertIsNone(self.peer())

    def test_07_bad_json(self):
        self.write_peer(raw="{not json at all")
        self.assertIsNone(self.peer())


class Bounds(PeerBase):
    """A hostile peer: numbers out of range become null, long strings are cut."""

    def test_01_threads_capped(self):
        cpu = dict(PEER_CPU, threads=[{"use": 1.0, "mhz": 4000, "group": 0, "core": 0,
                                       "smt": False}] * 1000)
        self.write_peer(peer_payload(cpu=cpu))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertLessEqual(len(d["cpu"]["threads"]), 256)

    def test_02_gpu_name_cut(self):
        self.write_peer(peer_payload(gpu=dict(PEER_GPU, name="n" * 500)))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertLessEqual(len(d["gpu"]["name"]), 80)

    def test_03_label_cut(self):
        cpu = dict(PEER_CPU, temps=[{"label": "L" * 200, "c": 50.0, "warn": 80, "crit": 90}])
        self.write_peer(peer_payload(cpu=cpu))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertLessEqual(len(d["cpu"]["temps"][0]["label"]), 20)

    def test_05_pct_not_a_number(self):
        self.write_peer(peer_payload(cpu=dict(PEER_CPU, pct="abc")))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertIsNone(d["cpu"]["pct"])

    def test_06_pct_out_of_range(self):
        self.write_peer(peer_payload(cpu=dict(PEER_CPU, pct=1e9)))
        d = self.peer()
        self.assertIsNotNone(d)
        self.assertIsNone(d["cpu"]["pct"])

    def test_07_throttle_bits_mapped(self):
        self.write_peer()
        d = self.peer()
        self.assertIsNotNone(d)
        gpu = d["gpu"]
        self.assertNotIn("throttle_bits", gpu)
        self.assertEqual(["idle"], gpu["throttle"])


class MonitorApi(PeerBase):
    """/api/monitor: the peer is only there when there is a peer file."""

    def monitor(self):
        time.sleep(1.1)   # (the API caches for ~0.9 s, so a call that must differ waits first)
        return self.app.monitor()

    def test_01_fresh_peer_in_monitor(self):
        self.write_peer()
        d = self.monitor()
        self.assertIn("peer", d)
        self.assertIn("local_name", d)
        self.assertIsNotNone(d["peer"])
        self.assertIsInstance(d["local_name"], str)

    def test_02_no_peer_file(self):
        self.assertFalse(os.path.exists(self.peer_path))
        d = self.monitor()
        self.assertNotIn("peer", d)


class PeerPull(unittest.TestCase):
    """peer/peer-pull.py: the dash's own host pulls the peer's numbers over ssh."""

    def setUp(self):
        if not os.path.exists(PEER_PULL):
            self.skipTest("peer/peer-pull.py is not here")
        os.makedirs(BASE, exist_ok=True)
        self.tmp = tempfile.mkdtemp(dir=BASE)
        self.open_file = os.path.join(self.tmp, "monitor-open")
        self.out_file = os.path.join(self.tmp, "peer-monitor.json")
        self.fake_ssh = os.path.join(self.tmp, "fake-ssh")
        with open(self.fake_ssh, "w") as f:
            f.write("#!/usr/bin/env python3\n"
                    "import json, sys, time\n"
                    "sys.stdin.read()\n"
                    "print(json.dumps({\"cpu\": {\"pct\": 5}}), flush=True)\n"
                    "time.sleep(1)\n"
                    "print(json.dumps({\"cpu\": {\"pct\": 5}}), flush=True)\n")
        os.chmod(self.fake_ssh, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cmd(self, ssh="peerbox"):
        return [sys.executable, PEER_PULL, "--name", "peerbox", "--local-name", "dashbox",
                "--ssh", ssh, "--ssh-bin", self.fake_ssh,
                "--open", self.open_file, "--out", self.out_file]

    def test_01_writes_the_file(self):
        open(self.open_file, "a").close()
        p = subprocess.Popen(self.cmd(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=REPO)
        time.sleep(4)
        p.terminate()
        p.wait(timeout=10)
        self.assertTrue(os.path.exists(self.out_file))
        self.assertEqual(0o644, stat.S_IMODE(os.stat(self.out_file).st_mode))
        with open(self.out_file) as f:
            d = json.load(f)
        for k in ("name", "local_name", "at", "data"):
            self.assertIn(k, d)
        self.assertEqual(5, d["data"]["cpu"]["pct"])

    def test_02_closed_page_writes_nothing(self):
        old = time.time() - 60
        open(self.open_file, "a").close()
        os.utime(self.open_file, (old, old))
        p = subprocess.Popen(self.cmd(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=REPO)
        time.sleep(4)
        p.terminate()
        p.wait(timeout=10)
        self.assertFalse(os.path.exists(self.out_file))

    def test_03_bad_ssh_host_is_refused(self):
        open(self.open_file, "a").close()
        t0 = time.time()
        p = subprocess.run(self.cmd(ssh="-oProxyCommand=x"), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, cwd=REPO)
        self.assertEqual(2, p.returncode)
        self.assertLess(time.time() - t0, 15)


if __name__ == "__main__":
    unittest.main()


class DeepNesting(unittest.TestCase):
    """Review 2026-12-09: a peer line nested thousands deep must not crash the puller or /api/monitor."""

    def test_app_survives_a_deeply_nested_file(self):
        import json as _j
        app = load_app()
        d = tempfile.mkdtemp(dir=os.path.expanduser("~/.local/share/claude-sbx"))
        try:
            app.PEER_FILE = os.path.join(d, "peer-monitor.json")
            with open(app.PEER_FILE, "w") as f:
                f.write('{"name":"x","at":%f,"data":{"a":%s%s}}' % (time.time(), "[" * 9999, "]" * 9999))
            self.assertIsNone(app.monitor_peer())
            m = app.monitor()
            self.assertIn("cpu", m)
            self.assertNotIn("peer", m)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_puller_skips_deep_lines(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("peer_pull", os.path.join(os.path.dirname(__file__), "..", "peer", "peer-pull.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertLessEqual(mod.depth({"cpu": {"threads": [{"use": 1}]}}), 8)
        deep = {}
        cur = deep
        for _ in range(50):
            cur["a"] = {}
            cur = cur["a"]
        self.assertGreater(mod.depth(deep), 8)
