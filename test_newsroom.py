import json
import os
import subprocess

import alerts as AL
import commitments as CM
import newsroom as NR
from test_newdata import put
from test_results import Base, row

CH = ["body", "reference", "commitment", "commitment_url", "status", "evidence_url", "as_of", "note", "document"]


def cm(**k):
    d = dict(body="INEC", reference="R1", commitment="Publish polling unit results on time.", commitment_url="https://inec.example.org/p", status="partly_implemented",
             evidence_url="https://inec.example.org/report", as_of="2026-12-01", note="", document="")
    d.update(k)
    return [d[h] for h in CH]


class Commitments(Base):
    def test_status_needs_a_document_and_changes_keep_history(self):
        f = put(self.d, "c.csv", CH, [cm(), cm(reference="R2", status="implemented", evidence_url=""), cm(reference="R3", status="no_document_found", evidence_url=""), cm(reference="R4", status="done")])
        st = CM.load(self.d, f)
        self.assertEqual((st["new"], len(st["rejected"])), (2, 2))
        f2 = put(self.d, "c2.csv", CH, [cm(status="implemented", as_of="2027-01-02")])
        self.assertEqual(CM.load(self.d, f2)["changed"], 1)
        r = [x for x in CM.read(self.d) if x["reference"] == "R1"][0]
        self.assertEqual((r["status"], [e["status"] for e in r["earlier"]]), ("implemented", ["partly_implemented"]))

    def test_page_says_no_document_is_not_a_finding(self):
        CM.load(self.d, put(self.d, "c.csv", CH, [cm(reference="R3", status="no_document_found", evidence_url="")]))
        self.imp([row()])
        self.build()
        t = self.page("commitments.html")
        self.assertIn("does not judge", t)
        self.assertIn("says nothing about whether it was done", t)


class Newsroom(Base):
    def test_home_has_the_centre_and_new_pages_exist(self):
        self.imp([row(valid=290)])
        self.imp([row(valid=295, cast=305, acc=305)])
        self.build()
        h = self.page("index.html")
        self.assertIn("Live investigation centre", h)
        self.assertIn("changes recorded in all", h)
        for p in ("calculate.html", "charter.html", "commitments.html"):
            self.assertIn(p, h)
            self.assertTrue(os.path.exists(os.path.join(self.d, "site", p)))
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "calc.js")))
        self.assertIn("Draft", self.page("charter.html"))
        self.assertIn("not confirmation", self.page("calculate.html"))

    def test_calculator_arithmetic_runs_in_a_browser_engine(self):
        js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "calc.js")
        script = ("var els={};function mk(){return {value:'',innerHTML:'',addEventListener:function(){}}}"
                  "var box=mk(),t=mk(),f=mk(),o=mk();"
                  "global.document={getElementById:function(i){return {calc:box,ct:t,cf:f,co:o,defaults:mk()}[i]||mk()},querySelectorAll:function(){return []}};"
                  "global.fetch=function(){return Promise.reject()};"
                  "require(%s);t.value='11,088,238';f.value='1,608,660';box.innerHTML='';" % json.dumps(js))
        # trigger run through the registered handler by re-requiring after values are set
        script2 = ("var box={innerHTML:''},o={innerHTML:''},t={value:'11,088,238',addEventListener:function(){}},f={value:'1,608,660',addEventListener:function(){}};"
                   "global.document={getElementById:function(i){return {calc:box,ct:t,cf:f,co:o}[i]||{innerHTML:'',addEventListener:function(){}}},querySelectorAll:function(){return []}};"
                   "global.fetch=function(){return Promise.reject()};require(%s);console.log(o.innerHTML);" % json.dumps(js))
        out = subprocess.run(["node", "-e", script2], capture_output=True, text=True, timeout=30).stdout
        self.assertIn("14.51%", out)
        self.assertIn("9,479,578", out)
        self.assertIn("does not confirm", out)

    def test_the_new_pages_never_call_or_rank_a_result(self):
        self.imp([row()])
        self.build()
        for p in ("commitments.html", "calculate.html", "charter.html", "index.html"):
            t = self.page(p).lower()
            for w in ("winner", "winning", "leading", "ahead"):
                self.assertNotIn(w, t, p)


import rules_log as RL
import verify_chain


class Rules(Base):
    def setcfg(self, **kw):
        c = json.load(open(os.path.join(self.d, "sources.json")))
        for k, v in kw.items():
            c[k] = v
        json.dump(c, open(os.path.join(self.d, "sources.json"), "w"))

    def test_a_changed_setting_is_recorded_published_and_alerted_and_secrets_are_hidden(self):
        self.imp([row()])
        self.setcfg(suspicions={"confirmations_required": 1}, reader={"api_key": "sk-verysecret", "model": "m", "providers": [{"name": "a", "key_env": "A_KEY", "url": "https://x.example/y"}]})
        self.assertEqual(RL.record(self.d), [])
        self.assertEqual(RL.record(self.d), [])
        self.setcfg(suspicions={"confirmations_required": 2}, rule_note="two people from now on")
        ch = RL.record(self.d)
        self.assertEqual([(c["key"], c["old"], c["new"]) for c in ch], [("rule_note", None, '"two people from now on"'), ("suspicions.confirmations_required", "1", "2")])
        t = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read()
        self.assertTrue(verify_chain.check(t)["ok"])
        self.assertIn("suspicions.confirmations_required changed from 1 to 2", t)
        self.assertIn("two people from now on", t)
        self.assertNotIn("sk-verysecret", json.dumps(RL.read(self.d)))
        self.assertIn("Setting or rule", {a["area"] for a in AL.collect(self.d)})

    def test_page_on_site_lists_the_change_history(self):
        self.imp([row()])
        self.build()
        self.setcfg(suspicions={"confirmations_required": 2})
        self.build()
        t = self.page("rules_settings.html")
        self.assertIn("confirmations_required", t)
        self.assertIn("none can change without a line appearing", t)


