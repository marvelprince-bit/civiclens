import hashlib, json, os, unittest
import test_agents as TA
import agents as A
import pulist, results
import reported_totals as RT

PAGE = "Ward A, Gboko: the APC scored 450 votes and total valid votes were 2000, the returning officer announced."
PAGE2 = "Ward A, Gboko: the APC scored 450 votes and total valid votes were 2000, returning officer announces results."
LIVE = "Gboko Ward A results: APC polled 450 votes; valid votes 2000; the collation officer read them out on Thursday night."


class Base(TA.Base):
    def store(self, text):
        data = text.encode()
        sha = hashlib.sha256(data).hexdigest()
        od = os.path.join(self.d, "archive", "objects"); os.makedirs(od, exist_ok=True)
        open(os.path.join(od, sha + ".txt"), "wb").write(data)
        return sha

    def spec(self, text, url, **kw):
        s = {"election": "pres2027", "level": "ward", "state": "Benue", "lga": "Gboko", "ward": "Ward A", "totals": {"votes for APC": 450, "valid": 2000},
             "source_kind": "news", "url": url, "source_sha256": self.store(text), "quote": text}
        s.update(kw)
        return s

    def units(self):
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','2026-12-01','2026-12-01','',NULL,3)")
        for i, reg in ((1, 500), (2, 400), (3, 300)):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", ("13/02/03/00%d" % i, "Benue", "Gboko", "Ward A", "unit", reg))
        db.commit()
        return db


