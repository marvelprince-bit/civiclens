import hashlib, json, os, shutil, tempfile, unittest
import investigator as inv
import investigate as IV
import agents as A


class Fake:
    def __init__(self, model, fn):
        self.model, self.fn = model, fn

    def call(self, image, mime, prompt, max_tokens=0, system=None):
        return self.fn(prompt), 1, 1


def page(sentences):
    return ("<html><body><h1>Report</h1>" + "".join("<p>%s</p>" % s for s in sentences) + "</body></html>").encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "t", "sources": []}, open(os.path.join(self.d, "sources.json"), "w"))
        os.makedirs(os.path.join(self.d, "archive"), exist_ok=True)
        self.n = 0
        self.extract = {}          # sha -> claims list the fake extractor returns
        self.same = True
        self.provs = None

    def add(self, host, sentences, claims=None):
        data = page(sentences)
        self.n += 1
        sid = "src%d" % self.n
        db = inv.open_db(self.d)
        inv.store_object(self.d, data, ".html")
        h = hashlib.sha256(data).hexdigest()
        db.execute("INSERT OR REPLACE INTO sources(id,title,url,origin_group,scope,status) VALUES(?,?,?,?,?,?)", (sid, "Doc %d" % self.n, "https://%s/doc%d" % (host, self.n), host, "", "ok"))
        inv.record_version(db, sid, h, ".html", len(data)); db.commit(); db.close()
        if claims is not None:
            self.extract[h] = claims
        return h

    def ext_fn(self, prompt):
        for h, cl in self.extract.items():
            if any(c["quote"] in prompt for c in cl):
                return json.dumps({"claims": cl})
        return json.dumps({"claims": []})

    def run_iv(self, checker=True):
        provs = [Fake("extractor-model", self.ext_fn)]
        if checker:
            provs.append(Fake("checker-model", lambda p: json.dumps({"same": self.same, "reason": "r", "ordinary_explanations": ["a revision"]})))
        IV.providers = lambda d, env: provs
        return IV.run(self.d, env={})

    def cases(self):
        return json.load(open(os.path.join(self.d, "public", "investigations.json")))["cases"]


S1 = "INEC said the budget for the 2027 general election is 355,000,000,000 naira."
S2 = "The approved 2027 general election budget for INEC was put at 318,000,000,000 naira."


def C(q, v, kind="budget", period="2027", subject="INEC 2027 general election budget"):
    return {"actor": "INEC", "subject": subject, "metric": "budget_amount", "value": v, "unit": "naira", "period": period, "kind": kind, "quote": q}


