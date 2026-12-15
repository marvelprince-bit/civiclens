import json
import os
import shutil
import tempfile
import unittest

import ocds as OC


def rel(ocid, date, value, award_value=None, tenderers=3, supplier="Alpha Ltd", signed="2027-02-10", award_date="2027-02-01", tender_end="2027-01-20", txs=(), title="Supply of cartons",
        buyer="Independent National Electoral Commission", cat="goods", cid="c1"):
    return {"ocid": ocid, "id": ocid + "-" + date, "date": date, "buyer": {"name": buyer},
            "tender": {"title": title, "numberOfTenderers": tenderers, "mainProcurementCategory": cat, "tenderPeriod": {"endDate": tender_end}},
            "awards": [{"id": "a1", "date": award_date, "value": {"amount": award_value if award_value is not None else value, "currency": "NGN"}, "suppliers": [{"name": supplier}]}],
            "contracts": [{"id": cid, "awardID": "a1", "title": title, "dateSigned": signed, "value": {"amount": value, "currency": "NGN"},
                           "implementation": {"transactions": [{"value": {"amount": t, "currency": "NGN"}} for t in txs]}}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "x", "procurement": {"buyers": ["Electoral"]}}, open(os.path.join(self.d, "sources.json"), "w"))

    def put(self, *rels, name="p.json"):
        p = os.path.join(self.d, name)
        json.dump({"releases": list(rels)}, open(p, "w"))
        return OC.load(self.d, [p])


class Checks(Base):
    def codes(self, today="2027-03-01"):
        return sorted({f["code"] for f in OC.evaluate(self.d, today)})

    def test_each_check_fires_on_its_own_pattern_and_a_clean_record_raises_nothing(self):
        self.put(rel("ocds-1", "2027-02-10", 1000, txs=[400]))
        self.assertEqual(self.codes(), [])
        self.put(rel("ocds-2", "2027-02-10", 1200, award_value=1000, tenderers=1, txs=[900, 500], signed="2027-01-25", award_date="2027-02-01"), name="b.json")
        c = self.codes()
        for k in ("P1", "P3", "P4", "P5"):
            self.assertIn(k, c)

    def test_increase_across_versions_and_no_payment_after_the_wait(self):
        self.put(rel("ocds-3", "2027-02-10", 1000, txs=[1]), rel("ocds-3", "2027-03-10", 1400, txs=[1]))
        f = [x for x in OC.evaluate(self.d, "2027-04-01") if x["code"] == "P2"]
        self.assertEqual(len(f), 1)
        self.assertIn("+40.0%", f[0]["detail"])
        self.put(rel("ocds-4", "2027-02-10", 500, signed="2026-01-01"), name="c.json")
        self.assertIn("P8", self.codes("2027-06-01"))

    def test_duplicates_and_outliers_need_the_stated_evidence(self):
        self.put(rel("ocds-5", "2027-02-10", 777, txs=[1]), rel("ocds-6", "2027-02-11", 777, txs=[1]))
        self.assertIn("P6", self.codes())
        rels = [rel("ocds-q%d" % i, "2027-02-10", 100 + i, txs=[1], title="item %d" % i) for i in range(9)] + [rel("ocds-big", "2027-02-10", 50000, txs=[1], title="big item")]
        self.put(*rels, name="d.json")
        self.assertIn("P7", self.codes())

    def test_other_buyers_are_kept_but_not_checked_when_buyers_are_listed(self):
        self.put(rel("ocds-7", "2027-02-10", 1200, award_value=1000, buyer="Some Ministry"))
        self.assertEqual(self.codes(), [])


class Keep(Base):
    def test_flags_are_kept_after_a_later_release_fixes_them_and_the_page_says_so(self):
        self.put(rel("ocds-8", "2027-02-10", 1200, award_value=1000, txs=[1]))
        OC.check(self.d, "2027-03-01")
        self.put(rel("ocds-8", "2027-03-01", 1000, award_value=1000, txs=[1]), name="e.json")
        r = OC.check(self.d, "2027-03-02")
        rows = OC.read(self.d, "P1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["still_raised"], 0)
        html = OC.page(self.d, "", "T", lambda t, ds, b, root, base, p, st, **k: b, str)["procurement.html"]
        self.assertIn("none of these lines says that anyone did anything wrong", html.lower().replace("<b>", "").replace("</b>", ""))
        self.assertIn("no longer raised (kept)", html)
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "results", "procurement_counts.csv")))

    def test_imports_are_write_once_and_scan_finds_saved_json_in_the_archive(self):
        self.put(rel("ocds-9", "2027-02-10", 100))
        self.assertEqual(self.put(rel("ocds-9", "2027-02-10", 100), name="again.json")["new_releases"], 0)
        import investigator as inv
        data = json.dumps({"releases": [rel("ocds-10", "2027-02-10", 5)]}).encode()
        h, _ = inv.store_object(self.d, data, ".json")
        db = OC.open_db(self.d)
        db.executescript("CREATE TABLE IF NOT EXISTS versions(source_id TEXT, sha256 TEXT, ext TEXT, size INTEGER, first_seen TEXT, PRIMARY KEY(source_id, sha256));")
        db.execute("INSERT INTO versions VALUES('s',?,'.json',1,'x')", (h,))
        db.commit()
        db.close()
        self.assertEqual(OC.scan(self.d)["new_releases"], 1)
        self.assertEqual(OC.scan(self.d)["documents_checked"], 0)
