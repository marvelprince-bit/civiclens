import json, os, shutil, subprocess, tempfile, unittest
import anchor as A
import merkle as M
import investigator as inv

SEED = "11" * 32
HAVE = shutil.which("openssl") is not None


@unittest.skipUnless(HAVE, "openssl not installed")
class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "public"))
        open(os.path.join(self.d, "public", "changelog.jsonl"), "w").write('{"a":1}\n{"a":2}\n')
        json.dump({"publisher": "x", "anchor": {"tsa_urls": ["http://stand-in/tsr"]}}, open(os.path.join(self.d, "sources.json"), "w"))
        M.checkpoint(self.d, {M.ENV: SEED}, "2026-12-14T00:00:00Z")
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)
        t = self.t
        run = lambda *a: subprocess.run(a, cwd=t, check=True, capture_output=True)
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "tsa.key", "-out", "tsa.crt", "-subj", "/CN=Test TSA", "-days", "2", "-addext", "extendedKeyUsage=critical,timeStamping")
        open(os.path.join(t, "serial"), "w").write("01\n")
        open(os.path.join(t, "tsa.cnf"), "w").write("[tsa]\ndefault_tsa=t\n[t]\ndir=%s\nserial=$dir/serial\ncrypto_device=builtin\nsigner_cert=$dir/tsa.crt\ncerts=$dir/tsa.crt\nsigner_key=$dir/tsa.key\nsigner_digest=sha256\ndefault_policy=1.2.3.4.1\ndigests=sha256\naccuracy=secs:1\nordering=yes\ntsa_name=yes\ness_cert_id_chain=no\ness_cert_id_alg=sha256\n" % t)

    def tsa(self, url, req):
        q, r = os.path.join(self.t, "q.tsq"), os.path.join(self.t, "r.tsr")
        open(q, "wb").write(req)
        subprocess.run(["openssl", "ts", "-reply", "-queryfile", q, "-config", os.path.join(self.t, "tsa.cnf"), "-out", r], check=True, capture_output=True, cwd=self.t)
        return open(r, "rb").read()

    def test_request_is_valid_der_and_carries_the_digest(self):
        dg = "ab" * 32
        f = os.path.join(self.d, "q.tsq"); open(f, "wb").write(A.request(dg))
        out = subprocess.run(["openssl", "ts", "-query", "-in", f, "-text"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("ab ab ab ab", out.stdout.lower())

    def test_stamp_stores_the_token_and_it_verifies_against_the_authoritys_certificate(self):
        r = A.stamp(self.d, post=self.tsa)
        self.assertTrue(r["results"][0]["ok"])
        rows = A.read(self.d)
        self.assertEqual(len(rows), 1)
        v = A.verify(self.d, rows[0]["id"], os.path.join(self.t, "tsa.crt"))
        self.assertTrue(v["ok"], v)
        self.assertEqual(A.stamp(self.d, post=self.tsa)["results"], [])   # already stamped: nothing new
        # a different digest must not verify against the stored token
        db = A.R.open_results_db(self.d); db.execute("UPDATE anchors SET checkpoint_digest=?", ("00" * 32,)); db.commit(); db.close()
        self.assertFalse(A.verify(self.d, rows[0]["id"], os.path.join(self.t, "tsa.crt"))["ok"])

    def test_without_an_authority_or_with_a_failing_one_nothing_breaks(self):
        def boom(u, r): raise OSError("down")
        self.assertFalse(A.stamp(self.d, post=boom)["results"][0]["ok"])
        json.dump({"publisher": "x"}, open(os.path.join(self.d, "sources.json"), "w"))
        self.assertIn("skipped", A.stamp(self.d))
