import hashlib, json, os, shutil, tempfile, time, unittest
import agents as A
import named_cases as N

DOC = "The Commissioner, Mr Adewale Bello, approved the award of the printing contract on 3 March 2026."
NOW = time.mktime(time.gmtime())


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "t", "sources": [], "named_cases": {"approvers": ["Emmanuel Ikeme"], "reply_window_days": 3}}, open(os.path.join(self.d, "sources.json"), "w"))
        od = os.path.join(self.d, "archive", "objects"); os.makedirs(od)
        self.data = DOC.encode()
        self.sha = hashlib.sha256(self.data).hexdigest()
        open(os.path.join(od, self.sha + ".txt"), "wb").write(self.data)
        self.db = N.open_db(self.d)

    def spec(self, **kw):
        s = {"kind": "allegation", "subject_type": "official", "name": "Adewale Bello", "role": "State Commissioner",
             "identity_source_url": "https://example.gov/staff", "identity_quote": "The Commissioner, Mr Adewale Bello",
             "source_url": "https://example.gov/award.txt", "source_sha256": self.sha, "source_quote": "approved the award of the printing contract on 3 March 2026",
             "summary": "approved a printing contract on 3 March 2026 that the report says was not advertised", "alleged_by": "The Audit Office report"}
        s.update(kw)
        return s

    def ago(self, days):
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(NOW - days * 86400))


class Opening(Base):
    def test_a_case_needs_identity_source_and_verbatim_quote(self):
        cid = N.open_case(self.db, self.d, self.spec(), "Emmanuel Ikeme")
        c = N.case(self.db, cid)
        self.assertTrue(c["source_verified"]); self.assertEqual(c["status"], "reported")
        with self.assertRaises(Exception): N.open_case(self.db, self.d, self.spec(identity_quote="The Commissioner, Mr Someone Else"), "x")
        with self.assertRaises(Exception): N.open_case(self.db, self.d, self.spec(source_url=""), "x")
        with self.assertRaises(Exception): N.open_case(self.db, self.d, self.spec(alleged_by=""), "x")

    def test_a_quote_that_is_not_in_the_stored_source_leaves_the_case_unsignable(self):
        cid = N.open_case(self.db, self.d, self.spec(source_quote="took a payment from the contractor"), "x")
        self.assertFalse(N.case(self.db, cid)["source_verified"])
        N.contact(self.db, cid, "email", "sent", "x", self.ago(10))
        with self.assertRaises(Exception) as cm: N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        self.assertIn("source is not verified", str(cm.exception))

    def test_voters_minors_and_guilt_wording_are_refused_outright(self):
        for kw in ({"subject_type": "voter"}, {"is_minor": True}, {"summary": "is guilty of taking a bribe at the polling unit"}, {"summary": "short"}):
            with self.assertRaises(Exception, msg=str(kw)): N.open_case(self.db, self.d, self.spec(**kw), "x")
        with self.assertRaises(Exception): N.open_case(self.db, self.d, self.spec(subject_type="private_person", kind="record_fact"), "x")