class Investigate(Base):
    def test_difference_is_challenged_verified_and_published(self):
        self.add("inecnigeria.org", [S1, "Other text."], [C(S1, 355000000000)])
        self.add("budgetoffice.gov.ng", [S2], [C(S2, 318000000000, kind="release")])
        out = self.run_iv()
        self.assertEqual(out["claims_kept"], 2); self.assertEqual(out["cases_opened"], 1); self.assertEqual(out["published"], 1, out)
        c = [x for x in self.cases() if x["origin"] == "documents_differ"][0]
        self.assertEqual(c["status"], "published")
        self.assertEqual([s["step"] for s in c["steps"]], ["connect", "challenge", "verify", "publish"])
        self.assertEqual(len(c["evidence"]), 2)
        db = A.open_db(self.d)
        txt = db.execute("SELECT text FROM agent_published WHERE agent='investigate'").fetchone()[0]; db.close()
        self.assertIn("not a statement about cause", txt); self.assertIn("355,000,000,000", txt)
        A.guard(txt)
        q = json.load(open(os.path.join(self.d, "investigation_questions.json")))
        self.assertIsInstance(q, list)
        a = json.load(open(os.path.join(self.d, "public", "intelligence_activity.json")))
        self.assertEqual(a["documents_analysed"], 2); self.assertEqual(a["published"], 1)
        self.assertEqual(self.run_iv()["published"], 0)          # nothing published twice

    def test_invented_sentence_or_number_is_refused(self):
        self.add("a.ng", [S1], [C("INEC said the budget is 999,000,000,000 naira for everything.", 999000000000), C(S1, 123)])
        out = self.run_iv()
        self.assertEqual(out["claims_kept"], 0); self.assertEqual(out["claims_refused"], 2)

    def test_without_second_model_it_stays_a_lead(self):
        self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [S2], [C(S2, 318000000000)])
        out = self.run_iv(checker=False)
        self.assertEqual(out["published"], 0); self.assertEqual(out["held"], 1)
        self.assertEqual(self.cases()[0]["status"], "lead")

    def test_checker_says_different_quantities(self):
        self.same = False
        self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [S2], [C(S2, 318000000000)])
        self.assertEqual(self.run_iv()["published"], 0)

    def test_different_years_is_an_ordinary_explanation(self):
        s3 = "The budget for the 2023 general election was 305,000,000,000 naira, INEC said."
        self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [s3], [C(s3, 305000000000, period="2023", subject="INEC 2027 general election budget")])
        out = self.run_iv()
        self.assertEqual(out["published"], 0); self.assertEqual(out["cases_opened"], 0)   # different years: not a discrepancy, so no case

    def test_tampered_archive_is_not_published(self):
        h1 = self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [S2], [C(S2, 318000000000)])
        IV.providers = lambda d, env: [Fake("x", self.ext_fn)]
        db = IV.open_db(self.d); IV.understand(db, self.d, {}, 10, [Fake("x", self.ext_fn)]); IV.connect(db, self.d, {}); db.commit(); db.close()
        p = os.path.join(self.d, "archive", "objects", h1 + ".html")
        os.chmod(p, 0o644); open(p, "ab").write(b"x")
        out = self.run_iv()
        self.assertEqual(out["published"], 0)
        self.assertEqual(self.cases()[0]["status"], "unresolved")

    def test_missing_evidence_then_found(self):
        p1 = "INEC plans to deploy 176,846 BVAS devices for the 2027 elections."
        self.add("inecnigeria.org", [p1], [{"actor": "INEC", "subject": "BVAS devices for the 2027 elections", "metric": "devices", "value": 176846, "unit": "units", "period": "2027", "kind": "plan", "quote": p1}])
        out = self.run_iv()
        self.assertEqual(out["missing_evidence_opened"], 1)
        q = json.load(open(os.path.join(self.d, "investigation_questions.json")))
        self.assertTrue(any("bvas" in x["terms"] for x in q))
        p2 = "In total 176,846 BVAS devices were delivered for the 2027 elections."
        self.add("observer.ng", [p2], [{"actor": "observer", "subject": "BVAS devices delivered for the 2027 elections", "metric": "devices", "value": 176846, "unit": "units", "period": "2027", "kind": "delivery", "quote": p2}])
        self.run_iv()
        m = [c for c in self.cases() if c["origin"] == "missing_evidence"][0]
        self.assertEqual(m["status"], "evidence_found")

    def test_later_document_agreeing_is_published_as_update(self):
        self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [S2], [C(S2, 318000000000)])
        self.run_iv()
        s4 = "A revised notice puts the 2027 general election budget for INEC at 318,000,000,000 naira."
        self.add("c.ng", [s4], [C(s4, 318000000000)])
        out = self.run_iv()
        self.assertEqual(out["updates"], 1)

    def test_rules_without_ai(self):
        t1 = "INEC said the number of registered voters nationwide is 93,469,008 for the 2023 election."
        t2 = "In 2023 the registered voters nationwide were 93,522,272 according to a later INEC table."
        self.add("inecnigeria.org", [t1]); self.add("other.ng", [t2])
        IV.providers = lambda d, env: []
        out = IV.run(self.d, env={})
        self.assertEqual(out["claims_kept"], 2); self.assertEqual(out["cases_opened"], 1)
        self.assertEqual(out["published"], 0)                      # rules alone never publish: no second model to confirm


class Helpers(unittest.TestCase):
    def test_number_printed(self):
        self.assertTrue(IV.number_printed(93469008, "voters 93,469,008 in"))
        self.assertTrue(IV.number_printed(93469008, "voters 93469008."))
        self.assertFalse(IV.number_printed(93469008, "voters 3,469,008"))
        self.assertTrue(IV.number_printed(12.5, "a share of 12.5 percent"))


