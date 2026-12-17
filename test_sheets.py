import hashlib, io, json, os, unittest
import agents as A
import capture as CP
import pulist
import results
import test_agents as TA
from test_agents import png, form


class Sheets(TA.Base):
    def send(self, area, data, figures, form_type="EC8A", capacity="citizen", party=None, how="posted"):
        sha = hashlib.sha256(data).hexdigest(); self.figs[sha] = figures
        CP.stage_stream(self.d, io.BytesIO(data), len(data), sha, 10 ** 8)
        r = CP.receive(self.d, {"receipt_code": hashlib.sha256((area + sha + form_type).encode()).hexdigest()[:30], "election": "pres2027", "pu_code": area,
                                "form_type": form_type, "capacity": capacity, "party": party, "how_seen": how, "files": [{"sha256": sha, "role": "form"}]}, self.env)
        return r["body"]["submission"], sha

    def area(self):
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,4)")
        for c, w in (("13/02/03/001", "Ward A"), ("13/02/03/002", "Ward A"), ("13/02/04/001", "Ward B"), ("13/02/04/002", "Ward B")):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", (c, "Benue", "Gboko", w, "u", 900))
        db.execute("INSERT INTO agg_totals VALUES('pres2027','ward','Benue','Gboko','Ward A',1,'t',NULL,NULL,NULL,NULL,NULL,?,NULL,NULL)", (json.dumps({"APC": 999, "LP": 160, "PDP": 80}),))
        db.commit()

    def test_capture_rules_for_forms_and_agents(self):
        with self.assertRaises(ValueError):
            self.send("13/02/03/001", png(1), form(), form_type="EC8B")                       # a ward sheet needs a ward code
        with self.assertRaises(ValueError):
            self.send("13/02/03/001", png(1), form(), capacity="party_agent", party="NOPE")    # party must be registered
        sid, _ = self.send("13/02/03", png(2), form(), form_type="EC8B", capacity="party_agent", party="LP")
        self.assertEqual(tuple(self.db().execute("SELECT form_type, capacity, party FROM capture_meta WHERE submission_id=?", (sid,)).fetchone()), ("EC8B", "party_agent", "LP"))
        with self.assertRaises(ValueError):
            CP.receive(self.d, {"receipt_code": "x" * 30, "election": "pres2027", "pu_code": "NG", "form_type": "EC8A", "how_seen": "posted", "files": [{"sha256": "a" * 64, "role": "form"}]}, self.env)

    def test_agents_of_two_parties_with_different_signed_copies(self):
        self.gate()
        self.send("13/02/03/001", png(1), form(apc=120), capacity="party_agent", party="APC", how="handed")
        self.send("13/02/03/001", png(2), form(apc=210, valid=330, used=340), capacity="party_agent", party="LP", how="handed")
        self.read(); self.run_agent("crosscheck")
        t = [p["text"] for p in self.published("crosscheck")][0]
        self.assertIn("accredited party agent's photo of a signed copy", t); self.assertIn("agents of two different parties", t)
        self.assertNotIn("APC agent", t); self.assertNotIn("LP agent", t)
        j = json.load(open(os.path.join(self.d, "public", "agents", "agents_by_party.json"))) if os.path.exists(os.path.join(self.d, "public", "agents", "agents_by_party.json")) else None
        self.run_agent("sheets")
        j = json.load(open(os.path.join(self.d, "public", "agents", "agents_by_party.json")))
        self.assertEqual(j["party_agent_photos"]["pres2027"]["EC8A"], {"APC": 1, "LP": 1})

    def test_collation_sheets_against_units_inec_lower_sheets_and_each_other(self):
        self.gate(); self.area()
        self.send("13/02/03/001", png(1), form(apc=120, lp=80, pdp=40))
        self.send("13/02/03/002", png(2), form(apc=80, lp=80, pdp=40))
        ward = dict(form(apc=100, lp=160, pdp=80)); ward["TOTAL VALID VOTES"] = 340; ward["TOTAL USED"] = 350
        self.send("13/02/03", png(3), ward, form_type="EC8B", capacity="observer")
        self.send("13/02/04", png(4), dict(ward, APC=150), form_type="EC8B", capacity="party_agent", party="PDP")
        self.send("13/02/04", png(6), dict(ward, APC=100), form_type="EC8B", capacity="observer")
        lga = dict(ward, APC=50)
        self.send("13/02", png(5), lga, form_type="EC8C", capacity="journalist")
        self.read()
        r = self.run_agent("sheets")
        kinds = {}
        for p in self.published("sheets"):
            kinds.setdefault(p["kind"], []).append(p["text"])
        self.assertTrue(any("at least 200" in t and "Ward collation sheet (EC8B) for 13/02/03" in t for t in kinds["collation_sheet_vs_units"]), kinds)
        self.assertTrue(any("APC 100 against 999" in t for t in kinds["collation_sheet_vs_inec"]))
        self.assertTrue(any("Local government collation sheet (EC8C) for 13/02" in t and "at least 100" in t for t in kinds["collation_sheet_vs_lower_sheets"]))
        self.assertTrue(any("APC 150 against 100" in t and "13/02/04" in t for t in kinds["collation_sheets_differ"]))
        for ts in kinds.values():
            for t in ts:
                A.guard(t); self.assertNotIn("PDP agent", t)
        self.assertEqual([x for x in A.readings(self.db()) if x["form_type"] != "EC8A"], [])     # sheets never enter unit-level checks
        self.changelog()
        self.run_agent("cases")
        idx = open(os.path.join(self.d, "cases", "INDEX.csv")).read()
        self.assertIn("collation sheet", idx)

    def test_nothing_from_sheets_before_the_gate(self):
        self.area()
        self.send("13/02/03/001", png(1), form(apc=120))
        self.send("13/02/03", png(3), dict(form(apc=10)), form_type="EC8B")
        self.read(); self.run_agent("sheets")
        self.assertEqual(self.published("sheets"), [])


if __name__ == "__main__":
    unittest.main()
