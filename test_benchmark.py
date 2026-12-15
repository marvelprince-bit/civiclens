import csv
import json
import os

import benchmark as BM
from test_reader import Base, U1, U2, U3, reply


def write(path, head, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(rows)
    return path


class Reading(Base):
    def test_exact_match_confident_errors_and_catches_are_counted_separately(self):
        # U1: both passes right. U2: both passes agree but are WRONG (the dangerous case). U3: passes disagree and the first is wrong.
        self.run_reader({U1: [reply(), reply()], U2: [reply(valid=280, cast=290, acc=290), reply(valid=280, cast=290, acc=290)], U3: [reply(valid=111), reply(valid=290)]})
        t = write(os.path.join(self.d, "truth.csv"), ["pu_code", "registered", "accredited", "valid", "rejected", "votes_cast", "AA", "MM"],
                  [[U1, 500, 300, 290, 10, 300, 150, 140], [U2, 500, 300, 290, 10, 300, 150, 140], [U3, 500, 300, 290, 10, 300, 150, 140], ["13/02/03/004", 500, 300, 290, 10, 300, 150, 140]])
        r = BM.reading(self.d, t)
        f = r["forms"]
        self.assertEqual((f["truth_forms"], f["with_any_read"], f["not_read"]), (4, 3, 1))
        self.assertEqual((f["agreed"], f["agreed_and_all_correct"], f["agreed_but_wrong"]), (2, 1, 1))
        self.assertEqual((f["disagreed"], f["disagreed_and_would_have_been_wrong"]), (1, 1))
        self.assertEqual(r["agreed_but_wrong_rate"]["k"], 1)
        self.assertEqual(r["wrong_readings_caught_by_disagreement"]["n"], 2)
        self.assertEqual(r["per_field_exact_match"]["valid"]["n"], 3)
        self.assertEqual(r["per_field_exact_match"]["valid"]["k"], 1)
        self.assertEqual(r["per_field_exact_match"]["registered"]["k"], 3)
        self.assertIn("interval95", r["coverage"])
        self.assertGreater(r["cost"]["tokens_in"], 0)
        self.assertNotIn("overall_accuracy", json.dumps(r))

    def test_publish_writes_a_file_under_public_validation(self):
        self.run_reader({U1: [reply(), reply()]})
        t = write(os.path.join(self.d, "truth.csv"), ["pu_code", "valid"], [[U1, 290]])
        fn = BM.publish(self.d, BM.reading(self.d, t), "reading")
        self.assertTrue(os.path.exists(fn))
        self.assertIn("public", fn)


class Rediscovery(Base):
    def test_known_items_are_matched_by_unit_and_extras_are_listed_not_condemned(self):
        self.run_reader({U1: [reply(valid=999), reply(valid=999)]})
        import disc
        disc.refresh(self.d)
        k = write(os.path.join(self.d, "known.csv"), ["pu_code", "kind"], [[U1, "arithmetic"], ["13/02/03/009", "arithmetic"]])
        r = BM.rediscovery(self.d, k)
        self.assertEqual(r["per_kind"]["arithmetic"]["known"], 2)
        self.assertLessEqual(r["per_kind"]["arithmetic"]["found"], 1)
        self.assertIn("No overall percentage", r["note"])


class Blind(Base):
    def test_blind_dataset_key_fingerprint_and_scoring_by_type(self):
        out = os.path.join(self.d, "blind")
        m = BM.blind_make(out, n=1500, seed=7, fraction=0.04)
        self.assertGreater(m["planted"], 10)
        key = json.load(open(os.path.join(out, "SEALED_KEY.json")))
        self.assertNotIn("plants", open(os.path.join(out, "dataset.csv")).read())
        flagged = os.path.join(self.d, "flagged.csv")
        codes = list(key["plants"])
        write(flagged, ["pu_code"], [[c] for c in codes[: len(codes) // 2]] + [["PU999999"]])
        r = BM.blind_score(os.path.join(out, "key_fingerprint.txt"), os.path.join(out, "SEALED_KEY.json"), flagged)
        self.assertEqual(r["flagged_not_planted"], 1)
        self.assertEqual(sum(v["k"] for v in r["per_manipulation"].values()), len(codes) // 2)
        self.assertNotIn("overall", json.dumps(r).lower().replace("overall percentage", ""))

    def test_a_changed_key_is_refused(self):
        out = os.path.join(self.d, "blind")
        BM.blind_make(out, n=800, seed=3)
        p = os.path.join(out, "SEALED_KEY.json")
        k = json.load(open(p))
        k["plants"] = {}
        json.dump(k, open(p, "w"))
        write(os.path.join(self.d, "f.csv"), ["pu_code"], [["PU000001"]])
        with self.assertRaises(SystemExit):
            BM.blind_score(os.path.join(out, "key_fingerprint.txt"), p, os.path.join(self.d, "f.csv"))