class PdfLeads(unittest.TestCase):
    def make(self, text_layer, agreed_values):
        import sqlite3
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        dr = sqlite3.connect(os.path.join(d, "documents.db"))
        dr.executescript("CREATE TABLE dr_docs(sha256 TEXT, name TEXT, kind TEXT, pages INT, bytes INT, at TEXT, note TEXT);"
                         "CREATE TABLE dr_pages(sha256 TEXT, page INT, reader TEXT, chars INT, text_sha256 TEXT, text TEXT, weakly_independent INT);"
                         "CREATE TABLE dr_numbers(id INTEGER PRIMARY KEY, sha256 TEXT, page INT, value INT, status TEXT, layer_count INT, ocr_count INT, context TEXT);")
        dr.execute("INSERT INTO dr_docs VALUES('abc','Report.pdf','official',1,1,'t','')")
        dr.execute("INSERT INTO dr_pages VALUES('abc',1,'layer',%d,'x',?,0)" % len(text_layer), (text_layer,))
        for v, st in agreed_values:
            dr.execute("INSERT INTO dr_numbers(sha256,page,value,status,layer_count,ocr_count,context) VALUES('abc',1,?,?,1,1,'')", (v, st))
        dr.commit(); dr.close()
        return d

    def test_only_numbers_both_readings_agreed_on_become_private_leads_and_cannot_be_published(self):
        d = self.make("After the exercise the commission reduced the number of registered voters to 9,518,188.", [(9518188, "agreed")])
        db = IV.open_db(d)
        n = IV.pdf_leads(db, d)
        self.assertEqual((n["pdf_docs"], n["pdf_claims"]), (1, 1))
        c = dict(db.execute("SELECT * FROM iv_claims").fetchone())
        self.assertEqual((c["value"], c["method"], c["url"]), (9518188.0, "pdf-two-readings", ""))
        self.assertFalse(IV.recheck(d, c)[0])                                   # there is no archived web copy, so the verify step can never pass: it stays a lead
        self.assertEqual(IV.pdf_leads(db, d)["pdf_docs"], 0)                    # a document is taken once

    def test_a_number_the_readings_disputed_is_not_used(self):
        d = self.make("After the exercise the commission reduced the number of registered voters to 9,518,188.", [(9518188, "disputed")])
        db = IV.open_db(d)
        self.assertEqual(IV.pdf_leads(db, d)["pdf_claims"], 0)

    def test_nothing_happens_without_the_documents_database(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(IV.pdf_leads(IV.open_db(d), d), {"pdf_docs": 0, "pdf_claims": 0})


def V(value, quote, url="https://a.org/1", metric="registered_voters", unit="people", method="rules", period="2023"):
    return {"value": value, "quote": quote, "url": url, "metric": metric, "unit": unit, "method": method, "period": period, "kind": "statement", "subject": "registered voters", "actor": ""}


class FalseCases(unittest.TestCase):
    """Each of these opened a false public question on the live site before 25 December 2026."""
    ALL = "INEC said Nigeria's register had 93,469,008 registered voters nationwide in 2023."

    def why(self, a, b):
        ok, why = IV.comparable(a, b)
        self.assertFalse(ok); return why

    def test_an_age_group_is_not_the_whole_register(self):
        b = V(37060399, "Nigeria's registered voters aged 18-34 nationwide were 37,060,399 in 2023.", "https://b.org/2")
        self.assertIn("different groups", self.why(V(93469008, self.ALL), b))

    def test_the_whole_named_beside_a_group_is_the_whole(self):
        q = "INEC recorded 37,060,399 registered voters aged 18 to 34 out of 93,469,008."
        self.assertEqual(IV.group_of(93469008, q), ""); self.assertEqual(IV.group_of(37060399, q), "age 18-34")

    def test_inecs_own_name_does_not_make_a_figure_national(self):
        self.assertNotIn("national", IV.scope("The Independent National Electoral Commission recorded 891,947 voters."))
        self.assertIn("national", IV.scope("The Independent National Electoral Commission recorded 93,469,008 voters nationwide."))

    def test_two_copies_of_one_page_are_one_document(self):
        self.assertIn("same web page", self.why(V(93469008, self.ALL), V(93469010, self.ALL.replace("008", "010"))))

    def test_a_magazine_price_is_not_election_money(self):
        k = dict(metric="budget_amount", unit="naira")
        self.assertIn("cover price", self.why(V(12500, "Present issue N12,500 per copy.", **k), V(10500, "Present issue N10,500.00 per copy.", "https://b.org/2", **k)))
        self.assertTrue(IV.not_deliverable(V(85000, "Annual Subscription from 1st January, 2026 is Local : N85,000.00", **k)))

    def test_only_money_and_things_can_be_delivered(self):
        for m in ("percentage", "date_deadline", "count", "staff"):
            self.assertTrue(IV.not_deliverable(V(70, "attains the age of 70 years", metric=m)))
        self.assertEqual(IV.not_deliverable(V(5000, "INEC will deploy 5,000 BVAS devices.", metric="devices")), "")

    def test_the_same_pair_is_one_case(self):
        a, b = V(93469008, self.ALL), V(94000000, self.ALL.replace("93,469,008", "94,000,000"), "https://b.org/2")
        self.assertEqual(IV.pair_key(a, b), IV.pair_key(dict(b, url="https://c.org/9"), a))

    def test_a_genuine_difference_still_passes(self):
        self.assertEqual(IV.comparable(V(93469008, self.ALL), V(94000000, self.ALL.replace("93,469,008", "94,000,000"), "https://b.org/2")), (True, ""))


if __name__ == "__main__":
    unittest.main()


class FreePlanLimits(Base):
    def limited(self, p):
        raise RuntimeError("HTTP 429")

    def test_rate_limited_extractor_leaves_documents_for_the_next_pass(self):
        self.add("inecnigeria.org", [S1], [C(S1, 355000000000)])
        IV.providers = lambda d, env: [Fake("extractor-model", self.limited)]
        out = IV.run(self.d, env={})
        self.assertEqual(out["docs_read"], 0)
        self.assertIn("next pass", out["ai_deferred"])
        out = self.run_iv()
        self.assertEqual(out["docs_read"], 1)
        self.assertEqual(out["claims_kept"], 1)

    def test_rate_limited_checker_keeps_the_case_open_instead_of_downgrading_it(self):
        self.add("inecnigeria.org", [S1, "Other text."], [C(S1, 355000000000)])
        self.add("budgetoffice.gov.ng", [S2], [C(S2, 318000000000, kind="release")])
        IV.providers = lambda d, env: [Fake("extractor-model", self.ext_fn), Fake("checker-model", self.limited)]
        out = IV.run(self.d, env={})
        self.assertEqual(out["published"], 0)
        self.assertEqual(out["held"], 0)
        self.assertEqual(out.get("checker_deferred"), 1)
        out = self.run_iv()
        self.assertEqual(out["published"], 1, out)

    def test_server_defaults_name_free_providers_by_env_var_only(self):
        j = json.load(open(os.path.join(os.path.dirname(os.path.abspath(IV.__file__)), "deploy", "server_defaults.json")))
        ps = [j["investigate"]["extractor"], j["investigate"]["checker"]] + j["ai_reader"]["readers"] + j["ai_reader"]["backups"] + j["ai_reader"]["rereaders"]
        for p in ps:
            self.assertRegex(p["key_env"], r"^[A-Z_]+_API_KEY$")
            self.assertTrue(p["url"].startswith("https://"))
        self.assertNotEqual(j["investigate"]["extractor"]["model"], j["investigate"]["checker"]["model"])
        allp = j["ai_reader"]["readers"]
        self.assertEqual(len(allp), 2)
        self.assertEqual(len({p["model"] for p in allp + j["ai_reader"]["backups"]}), 3)   # two readers, and a backup that is a different model
        paid = [p["name"] for p in allp if p["name"] == "openai"]
        self.assertEqual(paid, ["openai"])                                                 # the one paid reader is named, and has a per-run stop
        self.assertTrue([p for p in allp if p["name"] == "openai"][0]["token_cap"] > 0)


class PaidCap(Base):
    def paid_fake(self):
        f = Fake("paid-model", self.ext_fn)
        f.paid, f.used, f.token_cap, f.name = True, 0, 0, "openai"
        return f

    def run_paid(self, cap=2):
        json.dump({"publisher": "t", "sources": [], "investigate": {"paid_passes_per_day": cap, "paid_docs_per_pass": 5}}, open(os.path.join(self.d, "sources.json"), "w"))
        f = self.paid_fake()
        IV.providers = lambda d, env: [f]
        return IV.run(self.d, env={}), f

    def test_paid_model_runs_at_most_twice_a_day_then_free_rules_continue(self):
        self.add("inecnigeria.org", [S1], [C(S1, 355000000000)])
        r1, f1 = self.run_paid()
        self.assertEqual(r1["paid_passes_today"], 1)
        self.add("budgetoffice.gov.ng", [S2], [C(S2, 318000000000, kind="release")])
        r2, f2 = self.run_paid()
        self.assertEqual(r2["paid_passes_today"], 2)
        self.add("other.gov.ng", ["Fresh page with a figure of 1,234,000 registered voters."], [])
        r3, f3 = self.run_paid()
        self.assertIn("paused", r3["paid_ai"])
        self.assertEqual(r3["ai_models"], [])
        self.assertEqual(f3.used, 0)                                 # the paid model was not called a third time
        self.assertEqual(r3["docs_read"], 1)                         # the new page was still read, by the fixed rules

    def test_no_cap_means_no_pause(self):
        self.add("inecnigeria.org", [S1], [C(S1, 355000000000)])
        r, f = self.run_paid(cap=0)
        self.assertNotIn("paid_ai", r)

    def test_calls_are_counted_and_logged(self):
        import providers as PV
        self.add("inecnigeria.org", [S1], [C(S1, 355000000000)])
        r, f = self.run_paid()
        self.assertGreater(f.used, 0)
        db = inv.open_db(self.d)
        try:
            db.executescript(PV.SCHEMA)
            n = db.execute("SELECT COUNT(*) FROM provider_calls WHERE provider='openai' AND ok=1").fetchone()[0]
        finally:
            db.close()
        self.assertGreaterEqual(n, 1)

    def test_token_cap_stops_the_investigator_path_too(self):
        f = self.paid_fake(); f.token_cap, f.used = 10, 10
        with self.assertRaises(RuntimeError):
            IV.metered(self.d, f, "x", 10)

    def test_server_defaults_cap_paid_reading_at_two_a_day(self):
        j = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "server_defaults.json")))
        self.assertEqual(j["investigate"]["paid_passes_per_day"], 2)
        self.assertEqual(j["investigate"]["paid_providers"], ["openai"])


