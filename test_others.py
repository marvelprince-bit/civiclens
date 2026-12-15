import csv
import json
import os
import unittest

import live
import others as O
import verify_chain
from test_results import Base, row

H = ["source_name", "source_type", "source_url", "as_of", "election", "level", "state", "lga", "ward", "pu_code", "metric", "party", "value", "note", "document"]


def r(**k):
    d = dict(source_name="Observer Group A", source_type="observer", source_url="https://obs.example/report", as_of="2026-12-11 17:00", election="pres", level="national",
             state="", lga="", ward="", pu_code="", metric="valid", party="", value="1000", note="", document="")
    d.update(k)
    return [d[h] for h in H]


class T(Base):
    def put(self, rows, name="o.csv"):
        p = os.path.join(self.d, name)
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(H)
            w.writerows(rows)
        return p

    def load(self, rows, **k):
        return O.load(self.d, self.put(rows), **k)


class Load(T):
    def test_loads_figures_and_publishes_a_csv_in_the_history(self):
        st = self.load([r(), r(metric="party_votes", party="aa", value="600")])
        self.assertEqual((st["new"], st["rejected"]), (2, []))
        with open(os.path.join(self.d, "public", "results", "others.csv"), encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual({x["party"] for x in rows}, {"", "AA"})
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            t = fh.read()
        self.assertTrue(verify_chain.check(t)["ok"])
        self.assertIn("not verified by CivicLens", t)

    def test_bad_rows_are_refused_with_a_reason_and_good_rows_still_load(self):
        st = self.load([r(), r(source_name=""), r(level="pu", pu_code="nonsense"), r(metric="winner"), r(value="12abc"), r(level="state"), r(source_type="cult")])
        self.assertEqual(st["new"], 1)
        self.assertEqual(len(st["rejected"]), 6)

    def test_same_figure_twice_changes_nothing_and_a_new_value_is_a_version(self):
        self.load([r()])
        self.assertEqual(self.load([r()])["unchanged"], 1)
        st = self.load([r(value="1200", as_of="2026-12-11 19:00")])
        self.assertEqual(st["changed"], 1)
        x = O.read(self.d)[0]
        self.assertEqual((x["value"], x["version"], [e["value"] for e in x["earlier"]]), (1200, 2, [1000]))
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertIn("reported a different figure", fh.read())

    def test_a_document_is_kept_write_once_and_only_its_fingerprint_is_public(self):
        with open(os.path.join(self.d, "shot.png"), "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n" + b"x" * 30)
        st = self.load([r(document="shot.png")])
        self.assertEqual(st["documents_kept"], 1)
        sha = O.read(self.d)[0]["doc_sha256"]
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", sha + ".png")))
        self.assertEqual(self.load([r(document="shot.png")])["unchanged"], 1)
        bad = self.load([r(metric="registered", document="missing.pdf"), r(metric="rejected", document="run.exe")])
        self.assertEqual(len(bad["rejected"]), 2)

    def test_personal_data_in_a_note_is_removed(self):
        self.load([r(note="call 08031234567 for details")])
        self.assertNotIn("08031234567", O.read(self.d)[0]["note"])

    def test_spreadsheet_formula_cells_are_neutralised_in_the_csv(self):
        self.load([r(source_name="=HYPERLINK(1)")])
        with open(os.path.join(self.d, "public", "results", "others.csv"), encoding="utf-8") as fh:
            self.assertTrue(list(csv.DictReader(fh))[0]["source_name"].startswith("'"))


class Compare(T):
    def test_pu_figure_is_set_beside_inecs_form_and_aggregates_are_not_judged(self):
        self.imp([row(code="24/01/01/001", valid=290), row(code="24/01/01/002", valid=190)])
        self.load([r(level="pu", pu_code="24/01/01/001", value="290"), r(level="pu", pu_code="24/01/01/002", value="500"),
                   r(level="state", state="Lagos", value="480"), r(level="pu", pu_code="24/09/09/009", value="5")])
        by = {(x["level"], x["pu_code"]): x for x in O.read(self.d)}
        self.assertEqual(by[("pu", "24/01/01/001")]["inec"], 290)
        self.assertEqual(by[("pu", "24/01/01/002")]["inec"], 190)
        self.assertIsNone(by[("pu", "24/09/09/009")]["inec"])
        st = by[("state", "")]
        self.assertEqual((st["inec"], st["inec_units"]), (480, 2))

    def test_party_votes_compare_by_party_code(self):
        self.imp([row(code="24/01/01/001", zz=200)])
        self.load([r(level="pu", pu_code="24/01/01/001", metric="party_votes", party="zz", value="200")])
        self.assertEqual(O.read(self.d)[0]["inec"], 200)


class Pages(T):
    def test_page_and_live_section_show_sources_and_never_blend_with_inec_totals(self):
        self.imp([row(code="24/01/01/001", valid=290)])
        self.load([r(level="pu", pu_code="24/01/01/001", value="999"), r(source_name="Party X", source_type="party", level="state", state="Lagos", metric="party_votes", party="AA", value="123456")])
        before = live.snapshot(self.d)["elections"]["pres"]["results"]["totals"]["valid"]
        self.assertEqual(before, 290)
        self.build()
        html = self.page("others.html")
        for s in ("Observer Group A", "Party X", "not verified by CivicLens", "INEC form: 290 (different)", "https://obs.example/report", "123,456"):
            self.assertIn(s, html)
        self.assertIn("others.html", self.page("index.html"))
        j = json.loads(self.page("data/live.json"))["elections"]["pres"]
        self.assertEqual(j["reported_by_others"]["figures_held"], 2)
        self.assertEqual([x["source"] for x in j["reported_by_others"]["headline_figures"]], ["Party X"])
        self.assertEqual(j["results"]["totals"]["valid"], 290)
        self.assertIn("others.csv", "".join(os.listdir(os.path.join(self.d, "site", "data", "results"))))

    def test_page_exists_when_nothing_is_loaded(self):
        self.imp([row()])
        self.build()
        self.assertIn("No figures have been loaded yet", self.page("others.html"))

    def test_a_hostile_source_name_and_link_cannot_inject_html(self):
        self.load([r(source_name="<script>alert(1)</script>", source_url="javascript:alert(1)")])
        self.imp([row()])
        self.build()
        html = self.page("others.html")
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("javascript:", html)


if __name__ == "__main__":
    unittest.main()
