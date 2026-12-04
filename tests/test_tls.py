"""Integrations over https: an API key or login goes only to a server whose certificate checks out. There is no switch
to turn that off. (Health checks and service icons don't check certificates, on purpose: they carry no key.)"""
import json
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

from helpers import Upstream, load_app, post_raw, serve


@unittest.skipUnless(shutil.which("openssl") or os.environ.get("CI"), "needs the openssl command to make a certificate")
class UntrustedCertificate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.mkdtemp(prefix="hd-tls-")
        key, crt = os.path.join(tmp, "key.pem"), os.path.join(tmp, "crt.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", crt],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        cls.up = Upstream({"/": (200, {}, "hello")})   # a certificate nobody vouches for, otherwise fine (right name, dates)
        cls.up.server.socket = ctx.wrap_socket(cls.up.server.socket, server_side=True, do_handshake_on_connect=False)
        cls.tls_url = cls.up.url.replace("http://", "https://")
        cls.integrations = load_app().cfgstore.INTEGRATIONS   # (all there are, so a new one is tested too)
        env = {}
        for url_env, fields in cls.integrations.values():
            env.update({url_env: cls.tls_url, **{e: "the-key-" + e.lower() for _, e in fields}})
        cls.app = load_app(**env)
        cls.srv, cls.url = serve(cls.app.Handler)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.up.close()

    def setUp(self):
        self.up.hits.clear()

    def test_no_integration_talks_to_it(self):
        for name in self.integrations:
            st, d = post_raw(self.url + "/api/settings/test", json.dumps({"name": name}).encode())
            self.assertEqual((st, d["ok"]), (200, False), name)
            self.assertRegex(d["detail"], re.compile("certificate verify failed", re.I), name)
            self.assertEqual(self.up.hits, [], f"{name}: not one request (they carry the key) got through")

    def test_nor_do_the_posters(self):
        for path in ("/api/plexart?img=/library/metadata/1/thumb/2", "/api/jfart?id=" + "a" * 32):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.url + path, timeout=10)
            self.assertEqual(e.exception.code, 404)
            self.assertEqual(self.up.hits, [], path)

    def test_a_health_check_does_and_sends_no_key(self):
        """(This also shows the server works, so the two tests above are about its certificate.)"""
        r = self.app.check_once({"name": "nas.example", "upstream": self.tls_url, "auth": False})
        self.assertTrue(r["up"], r)
        self.assertEqual([(m, p) for m, p, _ in self.up.hits], [("GET", "/")])
        self.assertNotIn("the-key-", str(self.up.hits))


if __name__ == "__main__":
    unittest.main()