class Comparable(Base):
    def test_scope_and_comparable(self):
        self.assertEqual(IV.scope("There are 2,000,000 registered voters in Lagos State."), frozenset({"lagos"}))
        self.assertIn("national", IV.scope("Registered voters nationwide number 93 million."))
        self.assertIn("sub:3", IV.scope("Ward 3 has 4,000 voters."))
        mk = lambda q, v, **k: dict({"quote": q, "subject": "registered voters", "period": "2023", "value": v, "method": "ai:x"}, **k)
        self.assertFalse(IV.comparable(mk("Lagos has 7,000,000 registered voters.", 7e6), mk("Kano has 5,000,000 registered voters.", 5e6))[0])
        self.assertFalse(IV.comparable(mk("Registered voters were 1,906,390.", 1906390), mk("Registered voters were 93,469,008.", 93469008))[0])      # no place, 49x
        self.assertFalse(IV.comparable(mk("Registered voters were 1,906,390.", 1906390, method="rules"), mk("Registered voters were 1,800,000.", 1800000, method="rules"))[0])
        self.assertTrue(IV.comparable(mk("Registered voters were 93,469,008.", 93469008), mk("Registered voters were 93,522,272.", 93522272))[0])
        self.assertTrue(IV.comparable(mk("Lagos has 7,000,000 registered voters.", 7e6), mk("Registered voters in Lagos are 7,100,000.", 7.1e6))[0])

    def test_the_gate_uses_the_stored_structured_key_not_a_fresh_word_match(self):
        a, b = "Lagos State had 7,000,000 registered voters in 2023.", "Registered voters in Kano State were 5,000,000 in 2023."
        self.add("a.ng", [a], [C(a, 7e6, kind="statement", subject="registered voters")])
        self.add("b.ng", [b], [C(b, 5e6, kind="statement", subject="registered voters")])
        self.run_iv()
        db = inv.open_db(self.d)
        try:
            rows = db.execute("SELECT c.*, k.country kc, k.level kl, k.state ks, k.sub ksub, k.election_type ke, k.years ky FROM iv_claims c JOIN iv_keys k ON k.claim_id=c.id").fetchall()
        finally:
            db.close()
        self.assertEqual(len(rows), 2)
        for r in rows:
            k = IV.claim_key(dict(r))
            self.assertEqual((r["kc"], r["kl"], r["ks"], r["ksub"], r["ke"], r["ky"]), (k["country"], k["level"], k["state"], k["sub"], k["election_type"], k["years"]))
        self.assertEqual(sorted(r["ks"] for r in rows), ["kano", "lagos"])
        ok, why = IV.comparable(dict(rows[0]), dict(rows[1]))
        self.assertFalse(ok); self.assertIn("different places", why)

    def test_old_noisy_cases_are_withdrawn_not_deleted_and_published_untouched(self):
        a, b = "Registered voters were 1,906,390 in 2023.", "Registered voters were 93,469,008 in 2023."
        self.add("a.ng", [a], [C(a, 1906390, kind="statement", subject="registered voters")])
        self.add("b.ng", [b], [C(b, 93469008, kind="statement", subject="registered voters")])
        db = IV.open_db(self.d); IV.understand(db, self.d, {}, 10, [Fake("x", self.ext_fn)])
        rows = [dict(r) for r in db.execute("SELECT * FROM iv_claims")]
        db.execute("INSERT INTO iv_cases VALUES(?,?,?,?,?,?,?,?,?,?)", ("diff:old", "2026-12-22", "documents_differ", "q", "s", "budget_amount", "naira", "2023", rows[0]["id"], rows[1]["id"]))
        IV.step(db, "diff:old", "connect", "open", "t"); db.commit()
        self.assertEqual(IV.withdraw_noise(db), 1); db.commit()
        self.assertEqual(IV.status_of(db, "diff:old"), "withdrawn")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM iv_steps WHERE case_id='diff:old'").fetchone()[0], 2)    # history kept
        self.assertEqual(IV.withdraw_noise(db), 0); db.close()