class Seed(Base):
    def test_the_eu_recommendations_seed_loads_all_23_with_six_priorities(self):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seeds", "eu_eom_nigeria_2023_recommendations.csv")
        st = CM.load(self.d, p)
        self.assertEqual((st["new"], len(st["rejected"])), (23, 0))
        rs = CM.read(self.d)
        self.assertEqual(sum(1 for r in rs if r["note"].startswith("EU priority")), 6)
        self.assertEqual({r["status"] for r in rs}, {"no_document_found"})


import track as TK
import investigator as INV


class Tracking(Base):
    def keep(self, name, ext, body, title):
        sha = INV.store_object(self.d, body.encode(), ext) if False else None
        import hashlib
        sha = hashlib.sha256(body.encode()).hexdigest()
        od = os.path.join(self.d, "archive", "objects")
        os.makedirs(od, exist_ok=True)
        open(os.path.join(od, sha + ext), "wb").write(body.encode())
        db = self.db()
        db.execute("INSERT OR REPLACE INTO sources(id,title,url,origin_group,scope,as_of,path,sha256,fetched_at,status) VALUES(?,?,?,?,?,?,?,?,?,?)", (name, title, "https://news.example/" + name, "g", "s", "", "", sha, "2026-12-11T00:00:00Z", "ok"))
        db.execute("INSERT OR REPLACE INTO versions VALUES(?,?,?,?,?)", (name, sha, ext, len(body), "2026-12-11T00:00:00Z"))
        db.commit()
        db.close()

    def test_documents_are_matched_automatically_and_nothing_is_judged(self):
        CM.load(self.d, put(self.d, "c.csv", CH, [cm(reference="R6", commitment="Upload polling unit and collation results in real time to a database that can be tracked and scraped.", status="no_document_found", evidence_url="")]))
        self.keep("a", ".html", "<html><body><p>INEC says polling unit results will be uploaded in real time and collation results published to a tracked database that anyone can scrape.</p></body></html>", "INEC statement")
        self.keep("b", ".html", "<html><body><p>The weather in Abuja is warm. Results of the football match were uploaded.</p></body></html>", "Unrelated")
        st = TK.run(self.d)
        self.assertEqual(st["new_matches"], 1)
        self.assertEqual(TK.run(self.d)["scanned"], 0)
        m = TK.read(self.d)[("INEC", "R6")]
        self.assertEqual([x["title"] for x in m], ["INEC statement"])
        a = [x for x in AL.collect(self.d) if x["area"] == "Document bearing on a commitment"]
        self.assertEqual(len(a), 1)
        self.imp([row()])
        self.build()
        t = self.page("commitments.html")
        self.assertIn("INEC statement", t)
        self.assertIn("1 document may bear on this", t)
        for w in ("failed", "broken promise", "not delivered", "delivered"):
            self.assertNotIn(w, t.lower())

    def test_a_new_commitment_is_matched_against_documents_already_kept(self):
        self.keep("a", ".html", "<p>Campaign money must pass through dedicated bank accounts with disclosure and sanctions for breaches.</p>", "Finance rules")
        CM.load(self.d, put(self.d, "c.csv", CH, [cm(reference="R11", commitment="Require dedicated bank accounts for campaign money, with disclosure and sanctions.", status="no_document_found", evidence_url="")]))
        self.assertEqual(TK.run(self.d)["new_matches"], 1)


class Leaks(Base):
    def test_credentials_hidden_in_lists_urls_and_bare_values(self):
        c = {"reader": {"providers": [{"name": "a", "key_env": "A_KEY", "api_key": "sk-LEAK-123456789", "url": "https://x.example/y?token=abc123secretvalue&m=1"}]},
             "note": "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV", "x": {"headers": [{"Authorization": "Bearer zzzzzzzzzz"}]}, "other": ["AIzaSyABCDEFGHIJKLMNOPQRSTUVWXYZ0123"]}
        blob = json.dumps(RL.flatten(c))
        for leak in ("LEAK-123456789", "abc123secretvalue", "ABCDEFGHIJKLMNOPQRSTUV", "zzzzzzzzzz", "AIzaSyABCDEFGHIJ"):
            self.assertNotIn(leak, blob)
        self.assertIn("A_KEY", blob)
        self.assertIn("m=1", blob)

    def test_a_secret_added_later_never_reaches_the_public_history(self):
        self.imp([row()])
        RL.record(self.d)
        c = json.load(open(os.path.join(self.d, "sources.json")))
        c["reader"] = {"providers": [{"name": "a", "api_key": "sk-REALKEY-987654321"}]}
        json.dump(c, open(os.path.join(self.d, "sources.json"), "w"))
        RL.record(self.d)
        everything = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read() + json.dumps(RL.read(self.d))
        self.assertNotIn("REALKEY", everything)
