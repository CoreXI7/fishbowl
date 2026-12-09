"""Tests for the /monitoring page and /api/monitor (SPEC-monitoring.md).

Run from the repo root:  python3 -m unittest discover -s tests
"""
import json, os, time, unittest, urllib.request, urllib.error
from helpers import load_app, serve


def get(url):
    """GET a URL. Returns (status, content-type, body bytes)."""
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return r.status, r.headers.get("Content-Type") or "", r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type") or "", e.read()


class Demo(unittest.TestCase):
    """The demo data set: the page and the API answer without a host."""

    @classmethod
    def setUpClass(cls):
        cls.app = load_app(DEMO="1")
        cls.server, cls.url = serve(cls.app.Handler)

    def test_monitoring_page(self):
        status, ctype, body = get(self.url + "/monitoring")
        self.assertEqual(200, status)
        self.assertIn("text/html", ctype)
        text = body.decode("utf-8", "replace")
        self.assertIn('id="cpu-chart"', text)
        self.assertIn('id="gpu-chart"', text)
        self.assertIn("/js/monitoring.js", text)

    def test_monitoring_css(self):
        status, ctype, _ = get(self.url + "/monitoring.css")
        self.assertEqual(200, status)
        self.assertIn("text/css", ctype)

    def test_monitoring_js_has_no_innerhtml(self):
        status, _, body = get(self.url + "/js/monitoring.js")
        self.assertEqual(200, status)
        text = body.decode("utf-8", "replace")
        self.assertNotIn("innerHTML", text)
        self.assertNotIn("insertAdjacentHTML", text)

    def test_api_monitor_shape(self):
        status, ctype, body = get(self.url + "/api/monitor")
        self.assertEqual(200, status)
        self.assertIn("json", ctype)
        d = json.loads(body)
        for k in ("ts", "cpu", "gpu", "top"):
            self.assertIn(k, d)
        cpu = d["cpu"]
        self.assertIsNotNone(cpu)
        for k in ("pct", "user", "system", "iowait", "threads", "temps", "power_w", "load",
                  "nthreads", "psi_some10", "mem_total", "mem_avail"):
            self.assertIn(k, cpu)
        self.assertIsInstance(cpu["threads"], list)
        self.assertTrue(cpu["threads"])
        self.assertIsInstance(cpu["load"], list)
        self.assertEqual(3, len(cpu["load"]))
        for v in cpu["load"]:
            self.assertIsInstance(v, (int, float))
        gpu = d["gpu"]
        self.assertIsNotNone(gpu)
        for k in ("name", "util", "enc", "dec", "sessions", "mem_used", "mem_total", "clk_gr",
                  "pstate", "throttle", "fast"):
            self.assertIn(k, gpu)
        self.assertIsInstance(gpu["throttle"], list)
        self.assertIsInstance(gpu["fast"], bool)
        top = d["top"]
        self.assertIsInstance(top, list)
        self.assertLessEqual(len(top), 6)
        for item in top:
            for k in ("name", "kind", "cpu"):
                self.assertIn(k, item)


class Real(unittest.TestCase):
    """The real data path: hw.json (10 s numbers) and gpu.json (fast numbers)."""

    @classmethod
    def setUpClass(cls):
        cls.app = load_app()
        cls.server, cls.url = serve(cls.app.Handler)
        cls.hw_file = cls.app.HW_FILE
        cls.gpu_file = os.path.join(os.path.dirname(cls.hw_file), "gpu.json")
        cls.req_dir = os.environ["REQ_DIR"]
        status, _, _ = get(cls.url + "/api/monitor")
        cls.login_required = (status == 401)

    def skip_if_login(self):
        if self.login_required:
            self.skipTest("login required in this config")

    def monitor(self):
        """GET /api/monitor (the API caches for ~0.9 s, so wait before a call that must differ)."""
        time.sleep(1)
        status, ctype, body = get(self.url + "/api/monitor")
        self.assertEqual(200, status)
        self.assertIn("json", ctype)
        return json.loads(body)

    def write_json(self, path, data):
        with open(path, "w") as f:
            json.dump(data, f)

    def test_01_no_hw_json(self):
        self.skip_if_login()
        self.assertFalse(os.path.exists(self.hw_file))
        d = self.monitor()
        self.assertIsNone(d["gpu"])
        self.assertEqual([], d["top"])

    def test_02_hw_json(self):
        self.skip_if_login()
        self.write_json(self.hw_file, {
            "updated": time.time(),
            "gpu": {"name": "Test GPU", "util": 40, "enc": 10, "dec": 5, "sessions": 2,
                    "mem_used": 1000, "mem_total": 8192, "temp": 60, "fan": 30, "power": 50},
            "usage": {"groups": [{"name": "a", "kind": "container", "cpu": 1.5},
                                 {"name": "b", "kind": "process", "cpu": 3.0}]},
            "power": {"pkg_w": 80.5, "limit_w": None}})
        d = self.monitor()
        self.assertIsNotNone(d["gpu"])
        self.assertEqual("Test GPU", d["gpu"]["name"])
        self.assertFalse(d["gpu"]["fast"])
        self.assertIsNone(d["gpu"]["clk_gr"])
        self.assertIsNone(d["gpu"]["throttle"])
        self.assertTrue(d["top"])
        self.assertEqual("b", d["top"][0]["name"])

    def test_03_gpu_json(self):
        self.skip_if_login()
        self.write_json(self.gpu_file, {
            "name": "Fast GPU", "util": 77, "mem_util": 20, "enc": 0, "dec": 0, "sessions": 0,
            "mem_used": 500, "mem_total": 8192, "temp": 50, "fan": 40, "power": 30,
            "power_limit": 105, "clk_gr": 1500, "clk_gr_max": 1708, "clk_mem": 3802,
            "clk_mem_max": 3802, "pstate": 0, "throttle_bits": 5, "at": time.time()})
        d = self.monitor()
        self.assertIsNotNone(d["gpu"])
        self.assertEqual("Fast GPU", d["gpu"]["name"])
        self.assertTrue(d["gpu"]["fast"])
        self.assertEqual(["idle", "power-cap"], d["gpu"]["throttle"])

    def test_04_stale_gpu_json_falls_back(self):
        self.skip_if_login()
        old = time.time() - 10
        os.utime(self.gpu_file, (old, old))
        d = self.monitor()
        self.assertIsNotNone(d["gpu"])
        self.assertEqual("Test GPU", d["gpu"]["name"])
        self.assertFalse(d["gpu"]["fast"])

    def test_05_hostile_gpu_json(self):
        self.skip_if_login()
        self.write_json(self.gpu_file, {
            "name": "Hostile GPU", "util": "x", "mem_util": 20, "enc": 0, "dec": 0, "sessions": 0,
            "mem_used": 500, "mem_total": 8192, "temp": True, "fan": -5, "power": 1e300,
            "power_limit": 105, "clk_gr": 1500, "clk_gr_max": 1708, "clk_mem": 3802,
            "clk_mem_max": 3802, "pstate": 0, "throttle_bits": 0, "at": time.time()})
        d = self.monitor()
        self.assertIsNotNone(d["gpu"])
        for k in ("util", "temp", "fan", "power"):
            self.assertIsNone(d["gpu"][k], k)

    def test_06_monitor_open_file(self):
        self.skip_if_login()
        self.monitor()
        self.assertTrue(os.path.exists(os.path.join(self.req_dir, "monitor-open")))


if __name__ == "__main__":
    unittest.main()
