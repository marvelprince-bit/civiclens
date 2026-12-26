import hashlib, io, json, os, unittest
from PIL import Image
import agents as A
import ai_reader as AI
import irev
import pulist
import results
import tabulate as TB
import test_agents as TA
from test_agents import png, form


class Tabulate(TA.Base):
    def put_form(self, code, version, data, ext, figures):
        db = self.db(); db.executescript(results.RSCHEMA + irev.SCHEMA + pulist.SCHEMA)
        sha = hashlib.sha256(data).hexdigest()
        od = os.path.join(self.d, "archive", "objects"); os.makedirs(od, exist_ok=True)
        open(os.path.join(od, sha + ext), "wb").write(data)
        seen = AI.pdf_first_page_png(data) if ext == ".pdf" else data
        self.figs[hashlib.sha256(seen).hexdigest()] = figures
        db.execute("INSERT INTO irev_forms(election,pu_code,version,seen_at,uploaded_at,form_url,form_sha256) VALUES('pres2027',?,?,'t','t',?,?)", (code, version, "https://f/%s%s" % (sha[:8], ext), sha))
        db.commit()
        return sha

    def area(self, apc_total):
        db = self.db()
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,3)")
        for i in (1, 2, 3):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", ("13/02/03/00%d" % i, "Benue", "Gboko", "Ward A", "u", 900))
        db.execute("INSERT INTO agg_totals VALUES('pres2027','ward','Benue','Gboko','Ward A',1,'t',2700,NULL,NULL,NULL,NULL,?,NULL,NULL)", (json.dumps({"APC": apc_total}),))
        db.commit()

    def test_every_uploaded_form_is_read_replacements_and_totals_are_checked(self):
        self.gate()
        b = io.BytesIO(); Image.open(io.BytesIO(png(3))).save(b, "PDF"); pdf = b.getvalue()
        self.put_form("13/02/03/001", 1, png(1), ".png", form(apc=120))
        self.put_form("13/02/03/002", 1, png(2), ".png", form(apc=100))
        self.put_form("13/02/03/002", 2, png(4), ".png", form(apc=190, valid=310, used=320))     # replaced upload, figures changed
        self.put_form("13/02/03/003", 1, pdf, ".pdf", form(apc=80))
        self.area(apc_total=500)                                  # exact sum of latest forms is 120 + 190 + 80 = 390
        self.cfg["agents"] = {"tabulate": {"workers": 4}}; self.save()
        r = self.run_agent("tabulate")
        self.assertEqual((r["read"], r["failed"], r["units_tabulated"]), (4, 0, 3))
        kinds = {p["kind"]: p["text"] for p in self.published("tabulate")}
        self.assertIn("replaced_upload_differs", kinds); self.assertIn("APC 100 against 190", kinds["replaced_upload_differs"])
        self.assertIn("tabulation_bound", kinds); self.assertIn("higher than 390", kinds["tabulation_bound"])
        csvp = os.path.join(self.d, "public", "agents", "tabulation_pres2027.csv")
        self.assertEqual(len(open(csvp).read().strip().splitlines()), 4)
        self.assertEqual(self.run_agent("tabulate")["read"], 0)                               # write-once: nothing read twice
        self.cap("13/02/03/001", png(9), form(apc=150, valid=270, used=280))                   # the posted form a witness saw
        self.read()
        self.run_agent("crosscheck")
        t = [p["text"] for p in self.published("crosscheck") if p["kind"] == "posted_form_differs_from_upload"]
        self.assertEqual(len(t), 1); self.assertIn("APC 150 against 120", t[0])

    def test_nothing_published_before_the_gate_and_mislisted_forms_left_out(self):
        TA.FORM["model-a"] = TA.FORM["model-b"] = lambda sha: {"pu_code": "13/02/03/099", "parties_printed": [], "words": {}}
        bad = form(); bad["TOTAL VALID VOTES"] = 1
        self.put_form("13/02/03/001", 1, png(1), ".png", bad)
        self.run_agent("tabulate")
        self.assertEqual(self.published("tabulate"), [])
        self.assertEqual(TB.tally(self.db()), [])


class Widest(unittest.TestCase):
    def test_confirmed_range_never_publishes_a_possible_sum(self):
        from unittest.mock import patch
        import agents, autoread
        def check(*args, partial):
            partial["LP"] = "2?"
            return True, ""
        with patch.object(agents, "confirm", check):
            for total, publish in [(29, False), (20, False), (30, True), (19, True)]:
                vals = {"LP": 21, "TOTAL VALID VOTES": total}
                c = autoread._eq("party votes add up to total valid votes", [21], total)
                good, held = autoread.confirmed_failures("", None, {}, "", vals, [c], ["LP"], allow_range=True)
                self.assertEqual((bool(good), bool(held)), (publish, not publish))

    def test_one_bad_checker_widens_the_range_but_does_not_erase_the_form(self):
        import json, sqlite3
        import ag_collation as COL
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE confirm_reads(file_sha256 TEXT, row TEXT, model TEXT, value TEXT, at TEXT)")
        def put(sha, *vals):
            for i, v in enumerate(vals):
                db.execute("INSERT INTO confirm_reads VALUES(?,?,?,?,'t')", (sha, "APC", "m%d" % i, json.dumps(v)))
            return {"sha": sha, "values": {"APC": 82}, "pu_code": sha}
        self.assertEqual(COL.widest(db, put("a", 32, 82, 82), "APC"), (32, 82))
        self.assertIsNone(COL.widest(db, put("b", 32, 33, 34), "APC"))        # no checker agrees: the form is not used
        self.assertIsNone(COL.widest(db, put("c", 82, "?", 82), "APC"))       # a wholly unclear reading: the form is not used
        areas = {"a": ("S", "L", "W", 900), "z": ("S", "L", "W", 700)}
        units = {"a": [{"values": {"APC": 82}, "submission_id": None}]}
        self.assertEqual(COL.bounds(["a", "z"], units, areas, "APC", {"a": (32, 82)})[:3], (32, 782, 1))
        self.assertEqual(COL.bounds(["a", "z"], units, areas, "APC", {"a": None})[:3], (0, 1600, 0))


if __name__ == "__main__":
    unittest.main()
