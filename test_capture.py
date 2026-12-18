import hashlib, io, json, os, shutil, sqlite3, tempfile, threading, unittest, urllib.request, urllib.error
from PIL import Image, ImageDraw
import capture as CP
import merkle as M

KEY = "5a" * 32
SEED = "6b" * 32


def png(n=0, size=(1400, 1000)):
    im = Image.new("RGB", size, "white"); dr = ImageDraw.Draw(im)
    for i in range(40):
        dr.text((30, 20 + 24 * i), "APC %d   LP %d   PDP %d" % (i * 37 + n, i * 11, i * 5), fill="black")
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "test"}, open(os.path.join(self.d, "sources.json"), "w"))
        self.env = {CP.KEY_ENV: KEY, M.ENV: SEED}
        self.srv = CP.Server(("127.0.0.1", 0), self.d, env=self.env, seal=False)
        th = threading.Thread(target=self.srv.serve_forever, daemon=True); th.start()
        self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def req(self, path, data=None, headers=None):
        r = urllib.request.Request(self.base + path, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(r, timeout=30) as f:
                return f.status, f.read(), dict(f.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def blob(self, b, sha=True, role="form"):
        h = {"X-Role": role}
        if sha:
            h["X-Content-SHA256"] = hashlib.sha256(b).hexdigest() if sha is True else sha
        return self.req("/api/blob", b, h)

    def submit(self, files, code="c" * 24, **kw):
        m = {"receipt_code": code, "election": "pres2027", "pu_code": "13/02/03/005", "how_seen": "posted", "notes": "Posted at 6pm. Call 0803 123 4567",
             "phone_time": "2027-01-16T17:05:00Z", "files": files, "location": {"lat": 7.6, "lon": 5.2, "accuracy_m": 12}}
        m.update(kw)
        return self.req("/api/submit", json.dumps(m).encode(), {"Content-Type": "application/json"})

    def test_page_and_assets_with_strict_headers(self):
        s, b, h = self.req("/capture")
        self.assertEqual(s, 200); self.assertIn(b"Never photograph a marked ballot", b)
        s2, b2, _ = self.req("/")
        self.assertEqual(s2, 200); self.assertIn(b"Live investigations", b2); self.assertIn(b"/capture", b2)
        self.assertEqual(self.req("/../../etc/passwd")[0], 404)
        self.assertIn("script-src 'self'", h["Content-Security-Policy"]); self.assertNotIn("unsafe-eval", h["Content-Security-Policy"])
        for p in ("/capture.js", "/queue.js", "/sw.js", "/manifest.webmanifest"):
            self.assertEqual(self.req(p)[0], 200)
        k = json.loads(self.req("/api/receipt-key")[1]); self.assertEqual(len(k["public_key"]), 64)

    def test_upload_refuses_changed_files_and_wrong_types(self):
        b = png()
        s, out, _ = self.blob(b, sha="0" * 64)
        self.assertEqual(s, 400); self.assertIn(b"changed in transit", out)
        self.assertEqual(os.listdir(CP.staging_dir(self.d)), [])
        self.assertEqual(self.blob(b"%PDF-1.4 not a photo" + b"x" * 100)[0], 400)
        s, out, _ = self.blob(b); self.assertEqual(json.loads(out)["stored"], "new")
        s, out, _ = self.blob(b); self.assertEqual(json.loads(out)["stored"], "already")
        s, out, _ = self.blob(png(1), sha=False); self.assertEqual(s, 200)

    def test_capture_receipt_idempotency_privacy_and_public_record(self):
        a, b = png(1), png(2)
        self.blob(a); self.blob(b, role="close-up")
        fa, fb = hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest()
        self.assertEqual(self.submit([{"sha256": fa, "role": "close-up"}])[0], 400)
        s, out, _ = self.submit([{"sha256": fa, "role": "form"}, {"sha256": fb, "role": "close-up"}])
        self.assertEqual(s, 200, out)
        rec = json.loads(out)["receipt"]
        self.assertTrue(CP.verify_receipt(rec, json.loads(self.req("/api/receipt-key")[1])["public_key"]))
        bad = json.loads(json.dumps(rec)); bad["body"]["pu_code"] = "13/02/03/006"
        self.assertFalse(CP.verify_receipt(bad))
        self.assertEqual(json.loads(self.submit([{"sha256": fa, "role": "form"}, {"sha256": fb, "role": "close-up"}])[1])["receipt"], rec)
        self.assertEqual(self.submit([{"sha256": fa, "role": "form"}])[0], 400)
        for f in (fa, fb):
            self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", f + ".png")))
        self.assertEqual(os.listdir(CP.staging_dir(self.d)), [])
        sh = CP.show(self.d, rec["body"]["submission"])
        self.assertEqual(sh["location"]["lat"], 7.6); self.assertEqual(sh["clock_skew_seconds"] is not None, True)
        self.assertNotIn("0803", sh["submission"]["description"])
        self.assertTrue(sh["server_quality"][fa]["checked"])
        s, out, _ = self.req("/api/status", json.dumps({"code": "c" * 24}).encode())
        self.assertFalse(json.loads(out)["public_history"]["recorded"])
        self.srv.sealer.last_cp = 0
        r = self.srv.sealer.once()
        self.assertTrue(r["checkpoint"])
        log = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read()
        self.assertIn(rec["body"]["fingerprint"], log)
        for secret in ("7.6", "Posted at 6pm", "c" * 24, fa):
            self.assertNotIn(secret, log)
        st = json.loads(self.req("/api/status", json.dumps({"code": "c" * 24}).encode())[1])
        self.assertTrue(st["public_history"]["recorded"]); self.assertTrue(st["public_history"]["signed_checkpoint"])
        db = sqlite3.connect(os.path.join(self.d, "results.sqlite")) if os.path.exists(os.path.join(self.d, "results.sqlite")) else CP.open_db(self.d)
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("UPDATE captures SET how_seen='other'"); db.commit()
        db.close()

    def test_court_pack_includes_and_checks_the_signed_receipt_without_location(self):
        import courtpack, subprocess, sys
        a = png(9); self.blob(a)
        rec = json.loads(self.submit([{"sha256": hashlib.sha256(a).hexdigest(), "role": "form"}])[1])["receipt"]
        self.srv.sealer.last_cp = 0; self.srv.sealer.once()
        out = os.path.join(self.d, "pack")
        courtpack.build(self.d, rec["body"]["submission"], out)
        pub = json.load(open(os.path.join(out, "published_records.json")))
        self.assertEqual(pub["capture"]["signed_receipt"], rec); self.assertNotIn("location", pub["capture"])
        p = subprocess.run([sys.executable, os.path.join(out, "verify_pack.py")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout); self.assertIn("witness's receipt is signed", p.stdout)

    def test_validation(self):
        a = png(3); self.blob(a); fa = hashlib.sha256(a).hexdigest()
        self.assertEqual(self.submit([{"sha256": fa, "role": "form"}], pu_code="13-02-03")[0], 400)
        self.assertEqual(self.submit([{"sha256": fa, "role": "form"}], election="nope")[0], 400)
        self.assertEqual(self.submit([{"sha256": fa, "role": "form"}], location={"lat": 400, "lon": 1})[0], 400)
        self.assertEqual(self.submit([{"sha256": "1" * 64, "role": "form"}])[0], 400)
        self.assertEqual(self.submit([{"sha256": fa, "role": "form"}], code="short")[0], 400)
        self.assertEqual(self.submit([{"sha256": fa, "role": "video"}])[0], 400)
        s, out, _ = self.submit([{"sha256": fa, "role": "form"}], location=None, notes="")
        self.assertEqual(s, 200); self.assertIsNone(CP.show(self.d, json.loads(out)["receipt"]["body"]["submission"])["location"])

    def test_rate_limit_uses_the_proxys_last_forwarded_address_only_when_trusted(self):
        class H:
            pass
        h = H(); h.server = self.srv; h.client_address = ("127.0.0.1", 1)
        h.headers = {"X-Forwarded-For": "6.6.6.6, 41.58.1.2"}
        self.srv.trust_proxy = False
        self.assertEqual(CP.Handler._client(h), "127.0.0.1")
        self.srv.trust_proxy = True
        self.assertEqual(CP.Handler._client(h), "41.58.1.2")
        h.client_address = ("10.0.0.9", 1)
        self.assertEqual(CP.Handler._client(h), "10.0.0.9")

    def test_server_refuses_to_start_without_a_receipt_key(self):
        with self.assertRaises(SystemExit):
            CP.Server(("127.0.0.1", 0), self.d, env={}, seal=False)
