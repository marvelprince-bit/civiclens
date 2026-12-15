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


if __name__ == "__main__":
    unittest.main()
