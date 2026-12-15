import json
import os
import unittest

import live
import results as R
from test_results import Base, row


class Snap(Base):
    def test_sums_and_parties_are_plain_and_alphabetical(self):
        self.imp([row(code="24/01/01/001", reg=500, acc=300, valid=290, rej=10, cast=300, zz=200, aa=50, mm=40),
                  row(code="24/01/01/002", reg=400, acc=200, valid=190, rej=10, cast=200, zz=100, aa=60, mm=30)])
        e = live.snapshot(self.d)["elections"]["pres"]["results"]
        self.assertEqual(e["units_with_figures"], 2)
        self.assertEqual(e["totals"]["registered"], 900)
        self.assertEqual(e["totals"]["valid"], 480)
        names = [p["party"] for p in e["parties_alphabetical"]]
        self.assertEqual(names, sorted(names))
        self.assertEqual({p["party"]: p["votes"] for p in e["parties_alphabetical"]}["ZZ"], 300)
        self.assertNotIn("winner", json.dumps(live.snapshot(self.d)).lower())

    def test_a_unit_that_does_not_add_up_is_counted_not_hidden(self):
        self.imp([row(code="24/01/01/001"), row(code="24/01/01/002", valid=999)])
        e = live.snapshot(self.d)["elections"]["pres"]["results"]
        self.assertEqual(e["units_whose_figures_do_not_add_up_as_printed"], 1)
        self.assertEqual(e["units_with_figures"], 2)

    def test_figures_not_from_inec_are_left_out_of_the_totals(self):
        self.imp([row(code="24/01/01/001")])
        db = self.db()
        db.execute("UPDATE pu_results SET source='other' WHERE pu_code='24/01/01/001'")
        db.commit()
        db.close()
        e = live.snapshot(self.d)["elections"]["pres"]["results"]
        self.assertEqual((e["units_with_figures"], e["units_not_counted_here"], e["totals"]["valid"]), (0, 1, 0))

    def test_a_changed_form_is_counted_and_the_latest_figures_are_used(self):
        self.imp([row(code="24/01/01/001", valid=290, rej=10, cast=300, zz=200, aa=50, mm=40)])
        self.imp([row(code="24/01/01/001", valid=280, rej=20, cast=300, zz=190, aa=50, mm=40)])
        e = live.snapshot(self.d)["elections"]["pres"]["results"]
        self.assertEqual((e["units_with_changed_figures"], e["totals"]["valid"]), (1, 280))

    def test_shares_gap_turnout_and_coverage_are_plain_arithmetic_with_coverage_beside_them(self):
        self.imp([row(code="24/01/01/001", reg=500, acc=300, valid=290, rej=10, cast=300, zz=200, aa=50, mm=40),
                  row(code="24/01/01/002", reg=500, acc=200, valid=190, rej=10, cast=200, zz=100, aa=60, mm=30)])
        a = live.snapshot(self.d)["elections"]["pres"]["results"]["analysis"]
        self.assertEqual([(x["party"], x["votes"]) for x in a["shares_ranked"]], [("ZZ", 300), ("AA", 110), ("MM", 70)])
        self.assertEqual([x["share_of_valid_percent"] for x in a["shares_ranked"]], [62.5, 22.92, 14.58])
        self.assertEqual((a["lead"]["highest"], a["lead"]["second"], a["lead"]["votes"], a["lead"]["points"], a["lead"]["tie"]), ("ZZ", "AA", 190, 39.58, False))
        self.assertEqual((a["turnout_percent"], a["rejected_percent_of_votes_cast"], a["valid_votes_behind_shares"]), (50.0, 4.0, 480))
        self.assertEqual(a["coverage"]["units_confirmed"], 2)
        j = json.dumps(live.snapshot(self.d)).lower()
        for w in ("winner", "winning", "projected to", "declared"):
            self.assertNotIn(w, j)

    def test_ties_ties_and_single_party_have_no_invented_leader(self):
        self.imp([row(code="24/01/01/001", zz=100, aa=100, mm=90, valid=290)])
        a = live.snapshot(self.d)["elections"]["pres"]["results"]["analysis"]
        self.assertTrue(a["lead"]["tie"])
        self.assertEqual(a["lead"]["votes"], 0)
        self.assertEqual([x["party"] for x in a["shares_ranked"][:2]], ["AA", "ZZ"])         # tie broken alphabetically, never by chance
        self.assertIsNone(live.analyse([])["lead"])

    def test_by_state_table_and_history_only_grow_when_numbers_change(self):
        self.imp([row(state="Lagos", code="24/01/01/001"), row(state="Ogun", code="25/01/01/001", zz=10, aa=200, mm=80)])
        live.write(self.d)
        live.write(self.d)
        with open(os.path.join(self.d, "public", "live_history.jsonl"), encoding="utf-8") as fh:
            self.assertEqual(len(fh.readlines()), 1)
        self.imp([row(state="Lagos", code="24/01/01/002", zz=5, aa=5, mm=5, valid=15, rej=0, cast=15, acc=15)])
        s = live.write(self.d)
        self.assertEqual(len(s["history"]["pres"]), 2)
        bs = {x["area"]: x for x in s["elections"]["pres"]["results"]["by_state"]}
        self.assertEqual((bs["Lagos"]["units"], bs["Ogun"]["highest"]["party"]), (2, "AA"))
        self.assertTrue(s["history"]["pres"][1]["valid"] > s["history"]["pres"][0]["valid"])

    def test_unconfirmed_ai_readings_never_enter_the_shares(self):
        self.imp([row(code="24/01/01/001")])
        db = self.db()
        db.execute("UPDATE pu_results SET source='inec-form-ai'")
        db.commit()
        db.close()
        r = live.snapshot(self.d)["elections"]["pres"]["results"]
        self.assertEqual(r["analysis"]["shares_ranked"], [])
        self.assertEqual(r["analysis"]["coverage"]["units_read_by_ai_unconfirmed"], 1)
        self.assertEqual(r["read_by_ai_awaiting_confirmation"]["units"], 1)

    def test_empty_workspace_gives_an_empty_snapshot(self):
        s = live.snapshot(self.d)
        self.assertEqual(s["elections"], {})

    def test_write_is_atomic_and_valid_json(self):
        live.write(self.d)
        p = os.path.join(self.d, "public", "live.json")
        self.assertTrue(json.load(open(p))["generated_at"])
        self.assertFalse(os.path.exists(p + ".tmp"))


