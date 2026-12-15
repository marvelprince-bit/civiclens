import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest

import deepdiscovery as DD
import providers as PV
from test_results import Base, row

os.environ["CIVICLENS_FAST"] = "1"


def server(texts):
    """Answers each POST with the next text (anthropic format). Records the prompts."""
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(s, *a):
            pass

        def do_POST(s):
            body = json.loads(s.rfile.read(int(s.headers["Content-Length"])))
            seen.append(body)
            t = texts.pop(0) if len(texts) > 1 else texts[0]
            s.send_response(200)
            s.send_header("Content-Type", "application/json")
            s.end_headers()
            s.wfile.write(json.dumps({"content": [{"type": "text", "text": t}], "usage": {"input_tokens": 5, "output_tokens": 5}}).encode())
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/x" % srv.server_address[1], seen


class Verify(unittest.TestCase):
    V = {1: 100, 2: 100, 3: 60, 4: 41, 5: 101}

    def test_equals_sum_and_percent_are_computed_by_the_engine(self):
        self.assertEqual(DD.verify({"type": "equals", "claims": [1, 2]}, self.V)[0], "matches")
        r, det = DD.verify({"type": "equals", "claims": [1, 3]}, self.V)
        self.assertEqual((r, det["difference"]), ("differs", 40))
        r, det = DD.verify({"type": "sum_equals", "claims": [3, 4], "target": 1}, self.V)
        self.assertEqual((r, det["sum"], det["difference"]), ("differs", 101, 1))
        self.assertEqual(DD.verify({"type": "within_percent", "claims": [1, 5], "percent": 2}, self.V)[0], "matches")
        self.assertEqual(DD.verify({"type": "within_percent", "claims": [1, 5], "percent": 0.5}, self.V)[0], "differs")

    def test_anything_malformed_or_invented_is_refused(self):
        for bad in ({"type": "equals", "claims": [1, 99]}, {"type": "equals", "claims": [1]}, {"type": "sum_equals", "claims": [3, 4]}, {"type": "mean", "claims": [1, 2]},
                    {"type": "equals", "claims": [1, 1]}, {"type": "equals", "claims": ["1", "2"]}, {"type": "within_percent", "claims": [1, 2], "percent": 500},
                    {"type": "within_percent", "claims": [1, 2], "percent": True}, {"type": "sum_equals", "claims": [3, 4], "target": 77}):
            with self.assertRaises(ValueError, msg=str(bad)):
                DD.verify(bad, self.V)


class Run(Base):
    def claims(self):
        db = self.db()
        for sid, t, u in (("s1", "Report A", "https://a.example/r"), ("s2", "Report B", "https://b.example/r")):
            db.execute("INSERT OR REPLACE INTO sources(id,title,url,origin_group,scope,as_of,path,sha256,fetched_at,status) VALUES(?,?,?,?,?,?,?,?,?,?)", (sid, t, u, "g", "s", "", "", "x", "2026-12-11", "ok"))
        ids = []
        for sid, m, v in (("s1", "registered_voters", 1000), ("s2", "registered_voters", 990), ("s1", "male", 600), ("s1", "female", 395)):
            cur = db.execute("INSERT INTO claims(source_id,sha256,metric,value,confidence,excerpt,locator) VALUES(?,?,?,?,?,?,?)", (sid, "x", m, v, "high", "SECRET EXCERPT TEXT", "p.%d" % v))
            ids.append(cur.lastrowid)
        db.commit()
        db.close()
        return ids

    def gw(self, *texts_by_provider):
        provs = []
        for n, texts in enumerate(texts_by_provider):
            srv, url, seen = server(list(texts))
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            provs.append({"name": "p%d" % n, "kind": "anthropic", "model": "m", "url": url})
        self.seen = seen
        return PV.Gateway(self.d, {"providers": provs}, lambda p: "", lambda t: None, env={})

    def test_proposals_are_verified_invented_ones_are_thrown_away_and_a_second_service_gives_other_views(self):
        a, b, m, f = self.claims()
        prop = json.dumps({"checks": [
            {"question": "Do the two reports give the same registered voters?", "why": "same metric, two sources", "check": {"type": "equals", "claims": [a, b]}},
            {"question": "Do male and female add up to registered voters?", "why": "parts and whole", "check": {"type": "sum_equals", "claims": [m, f], "target": a}},
            {"question": "invented", "why": "x", "check": {"type": "equals", "claims": [a, 99999]}},
            {"question": "bad type", "why": "x", "check": {"type": "average", "claims": [a, b]}}]})
        g = self.gw([prop], ["Different cut-off dates. Rounding."])
        st = DD.run(self.d, gateway=g)
        self.assertEqual((st["proposed"], st["verified"], st["differs"], st["rejected"]), (4, 2, 2, 2))
        cs = DD.read(self.d)["checks"]
        diff = [c for c in cs if c["check"]["type"] == "equals"][0]
        self.assertEqual(diff["detail"]["difference"], 10)
        self.assertEqual([c for c in cs if c["check"]["type"] == "sum_equals"][0]["detail"]["sum"], 995)
        self.assertEqual(diff["other_provider"], "p1")
        self.assertIn("cut-off", diff["other_view"])

    def test_the_prompt_carries_figures_and_titles_but_no_excerpts_and_repeats_are_not_stored_twice(self):
        a, b, m, f = self.claims()
        prop = json.dumps({"checks": [{"question": "q", "why": "w", "check": {"type": "equals", "claims": [a, b]}}]})
        g = self.gw([prop, prop], ["reasons"])
        DD.run(self.d, gateway=g)
        sent = json.dumps(g.providers[0].__dict__.get("name")) + json.dumps(self.seen)
        self.assertNotIn("SECRET EXCERPT", sent)
        DD.run(self.d, gateway=g)
        self.assertEqual(len(DD.read(self.d)["checks"]), 1)

    def test_a_reply_that_is_not_json_is_counted_and_nothing_is_stored(self):
        self.claims()
        st = DD.run(self.d, gateway=self.gw(["I would rather not."]))
        self.assertEqual((st["verified"], st["rejected"]), (0, 1))

    def test_page_labels_it_preliminary_and_never_accuses(self):
        a, b, m, f = self.claims()
        DD.run(self.d, gateway=self.gw([json.dumps({"checks": [{"question": "Same?", "why": "w", "check": {"type": "equals", "claims": [a, b]}}]})], ["Different dates."]))
        self.imp([row()])
        self.build()
        t = self.page("ai_checks.html")
        self.assertIn("Preliminary", t)
        self.assertIn("a question, not a finding", t)
        self.assertIn("https://a.example/r", t)
        for w in ("fraud", "rigged", "manipulat", "winner"):
            self.assertNotIn(w, t.lower())
        self.assertIn("ai_checks.html", self.page("index.html"))

    def test_a_provider_without_accept_text_is_never_sent_the_figures(self):
        g = PV.Gateway(self.d, {"providers": [{"name": "r", "kind": "anthropic", "url": "https://api.example.com/x", "key_env": "K"}]}, lambda p: "", lambda t: None, env={"K": "v"})
        with self.assertRaises(RuntimeError) as cm:
            g.complete("hello")
        self.assertIn("accept_text not set", str(cm.exception))
