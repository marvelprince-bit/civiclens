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
        self.assertEqual(out["published"], 0)
        ch = [s for s in self.cases()[0]["steps"] if s["step"] == "challenge"][0]
        self.assertIn("different years", ch["text"])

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
        t1 = "INEC said the number of registered voters is 93,469,008 for the 2023 election."
        t2 = "In 2023 the registered voters were 93,522,272 according to a later INEC table."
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
        ps = [j["investigate"]["extractor"], j["investigate"]["checker"]] + j["ai_reader"]["readers"] + [j["ai_reader"]["arbiter"]]
        for p in ps:
            self.assertRegex(p["key_env"], r"^[A-Z_]+_API_KEY$")
            self.assertTrue(p["url"].startswith("https://"))
        self.assertNotEqual(j["investigate"]["extractor"]["model"], j["investigate"]["checker"]["model"])
        self.assertEqual(len({p["model"] for p in j["ai_reader"]["readers"] + [j["ai_reader"]["arbiter"]]}), 3)
