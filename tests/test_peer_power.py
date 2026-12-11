"""Peer probe: the optional package-power file (SPEC-monitoring.md, 'Second machine', power).

The probe runs as a normal user, so it can't read the root-only energy counter; a root service on the peer may
publish {"time", "watts"} instead. The probe must take only a fresh, sane, regular file and never fail on it.
Run from the repo root:  python3 -m unittest discover -s tests
"""
import importlib.util
import json
import os
import tempfile
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROBE = os.path.join(os.path.dirname(_HERE), "peer", "peer-probe.py")
BASE = os.path.expanduser("~/.local/share/claude-sbx")


def load_probe():
    spec = importlib.util.spec_from_file_location("peer_probe", _PROBE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PeerPower(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = load_probe()

    def setUp(self):
        os.makedirs(BASE, exist_ok=True)
        self.dir = tempfile.mkdtemp(dir=BASE, prefix="peerpower-")
        self.f = os.path.join(self.dir, "watts.json")

    def tearDown(self):
        for n in os.listdir(self.dir):
            os.unlink(os.path.join(self.dir, n))
        os.rmdir(self.dir)

    def write(self, obj, raw=None):
        with open(self.f, "w") as fh:
            fh.write(raw if raw is not None else json.dumps(obj))

    def test_01_missing_file(self):
        self.assertIsNone(self.p._power(self.f))

    def test_02_fresh_value(self):
        now = time.time()
        self.write({"time": int(now) - 2, "watts": 87})
        self.assertEqual(self.p._power(self.f, now=now), 87.0)

    def test_03_stale_value_is_none(self):
        now = time.time()
        self.write({"time": int(now) - 60, "watts": 87})
        self.assertIsNone(self.p._power(self.f, now=now))

    def test_04_future_time_is_none(self):
        now = time.time()
        self.write({"time": int(now) + 60, "watts": 87})
        self.assertIsNone(self.p._power(self.f, now=now))

    def test_05_out_of_range_and_wrong_types(self):
        now = time.time()
        for bad in ({"time": int(now), "watts": -1}, {"time": int(now), "watts": 5000}, {"time": int(now), "watts": "87"},
                    {"time": int(now), "watts": True}, {"time": "x", "watts": 87}, [1, 2], {"watts": 87}):
            self.write(bad)
            self.assertIsNone(self.p._power(self.f, now=now), bad)

    def test_06_garbage_and_huge(self):
        self.write(None, raw="{not json")
        self.assertIsNone(self.p._power(self.f))
        self.write(None, raw=" " * 5000 + "{}")
        self.assertIsNone(self.p._power(self.f))

    def test_07_symlink_refused(self):
        real = os.path.join(self.dir, "real.json")
        with open(real, "w") as fh:
            json.dump({"time": int(time.time()), "watts": 50}, fh)
        os.symlink(real, self.f)
        self.assertIsNone(self.p._power(self.f))

    def test_08_fifo_does_not_hang(self):
        os.mkfifo(self.f)
        t0 = time.monotonic()
        self.assertIsNone(self.p._power(self.f))
        self.assertLess(time.monotonic() - t0, 2)


if __name__ == "__main__":
    unittest.main()
