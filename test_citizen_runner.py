import json
import os

import citizen as CZ
import coverage as CV
import flagarchive as FA
import intake as N
import results as R
import runner as RN
from test_intake import FIELDS
from test_media import photo_with_hidden_data
from test_reader import Base, EL, U1, U2, U3, reply


class Be:
    name, model = "mock", "m"

    def __init__(self, text):
        self.text = text

    def read(self, img, mime, pass_no):
        return self.text, 10, 5


class Citizen(Base):
    def submit(self, cat="posted_copy", code=U1):
        N.receive(self.d, dict(FIELDS, election=EL, pu_code=code, category=cat), [photo_with_hidden_data()])
        N.decide(self.d, 1, "publish")

    def test_a_photo_that_reads_differently_is_flagged_c1_and_one_that_matches_is_not(self):
        self.run_reader({U1: [reply(valid=290), reply(valid=290)]})
        self.submit()
        r = CZ.run(self.d, backend=Be(reply(valid=250, rej=10, cast=260, acc=300)))
        self.assertEqual(r["differs"], 1)
        FA.run(self.d, EL)
        c1 = FA.find(self.d, code="C1")
        self.assertEqual([x["pu_code"] for x in c1], [U1])
        self.assertIn("valid portal 290, photo 250", c1[0]["detail"])
        self.assertEqual(CZ.run(self.d, backend=Be(reply())), {"read": 0, "match": 0, "differs": 0, "no_portal_figures": 0, "unreadable": 0})

    def test_matching_photo_and_unreadable_photo(self):
        self.run_reader({U1: [reply(), reply()]})
        self.submit()
        self.assertEqual(CZ.run(self.d, backend=Be(reply()))["match"], 1)
        self.assertEqual(len(FA.find(self.d, code="C1")), 0)

    def test_without_any_provider_the_photo_is_recorded_unreadable_not_matched(self):
        self.run_reader({U1: [reply(), reply()]})
        self.submit()
        r = CZ.run(self.d)
        self.assertEqual(r["unreadable"], 1)
        self.assertEqual(CZ.read(self.d)[0]["result"], "unreadable")


class Defects(Base):
    def test_only_posted_form_photos_count_as_a_second_copy(self):
        db = R.open_results_db(self.d)
        db.execute("INSERT OR REPLACE INTO pu_units VALUES(?,?,?,?,?,?)", (EL, U1, "Ekiti", "Efon", "Efon III", "x"))
        db.commit()
        db.close()
        N.receive(self.d, dict(FIELDS, election=EL, pu_code=U1, category="other"), [photo_with_hidden_data()])
        N.decide(self.d, 1, "publish")
        rows = {r["state"]: r for r in CV.snapshot(self.d)["by_state"][EL]}
        self.assertEqual(rows["Ekiti"]["citizen_photo"], 0)

    def test_gaps_are_logged_even_before_any_figures_exist(self):
        import sqlite3
        d = self.d
        db = R.open_results_db(d)
        db.execute("DELETE FROM pu_results")
        db.execute("DELETE FROM irev_forms")
        db.execute("INSERT OR REPLACE INTO pu_units VALUES(?,?,?,?,?,?)", (EL, U1, "Ekiti", "Efon", "Efon III", "x"))
        db.commit()
        db.close()
        out = FA.run(d, EL)
        self.assertEqual(out[0]["forms"], 0)
        self.assertEqual([x["pu_code"] for x in FA.find(d, code="G1")], [U1])


class Runner(Base):
    def setUp(self):
        super().setUp()
        import crawler                      # tests never reach the internet: the crawl stage gets a stub
        orig = crawler.crawl
        crawler.crawl = lambda d: {"fetched": 0, "unchanged": 0, "still_queued": 0, "new": [], "changed": [], "errors": []}
        self.addCleanup(setattr, crawler, "crawl", orig)

    def test_a_cycle_runs_every_stage_skips_what_is_not_configured_and_survives_a_failure(self):
        import disc
        orig = disc.refresh
        disc.refresh = lambda d, *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            rec = RN.cycle(self.d)
        finally:
            disc.refresh = orig
        names = [s["stage"] for s in rec["stages"]]
        self.assertIn("refresh discrepancy log", rec["failed"])
        self.assertIn("update flag archive", names)
        self.assertIn("rebuild site", names)
        self.assertTrue(any(s.get("skipped") for s in rec["stages"]))
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "cycles.json")))
        self.assertIn("update flag archive", [s["stage"] for s in rec["stages"] if s["ok"]])
        self.assertEqual(CV.snapshot(self.d)["last_cycle"]["failed_stages"], rec["failed"])

    def test_signs_a_checkpoint_only_when_the_key_is_set_and_blocks_a_second_cycle(self):
        os.environ["CIVICLENS_SIGNING_KEY"] = "33" * 32
        try:
            rec = RN.cycle(self.d)
            sc = [s for s in rec["stages"] if s["stage"] == "sign checkpoint"][0]
            self.assertFalse(sc.get("skipped"))
        finally:
            del os.environ["CIVICLENS_SIGNING_KEY"]
        open(os.path.join(self.d, RN.LOCK), "w").write(str(os.getpid()))          # a live process holds the lock
        self.assertIn("skipped", RN.once(self.d))
        open(os.path.join(self.d, RN.LOCK), "w").write("999999999")                # left behind by a process that is gone
        self.assertNotIn("skipped", RN.once(self.d))

class CitizenV13(Citizen):
    def test_partial_photo_is_not_a_full_match(self):
        self.run_reader({U1:[reply(),reply()]}); self.submit()
        self.assertEqual(CZ.run(self.d,backend=Be(reply(reg=None,acc=None,parties={'AA':150})))['unreadable'],1)
    def test_wrong_unit_never_matches(self):
        self.run_reader({U1:[reply(),reply()]}); self.submit()
        self.assertEqual(CZ.run(self.d,backend=Be(reply(code=U2)))['unreadable'],1)
    def test_recompare_after_portal_update(self):
        self.run_reader({U1:[reply(),reply()]}); self.submit()
        self.assertEqual(CZ.run(self.d,backend=Be(reply()))['match'],1)
        db=R.open_results_db(self.d); db.execute('UPDATE pu_results SET valid=289 WHERE pu_code=?',(U1,));db.commit();db.close()
        self.assertEqual(CZ.run(self.d,backend=None)['differs'],1)
        db=CZ.open_db(self.d);self.assertEqual(db.execute('SELECT COUNT(*) FROM citizen_compare_history').fetchone()[0],2);db.close()
