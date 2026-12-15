import json, os, unittest
import addup as U

HERE = os.path.dirname(os.path.abspath(__file__))


class T(unittest.TestCase):
    def test_columns_add_up_differ_or_are_incomplete(self):
        t = {"rows": ["a", "b", "TOTAL"], "cols": ["X", "Y", "Z"], "total": "TOTAL",
             "values": {"a": {"X": 1, "Y": 5, "Z": None}, "b": {"X": "2", "Y": 5, "Z": 1}, "TOTAL": {"X": 3, "Y": "1,000", "Z": 9}}}
        r = {x["column"]: x for x in U.check_table(t)}
        self.assertEqual(r["X"]["status"], "adds up")
        self.assertEqual(r["Y"]["status"], "does not add up"); self.assertEqual(r["Y"]["gap"], -990)
        self.assertEqual(r["Z"]["status"], "undetermined"); self.assertEqual(r["Z"]["unread_parts"], ["a"])

    def test_unreadable_is_never_zero_and_csv_works(self):
        t = U.table_from_csv("row,APC\nx,5\ny,?\nTOTAL,5\n")
        self.assertEqual(U.check_table(t)[0]["status"], "undetermined")

    def test_readable_digits_can_prove_a_gap_and_cannot_invent_one(self):
        rows = ["a", "b", "c", "TOTAL"]
        def col(a, b, c, tot):
            return U.check_table({"rows": rows, "cols": ["X"], "total": "TOTAL", "values": {"a": {"X": a}, "b": {"X": b}, "c": {"X": c}, "TOTAL": {"X": tot}}})[0]
        r = col("31?,468", 8914, "?", 300000)
        self.assertEqual(r["status"], "does not add up"); self.assertTrue(r["proven_despite_unreadable"]); self.assertEqual(r["gap_at_least"], 19382)
        self.assertEqual(col("31?,468", 8914, 5, "32?,???")["status"], "undetermined")
        self.assertEqual(col("31?,468", 8914, 5, "33?,???")["gap_at_least"], 330000 - 328387)
        r = col("1??", "2?", 3, 5000)
        self.assertEqual(r["status"], "does not add up"); self.assertEqual(r["direction"], "parts fall short of the total"); self.assertEqual(r["gap_at_least"], 5000 - (199 + 29 + 3))
        self.assertEqual(col(1, 2, 3, "?")["status"], "undetermined")
        self.assertEqual(U.normal("31?,468"), "31?468"); self.assertEqual(U.normal("310,468"), 310468); self.assertIsNone(U.normal(" ? "))
        with self.assertRaises(ValueError):
            U.parse("31O,468")

    def test_reproduces_the_2023_state_to_national_gaps(self):
        d = json.load(open(os.path.join(HERE, "research", "nigeria_2023_party_cells.json")))
        fix = {("ONDO", 1): 47350, ("EBONYI", 3): 1661, ("KWARA", 3): 3141}
        parts = {}
        for s, _, t in d["rows"]:
            parts[s] = {p: fix.get((s, i), int("".join(ch for ch in t[i] if ch.isdigit()))) for i, p in enumerate(d["party_order"])}
        res = {x["column"]: x for x in U.check_parent({"parent": {"APC": 8794726, "LP": 6101533, "PDP": 6984520, "NNPP": 1496687}, "parts": parts})}
        self.assertEqual(res["LP"]["status"], "adds up"); self.assertEqual(res["PDP"]["status"], "adds up"); self.assertEqual(res["NNPP"]["status"], "adds up")
        self.assertEqual(res["APC"]["gap"], 10929)
