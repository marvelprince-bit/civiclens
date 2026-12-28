import json, os, sqlite3, threading, unittest, urllib.error, urllib.parse, urllib.request
import agents as A
import ag_news as NW
import holdings as H
import human_queue as HQ
import livefeed as LF
import named as NM
import partners as N
import review
import test_reported_totals as TR
from test_livefeed import Fake


class Q(TR.Base):
    def setUp(self):
        super().setUp(); self.db = self.units(); HQ.ensure(self.db); LF.RT.open_db(self.d).close()

    def whys(self, source=None):
        return " | ".join(r["why"] for r in HQ.waiting(self.db, 1000, source=source))

    def feed(self, text, **k):
        return LF.ingest_page(self.db, self.d, "pres2027", self.store(text), "https://example.org/r", text, **k)

    def test_reported_results_that_cannot_be_placed_go_to_a_person(self):
        for text, why in (("Atlantis Ward: APC 10 votes, LP 20 votes.", "no ward of that name"),
                          ("Mbayion Ward and Yandev Ward in Gboko: APC polled 450 votes, LP 300 votes.", "Two wards"),
                          ("At polling unit 003 in Ward A, Gboko: APC polled 45 votes, LP 30 votes.", "one polling unit")):
            n = self.feed(text)
            self.assertEqual((n["added"], n["to_a_person"]), (0, 1), (text, n)); self.assertIn(why, self.whys("ward_report"))
        before = HQ.counts(self.db)["ever_received"]
        self.feed("Atlantis Ward: APC 10 votes, LP 20 votes.")
        self.assertEqual(HQ.counts(self.db)["ever_received"], before)            # the same page again is the same item

    def test_a_result_the_ai_misquotes_goes_to_a_person(self):
        text = "Ward A in Gboko: APC polled 450 votes, LP 300 votes and PDP 120 votes."
        bad = {"reports": [{"level": "ward", "lga": "Gboko", "ward": "Ward B", "figures": {"APC": 450, "LP": "about 300"}, "quote": "Ward B in Gboko: APC polled 450 votes"}]}
        n = self.feed(text, prov=Fake(json.dumps(bad)))
        self.assertEqual((n["added"], n["to_a_person"]), (1, 2), n); self.assertIn("not a number", self.whys())
        differs = {"reports": [{"level": "ward", "lga": "Gboko", "ward": "Ward A", "figures": {"APC": 451}, "quote": text}]}
        self.assertEqual(self.feed(text, prov=Fake(json.dumps(differs)))["to_a_person"], 1); self.assertIn("451", self.whys())

    def test_an_ai_answer_that_cannot_be_read_is_not_taken_as_nothing_found(self):
        text = "Ward A in Gboko: APC polled 450 votes, LP 300 votes and PDP 120 votes."
        self.assertTrue(self.feed(text, prov=Fake("I am sorry"))["ai_failed"])
        self.db.commit(); db = H.open_db(self.d); sha = self.store("Dr Amina Yusuf spoke in Gboko today.")
        n = H.collect_text(db, self.d, sha, "https://x.org", "Dr Amina Yusuf spoke in Gboko today.", Fake("I am sorry"))
        self.assertEqual(n["stored"], 1); self.assertEqual(len(HQ.waiting(db, source="page")), 1)

    def test_partner_rows_that_cannot_be_filed_go_to_a_person(self):
        db = N.open_db(self.d)
        N.add_partner_sheet(db, self.d, "pres2027", "x", "party", "state,lga,ward,APC,LP\nBenue,Gboko,Ward A,450,300\nBenue,Gboko,Ward B,4l0,310\n")
        r = HQ.waiting(db)
        self.assertEqual(len(r), 1); self.assertIn("4l0", r[0]["what"].lower()); self.assertIn("whole number", r[0]["why"]); self.assertEqual(r[0]["place"], "Ward B, Gboko, Benue")

    def test_names_with_a_doubtful_source_wait_but_numbers_and_minors_are_kept_nowhere(self):
        db = H.open_db(self.d); text = "Mr Chinedu Okafor reached Gboko late."; sha = self.store(text)
        items = [{"kind": "person", "value": "Chinedu Okafor", "quote": "words that are not there"}, {"kind": "person", "value": "0803 111 2222", "quote": text},
                 {"kind": "person", "value": "Ngozi Child", "minor": True, "quote": text}, {"kind": "car", "value": "Hilux", "quote": text}]
        n = H.collect_text(db, self.d, sha, "https://x.org", text, Fake(json.dumps({"items": items})))
        self.assertEqual((n["stored"], n["refused"], n["never_stored"]), (0, 4, 2))
        kept = json.dumps(HQ.waiting(db)); self.assertIn("Chinedu", kept); self.assertIn("Hilux", kept)
        self.assertNotIn("Ngozi", kept); self.assertNotIn("2222", kept)

    def test_phone_numbers_are_cut_out_and_vote_figures_are_not(self):
        self.assertEqual(HQ.tidy("call 0803 111 2222 or +234 803 111 2222, account 0123456789", 200).count("[number removed]"), 3)
        for s in ("APC 450 300 120 900 on 2027-01-16", "24,125,316 votes at 13/02/03/005"):
            self.assertEqual(HQ.tidy(s, 200), s)

    def test_names_the_report_does_not_print_and_unreadable_answers_are_kept_for_a_person(self):
        u = []
        self.assertEqual(NM._names('{"people":[{"name":"Ada Obl","what":"w"},{"name":"Cher","what":"w"}]}', "Ada Obi and Cher spoke", u), [])
        self.assertIn("NOT printed", u[0][1]); self.assertIn("could be anyone", u[1][1])
        NM._names("sorry", "x", u); self.assertEqual(len(u), 3)

    def test_news_figures_only_one_reader_saw_are_kept(self):
        f = lambda *v: Fake(json.dumps({"figures": [{"office": "presidential", "level": "national", "party": p, "metric": "party_votes", "value": n} for p, n in v]}))
        u = []
        good, _ = NW.extract([f(("APC", 450), ("LP", 300)), f(("APC", 450), ("LP", 310))], "APC 450 votes. LP 300 votes.", u)
        self.assertEqual([x["party"] for x in good], ["APC"]); self.assertEqual(len(u), 2)

    def test_a_finding_with_a_refused_word_is_held_and_not_published(self):
        db = A.open_db(self.d)
        self.assertFalse(A.publish(db, self.d, "t", "k1", "x", "This was rigged."))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_published").fetchone()[0], 0)
        HQ.gather(db); r = HQ.waiting(db, source="finding"); self.assertEqual(len(r), 1); self.assertIn("rigged", r[0]["why"])

    def test_answers_keep_everything_and_unsure_stays_on_the_list(self):
        HQ.send(self.db, "ward_report", "a", "w", key="1"); HQ.send(self.db, "ward_report", "b", "w", key="2"); HQ.send(self.db, "news", "Thugs snatched the box", "w", key="3")
        self.assertEqual(HQ.waiting(self.db)[0]["key"], "news:3")                  # violence and snatching first
        HQ.answer(self.db, "ward_report:1", "no", "Ada"); HQ.answer(self.db, "ward_report:2", "unsure", "Ada")
        self.assertEqual({r["key"] for r in HQ.waiting(self.db)}, {"ward_report:2", "news:3"})
        self.assertEqual(HQ.counts(self.db)["settled_and_kept"], 1); self.assertEqual(HQ.item(self.db, "ward_report:1")["answers"][0]["by"], "Ada")
        for bad in (("ward_report:2", "yes", " "), ("ward_report:2", "maybe", "Ada"), ("nope", "yes", "Ada"), ("ward_report:2", "yes", HQ.MACHINE)):
            with self.assertRaises(ValueError):
                HQ.answer(self.db, *bad)
        for sql in ("DELETE FROM hq_items", "UPDATE hq_items SET what=''", "DELETE FROM hq_answers", "UPDATE hq_answers SET answer='no'"):
            with self.assertRaises(sqlite3.DatabaseError):
                self.db.execute(sql)

    def test_a_form_in_doubt_waits_is_settled_by_a_later_reading_and_can_come_back(self):
        import reading_queue as RQ
        old = RQ.exceptions; self.addCleanup(setattr, RQ, "exceptions", old)
        bad = dict(source="machine_tally", fingerprint="f" * 64, unit="13/02/03/005", election="pres2027", reasons=["unread: LP"])
        notyet = dict(source="irev_forms", fingerprint="e" * 64, unit="13/02/03/006", election="pres2027", reasons=["no matching reading"])
        RQ.exceptions = lambda db: [bad, notyet]
        self.assertEqual(HQ.gather(self.db)["waiting"], 1); self.assertEqual(HQ.gather(self.db)["new"], 0)
        RQ.exceptions = lambda db: []
        r = HQ.gather(self.db); self.assertEqual((r["waiting"], r["settled_by_a_later_reading"], r["ever_received"]), (0, 1, 1)); self.assertEqual(HQ.gather(self.db)["settled_by_a_later_reading"], 0)
        RQ.exceptions = lambda db: [bad]
        self.assertEqual(HQ.gather(self.db)["waiting"], 1)
        HQ.answer(self.db, HQ.waiting(self.db)[0]["key"], "yes", "Ada"); self.assertEqual(HQ.gather(self.db)["waiting"], 0)      # a person's answer stands

    def test_only_real_doubt_puts_a_form_on_the_list(self):
        import reading_queue as RQ, read_recovery as RR
        old = RR.valid; self.addCleanup(setattr, RR, "valid", old); RR.valid = lambda raw, cfg: True
        db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE machine_tally(form_sha256,election,pu_code,status,record,checks)")
        cell = lambda n: {"FIGURE": n}
        blank = {"BALLOTS ISSUED": cell(None), "UNUSED": cell(None), "SPOILED": cell(None)}
        for unit, vals, extra in (("ok", {"APC": cell(5)}, {}), ("empty", {"APC": cell(5), "LP": cell(None)}, {"empty": ["LP|FIGURE"]}), ("doubt", {"APC": cell(None)}, {}), ("differ", {"APC": cell(5)}, {"disputed": ["UNUSED|FIGURE"]})):
            db.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,?)", (unit, "e", unit, "read", json.dumps(dict(extra, values=dict(vals, **blank))), "[]"))
        HQ.gather(db); r = {x["place"]: x["why"] for x in HQ.waiting(db)}
        self.assertEqual(set(r), {"doubt", "differ"}); self.assertEqual(r["doubt"], "The APC figure could not be read")

    def test_the_page_shows_items_and_saves_an_answer(self):
        db = A.open_db(self.d); HQ.send(db, "ward_report", "<b>Atlantis</b> APC 10", "no ward of that name", key="1"); db.commit(); db.close()
        srv = review.Desk(self.d, 0); base = "http://127.0.0.1:%d" % srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        get = lambda p: urllib.request.urlopen(base + p + ("&" if "?" in p else "?") + "t=" + srv.token).read().decode()
        self.assertIn("Waiting for you: 1 things", get("/")); page = get("/waiting")
        self.assertIn("&lt;b&gt;Atlantis", page); self.assertIn("no ward of that name", page)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/waiting?t=wrong")
        body = lambda **k: urllib.parse.urlencode(dict(k, t=srv.token)).encode()
        r = urllib.request.urlopen(base + "/answer", body(key="ward_report:1", answer="yes", by="", p="0", s="")).read().decode(); self.assertIn("Not saved", r)
        r = urllib.request.urlopen(base + "/answer", body(key="ward_report:1", answer="yes", by="Ada", p="0", s="")).read().decode()
        self.assertIn("Saved", r); self.assertIn("Waiting for you: 0", r); self.assertIn("Settled and kept: 1", r)


if __name__ == "__main__":
    unittest.main()
