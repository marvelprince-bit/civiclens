import csv
import json
import os

import alerts as AL
import declared as DC
import incidents as IN
from test_newdata import IH, inc, put
from test_results import Base, row


class Alerts(Base):
    def test_a_changed_form_lists_previous_and_current_values_and_nothing_else(self):
        self.imp([row(valid=290), row(code="24/01/01/002", valid=100)])
        self.assertEqual(AL.collect(self.d), [])
        self.imp([row(valid=295, cast=305, acc=305), row(code="24/01/01/002", valid=100)])
        a = AL.collect(self.d)
        by = {x["field"]: x for x in a}
        self.assertEqual((by["valid votes"]["previous"], by["valid votes"]["current"]), ("290", "295"))
        self.assertTrue(all(x["where"] == "24/01/01/001" for x in a))
        self.assertTrue(all(x["source"].startswith("https://inec.example.org") for x in a))
        self.assertTrue(all(x["version_from"] == 1 and x["version_to"] == 2 for x in a))

    def test_party_votes_are_listed_per_party(self):
        self.imp([row(zz=200)])
        self.imp([row(zz=230)])
        by = {x["field"]: x for x in AL.collect(self.d)}
        p = [k for k in by if k.startswith("votes: ")]
        self.assertEqual(len(p), 1)
        self.assertEqual((by[p[0]]["previous"], by[p[0]]["current"]), ("200", "230"))

    def test_other_sources_and_versioned_records_alert_too(self):
        IN.load(self.d, put(self.d, "i.csv", IH, [inc(count="12")]))
        IN.load(self.d, put(self.d, "i.csv", IH, [inc(count="20", as_of="2027-01-16 21:00")]))
        a = [x for x in AL.collect(self.d) if x["area"] == "Incident count"]
        self.assertIn(("12", "20"), [(x["previous"], x["current"]) for x in a])

    def test_ids_are_stable_and_files_are_written(self):
        self.imp([row(valid=290)])
        self.imp([row(valid=295, cast=305, acc=305)])
        ids = [x["alert_id"] for x in AL.collect(self.d)]
        self.assertEqual(ids, [x["alert_id"] for x in AL.collect(self.d)])
        self.assertEqual(len(set(ids)), len(ids))
        AL.write(self.d)
        j = json.load(open(os.path.join(self.d, "public", "alerts.json")))
        self.assertEqual(j["total"], len(ids))
        with open(os.path.join(self.d, "public", "results", "alerts.csv"), encoding="utf-8") as fh:
            self.assertEqual(len(list(csv.DictReader(fh))), len(ids))
        self.assertIn("<feed", open(os.path.join(self.d, "public", "alerts.xml"), encoding="utf-8").read())

    def test_page_and_feed_are_on_the_site_and_never_call_or_rank_anything(self):
        self.imp([row(valid=290)])
        self.imp([row(valid=295, cast=305, acc=305)])
        self.build()
        t = self.page("alerts.html").lower()
        self.assertIn("previous", t)
        self.assertIn("295", t)
        for w in ("winner", "winning", "declared", "leading", "ahead"):
            self.assertNotIn(w, t)
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "data", "alerts.xml")))
        self.assertIn("alerts.html", self.page("index.html"))

    def test_empty_ledger_gives_an_honest_empty_page(self):
        self.imp([row()])
        self.build()
        self.assertIn("No value has changed", self.page("alerts.html"))


import test_irev as TI


class IrevAlerts(TI.Base):
    def test_new_and_replaced_irev_forms_are_alerts(self):
        import irev as I
        I.ingest(self.d, [self.f], "e")
        a = AL.collect(self.d)
        self.assertEqual(len([x for x in a if x["area"] == "IReV form (new upload)"]), 10)
        self.assertEqual([x for x in a if x["area"] == "IReV form (replaced)"], [])
        u2 = list(TI.UNITS)
        u2[0] = (36922, "13/02/03/005", u2[0][2], u2[0][3], 36912, "aaaaaaaa-1335-4478-aba6-7a530f892c68", "2026-06-21T01:00:00.000Z")
        f2 = os.path.join(self.d, "ward2.txt")
        self.put(f2, TI.ward_file(u2))
        I.ingest(self.d, [f2], "e")
        r = [x for x in AL.collect(self.d) if x["area"] == "IReV form (replaced)"]
        self.assertTrue(r)
        self.assertTrue(all(x["where"] == "13/02/03/005" and x["version_from"] == 1 and x["version_to"] == 2 for x in r))
        self.assertIn("form link", {x["field"] for x in r})