class Gates(Base):
    def open(self, **kw):
        return N.open_case(self.db, self.d, self.spec(**kw), "Emmanuel Ikeme")

    def test_only_a_configured_approver_can_publish(self):
        cid = self.open(); N.contact(self.db, cid, "email", "", "x", self.ago(10))
        with self.assertRaises(Exception): N.sign_off(self.db, self.d, cid, "Claude")
        with self.assertRaises(Exception): N.sign_off(self.db, self.d, cid, "")

    def test_an_allegation_needs_contact_and_a_reply_or_the_window_to_pass(self):
        cid = self.open()
        with self.assertRaises(Exception) as cm: N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        self.assertIn("not been contacted", str(cm.exception))
        N.contact(self.db, cid, "email", "", "x", self.ago(1))
        with self.assertRaises(Exception) as cm: N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        self.assertIn("window is still open", str(cm.exception))
        N.reply(self.db, cid, "The award followed the procurement law", "Adewale Bello")
        self.assertTrue(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme"))
        text = self.db.execute("SELECT text FROM agent_published WHERE key=?", ("nc:%s:1" % cid,)).fetchone()[0]
        self.assertIn("Reported allegation, not verified by CivicLens", text); self.assertIn("Reply from Adewale Bello", text); self.assertIn("Only a court decides", text)

    def test_after_the_window_it_publishes_and_says_no_reply_had_come(self):
        cid = self.open(); N.contact(self.db, cid, "letter", "", "x", self.ago(5))
        self.assertTrue(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme"))
        self.assertIn("had not replied", self.db.execute("SELECT text FROM agent_published").fetchone()[0])

    def test_a_record_fact_about_an_official_needs_no_reply_window_but_still_the_sign_off(self):
        cid = self.open(kind="record_fact", alleged_by="")
        self.assertTrue(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme"))
        self.assertIn("Public record:", self.db.execute("SELECT text FROM agent_published").fetchone()[0])

    def test_a_private_person_needs_explicit_confirmation(self):
        cid = self.open(subject_type="private_person"); N.contact(self.db, cid, "phone", "", "x", self.ago(9))
        with self.assertRaises(Exception): N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        self.assertTrue(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme", confirm_private=True))

    def test_a_disproved_case_is_not_published_and_a_late_reply_becomes_a_new_line_not_an_edit(self):
        cid = self.open(); N.contact(self.db, cid, "email", "", "x", self.ago(9))
        with self.assertRaises(Exception): N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme", status="disproved")
        self.assertTrue(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme", status="reported"))
        N.reply(self.db, cid, "I deny it", "Adewale Bello")
        self.assertTrue(N.republish(self.db, self.d, cid, "Emmanuel Ikeme"))
        rows = self.db.execute("SELECT key, kind, text FROM agent_published ORDER BY at, key").fetchall()
        self.assertEqual(len(rows), 2); self.assertIn("I deny it", rows[1][2])
        self.assertIn("had not replied", rows[0][2])                      # the first line is untouched

    def test_withdrawing_publishes_a_correction_and_the_export_marks_the_case_withdrawn(self):
        cid = self.open(); N.contact(self.db, cid, "email", "", "x", self.ago(9)); N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        self.assertEqual(N.export(self.db, self.d), 1)
        N.withdraw(self.db, self.d, cid, "Emmanuel Ikeme", "the person named was misidentified")
        self.assertTrue(self.db.execute("SELECT 1 FROM agent_published WHERE kind='finding_withdrawn' AND text LIKE 'Correction:%'").fetchone())
        N.export(self.db, self.d)
        pub = json.load(open(os.path.join(self.d, "public", "named_cases.json")))
        self.assertTrue(pub["cases"][0]["withdrawn"])                    # still shown, marked withdrawn, with its history
        with self.assertRaises(Exception): N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")

    def test_history_is_write_once(self):
        self.open()
        with self.assertRaises(Exception): self.db.execute("UPDATE nc_events SET text='x'")
        with self.assertRaises(Exception): self.db.execute("DELETE FROM nc_events")

    def test_the_public_file_has_no_contact_details(self):
        cid = self.open(); N.contact(self.db, cid, "email", "reached him on 0803 111 2222", "x", self.ago(9)); N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme")
        N.export(self.db, self.d)
        self.assertNotIn("0803", open(os.path.join(self.d, "public", "named_cases.json")).read())

    def test_a_halt_stops_publication(self):
        cid = self.open(kind="record_fact", alleged_by="")
        json.dump({"reason": "test"}, open(os.path.join(self.d, A.HALT), "w"))
        self.assertFalse(N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_published").fetchone()[0], 0)


class Site(Base):
    def test_the_site_shows_published_cases_with_the_reply_and_escapes_hostile_text(self):
        import civiclens_site
        cid = N.open_case(self.db, self.d, self.spec(summary="approved a contract <script>alert(1)</script> without advertising it"), "Emmanuel Ikeme")
        N.contact(self.db, cid, "email", "", "x", self.ago(9)); N.sign_off(self.db, self.d, cid, "Emmanuel Ikeme"); N.export(self.db, self.d)
        body = civiclens_site.named_body(os.path.join(self.d, "public"))
        self.assertIn("Adewale Bello", body); self.assertIn("without saying it is true", body); self.assertNotIn("<script>", body)
        self.assertIn("No named cases", civiclens_site.named_body(os.path.join(self.d, "nothing")))


if __name__ == "__main__":
    unittest.main()