class Status(Base):
    def test_clipped_quotes_cannot_turn_units_into_votes(self):
        db = RT.open_db(self.d)
        text = "Ward A: APC won 12 polling units while LP won 3."
        for quote, party, value in (("APC won 12","APC",12),("LP won 3","LP",3)):
            with self.assertRaisesRegex(ValueError,"surrounding words"):
                RT.add_report(db,self.d,self.spec(text,"https://example.org/results",quote=quote,totals={"votes for "+party:value}),"test")

    def test_historical_misread_is_not_an_active_total(self):
        db = RT.open_db(self.d)
        db.execute("INSERT INTO rt_reports(election,level,state,lga,ward,quote,totals) VALUES('pres2027','ward','Benue','Gboko','Ward A',?,?)",
                   ("APC and LP got 450 and 300 votes respectively",json.dumps({"votes for LP":450})))
        self.assertEqual(RT.as_aggs(db),[])
        self.assertEqual(RT.area_rows(db,"pres2027","ward","Benue","Gboko","Ward A"),[])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM rt_reports").fetchone()[0],1)
    def test_a_report_needs_the_words_in_a_stored_copy_and_the_figures_in_the_words(self):
        db = RT.open_db(self.d)
        self.assertEqual(RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/a"), "me"), 1)
        with self.assertRaises(Exception): RT.add_report(db, self.d, dict(self.spec(PAGE, "https://x.com/b"), source_sha256="0" * 64), "me")
        with self.assertRaises(Exception): RT.add_report(db, self.d, dict(self.spec(PAGE, "https://x.com/b"), totals={"valid": 2001}), "me")
        with self.assertRaises(Exception): RT.add_report(db, self.d, dict(self.spec(PAGE, "https://x.com/b"), quote="the APC scored 450 votes and something else"), "me")
        with self.assertRaises(Exception): db.execute("UPDATE rt_reports SET quote='x'")

    def test_statuses(self):
        db = RT.open_db(self.d)
        st = lambda: RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["status"]
        self.assertEqual(st(), "no public result found")
        RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/a"), "me")
        self.assertEqual(st(), "reported")
        RT.add_report(db, self.d, self.spec(PAGE, "https://punchng.com/other-article"), "me")               # same site: still one origin
        self.assertEqual((st(), RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["origins"]), ("reported", 1))
        RT.add_report(db, self.d, self.spec(PAGE2, "https://www.copycat.ng/x"), "me")                      # nearly the same words: a copy, one origin
        self.assertEqual(RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["origins"], 1)
        RT.add_report(db, self.d, self.spec(LIVE, "https://www.livenews.ng/y", source_kind="livestream"), "me")
        self.assertEqual(st(), "corroborated")

    def test_a_site_that_credits_another_counts_with_it_and_different_figures_are_a_conflict(self):
        db = RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/a"), "me")
        RT.add_report(db, self.d, self.spec(LIVE, "https://www.livenews.ng/y", cites="https://punchng.com/a"), "me")
        self.assertEqual(RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["origins"], 1)
        other = "Gboko Ward A: APC polled 380 votes and valid votes were 1900, said a party agent in a statement."
        RT.add_report(db, self.d, self.spec(other, "https://www.thesun.ng/z", totals={"votes for APC": 380, "valid": 1900}, source_kind="party"), "me")
        self.assertEqual(RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["status"], "conflicting")
        self.assertEqual(len(RT.conflicts(db, "pres2027")), 1)

    def test_a_figure_is_refused_when_the_words_give_it_to_someone_else(self):
        db = RT.open_db(self.d)
        q = "Ward A, Gboko: APC 450 votes, LP 300 votes, valid votes 900, the returning officer announced."
        ok = self.spec(q, "https://x.com/b", totals={"votes for APC": 450, "votes for LP": 300, "valid": 900})
        RT.add_report(db, self.d, ok, "me")
        for wrong in ({"votes for APC": 300, "votes for LP": 450}, {"votes for APC": 900}, {"valid": 450}):
            with self.assertRaises(Exception): RT.add_report(db, self.d, dict(ok, totals=wrong), "me")

    def test_a_site_correcting_itself_is_an_earlier_version_not_a_conflict(self):
        db = RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/live"), "me")
        new = "Ward A, Gboko: the APC scored 460 votes and total valid votes were 2010, the corrected sheet shows."
        RT.add_report(db, self.d, self.spec(new, "https://www.punchng.com/live", totals={"votes for APC": 460, "valid": 2010}), "me")
        s = RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")
        self.assertEqual((s["status"], s["sets"][0]["totals"]["valid"], len(s["earlier"])), ("reported", 2010, 1))
        self.assertEqual(RT.conflicts(db, "pres2027"), [])

    def test_an_official_copy_marks_the_area_official(self):
        db = RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE, "https://inecnigeria.org/c", source_kind="certified_copy"), "me")
        self.assertEqual(RT.status(db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["status"], "official")

    def test_coverage_lists_wards_with_no_public_result_found_as_names_only(self):
        db = self.units()
        RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/a"), "me")
        db.execute("INSERT INTO pu_list VALUES('s1','13/02/03/009','Benue','Gboko','Ward B','unit',100)"); db.commit()
        out = RT.coverage(db, self.d, "pres2027")
        self.assertEqual(out["ward_status_counts"], {"reported": 1, "no public result found": 1})
        self.assertEqual(out["wards_with_no_public_result_found"], ["BENUE / GBOKO / WARD B"])


class Bounds(Base):
    def test_a_reported_total_is_checked_against_the_photographed_forms_and_labelled(self):
        self.gate()
        self.cap("13/02/03/001", TA.png(1), TA.form(apc=300, lp=50, pdp=20, reg=500, acc=400))
        self.cap("13/02/03/002", TA.png(2), TA.form(apc=200, lp=40, pdp=10, reg=400, acc=300))
        self.read()
        db = self.units()
        RT.open_db(self.d)
        RT.add_report(db, self.d, self.spec(PAGE, "https://www.punchng.com/a"), "me")        # APC 450, valid 2000: below the 500 the two forms add up to
        db.commit()
        r = self.run_agent("collation")
        texts = [p["text"] for p in self.published("collation")]
        self.assertGreaterEqual(r["contradictions"], 1, texts)
        apc = [t for t in texts if "votes for APC" in t][0]
        self.assertIn("reported by punchng.com (1 independent origin", apc)
        self.assertIn("not an INEC document", apc)
        self.assertNotIn("as CivicLens holds it from INEC", apc)
        self.assertIn("lower than 500", apc)


if __name__ == "__main__":
    unittest.main()
