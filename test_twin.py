import json, os, time, unittest
import test_agents as TA
import agents as A
import pulist, results
import reported_totals as RT
import twin as T
import test_reported_totals as TR


class Twin(TR.Base):
    def forms(self, db, rows):
        db.executescript(results.RSCHEMA)
        for pu, apc, lp, valid in rows:
            db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                       "VALUES('pres2027',?,1,'t','t',500,400,?,5,?,?, 'u','ab','inec','[]','ok')", (pu, valid, valid + 5, json.dumps({"APC": apc, "LP": lp})))
        db.commit()

    def get(self, now=None, cfg=None):
        db = self.db() if False else RT.open_db(self.d)
        T.run(self.d, db=db, now=now, cfg=cfg)
        return json.load(open(os.path.join(self.d, "public", "twin.json")))["elections"]["pres2027"], db

    def test_partial_ward_gets_a_range_and_a_complete_ward_an_exact_prediction(self):
        db = self.units()
        self.forms(db, [("13/02/03/001", 300, 100, 400)])
        e, db = self.get()
        w = e["wards"][0]
        self.assertEqual((w["uncertainty"], w["units_in_list"], w["units_with_inec_form"]), ("partial", 3, 1))
        self.assertEqual((w["prediction"]["kind"], w["prediction"]["valid_lower"], w["prediction"]["valid_upper"]), ("range", 400, 400 + 400 + 300))
        self.forms(db, [("13/02/03/002", 200, 60, 260), ("13/02/03/003", 100, 50, 150)])
        e, _ = self.get()
        w = e["wards"][0]
        self.assertEqual((w["uncertainty"], w["prediction"]), ("complete", {"kind": "exact", "valid": 810, "parties": {"APC": 600, "LP": 210}}))

    def test_announced_totals_are_compared_with_the_prediction_in_neutral_words(self):
        db = self.units()
        self.forms(db, [("13/02/03/001", 300, 100, 400), ("13/02/03/002", 200, 60, 260), ("13/02/03/003", 100, 50, 150)])
        RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE_ := "Ward A, Gboko: the APC scored 600 votes and total valid votes were 900, the returning officer announced.", "https://www.punchng.com/a",
                                            totals={"votes for APC": 600, "valid": 900}), "me")
        db.commit()
        e, _ = self.get()
        w = e["wards"][0]
        self.assertEqual(w["announced"]["status"], "reported")
        self.assertEqual(w["announced_vs_prediction"], "differs from the sum of the forms by 90")
        self.assertEqual(e["announced_totals_outside_what_the_forms_allow"], 1)

    def test_clock_only_runs_after_polls_close_and_neighbour_check_names_units_not_causes(self):
        db = self.units()
        self.forms(db, [("13/02/03/001", 300, 100, 400), ("13/02/03/002", 200, 60, 260)])
        close = "2027-01-16T14:30:00Z"
        t0 = T.parse_iso(close)
        e, _ = self.get(now=t0 - 3600, cfg={"polls_close_utc": {"pres2027": close}})
        self.assertIn("not closed", e["missing_form_clock"]["note"])
        e, _ = self.get(now=t0 + 7 * 3600, cfg={"polls_close_utc": {"pres2027": close}})
        self.assertEqual((e["missing_form_clock"]["units_without_form"], e["missing_form_clock"]["bucket_of_all_missing_units"]), (1, "6_to_12h"))
        self.assertEqual(e["neighbour_check"][0]["pu_code"], "13/02/03/003")
        self.assertIn("not a statement about cause", e["neighbour_check"][0]["note"])

    def test_priorities_rank_wards_where_missing_units_could_change_the_order(self):
        db = self.units()
        self.forms(db, [("13/02/03/001", 300, 290, 590)])               # lead of 10 votes, 700 registered voters in missing units
        e, _ = self.get()
        p = e["volunteer_priorities"][0]
        self.assertTrue(p["missing_units_could_change_the_order"]); self.assertEqual(p["lead_among_forms_so_far"], 10)

    def test_the_sample_is_reproducible_from_its_seed(self):
        areas = {"13/02/03/%03d" % i: ("Benue", "Gboko", "Ward %d" % (i % 5), 100) for i in range(200)}
        seed = "ab" * 32
        a, b = T.sample_units(areas, 20, seed), T.sample_units(areas, 20, seed)
        self.assertEqual(a, b); self.assertNotEqual(a, T.sample_units(areas, 20, "cd" * 32)); self.assertGreaterEqual(len(a), 20)


if __name__ == "__main__":
    unittest.main()
