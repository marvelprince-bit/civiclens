import json, unittest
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
        self.assertEqual((n["added"], n["refused"]), (0, 1))
        invented = [{"level": "ward", "ward": "Ward A", "figures": {"APC": 450}, "quote": "this sentence is not on the page at all"}]
        n = LF.ingest_page(self.db, self.d, "pres2027", sha, "https://x.com/a", PAGE, prov=Fake(json.dumps({"reports": invented})))
        self.assertEqual((n["added"], n["refused"]), (0, 1))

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

    def test_run_takes_each_archived_page_once(self):
        json.dump({"publisher": "t", "sources": [], "livefeed": {"source_ids": ["live1"], "elections": ["pres2027"]}}, open(self.d + "/sources.json", "w"))
        sha = self.store(PAGE)
        self.db.executescript("CREATE TABLE IF NOT EXISTS versions(source_id TEXT, sha256 TEXT, ext TEXT, size INTEGER, first_seen TEXT); ")
        self.db.execute("INSERT INTO versions VALUES('live1',?,'.txt',1,'t')", (sha,)); self.db.execute("INSERT INTO sources(id,url,title) VALUES('live1','https://www.punchng.com/live','t')"); self.db.commit()
        self.assertEqual(LF.run(self.d, env={}, db=self.db)["added"], 1)
        self.assertEqual(LF.run(self.d, env={}, db=self.db)["pages"], 0)


if __name__ == "__main__":
    unittest.main()
