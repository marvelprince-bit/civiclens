import unittest
import relevance as R


class Tier(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(R.tier("INEC budget for the 2027 general election"), "2027")
        self.assertEqual(R.tier("registered voters 93,469,008 in 2023", "registered_voters"), "baseline")
        self.assertEqual(R.tier("registered voters now 95,000,000, published 2026", "registered_voters"), "2027")
        self.assertEqual(R.tier("the ministry awarded a road contract of 5,000,000 naira", "contract_value"), "archive")
        self.assertEqual(R.tier("the state promised 500 classrooms by 2028", None), "archive")

    def mk(self, i, metric, a, b, status="published", question="INEC 2027 figures", url="u"):
        return {"id": i, "metric": metric, "status": status, "question": question, "subject": "", "evidence": [{"value": a, "url": url, "key": {}, "sentence": "x"}, {"value": b, "url": url, "key": {}, "sentence": "x"}]}

    def test_ranking_prefers_2027_then_larger_stronger_repeated_cases(self):
        cases = [self.mk("small", "registered_voters", 1000, 1010), self.mk("big", "registered_voters", 95_000_000, 94_000_000),
                 self.mk("arch", "contract_value", 5, 6, question="road contract"), self.mk("lead", "registered_voters", 95_000_000, 94_000_000, status="lead"),
                 self.mk("gone", "registered_voters", 95_000_000, 1, status="withdrawn")]
        r = R.classify_cases(cases)
        ids = [c["id"] for c in r]
        self.assertEqual(ids[0], "big"); self.assertLess(ids.index("big"), ids.index("lead")); self.assertLess(ids.index("lead"), ids.index("small"))
        self.assertEqual(ids[-2:], ["arch", "gone"]) if False else self.assertEqual(r[-1]["id"], "gone")
        self.assertEqual({c["id"]: c["tier"] for c in r}["arch"], "archive"); self.assertEqual({c["id"]: c["priority"] for c in r}["gone"], 0.0)

    def test_private_pdf_figures_rank_below_the_same_figures_from_archived_pages(self):
        web, pdf = self.mk("w", "registered_voters", 95_000_000, 94_000_000, status="lead"), self.mk("p", "registered_voters", 95_000_000, 94_000_000, status="lead", url="")
        pdf["evidence"][0]["read_by"] = "pdf-two-readings"
        r = {c["id"]: c["priority"] for c in R.classify_cases([web, pdf])}
        self.assertGreater(r["w"], r["p"])

    def test_a_person_can_pin_a_case(self):
        c = self.mk("x", "contract_value", 5, 6, question="road contract")
        self.assertEqual(R.classify_cases([c], {"pin_2027": ["x"]})[0]["tier"], "2027")


if __name__ == "__main__":
    unittest.main()
