import csv
import datetime as dt
import json
import os
import random
import tempfile
import unittest

import ec8a_audit as e


def form(**kw):
    f = {"pu_code": "PU1", "state": "S1", "lga": "", "ward": "", "registered": 500, "accredited": 200, "cast": 198,
         "valid": 190, "rejected": 8, "votes": {"A": 100, "B": 60, "C": 30}, "valid_words": None, "stamp": None,
         "signature": None, "upload_ts": None, "image_sha256": None, "bvas_accredited": None, "row": 2}
    f.update(kw)
    return f


def codes(f, close=None):
    return {c for c, _ in e.check_form(f, close)}


class Stats(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(e.chi2_sf(16.919, 9), 0.05, places=3)
        self.assertAlmostEqual(e.chi2_sf(3, 2), 0.22313, places=4)
        self.assertAlmostEqual(e.normal_sf(1.645), 0.05, places=3)

    def test_wilson_bounds(self):
        lo, hi = e.wilson(0, 100)
        self.assertEqual(lo, 0.0)
        self.assertTrue(0 < hi < 0.05)


class FormChecks(unittest.TestCase):
    def test_clean_form_has_no_flags(self):
        self.assertEqual(codes(form()), set())

    def test_each_arithmetic_check(self):
        self.assertIn("A1", codes(form(votes={"A": 100, "B": 60, "C": 31})))
        self.assertIn("A2", codes(form(rejected=9)))
        self.assertIn("A3", codes(form(accredited=150)))
        self.assertIn("A4", codes(form(registered=150, accredited=190, cast=150, valid=142)))
        self.assertIn("A7", codes(form(registered=150, accredited=500, cast=198)))
        self.assertIn("A6", codes(form(valid_words=180)))

    def test_procedural_and_xsrc(self):
        self.assertEqual(codes(form(stamp=False, signature=False)), {"D1", "D2"})
        self.assertEqual(codes(form(stamp=None)), set())
        close = dt.datetime(2000, 1, 1, 14, 30)
        self.assertIn("D5", codes(form(upload_ts=dt.datetime(2000, 1, 1, 12, 0)), close))
        self.assertNotIn("D5", codes(form(upload_ts=dt.datetime(2000, 1, 1, 16, 0)), close))
        self.assertIn("X1", codes(form(bvas_accredited=195)))
        self.assertNotIn("X1", codes(form(bvas_accredited=200)))

    def test_cross_form(self):
        a = form(pu_code="A", image_sha256="x" * 64, cast=198)
        b = form(pu_code="B", image_sha256="x" * 64)
        flags = e.cross_form_checks([a, b], ["A", "B", "C"])
        self.assertTrue(all("D3" in {c for c, _ in flags[i]} for i in (0, 1)))
        self.assertTrue(all("D4" in {c for c, _ in flags[i]} for i in (0, 1)))
        small = [form(pu_code="A", cast=40), form(pu_code="B", cast=40)]
        self.assertNotIn(0, e.cross_form_checks(small, ["A", "B", "C"]))
        dup = e.cross_form_checks([form(pu_code="Z"), form(pu_code="Z", cast=1)], ["A", "B", "C"])
        self.assertIn("D6", {c for c, _ in dup[0]})


class Loading(unittest.TestCase):
    def _write(self, rows, header=None):
        header = header or e.REQUIRED + ["votes_A", "votes_B"]
        fd, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(fd, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        self.addCleanup(os.remove, path)
        return path

    def test_bad_rows_reported_not_dropped_silently(self):
        path = self._write([["P1", "S", 100, 50, 50, 48, 2, 30, 18],
                            ["P2", "S", 100, 50, "x", 48, 2, 30, 18],
                            ["P3", "S", 100, 50, -5, 48, 2, 30, 18],
                            ["", "S", 100, 50, 50, 48, 2, 30, 18]])
        forms, party, errors, _ = e.load_forms(path)
        self.assertEqual(len(forms), 1)
        self.assertEqual([x["row"] for x in errors], [3, 4, 5])

    def test_missing_columns_raise(self):
        path = self._write([], header=["pu_code", "state"])
        with self.assertRaises(ValueError):
            e.load_forms(path)

    def test_thousands_separators(self):
        path = self._write([["P1", "S", "1,200", 500, 500, 480, 20, 300, 180]])
        forms, _, errors, _ = e.load_forms(path)
        self.assertEqual(forms[0]["registered"], 1200)
        self.assertEqual(errors, [])


class DatasetTests(unittest.TestCase):
    def test_integer_turnout_detects_fabrication(self):
        forms = e.make_world(4000, 3, noise=False)
        rng = random.Random(1)
        e.inject("I5", forms, 0.10, rng)
        self.assertLess(e.test_integer_turnout(forms)["p"], 1e-6)

    def test_heaping_detects_rounding(self):
        forms = e.make_world(4000, 4, noise=False)
        e.inject("I6", forms, 0.20, random.Random(2))
        self.assertLess(e.test_heaping(forms)["p"], 1e-6)

    def test_clean_worlds_rarely_flag(self):
        hits = 0
        for s in range(40):
            forms = e.make_world(1500, 500 + s, noise=False)
            _, tests = e.analyze(forms, list(forms[0]["votes"]), e.SIM_CLOSE)
            hits += len(e.dataset_signals(tests, 0.001))
        self.assertLessEqual(hits, 1)


class Harness(unittest.TestCase):
    def test_perfect_forms_have_no_tier1_flags(self):
        for s in range(15):
            forms = e.make_world(1500, 900 + s, noise=False)
            flags, _ = e.analyze(forms, list(forms[0]["votes"]), e.SIM_CLOSE)
            self.assertFalse([i for i, it in flags.items() if any(c in e.TIER1 for c, _ in it)])

    def test_world_is_deterministic(self):
        a = e.make_world(300, 11)
        b = e.make_world(300, 11)
        self.assertEqual([f["votes"] for f in a], [f["votes"] for f in b])

    def test_consistent_stuffing_needs_bvas(self):
        forms = e.make_world(3000, 21, noise=False)
        idx = e.inject("I2", forms, 0.10, random.Random(5))
        order = list(forms[0]["votes"])
        with_b, _ = e.analyze(forms, order, e.SIM_CLOSE)
        without_b, _ = e.analyze(e._strip_bvas(forms), order, e.SIM_CLOSE)
        t1 = lambda fl: {i for i, it in fl.items() if any(c in e.TIER1 for c, _ in it)}
        self.assertEqual(len(t1(with_b) & idx), len(idx))
        self.assertLess(len(t1(without_b) & idx), 0.1 * len(idx))

    def test_naive_stuffing_caught_without_bvas(self):
        forms = e.make_world(3000, 22, noise=False)
        idx = e.inject("I1", forms, 0.05, random.Random(6))
        flags, _ = e.analyze(e._strip_bvas(forms), list(forms[0]["votes"]), e.SIM_CLOSE)
        self.assertTrue(idx <= {i for i, it in flags.items() if any(c in e.TIER1 for c, _ in it)})


class ReportAndCLI(unittest.TestCase):
    def test_end_to_end_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as d:
            src, rep = os.path.join(d, "f.csv"), os.path.join(d, "r.json")
            self.assertEqual(e.main(["demo-data", src, "--n", "800"]), 0)
            self.assertEqual(e.main(["audit", src, "--label", "SYNTHETIC test", "--out", rep,
                                     "--flagged", os.path.join(d, "fl.csv"), "--html", os.path.join(d, "r.html"),
                                     "--polls-close", "2000-01-01T14:30:00"]), 0)
            self.assertEqual(e.main(["verify", rep]), 0)
            data = json.load(open(rep))
            self.assertTrue(all(q["status"] == "REVIEW REQUIRED" for q in data["review_queue"]))
            self.assertIn("cannot_detect", data)
            data["tier1_flagged_forms"] = 0
            json.dump(data, open(rep, "w"))
            self.assertEqual(e.main(["verify", rep]), 1)
            self.assertIn("SYNTHETIC DATA", open(os.path.join(d, "r.html")).read())


if __name__ == "__main__":
    unittest.main()