class Page(Base):
    def test_site_has_the_live_page_script_and_data_with_no_inline_script(self):
        self.imp([row()])
        self.build()
        html = self.page("live.html")
        self.assertIn('<script src="live.js"></script>', html)
        self.assertIn("connect-src &#x27;self&#x27;", html)
        self.assertNotIn("<script>", html)
        self.assertIn("not a projection and not a call", html)
        self.assertEqual(json.loads(self.page("data/live.json"))["elections"]["pres"]["results"]["units_with_figures"], 1)
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "live.js")))
        self.assertIn('href="live.html"', self.page("index.html"))



class Forms(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        import test_irev as T
        self.T = T
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources.starter.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["inc-s3-cache.incportals.com"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        self.folder = os.path.join(self.d, "saved")
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "ward1.txt"), "w", encoding="utf-8") as fh:
            fh.write(T.ward_file())

    def test_watch_loads_a_saved_file_once_and_counts_the_forms(self):
        live.watch(self.d, every=0, folder=self.folder, election="ekiti-governorship-2026", rounds=2)
        with open(os.path.join(self.d, "public", "live.json"), encoding="utf-8") as fh:
            f = json.load(fh)["elections"]["ekiti-governorship-2026"]["forms"]
        self.assertEqual((f["units_listed"], f["with_form"], f["units_with_new_version"]), (10, 10, 0))
        self.assertEqual(f["latest_upload"][:10], "2026-06-20")
        self.assertEqual(sum(x["forms"] for x in f["uploads_by_hour"]), 10)

    def test_a_bad_round_does_not_stop_the_watch(self):
        os.remove(os.path.join(self.d, "sources.json"))
        live.watch(self.d, every=0, folder=self.folder, rounds=2)


if __name__ == "__main__":
    unittest.main()
