import hashlib, io, json, os, random, unittest
from PIL import Image, ImageDraw
import agents as A
import capture as CP
import docforensics as DF
import gaps as G
import method
import patterns
import pulist
import results
import test_agents as TA
from test_agents import png, form


def noise(w=900, h=700, seed=1):
    rnd = random.Random(seed)
    im = Image.new("L", (w, h))
    im.putdata([rnd.randint(0, 255) for _ in range(w * h)])
    return im.convert("RGB")


class Forensics(unittest.TestCase):
    def test_editing_software_and_copied_region_are_leads(self):
        im = Image.new("RGB", (800, 600), "white")
        ex = Image.Exif(); ex[305] = "Adobe Photoshop 25.0"
        b = io.BytesIO(); im.save(b, "JPEG", exif=ex.tobytes()); facts, leads = DF.examine(b.getvalue())
        self.assertIn("editing_software", [l["kind"] for l in leads]); self.assertIsNotNone(facts.get("jpeg_quality_estimate"))
        im = noise()
        im.paste(im.crop((100, 100, 260, 260)), (500, 350))
        b = io.BytesIO(); im.save(b, "PNG"); facts, leads = DF.examine(b.getvalue())
        self.assertIn("repeated_region", [l["kind"] for l in leads]); self.assertEqual(facts["copy_move"]["offset"], [400, 250])

    def test_a_printed_grid_alone_is_not_a_lead(self):
        im = Image.new("RGB", (900, 700), "white"); d = ImageDraw.Draw(im)
        for x in range(0, 900, 40): d.line([(x, 0), (x, 700)], fill="black", width=2)
        for y in range(0, 700, 40): d.line([(0, y), (900, y)], fill="black", width=2)
        b = io.BytesIO(); im.save(b, "PNG")
        self.assertNotIn("repeated_region", [l["kind"] for l in DF.examine(b.getvalue())[1]])


class Agents(TA.Base):
    def test_forensics_agent_visual_leads_field_checks_and_public_counts_only(self):
        TA.VIS["model-a"] = TA.VIS["model-b"] = lambda sha: {"corrected_rows": ["APC"], "stamp_present": False, "presiding_officer_signature_present": True, "cut_torn_or_incomplete": False}
        for i in range(5):
            data = png(20 + i); sha = hashlib.sha256(data).hexdigest(); self.figs[sha] = form()
            CP.stage_stream(self.d, io.BytesIO(data), len(data), sha, 10 ** 8)
            CP.receive(self.d, {"receipt_code": hashlib.sha256(b"r%d" % i).hexdigest()[:30], "election": "pres2027", "pu_code": "13/02/03/%03d" % (i + 1), "how_seen": "posted",
                                "files": [{"sha256": sha, "role": "form"}], "client": {"connection": "same-connection"},
                                "location": {"lat": 7.3 + (0.1 if i == 1 else 0), "lon": 8.9}}, self.env)
        data = png(40); sha = hashlib.sha256(data).hexdigest(); self.figs[sha] = form()
        CP.stage_stream(self.d, io.BytesIO(data), len(data), sha, 10 ** 8)
        CP.receive(self.d, {"receipt_code": hashlib.sha256(b"q").hexdigest()[:30], "election": "pres2027", "pu_code": "13/02/03/002", "how_seen": "posted", "files": [{"sha256": sha, "role": "form"}],
                            "location": {"lat": 7.3, "lon": 8.9}}, self.env)
        r = self.run_agent("forensics")
        self.assertEqual(r["examined"], 6)
        db = self.db()
        kinds = {k for (lj,) in db.execute("SELECT leads FROM forensic_exams") for k in [l["kind"] for l in json.loads(lj)]}
        self.assertTrue({"corrections_seen", "stamp_missing"} <= kinds, kinds)
        field = {r[0] for r in db.execute("SELECT kind FROM field_leads")}
        self.assertEqual(field, {"rapid_batch", "witnesses_far_apart"})
        s = json.load(open(os.path.join(self.d, "public", "agents", "forensics_summary.json")))
        self.assertEqual(s["examined"], 6); self.assertNotIn("13/02/03", json.dumps(s))
        self.assertEqual(self.published("forensics"), [])

    def load_units(self, rows, registered=500):
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,?)", (len(rows),))
        for i, (apc, lp, pdp, used) in enumerate(rows):
            code = "13/02/03/%03d" % i
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", (code, "Benue", "Gboko", "Ward A", "u", registered))
            db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                       "VALUES('pres2027',?,1,'t','t',?,?,?,0,?,?,'',NULL,'inec','[]','ok')", (code, registered, used, apc + lp + pdp, used, json.dumps({"APC": apc, "LP": lp, "PDP": pdp})))
        db.commit()

    def test_patterns_gaps_and_method(self):
        rows = [(120, 80, 40, 240), (120, 80, 40, 240), (90, 60, 30, 180), (300, 200, 100, 600)] + [(100 + i, 50, 20, 170 + i) for i in range(8)]
        self.load_units(rows)
        r = self.run_agent("patterns")
        texts = {p["kind"]: p["text"] for p in self.published("patterns")}
        self.assertIn("13/02/03/000, 13/02/03/001", texts["repeated_figures"]); self.assertIn("600 ballots used against 500 registered", texts["over_capacity"])
        pj = json.load(open(os.path.join(self.d, "public", "agents", "patterns_pres2027.json")))
        self.assertIn("Benue", pj["by_state"]); self.assertIn("caution", pj)
        self.run_agent("gaps")
        gj = json.load(open(os.path.join(self.d, "public", "agents", "gaps_pres2027.json")))
        self.assertEqual(gj["national_grade"], "C")
        self.assertTrue(any("no collated ward total" in g["gap"] for g in gj["open_gaps"]))
        self.assertEqual([G.grade(10, 10, 1, False, True), G.grade(10, 10, 0, False, True), G.grade(10, 7, 0, False, True), G.grade(10, 10, 5, True, True), G.grade(10, 0, 0, False, False)],
                         ["A", "B", "D", "D", "E"])
        db = self.db()
        m, new = method.record(self.d, db); db.commit()
        self.assertTrue(new); self.assertEqual(len(m["detectors"]), len(method.DETECTORS))
        self.assertFalse(method.record(self.d, db)[1])
        self.cfg["agents"] = {"reuse": {"max_distance_bits": 8}}; self.save()
        m2, new = method.record(self.d, db); db.commit()
        self.assertTrue(new)
        self.assertTrue(any("reused_photo" in p["text"] for p in self.published("method")))


if __name__ == "__main__":
    unittest.main()
