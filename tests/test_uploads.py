"""Uploads are capped in size (2 MB each, on the request), in number and in total size (in save_upload()), so a stolen
session or a script can't fill the host's disk with images."""
import os
import unittest

from helpers import load_app, post_raw, serve

PNG = b"\x89PNG\r\n\x1a\n"


class Uploads(unittest.TestCase):
    def setUp(self):
        self.app = load_app()
        os.makedirs(self.app.cfgstore.UPLOAD_DIR, exist_ok=True)

    def test_one_image_is_at_most_2_mb(self):
        srv, url = serve(self.app.Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        most, kind = 2 * 1024 * 1024, "application/octet-stream"
        st, d = post_raw(url + "/api/upload", PNG.ljust(most, b"x"), ctype=kind)
        self.assertEqual(st, 200, d)
        self.assertEqual(os.path.getsize(os.path.join(self.app.cfgstore.UPLOAD_DIR, os.path.basename(d["url"]))), most)
        st, d = post_raw(url + "/api/upload", PNG, length=most + 1, ctype=kind)   # (refused without waiting for the rest)
        self.assertEqual((st, d["error"]), (400, "too large (max 2048 KB)"))
        self.assertEqual(len(os.listdir(self.app.cfgstore.UPLOAD_DIR)), 1)

    def test_count_limit(self):
        for i in range(self.app.MAX_UPLOADS):
            with open(os.path.join(self.app.cfgstore.UPLOAD_DIR, f"{i}.png"), "wb") as f:
                f.write(PNG)
        with self.assertRaisesRegex(self.app.cfgstore.Invalid, "too many"):
            self.app.save_upload(PNG + b"new")

    def test_total_size_limit(self):
        with open(os.path.join(self.app.cfgstore.UPLOAD_DIR, "big.png"), "wb") as f:
            f.truncate(self.app.MAX_UPLOAD_TOTAL)
        with self.assertRaisesRegex(self.app.cfgstore.Invalid, "full"):
            self.app.save_upload(PNG + b"new")

    def test_same_image_again_is_fine_when_full(self):
        url = self.app.save_upload(PNG + b"same")["url"]
        with open(os.path.join(self.app.cfgstore.UPLOAD_DIR, "big.png"), "wb") as f:
            f.truncate(self.app.MAX_UPLOAD_TOTAL)
        self.assertEqual(self.app.save_upload(PNG + b"same")["url"], url)

    def test_normal_upload(self):
        self.assertTrue(self.app.save_upload(PNG + b"x")["url"].startswith("/uploads/"))


if __name__ == "__main__":
    unittest.main()
