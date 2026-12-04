"""What a POST may be: its body at most so big (checked on Content-Length, before a byte of it is read: 80 connections
each holding a gigabyte would end the container) and its JSON at most 32 levels deep (json.loads on "[[[[..." can use up
the C stack and end the whole process). Asked for over a real connection to the app's own server."""
import json
import threading
import unittest

from helpers import load_app, post_raw

# path -> the most it takes. The first one answers people who aren't signed in.
LOGIN, OPEN = {"/api/login": 8192}, {"/api/settings": 256 * 1024, "/api/settings/test": 1024, "/api/security/known": 200}


class RequestLimits(unittest.TestCase):
    def serve(self, **env):
        srv = load_app(**env).make_servers("127.0.0.1", 0)[0]
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_too_big_a_body_is_refused_unread(self):
        """Only the headers are sent: an answer can't have waited for (or stored) the body they promise."""
        for env, limits in (({"AUTH": "login"}, LOGIN), ({}, OPEN)):
            url = self.serve(**env)
            for path, limit in limits.items():
                for n in (limit + 1, 999_999_999):
                    st, d = post_raw(url + path, length=n)
                    self.assertEqual(st, 400, (path, n, d))
                    self.assertIn("too large", d["error"], (path, n))
                for n in ("9" * 10, "-1", "+9", "0x10", "1e3"):   # (-1 would mean "read until the connection closes")
                    st, d = post_raw(url + path, length=n)
                    self.assertEqual((st, d["error"]), (400, "bad Content-Length"), (path, n))

    def test_a_body_of_exactly_the_limit_is_read(self):
        url = self.serve()
        st, d = post_raw(url + "/api/settings/test", json.dumps({"name": "x"}).encode().ljust(1024))
        self.assertEqual((st, d["error"]), (400, "unknown integration"))

    def test_deeply_nested_json_is_refused_before_it_is_parsed(self):
        too_deep = (400, "JSON nested too deeply")
        for env, path in (({"AUTH": "login"}, "/api/login"), ({}, "/api/settings")):
            url = self.serve(**env)

            def ask(text):
                st, d = post_raw(url + path, text.encode())
                return st, d.get("error")
            for n in (32, 33, 8000):   # levels in all, the object around the lists included
                text = '{"x": ' + "[" * (n - 1) + ("]" * (n - 1) + "}" if n < 100 else "")
                self.assertEqual(ask(text) == too_deep, n > 32, (path, n))
            self.assertEqual(ask('{"x": ' * 33 + "1" + "}" * 33), too_deep, "objects count too")
            # strings: brackets in one don't count, and one ending in an escaped backslash has ended
            self.assertNotEqual(ask(json.dumps({"x": '"' + "[" * 100})), too_deep)
            self.assertEqual(ask('{"x": "\\\\", "y": ' + "[" * 40 + "]" * 40 + "}"), too_deep)


if __name__ == "__main__":
    unittest.main()
