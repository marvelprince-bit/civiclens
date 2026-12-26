import json, os, unittest
import livefeed as LF
import reported_totals as RT
import test_reported_totals as TR


class Fake:
    model = "fake"
    def __init__(self, reply): self.reply = reply
    def call(self, image, mime, prompt, max_tokens=0, system=None): return self.reply, 1, 1


PAGE = ("LIVE UPDATES. Ward A in Gboko: APC polled 450 votes, LP 300 votes and PDP 120 votes, with total valid votes of 900, the returning officer said. "
        "Elsewhere, Atlantis Ward: APC 10 votes, LP 20 votes. Rain delayed collation in Makurdi.")


class Reader(TR.Base):
    def test_prose_units_and_ordered_totals(self):
        bad = "Ward A in Gboko: APC won 12 polling units while LP won 3."
        good = "Ward A in Gboko: APC and LP got 450 and 300 votes respectively."
        for text, expected in ((bad,0),(good,1)):
            result = LF.ingest_page(self.db,self.d,"pres2027",self.store(text),"https://example.org/result",text)
            self.assertEqual(result["added"],expected,result)
        rows = RT.as_aggs(self.db)
        self.assertEqual([json.loads(r["parties"]) for r in rows],[{"APC":450,"LP":300}])
    def setUp(self):
        super().setUp()
        self.db = self.units(); RT.open_db(self.d)

    def test_rule_reader_files_a_matched_ward_and_lists_the_unmatched_one(self):
        sha = self.store(PAGE)
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://www.punchng.com/live", PAGE)
        self.assertEqual((n["candidates"], n["added"], n["unmatched"]), (2, 1, 1)); self.assertEqual(n["unmatched_names"], ["Atlantis"])
        s = RT.status(self.db, "pres2027", "ward", "Benue", "Gboko", "Ward A")
        self.assertEqual(s["status"], "reported")
        self.assertEqual(s["sets"][0]["totals"], {"votes for APC": 450, "votes for LP": 300, "votes for PDP": 120, "valid": 900})

    def test_a_figure_that_is_not_in_the_quoted_sentence_is_refused_not_filed(self):
        sha = self.store(PAGE)
        bad = [{"level": "ward", "state": "Benue", "lga": "Gboko", "ward": "Ward A", "figures": {"APC": 451}, "quote": "Ward A in Gboko: APC polled 450 votes, LP 300 votes and PDP 120 votes"}]
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://x.com/a", PAGE, prov=Fake(json.dumps({"reports": bad})))
        self.assertEqual(n["added"], 1)                           # what the fixed rules read; the model's 451 is not filed
        self.assertNotIn("451", json.dumps(RT.status(self.db, "pres2027", "ward", "Benue", "Gboko", "Ward A")["sets"][0]["totals"]))
        invented = [{"level": "ward", "ward": "Ward A", "figures": {"APC": 450}, "quote": "this sentence is not on the page at all"}]
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://x.com/a", PAGE, prov=Fake(json.dumps({"reports": invented})))
        self.assertEqual((n["added"], n["already_filed"]), (0, 1))
        with self.assertRaises(Exception):
            RT.add_report(self.db, self.d, {"election": "pres2027", "level": "ward", "state": "Benue", "lga": "Gboko", "ward": "Ward A", "totals": {"votes for APC": 300}, "source_kind": "news",
                          "url": "https://x.com/a", "source_sha256": sha, "quote": bad[0]["quote"]}, "t")      # 300 is printed, but it is LP's

    def test_ai_reader_output_that_checks_out_is_filed(self):
        sha = self.store(PAGE)
        good = [{"level": "ward", "ward": "Ward A", "lga": "Gboko", "figures": {"APC": 450, "valid": 900}, "quote": "Ward A in Gboko: APC polled 450 votes, LP 300 votes and PDP 120 votes, with total valid votes of 900"}]
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://x.com/a", PAGE, prov=Fake(json.dumps({"reports": good})))
        self.assertEqual(n["added"], 1)

    def test_a_ward_name_shared_by_two_local_governments_is_not_guessed(self):
        self.db.execute("INSERT INTO pu_list VALUES('s1','13/03/01/001','Benue','Makurdi','Ward A','unit',100)"); self.db.commit()
        sha = self.store(PAGE.replace("Ward A in Gboko", "Ward A"))
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://x.com/a", PAGE.replace("Ward A in Gboko", "Ward A"))
        self.assertEqual((n["added"], n["unmatched"]), (0, 2))

    def archive(self, page, first_seen="2027-01-17T08:00:00Z", published="2027-01-17", title="Presidential election: ward results", sid="live1"):
        html = "<html><head><title>%s</title>%s</head><body><p>%s</p></body></html>" % (title, '<meta property="article:published_time" content="%sT07:00:00+00:00">' % published if published else "", page)
        sha = self.store(html)
        os.rename(os.path.join(self.d, "archive", "objects", sha + ".txt"), os.path.join(self.d, "archive", "objects", sha + ".html"))
        self.db.executescript("CREATE TABLE IF NOT EXISTS versions(source_id TEXT, sha256 TEXT, ext TEXT, size INTEGER, first_seen TEXT); ")
        self.db.execute("INSERT INTO versions VALUES(?,?,'.html',1,?)", (sid, sha, first_seen))
        if not self.db.execute("SELECT 1 FROM sources WHERE id=?", (sid,)).fetchone():
            self.db.execute("INSERT INTO sources(id,url,title) VALUES(?,'https://www.punchng.com/live','t')", (sid,))
        self.db.commit()
        json.dump({"publisher": "t", "sources": [], "livefeed": {"source_ids": ["live1"], "elections": ["pres2027", "gov2027"]}}, open(self.d + "/sources.json", "w"))
        return sha

    def go(self, **k):
        return LF.run(self.d, env={}, db=self.db, **k)

    def test_run_takes_each_archived_page_once(self):
        self.archive(PAGE)
        self.assertEqual(self.go()["added"], 1)
        self.assertEqual(self.go()["pages"], 0)

    def test_a_result_of_another_contest_or_time_is_held_with_the_reason(self):
        cases = [(dict(title="Osun governorship election: ward results"), "governor"),                      # held: no unit list or not that contest
                 (dict(title="Senatorial election: ward results"), "not set up"),
                 (dict(title="APC presidential primaries: ward results"), "more than one contest"),
                 (dict(title="Ward results"), "does not say which contest"),
                 (dict(title="Presidential election 2023: ward results"), "another year"),
                 (dict(published="2023-02-26"), "published on 2023-02-26"),
                 (dict(published=""), "does not say when it was published")]
        for i, (kw, why) in enumerate(cases[1:]):
            self.archive(PAGE + " " * i + "Note %s." % "x" * (i + 1), **kw)
            r = self.go()
            self.assertEqual(r["added"], 0, kw)
            self.assertTrue(any(why in k for k in r["held_reasons"]), (kw, r))
        self.assertGreaterEqual(self.db.execute("SELECT COUNT(*) FROM lf_held").fetchone()[0], 6)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rt_reports").fetchone()[0], 0)

    def test_a_page_archived_before_election_day_is_never_a_result(self):
        self.archive(PAGE, first_seen="2026-12-20T00:00:00Z")
        r = self.go()
        self.assertEqual((r["pages"], r["added"]), (0, 0))

    def test_a_page_read_without_the_unit_list_is_read_again_when_the_list_arrives(self):
        rows = self.db.execute("SELECT * FROM pu_list").fetchall()
        self.db.execute("DELETE FROM pu_list"); self.db.commit()
        self.archive(PAGE)
        r = self.go(); self.assertEqual((r["added"], r["to_read_again"]), (0, 1))
        self.db.executemany("INSERT INTO pu_list VALUES(%s)" % ",".join("?" * len(rows[0])), [tuple(x) for x in rows]); self.db.commit()
        self.assertEqual(self.go()["added"], 1)

    def test_a_printed_list_is_split_so_each_ward_gets_its_own_figures(self):
        t = ("LG: Gboko RA: 01 (Ward A) Registered voters: 1,000 A: 5 APC: 450 LP: 300 PDP: 120 Valid votes: 875 "
             "RA: 02 (Ward B) A: 7 APC: 200 LP: 310 PDP: 20 Valid votes: 537 "
             "PU: 003 (Market) Ward 4 - Umuaja A: 1 APC: 2 LP: 3 Valid votes: 6")
        b = [c for c in LF.rule_candidates(t)]
        self.assertEqual([(x["ward"], x["figures"]["votes for APC"], x["figures"]["votes for A"], x["figures"]["valid"]) for x in b][:2], [("Ward A", 450, 5, 875), ("Ward B", 200, 7, 537)])

    def test_every_party_inec_lists_is_read(self):
        f = LF._figures("Ward A: APC 450 votes, NDC 300 votes, ADC 120 votes, Accord 40 votes")
        self.assertEqual(f, {"votes for APC": 450, "votes for NDC": 300, "votes for ADC": 120, "votes for A": 40})


if __name__ == "__main__":
    unittest.main()
