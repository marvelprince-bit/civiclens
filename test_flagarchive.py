import json
import os

import flagarchive as FA
import irev
import results as R
from test_reader import Base, EL, U1, U2, U3, reply


class Archive(Base):
    def test_flags_are_kept_after_they_stop_being_raised_and_runs_are_recorded(self):
        self.run_reader({U1: [reply(valid=999), reply(valid=999)], U2: [reply(), reply()]})
        r1 = FA.run(self.d, EL)[0]
        self.assertGreater(r1["flags_raised"], 0)
        n1 = FA.summary(self.d)["flags_kept"]
        self.assertEqual(n1, r1["flags_raised"])
        # the same results again: nothing new, sightings go up
        r2 = FA.run(self.d, EL)[0]
        self.assertEqual(r2["new"], 0)
        self.assertEqual(r2["fingerprint"], r1["fingerprint"])
        # a correction replaces the form: old flag stays on record, marked as no longer raised
        db = R.open_results_db(self.d)
        row = dict(db.execute("SELECT * FROM pu_results WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (EL, U1)).fetchone())
        row["version"] += 1
        row["valid"], row["rejected"], row["votes_cast"] = 290, 10, 300
        row["parties"] = json.dumps({"AA": 150, "MM": 140})
        db.execute("INSERT INTO pu_results(%s) VALUES(%s)" % (",".join(row), ",".join("?" * len(row))), list(row.values()))
        db.commit()
        db.close()
        r3 = FA.run(self.d, EL)[0]
        self.assertGreaterEqual(r3["no_longer_raised_but_kept"], 1)
        s = FA.summary(self.d)
        self.assertGreaterEqual(s["no_longer_raised"], 1)
        self.assertGreaterEqual(s["flags_kept"], n1)
        self.assertEqual(s["runs"], 3)
        self.assertEqual(s["signal_records"], 9)

    def test_find_and_public_counts_carry_no_unit_codes(self):
        self.run_reader({U1: [reply(valid=999), reply(valid=999)]})
        FA.run(self.d, EL)
        rows = FA.find(self.d, pu=U1)
        self.assertTrue(rows)
        self.assertTrue(all(x["pu_code"] == U1 for x in rows))
        txt = open(os.path.join(self.d, "public", "results", "flag_archive_counts.csv"), encoding="utf-8").read()
        self.assertNotIn(U1, txt)
        self.assertIn("kept_in_archive", txt)


class Gaps(Base):
    def test_units_with_no_copy_or_one_copy_are_flagged_as_coverage_gaps_and_kept(self):
        db = R.open_results_db(self.d)
        for c in (U1, U2, U3, "13/02/03/099"):
            db.execute("INSERT OR REPLACE INTO pu_units VALUES(?,?,?,?,?,?)", (EL, c, "Ekiti", "Efon", "Efon III", "x"))
        db.commit()
        db.close()
        self.run_reader({U1: [reply(), reply()]})
        FA.run(self.d, EL)
        g1 = FA.find(self.d, code="G1")
        g2 = FA.find(self.d, code="G2")
        self.assertIn("13/02/03/099", [x["pu_code"] for x in g1])
        self.assertIn(U1, [x["pu_code"] for x in g2])
        self.assertTrue(all(x["tier1"] == 0 for x in g1 + g2))
        txt = open(os.path.join(self.d, "public", "results", "flag_archive_counts.csv"), encoding="utf-8").read()
        self.assertIn("G1", txt)
