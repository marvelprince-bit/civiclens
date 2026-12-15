import csv, hashlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, unittest
from PIL import Image, ImageDraw
import capture as CP
import merkle as M
import tribunal as TB
import witness as WT

KEY = "5a" * 32
SEED = "6b" * 32


def png(n):
    im = Image.new("RGB", (1200, 900), "white"); d = ImageDraw.Draw(im)
    for i in range(30):
        d.text((20, 20 + 25 * i), "APC %d LP %d" % (i * 7 + n, i), fill="black")
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "t"}, open(os.path.join(self.d, "sources.json"), "w"))
        self.priv, self.pub = WT.keygen()
        self.env = {CP.KEY_ENV: KEY, M.ENV: SEED, WT.PUB_ENV: self.pub}

    def cap(self, pu, n, code, witness=None):
        b = png(n)
        CP.stage_stream(self.d, io.BytesIO(b), len(b), hashlib.sha256(b).hexdigest(), 10 ** 8)
        m = {"receipt_code": code, "election": "pres2027", "pu_code": pu, "how_seen": "posted", "notes": "",
             "phone_time": "2027-01-16T17:05:00Z", "files": [{"sha256": hashlib.sha256(b).hexdigest(), "role": "form"}]}
        if witness:
            m["witness"] = witness
        return CP.receive(self.d, m, self.env)

    def seal(self):
        import threading
        s = CP.Sealer(self.d, threading.Lock(), self.env); s.once()

    def test_witness_is_sealed_withdrawable_and_never_public(self):
        w = {"name": "Ada Okafor", "phone": "+234 803 555 0101", "email": "", "role": "agent", "took_photos_myself": True, "consent": True}
        rec = self.cap("13/02/03/005", 1, "w" * 24, w)
        sid = rec["body"]["submission"]
        self.assertNotIn("Ada", json.dumps(rec))
        self.seal()
        blob = b"".join(open(os.path.join(r, f), "rb").read() for r, _, fs in os.walk(self.d) for f in fs)
        self.assertNotIn(b"Ada Okafor", blob); self.assertNotIn(b"2348035550101", blob)
        got = WT.open_one(self.d, sid, "petition preparation", {WT.PRIV_ENV: self.priv})
        self.assertEqual(got["name"], "Ada Okafor"); self.assertEqual(got["phone"], "+2348035550101")
        with self.assertRaises(SystemExit):
            WT.open_one(self.d, sid, "x", {WT.PRIV_ENV: self.priv})
        other_priv, _ = WT.keygen()
        with self.assertRaises(Exception):
            WT.open_one(self.d, sid, "wrong key test", {WT.PRIV_ENV: other_priv})
        self.assertTrue(CP.withdraw_witness(self.d, "w" * 24))
        self.assertEqual(CP.status(self.d, "w" * 24)["witness"], "withdrawn")
        with self.assertRaises(SystemExit):
            WT.open_one(self.d, sid, "after withdrawal", {WT.PRIV_ENV: self.priv})
        db = CP.open_db(self.d)
        self.assertEqual([r[0] for r in db.execute("SELECT outcome FROM witness_access ORDER BY id")], ["opened", "refused: withdrawn"])
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute("DELETE FROM witnesses"); db.commit()
        db.close()

    def test_witness_validation_and_server_without_key(self):
        with self.assertRaises(ValueError):
            self.cap("13/02/03/005", 2, "v" * 24, {"name": "A", "phone": "1", "took_photos_myself": True, "consent": True})
        with self.assertRaises(ValueError):
            self.cap("13/02/03/005", 2, "v" * 24, {"name": "Ada Okafor", "phone": "08035550101", "took_photos_myself": False, "consent": True})
        self.env.pop(WT.PUB_ENV)
        with self.assertRaises(ValueError):
            self.cap("13/02/03/005", 2, "v" * 24, {"name": "Ada Okafor", "phone": "08035550101", "took_photos_myself": True, "consent": True})
        self.assertEqual(self.cap("13/02/03/005", 2, "v" * 24)["body"]["pu_code"], "13/02/03/005")

    def test_ctc_list_and_pack(self):
        w = {"name": "Ada Okafor", "phone": "08035550101", "role": "observer", "took_photos_myself": True, "consent": True}
        r1 = self.cap("13/02/03/005", 3, "a" * 24, w)
        self.cap("13/02/03/006", 4, "b" * 24)
        self.cap("24/01/01/001", 5, "c" * 24)
        self.seal()
        M.checkpoint(self.d, self.env)
        out = os.path.join(self.d, "ctc.csv")
        r = TB.ctc_list(self.d, "pres2027", out)
        rows = list(csv.DictReader(open(out)))
        self.assertEqual(r["units"], 3)
        forms = {(x["form"], x["code"]) for x in rows}
        self.assertIn(("EC8A", "13/02/03/005"), forms); self.assertIn(("EC8B", "13/02/03"), forms); self.assertIn(("EC8C", "13/02"), forms)
        self.assertIn(("EC8D", "13"), forms); self.assertIn(("EC8E", "national"), forms)
        self.assertEqual(sum(1 for x in rows if x["form"] == "EC8E"), 1)
        self.assertEqual([x for x in rows if x["form"] == "EC8B" and x["code"] == "13/02/03"][0]["polling_units"], "2")
        self.assertNotIn("Ada", open(out).read())
        self.assertIn("CERTIFIED TRUE COPIES", open(r["letter"]).read())
        self.assertEqual(TB.ctc_list(self.d, "pres2027", os.path.join(self.d, "c2.csv"), state="24")["units"], 1)
        p = os.path.join(self.d, "pack")
        res = TB.pack(self.d, r1["body"]["submission"], p, include_files=True)
        self.assertEqual(res["witness"], "registered"); self.assertGreaterEqual(res["timing_lines"], 1)
        for f in ("00_INDEX.txt", "witness_statement_DRAFT.txt", "documents_to_rely_on.txt", "certified_copies_needed.csv", "timing.txt", "witness.txt", "evidence/verify_pack.py"):
            self.assertTrue(os.path.exists(os.path.join(p, f)), f)
        st = open(os.path.join(p, "witness_statement_DRAFT.txt")).read()
        self.assertIn(r1["body"]["files"][0]["sha256"], st); self.assertIn("Nigerian time (WAT)", st); self.assertNotIn("Ada", st)
        self.assertIn("paragraph 4(5)", open(os.path.join(p, "00_INDEX.txt")).read())
        self.assertIn("covered by the checkpoint", open(os.path.join(p, "timing.txt")).read())
        v = subprocess.run([sys.executable, os.path.join(p, "evidence", "verify_pack.py")], capture_output=True, text=True)
        self.assertEqual(v.returncode, 0, v.stdout)
        b = TB.bundle(self.d, "pres2027", os.path.join(self.d, "bundle"))
        self.assertEqual(b["packs"], 3)
        self.assertTrue(os.path.exists(os.path.join(self.d, "bundle", "certified_copies_to_request.csv")))
