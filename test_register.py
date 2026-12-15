import os
import tempfile
import unittest

import register_audit as r


def row(state="S", lga="L", prev=100000, added=12000, removed=2000, now=110000, dec=None, pop=None):
    return {"state": state, "lga": lga, "registered_prev": prev, "added": added, "removed": removed,
            "registered_now": now, "deceased_removed": dec, "adult_pop": pop}


class Register(unittest.TestCase):
    def test_roll_forward(self):
        rep = r.audit([row(), row(lga="M", now=111000)], [], "t", "x")
        self.assertEqual(rep["check_counts"]["R1"], 1)
        self.assertEqual(rep["national"]["roll_forward_gap"], -1000)

    def test_coverage_over_100(self):
        rep = r.audit([row(pop=105000)], [], "t", "x")
        self.assertEqual(rep["check_counts"]["R2"], 1)

    def test_planted_growth_found_and_clean_quiet(self):
        with tempfile.TemporaryDirectory() as d:
            clean, planted = os.path.join(d, "c.csv"), os.path.join(d, "p.csv")
            r.make_demo(clean, seed=3, plant=False)
            r.make_demo(planted, seed=3, plant=True)
            rc, ec = r.load(clean)
            rp, ep = r.load(planted)
            a = r.audit(rc, ec, "t", "x")
            b = r.audit(rp, ep, "t", "x")
            self.assertEqual(a["check_counts"]["R1"], 0)
            self.assertLessEqual(a["check_counts"]["R3"], 2)
            self.assertGreaterEqual(b["check_counts"]["R3"], 3)

    def test_mortality_only_with_stated_assumptions(self):
        rows = [row(dec=10), row(lga="M", dec=5)]
        self.assertNotIn("mortality_benchmark", r.audit(rows, [], "t", "x")["national"])
        m = r.audit(rows, [], "t", "x", years=3, death_rate=0.01)["national"]["mortality_benchmark"]
        self.assertEqual(m["expected_deaths_among_registrants"], 6000)
        self.assertEqual(m["deceased_removed"], 15)

    def test_bad_rows_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            open(p, "w").write("state,lga,registered_prev,added,removed,registered_now\nS,L,100,5,1,104\nS,M,abc,5,1,104\nS,N,0,5,1,4\n")
            rows, errs = r.load(p)
            self.assertEqual((len(rows), len(errs)), (1, 2))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            p, o = os.path.join(d, "x.csv"), os.path.join(d, "o.json")
            r.main(["demo", p])
            self.assertEqual(r.main(["audit", p, "--out", o, "--years", "3.5", "--adult-death-rate", "0.008"]), 0)


if __name__ == "__main__":
    unittest.main()