class AuditFixes(Base):
    def mk(self, q, v, **k):
        return dict({"quote": q, "subject": "registered voters", "period": "2023", "value": v, "method": "ai:x"}, **k)

    def test_countries_elections_and_wards(self):
        c = IV.comparable
        self.assertFalse(c(self.mk("Ghana had 17,000,000 registered voters.", 1.7e7), self.mk("Kenya had 17,500,000 registered voters.", 1.75e7))[0])
        self.assertFalse(c(self.mk("Lagos had 7,000,000 voters for the governorship election.", 7e6), self.mk("Lagos had 7,100,000 voters for the presidential election.", 7.1e6))[0])
        self.assertTrue(c(self.mk("Ward Ikeja 3 has 4,000 registered voters.", 4000), self.mk("Registered voters in Ikeja 3 ward were 4,200.", 4200))[0])
        self.assertFalse(c(self.mk("Ward Ikeja 3 has 4,000 registered voters.", 4000), self.mk("Registered voters in Ward Yaba 1 were 4,200.", 4200))[0])
        self.assertTrue(c(self.mk("Registered voters nationwide: 93,469,008.", 93469008), self.mk("For the presidential election registered voters nationwide were 93,522,272.", 93522272))[0])

    def test_update_is_not_published_from_a_different_state_or_year(self):
        s1 = "Lagos State had 7,000,000 registered voters in 2023, INEC said."
        s2 = "Lagos State had 7,200,000 registered voters in 2023, a later table shows."
        self.add("a.ng", [s1], [C(s1, 7000000, kind="statement", subject="Lagos registered voters", period="2023")]); self.add("b.ng", [s2], [C(s2, 7200000, kind="statement", subject="Lagos registered voters", period="2023")])
        for x in self.extract.values():
            for cl in x:
                cl["metric"] = "registered_voters"; cl["unit"] = "people"
        self.run_iv()
        s3 = "Kano State had 7,200,000 registered voters in 2019, a table shows."
        self.add("c.ng", [s3], [dict(C(s3, 7200000, kind="statement", subject="Lagos registered voters", period="2019"), metric="registered_voters", unit="people")])
        self.assertEqual(self.run_iv()["updates"], 0)

    def test_documents_read_by_rules_are_read_again_when_ai_arrives(self):
        t1 = "INEC said the number of registered voters nationwide is 93,469,008 for the 2023 election."
        self.add("inecnigeria.org", [t1])
        IV.providers = lambda d, env: []
        out = IV.run(self.d, env={})
        self.assertEqual(out["claims_kept"], 1)
        self.add("x.ng", ["Unrelated text."], None)
        out = self.run_iv()
        self.assertEqual(out["docs_reanalysed"], 1)
        db = IV.open_db(self.d)
        self.assertEqual(db.execute("SELECT method FROM iv_docs WHERE status='read' AND claims>=0 ORDER BY at LIMIT 1").fetchone()[0][:3] in ("ai:", "rul"), True); db.close()

    def test_lead_is_examined_again_when_a_second_model_is_added(self):
        self.add("a.ng", [S1], [C(S1, 355000000000)]); self.add("b.ng", [S2], [C(S2, 318000000000)])
        self.run_iv(checker=False)
        self.assertEqual(self.cases()[0]["status"], "lead")
        out = self.run_iv(checker=True)
        self.assertEqual(out["published"], 1); self.assertEqual(self.cases()[0]["status"], "published")
