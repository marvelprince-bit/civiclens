import json, os, unittest
import agents as A
import ladder as L
import lean
import pulist, results
import reported_totals as RT
import test_agents as TA
import test_sheets as TS
from test_agents import png, form


class Ladder(TA.Base):
    """Two wards (Ward A 13/02/03, Ward B 13/02/04) of two units each in Gboko, Benue."""
    send = TS.Sheets.send

    def setUp(self):
        super().setUp()
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,4)")
        for c, w in (("13/02/03/001", "Ward A"), ("13/02/03/002", "Ward A"), ("13/02/04/001", "Ward B"), ("13/02/04/002", "Ward B")):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", (c, "Benue", "Gboko", w, "u", 900))
        db.commit(); RT.open_db(self.d).close()

    def go(self):
        self.read(); db = A.open_db(self.d)
        try:
            L.ladder(self.d, db, self.env, force=True); db.commit()
        finally:
            db.close()
        return self.j("ladder_pres2027.json"), {s["code"]: s for s in self.j("ladder/pres2027_benue.json")["steps"]}

    def j(self, n):
        return json.load(open(os.path.join(self.d, "public", "agents", n)))

    def unit(self, i, pu, **k):
        self.send(pu, png(i), form(**k))

    def ward(self, **k):
        return dict(form(**dict(dict(acc=600, rej=20), **k)))             # two units of 300 accredited and 10 rejected

    def announce(self, text, kind="livestream", url="https://tv.example/live", **k):
        import hashlib
        data = text.encode(); sha = hashlib.sha256(data).hexdigest(); od = os.path.join(self.d, "archive", "objects"); os.makedirs(od, exist_ok=True)
        open(os.path.join(od, sha + ".txt"), "wb").write(data)
        db = RT.open_db(self.d)
        RT.add_report(db, self.d, dict({"election": "pres2027", "level": "ward", "state": "Benue", "lga": "Gboko", "ward": "Ward A", "source_kind": kind, "url": url, "source_sha256": sha, "quote": text}, **k), "t")
        db.commit(); db.close()

    def test_the_first_step_that_does_not_add_up_is_the_ward_and_not_the_levels_above_it(self):
        self.gate()
        for i, pu in enumerate(("13/02/03/001", "13/02/03/002", "13/02/04/001", "13/02/04/002")):
            self.unit(i + 1, pu, apc=100, lp=50, pdp=20)
        self.send("13/02/03", png(11), self.ward(apc=300, lp=100, pdp=40, reg=1800), form_type="EC8B", capacity="observer")       # the units give APC 200
        self.send("13/02/04", png(12), self.ward(apc=200, lp=100, pdp=40, reg=1800), form_type="EC8B", capacity="observer")
        self.send("13/02", png(13), self.ward(apc=500, lp=200, pdp=80, reg=3600, acc=1200, rej=40), form_type="EC8C", capacity="observer")          # adds up from the wards, not from the units
        j, s = self.go()
        self.assertEqual((s["13/02/03"]["status"], s["13/02/04"]["status"], s["13/02"]["status"]), (L.BREAKS, L.FITS, L.BREAKS))
        self.assertIn("The sheet shows 300 for APC; 2 of 2 polling unit sheets add up to 200.", s["13/02/03"]["say"])
        self.assertEqual([(b["code"], b["first"]) for b in j["breaks"]], [("13/02/03", True), ("13/02", False)])
        p = L.page(self.d); self.assertIn("First step that does not add up: 1 place", p); self.assertIn("Ward A", p)
        A.guard(L.page(self.d, "pres2027", "benue"))

    def test_missing_sheets_are_counted_and_never_estimated(self):
        self.gate(); self.unit(1, "13/02/03/001", apc=100)
        self.send("13/02/03", png(11), self.ward(apc=400), form_type="EC8B")
        _, s = self.go(); a = s["13/02/03"]
        self.assertEqual((a["status"], a["sheets"], a["units"]), (L.WAITS, 1, 2)); self.assertIn("1 of 2 polling unit sheets add up to at least 100 and allow at most 1,000", a["say"])
        self.assertEqual(s["13/02/04"]["say"], "Nobody has shown this figure yet.")

    def test_a_figure_that_no_missing_sheet_could_explain_breaks_even_with_sheets_missing(self):
        self.gate(); self.unit(1, "13/02/03/001", apc=100)
        self.send("13/02/03", png(11), self.ward(apc=90), form_type="EC8B")
        self.assertEqual(self.go()[1]["13/02/03"]["status"], L.BREAKS)

    def test_what_is_said_depends_on_where_the_figure_came_from(self):
        self.gate(); self.unit(1, "13/02/03/001", apc=100); self.unit(2, "13/02/03/002", apc=100)
        self.announce("Gboko, Ward A: APC scored 260 votes.", totals={"votes for APC": 260})
        self.assertIn("The announced figure, from a recording, is 260 for APC", self.go()[1]["13/02/03"]["say"])
        self.announce("Gboko, Ward B: APC scored 260 votes.", kind="news", url="https://news.example/a", ward="Ward B", totals={"votes for APC": 260})
        self.assertIn("Reported, not verified: 260 for APC", self.go()[1]["13/02/04"]["say"])

    def test_a_local_government_announced_on_air_is_checked_against_the_unit_sheets_with_no_ward_figure(self):
        self.gate()
        for i, pu in enumerate(("13/02/03/001", "13/02/03/002", "13/02/04/001", "13/02/04/002")):
            self.unit(i + 1, pu, apc=100)
        self.announce("Gboko local government: APC scored 700 votes, LP scored 320 votes, total valid votes 1020.", level="lga", ward="", totals={"votes for APC": 700, "votes for LP": 320, "valid": 1020})
        j, s = self.go(); self.assertEqual(s["13/02"]["status"], L.BREAKS); self.assertEqual([b["code"] for b in j["breaks"] if b["first"]], ["13/02"])
        self.assertEqual(j["levels"]["ward"]["not_obtained"], 2)

    def test_matching_copies_from_rival_agents_are_noted_without_naming_a_party(self):
        self.gate(); self.unit(1, "13/02/03/001"); w = self.ward(apc=150)
        self.send("13/02/03", png(11), w, form_type="EC8B", capacity="party_agent", party="APC"); self.send("13/02/03", png(12), w, form_type="EC8B", capacity="party_agent", party="LP")
        _, s = self.go(); a = s["13/02/03"]; self.assertEqual((a["copies"], a["rival_agents"]), (2, True))
        self.assertNotIn("party_agent", json.dumps(a)); self.assertIn("2 matching copies including agents of rival parties", L.page(self.d, "pres2027", "benue", "13/02"))

    def test_before_the_reading_test_only_fingerprints_and_counts_are_public(self):
        self.unit(1, "13/02/03/001", apc=123, lp=77)
        j, s = self.go()
        everything = "".join(open(os.path.join(r, f)).read() for r, _, fs in os.walk(os.path.join(self.d, "public")) for f in fs if "ladder" in r + f or "sealed" in r) + L.page(self.d) + L.page(self.d, "pres2027", "benue")
        self.assertNotIn("123", everything.replace(j["last_batch"], "")); self.assertIn("Figures are not shown yet", everything)
        self.assertIsNone(j["who_gains"]); self.assertEqual(j["breaks"], [])
        f = self.j("sealed/%s.json" % j["last_batch"][:32]); self.assertFalse(f["open"]); self.assertNotIn("sum", f["wards"][0]); self.assertEqual(L.verify_batch(f), [])

    def test_the_sum_is_sealed_first_opened_later_and_cannot_be_changed(self):
        self.unit(1, "13/02/03/001", apc=100); self.unit(2, "13/02/03/002", apc=100)
        j, _ = self.go(); b = j["last_batch"]; self.assertIn(b, self.changelog())
        self.assertEqual(self.go()[0]["last_batch"], b)                                   # nothing new: nothing sealed again
        self.send("13/02/03", png(11), self.ward(apc=300), form_type="EC8B"); self.gate()
        _, s = self.go(); z = s["13/02/03"]["sealed"]; self.assertEqual((z["batch"], z["sheets"], z["sums"]["APC"]), (b, 2, 200))
        f = self.j("sealed/%s.json" % b[:32]); self.assertTrue(f["open"]); self.assertEqual(L.verify_batch(f), [])
        f["wards"][0]["sum"]["sums"]["APC"]["sum"] = 300; self.assertEqual(len(L.verify_batch(f)), 1)
        f["wards"][0]["leaf"] = L.leaf(f["wards"][0]["salt"], f["wards"][0]["sum"]); self.assertIn("batch fingerprint", L.verify_batch(f)[0])
        n = self.db().execute("SELECT COUNT(*) FROM ls_seals").fetchone()[0]; self.unit(3, "13/02/03/002", apc=101); self.go()
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM ls_seals").fetchone()[0], n)     # once the ward figure is here the ward is not sealed again

    def test_a_break_the_other_models_do_not_confirm_is_not_called_out(self):
        self.gate(); self.unit(1, "13/02/03/001", apc=100); self.unit(2, "13/02/03/002", apc=100)
        _, sha = self.send("13/02/03", png(11), self.ward(apc=300), form_type="EC8B"); self.read()
        for m in ("model-c", "model-d", "model-e"):
            TA.IMG[m] = lambda keys, s: {k: "200" if s == sha else str(self.figs[s].get(k.split("|")[0], "?")) for k in keys}
        s = self.go()[1]["13/02/03"]
        self.assertEqual({r["row"]: r["status"] for r in s["rows"]}["APC"], L.CHECKING)

    def test_one_sided_changes_are_told_from_careless_ones(self):
        ch = lambda ups, downs: [("replaced", str(i), {"APC": 10 if i < ups else -10, "LP": 5 if i % 2 else -5}) for i in range(ups + downs)]
        t = {p["party"]: p for p in lean.table(ch(20, 20))["parties"]}; self.assertFalse(t["APC"]["one_sided"])
        t = lean.table(ch(38, 2)); p = {x["party"]: x for x in t["parties"]}; self.assertTrue(p["APC"]["one_sided"]); self.assertFalse(p["LP"]["one_sided"]); A.guard(t["say"] + t["method"])
        self.assertEqual({x["reading"] for x in lean.table(ch(5, 0))["parties"]}, {"Too few to say"})
        import random
        rng, alarms = random.Random(1), 0
        for _ in range(400):                                       # careless mistakes, looked at after every one of 200 sheets
            up = 0
            for n in range(1, 201):
                up += rng.random() < .5
                if n >= lean.MIN and lean.evidence(up, n - up) >= lean.LINE:
                    alarms += 1; break
        self.assertLessEqual(alarms, 8)

    def test_changes_are_collected_and_a_pattern_waits_for_a_person(self):
        self.gate()
        for i, pu in enumerate(("13/02/03/001", "13/02/03/002")):
            self.unit(i + 1, pu, apc=100)
        self.send("13/02/03", png(11), self.ward(apc=300), form_type="EC8B")
        j, _ = self.go(); self.assertEqual((j["who_gains"]["changes"], [p["net"] for p in j["who_gains"]["parties"] if p["party"] == "APC"]), (1, [100])); self.assertIn("too few to say", j["who_gains"]["say"])
        db = self.db(); lean.report(self.d, db, "pres2027", lean.table([("replaced", str(i), {"APC": 9}) for i in range(30)])); db.commit()
        self.assertEqual([r[0] for r in db.execute("SELECT kind FROM agent_held WHERE agent='ladder'")], ["changes_one_sided"]); self.assertFalse([p for p in self.published("ladder") if p["kind"] == "changes_one_sided"])


if __name__ == "__main__":
    unittest.main()
