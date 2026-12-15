import os, shutil, tempfile, unittest
import unitdir as U

OLD = "Polling Unit,Ward,LGA,State\nSchool A,W1,L1,X\nSchool B,W1,L1,X\nHall C,W2,L2,Y\nHall D,W2,L2,Y\n"
NEW = "Polling Unit,Ward,LGA,State\nSchool A,W1,L1,X\nSchool B,W1,L1,X\nHall C,W2,L2,Y\nHall D,W2,L2,Y\nHall E,W3,L3,Y\nHall F,W3,L3,Y\n"
RENAMED = "Polling Unit,Ward,LGA,State\nSchool A,W1,L1,X\nSchool B,W1,L1,X\nHall C,W2,L2b,Y\nHall D,W2,L2b,Y\n"


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.p = {}
        for k, v in (("old", OLD), ("new", NEW), ("ren", RENAMED)):
            self.p[k] = os.path.join(self.d, k + ".csv"); open(self.p[k], "w").write(v)

    def test_load_is_write_once_and_diff_finds_added_units_by_state(self):
        a = U.load(self.d, self.p["old"], "old"); self.assertTrue(a["new"])
        self.assertFalse(U.load(self.d, self.p["old"], "old")["new"])
        b = U.load(self.d, self.p["new"], "new")
        r = U.diff(self.d, a["sha256"][:8], b["sha256"][:8])
        self.assertEqual((r["keyed_by"], r["added"], r["removed"]), ("names", 2, 0))  # per-LGA counts
        y = [s for s in r["states"] if s["state"] == "Y"][0]
        self.assertEqual((y["old"], y["new"], y["added"]), (2, 4, 2))
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "results", "unit_directory_counts.csv")))

    def test_an_lga_rename_shows_as_removed_and_added_and_the_page_says_it_cannot_tell(self):
        a = U.load(self.d, self.p["old"], "old"); b = U.load(self.d, self.p["ren"], "ren")
        r = U.diff(self.d, a["sha256"][:8], b["sha256"][:8])
        self.assertEqual((r["added"], r["removed"]), (2, 2))
        x = U.read(self.d); row = [q for q in x["diffs"] if q["state"] == "Y"][0]
        self.assertIn("L2B", row["lgas_added"]); self.assertIn("L2", row["lgas_removed"])
        html = U.page(self.d, "", "T", lambda t, ds, b, root, base, p, st, **k: b, str)["unitdir.html"]
        self.assertIn("does not show when a unit was created", html)

    def test_reference_totals_are_compared_and_missing_columns_refuse(self):
        a = U.load(self.d, self.p["new"], "new")
        rp = os.path.join(self.d, "ref.csv"); open(rp, "w").write("state,count\nX,2\nY,2\n")
        U.load_reference(self.d, rp, "Table 2021")
        html = U.page(self.d, "", "T", lambda t, ds, b, root, base, p, st, **k: b, str)["unitdir.html"]
        self.assertIn("+2", html); self.assertNotIn("<td>X</td><td>2</td>", html)
        bad = os.path.join(self.d, "bad.csv"); open(bad, "w").write("a,b\n1,2\n")
        with self.assertRaises(SystemExit): U.load(self.d, bad, "bad")

    def test_codes_make_a_code_keyed_diff(self):
        o = os.path.join(self.d, "o.csv"); n = os.path.join(self.d, "n.csv")
        open(o, "w").write("code,unit,ward,lga,state\n01/01/01/001,A,W,L,X\n")
        open(n, "w").write("code,unit,ward,lga,state\n01/01/01/001,A2,W,L,X\n")
        a, b = U.load(self.d, o, "o"), U.load(self.d, n, "n")
        r = U.diff(self.d, a["sha256"][:8], b["sha256"][:8])
        self.assertEqual(r["keyed_by"], "code"); self.assertEqual((r["added"], r["removed"], r["changed"]), (0, 0, 1))
