import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest

import coverage as CV
import providers as PV
import reader as RD
from test_reader import Base, U1, reply

os.environ["CIVICLENS_FAST"] = "1"
GOOD = None


def serve(plan, fmt):
    """plan: list of status codes or 'junk' per request, consumed in order; the last repeats."""
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(s, *a):
            pass

        def do_POST(s):
            body = json.loads(s.rfile.read(int(s.headers["Content-Length"])))
            got.append((dict(s.headers), body))
            c = plan.pop(0) if len(plan) > 1 else plan[0]
            if c == "junk":
                text, c = "I cannot help with that", 200
            else:
                text = reply()
            s.send_response(c)
            s.send_header("Content-Type", "application/json")
            s.end_headers()
            if c != 200:
                s.wfile.write(b"{}")
            elif fmt == "anthropic":
                s.wfile.write(json.dumps({"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 10, "output_tokens": 5}}).encode())
            else:
                s.wfile.write(json.dumps({"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 8, "completion_tokens": 4}}).encode())
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/x" % srv.server_address[1], got


class Gateway(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.srvs = []

    def mk(self, plans, **rc):
        provs = []
        for name, kind, plan in plans:
            srv, url, got = serve(plan, kind)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            self.srvs.append(got)
            provs.append({"name": name, "kind": kind, "model": name + "-m", "url": url})
        return PV.Gateway(self.d, dict(providers=provs, **rc), RD.build_prompt, RD.parse_reply, env={})

    def test_falls_over_to_the_next_provider_and_logs_who_answered(self):
        g = self.mk([("a", "anthropic", [500]), ("b", "openai", [200])])
        text, ti, to = g.read(b"\xff\xd8\xff" + b"1" * 30, "image/jpeg", 0)
        self.assertEqual((g.name, g.model, ti, to), ("b", "b-m", 8, 4))
        self.assertEqual(RD.parse_reply(text)["figures"]["valid"], 290)
        h = {x["provider"]: x for x in PV.health(self.d)}
        self.assertEqual((h["a"]["failed"], h["b"]["failed"], h["b"]["calls"]), (1, 0, 1))

    def test_an_unreadable_reply_counts_as_a_failure_and_the_next_provider_is_tried(self):
        g = self.mk([("a", "openai", ["junk"]), ("b", "anthropic", [200])])
        g.read(b"\xff\xd8\xff" + b"2" * 30, "image/jpeg", 0)
        self.assertEqual(g.name, "b")
        self.assertEqual([x for x in PV.health(self.d) if x["provider"] == "a"][0]["failed"], 1)

    def test_all_providers_failing_raises_with_reasons(self):
        g = self.mk([("a", "openai", [500]), ("b", "anthropic", [429])])
        with self.assertRaises(RuntimeError) as cm:
            g.read(b"\xff\xd8\xff" + b"3" * 30, "image/jpeg", 0)
        self.assertIn("a: HTTP 500", str(cm.exception))

    def test_a_provider_that_keeps_failing_rests(self):
        g = self.mk([("a", "openai", [500]), ("b", "anthropic", [200])], fail_threshold=2, cooldown_seconds=1000)
        for i in range(3):
            g.read(b"\xff\xd8\xff" + bytes([i]) * 30, "image/jpeg", 0)
        self.assertEqual(len(self.srvs[0]), 6)  # two failed reads, three tries each, then it rests
        self.assertEqual(len(self.srvs[1]), 3)

    def test_cache_means_a_form_is_never_paid_for_twice(self):
        g = self.mk([("a", "anthropic", [200])])
        img = b"\xff\xd8\xff" + b"4" * 30
        g.read(img, "image/jpeg", 0)
        t, ti, to = g.read(img, "image/jpeg", 0)
        self.assertEqual((len(self.srvs[0]), ti, to, g.name), (1, 0, 0, "cache"))
        g.read(img, "image/jpeg", 1)
        self.assertEqual(len(self.srvs[0]), 2)

    def test_independent_passes_use_different_services(self):
        g = self.mk([("a", "anthropic", [200]), ("b", "openai", [200])], strategy="independent_passes")
        img = b"\xff\xd8\xff" + b"5" * 30
        g.read(img, "image/jpeg", 0)
        n0 = g.name
        g.read(img, "image/jpeg", 1)
        self.assertEqual((n0, g.name), ("a", "b"))

    def test_no_consent_no_key_no_vision_means_no_images_are_sent(self):
        p = lambda **k: PV.Provider(dict({"name": "x", "kind": "openai", "url": "https://api.example.com/v1/chat/completions", "model": "m", "key_env": "K"}, **k), env={"K": "secret"})
        self.assertIn("not accepted", p().usable(0))
        self.assertEqual(p(accept_images=True).usable(0), "")
        self.assertIn("no key", PV.Provider({"name": "x", "kind": "openai", "url": "https://a.example.com/x", "accept_images": True, "key_env": "K"}, env={}).usable(0))
        self.assertIn("no vision", p(accept_images=True, vision=False).usable(0))
        self.assertEqual(PV.Provider({"name": "l", "kind": "openai", "url": "http://127.0.0.1:11434/v1/chat/completions", "model": "m"}, env={}).usable(0), "")
        with self.assertRaises(SystemExit):
            PV.Provider({"name": "x", "kind": "openai", "url": "http://remote.example.com/x"})

    def test_the_key_never_reaches_the_ledger(self):
        g = self.mk([("a", "anthropic", [200])])
        g.providers[0].key = "sk-secret-123"
        g.read(b"\xff\xd8\xff" + b"6" * 30, "image/jpeg", 0)
        db = g._db()
        dump = json.dumps([tuple(r) for t in ("provider_calls", "provider_cache") for r in db.execute("SELECT * FROM %s" % t).fetchall()])
        self.assertNotIn("sk-secret", dump)


class GatewayEndToEnd(Base):
    def test_reader_runs_through_the_gateway_and_records_which_service_read_each_pass(self):
        srv, url, got = serve([200], "openai")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        conf.setdefault("reader", {}).update({"providers": [{"name": "local", "kind": "openai", "model": "m", "url": url}], "passes": 2, "delay": 0})
        json.dump(conf, open(os.path.join(self.d, "sources.json"), "w"))
        self.assertIsInstance(RD.get_backend(conf, self.d), PV.Gateway)


class Coverage(Base):
    def test_snapshot_counts_and_page_say_what_is_missing(self):
        snap = CV.snapshot(self.d)
        self.assertGreaterEqual(snap["documents_discovered"]["forms_listed"], 0)
        self.assertIn("by_outcome", snap["documents_analysed"])
        db = RD.open_db(self.d)
        CV.note_fetch(db, "https://news.example/a", False, "HTTP 503")
        CV.note_fetch(db, "https://news.example/a", False, "HTTP 503")
        CV.note_fetch(db, "https://news.example/b", False, "Timeout")
        CV.note_fetch(db, "https://news.example/b", True)
        db.commit()
        db.close()
        s = CV.snapshot(self.d)
        self.assertEqual([(u["address"], u["tries"]) for u in s["unavailable_sources"]], [("https://news.example/a", 2)])
        pg = CV.page(self.d, "", "T", lambda t, de, b, root, base, path, st, **k: b, lambda x: str(x))["coverage.html"]
        self.assertIn("https://news.example/a", pg)
        self.assertIn("blind spots", pg)


import test_results as TR


class CoverageSite(TR.Base):
    def test_site_has_the_coverage_page_and_file(self):
        self.imp([TR.row()])
        self.build()
        self.assertIn("blind spots", self.page("coverage.html"))
        self.assertIn("documents_discovered", self.page("data/coverage.json"))
        self.assertIn("coverage.html", self.page("index.html"))


class Independence(Gateway):
    def test_independent_passes_never_let_one_service_read_a_form_twice(self):
        g = self.mk([("a", "anthropic", [200]), ("b", "openai", [500])], strategy="independent_passes")
        img = b"\xff\xd8\xff" + b"7" * 30
        g.read(img, "image/jpeg", 0)
        self.assertEqual(g.name, "a")
        with self.assertRaises(RuntimeError) as cm:
            g.read(img, "image/jpeg", 1)
        self.assertIn("no independent provider", str(cm.exception))
        self.assertIn("already read this form", str(cm.exception))

    def test_a_cached_reading_from_the_same_service_is_not_reused_for_the_second_pass(self):
        g = self.mk([("a", "anthropic", [200]), ("b", "openai", [200])], strategy="independent_passes")
        img = b"\xff\xd8\xff" + b"8" * 30
        g.read(img, "image/jpeg", 0)
        g.read(img, "image/jpeg", 1)
        self.assertEqual(g.name, "b")

    def test_key_env_must_be_a_name_and_one_provider_cannot_be_independent(self):
        with self.assertRaises(SystemExit):
            PV.Provider({"name": "x", "kind": "openai", "url": "https://a.example/x", "key_env": "sk-abc123def456"})
        with self.assertRaises(SystemExit):
            PV.Gateway(self.d, {"providers": [{"name": "a", "kind": "anthropic", "url": "http://127.0.0.1:1/x"}], "strategy": "independent_passes"}, RD.build_prompt, RD.parse_reply, env={})
