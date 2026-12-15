import json, os, shutil, tempfile, unittest
import agreements as A
import unitdir as U
import investigator as inv

H = "Polling Unit,Ward,LGA,State\n"
A1 = H + "A,W1,L1,X\nB,W1,L1,X\nC,W2,L2,Y\n"
A2 = H + "A,W1,L1,X\nB,W1,L1,X\nC,W2,L2,Y\nD,W3,L2,Y\nE,W3,L2,Y\n"
A3 = H + "A,W1,L1,X\nB,W1,L1,X\nC,W2,L2,Y\nD,W3,L2,Y\n"
COD = "code,unit,ward,lga,state\n01/01/01/001,A,W,L,X\n01/01/01/003,B,W,L,X\n01/01/02/001,C,W2,L,X\n"


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.p = {}
        for k, v in (("a1", A1), ("a2", A2), ("a3", A3), ("cod", COD)):
            self.p[k] = os.path.join(self.d, k + ".csv"); open(self.p[k], "w").write(v)

    def ld(self, k, taken):
        return U.load(self.d, self.p[k], k, taken)["sha256"]

    def test_agreements_are_kept_disagreements_open_and_reopen_when_a_list_changes_and_resolve_when_equal(self):
        self.ld("a1", "2026-01-01"); self.ld("a2", "2026-02-01")
        s = A.run(self.d)
        self.assertEqual(s["opened"], 1)                       # state Y: 1 -> 3
        r = A.read(self.d)
        self.assertEqual((r["obs"], r["agree"]), (2, 1))       # X agrees and is kept
        self.assertEqual(A.run(self.d)["opened"], 0)           # same records: nothing new
        self.ld("a3", "2026-03-01")                            # a new newer list: new pair, new fingerprint
        s = A.run(self.d)
        self.assertGreaterEqual(s["opened"], 1)
        hist = [h["what"] for h in A.read(self.d)["hist"]]
        self.assertTrue(any(h.startswith("opened") for h in hist))

    def test_the_reference_table_and_unit_number_gaps_are_checked_and_explanations_are_searched(self):
        self.ld("cod", "2026-01-01")
        rp = os.path.join(self.d, "ref.csv"); open(rp, "w").write("state,count\nX,5\n")
        U.load_reference(self.d, rp, "Table")
        txt = b"INEC says 2 additional polling units were created in X."
        inv.store_object(self.d, txt, ".txt")
        db = A.open_db(self.d)
        h = __import__("hashlib").sha256(txt).hexdigest()
        db.executescript("CREATE TABLE IF NOT EXISTS versions(source_id TEXT, sha256 TEXT, ext TEXT, size INTEGER, first_seen TEXT);")
        db.execute("INSERT INTO versions VALUES('s',?,'.txt',1,'x')", (h,)); db.commit(); db.close()
        A.run(self.d)
        codes = {i["check_id"] for i in A.read(self.d)["inv"]}
        self.assertIn("X3", codes)                             # 001 then 003: 002 missing
        x2 = [i for i in A.read(self.d)["inv"] if i["check_id"] == "X2"]
        self.assertEqual(len(x2), 1)                           # 5 in the table, 3 in the list
        ex = json.loads(x2[0]["explanations"])
        self.assertEqual(len(ex["documents_mentioning_the_difference"]), 1)
