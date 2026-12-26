import time
import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import crawler
import investigator as inv

PAGES, REDIR, LOG, COND = {}, {}, [], []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        LOG.append(self.path)
        if self.path == "/robots.txt":
            body, ct = "User-agent: *\nDisallow: /private/\nCrawl-delay: 0\n", "text/plain"
        elif self.path == "/slow.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            for _ in range(6):
                self.wfile.write(b"x" * 70000)
                self.wfile.flush()
                time.sleep(0.4)
            return
        elif self.path in REDIR:
            self.send_response(302)
            self.send_header("Location", REDIR[self.path])
            self.end_headers()
            return
        elif self.path in PAGES:
            body, ct = PAGES[self.path], "text/html"
        else:
            self.send_response(404)
            self.end_headers()
            return
        etag = '"%s"' % hashlib.sha256(body.encode()).hexdigest()[:16]
        if self.headers.get("If-None-Match"):
            COND.append(self.path)
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("ETag", etag)
        self.end_headers()
        self.wfile.write(body.encode())


def page(title, body, links=()):
    return "<html><head><title>%s</title></head><body><p>%s</p>%s</body></html>" % (
        title, body, "".join('<a href="%s">%s</a>' % (l, l) for l in links))


GOOD = "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 390,000. Rejected votes: 5,000."
BIG_GAP = "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 300,000. Rejected votes: 5,000."


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        LOG.clear(); COND.clear(); REDIR.clear(); PAGES.clear()
        PAGES.update({
            "/": page("Home", "welcome", ["/results.html", "/private/secret.html", "http://other.example/x", "/deep1.html"]),
            "/results.html": page("2023 presidential results", GOOD),
            "/deep1.html": page("Deep 1", "x", ["/deep2.html"]),
            "/deep2.html": page("Deep 2", "x", ["/deep3.html"]),
            "/deep3.html": page("Deep 3", "x"),
            "/private/secret.html": page("Secret", "should never be fetched"),
            "/hidden.html": page("Unlinked", "never linked from anywhere"),
        })
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.base = "http://127.0.0.1:%d/" % self.port
        self.cfg = {"seeds": [self.base], "allowed_hosts": ["127.0.0.1"], "allow_http_hosts": ["127.0.0.1"], "delay": 0,
                    "max_depth": 2, "max_pages": 50, "recheck_hours": 1000,
                    "scope_rules": [{"pattern": "2023.*presidential", "scope": "2023 presidential national"}]}
        self.save()

    def save(self):
        with open(os.path.join(self.d, "sources.json"), "w") as fh:
            json.dump({"publisher": "Test", "sources": self.sources() if hasattr(self, "_srcs") else [], "crawl": self.cfg}, fh)

    def sources(self):
        return self._srcs

    def reload_cfg(self):
        with open(os.path.join(self.d, "sources.json")) as fh:
            conf = json.load(fh)
        conf["crawl"] = self.cfg
        with open(os.path.join(self.d, "sources.json"), "w") as fh:
            json.dump(conf, fh)

    def run_inv(self):
        return inv.run_once(self.d, "before", False)

    def count(self, path):
        return LOG.count(path)


class CrawlTests(Base):
    def test_follows_links_respects_robots_depth_allowlist_and_never_guesses(self):
        s = crawler.crawl(self.d)
        self.assertNotIn("/private/secret.html", LOG)
        self.assertNotIn("/hidden.html", LOG)
        self.assertNotIn("/deep3.html", LOG)
        self.assertIn("/deep2.html", LOG)
        self.assertFalse([p for p in LOG if "other.example" in p])
        self.assertEqual(s["blocked_by_robots"], 1)
        self.assertEqual(len(s["new"]), 4)

    def test_discovered_documents_flow_into_investigator(self):
        crawler.crawl(self.d)
        stats, notes, feed = self.run_inv()
        f = [x for x in feed["findings"] if x["code"] == "ID-BALLOTS"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["scope"], "2023 presidential national")
        self.assertTrue(f[0]["reconciles"])
        self.assertEqual(f[0]["evidence_level"], "established")

    def test_unlisted_host_and_insecure_scheme_refused(self):
        c = crawler.Crawler({"allowed_hosts": ["example.org"], "delay": 0})
        self.assertFalse(c.allowed("http://example.org/x"))
        self.assertFalse(c.allowed("https://evil.example/x"))
        self.assertTrue(c.allowed("https://example.org/x"))

    def test_robots_unreachable_means_do_not_crawl(self):
        c = crawler.Crawler({"allowed_hosts": ["127.0.0.1"], "allow_http_hosts": ["127.0.0.1"], "delay": 0})
        self.assertFalse(c.can_fetch("http://127.0.0.1:1/anything"))

    def test_sitemap_urls_are_used(self):
        PAGES["/sitemap.xml"] = "<urlset><url><loc>http://127.0.0.1:%d/from-sitemap.html</loc></url></urlset>" % self.port
        PAGES["/from-sitemap.html"] = page("Register notice", "x")
        crawler.crawl(self.d)
        self.assertIn("/from-sitemap.html", LOG)

    def test_sitemap_is_read_at_most_once_a_day(self):
        PAGES["/sitemap.xml"] = "<urlset></urlset>"
        crawler.crawl(self.d)
        crawler.crawl(self.d)
        self.assertEqual(self.count("/sitemap.xml"), 1)

    def test_context_hosts_never_trigger_a_sitemap_read(self):
        self.cfg["allowed_hosts"] = []
        self.cfg["seeds"] = []
        self.cfg["context_seeds"] = [self.base]
        self.cfg["context_hosts"] = ["127.0.0.1"]
        self.reload_cfg()
        PAGES["/sitemap.xml"] = "<urlset></urlset>"
        crawler.crawl(self.d)
        self.assertEqual(self.count("/sitemap.xml"), 0)

    def test_time_limit_stops_the_pass_and_the_next_pass_resumes(self):
        self.cfg["max_minutes"] = 0
        self.reload_cfg()
        s1 = crawler.crawl(self.d)
        self.assertTrue(s1["time_limit"])
        self.assertEqual(s1["fetched"], 0)
        self.assertGreater(s1["still_queued"], 0)
        self.cfg["max_minutes"] = 5
        self.reload_cfg()
        s2 = crawler.crawl(self.d)
        self.assertFalse(s2["time_limit"])
        self.assertIn("/results.html", LOG)

    def test_a_trickling_server_is_cut_off_and_skipped_for_the_run(self):
        c = crawler.Crawler({"allowed_hosts": ["127.0.0.1"], "allow_http_hosts": ["127.0.0.1"], "delay": 0, "max_seconds_per_request": 1})
        t = time.time()
        with self.assertRaises(TimeoutError):
            c.get(self.base + "slow.html")
        self.assertLess(time.time() - t, 2.5)
        self.assertIn("127.0.0.1", c.down)
        with self.assertRaises(crawler.HostDown):
            c.get(self.base + "results.html")

    def test_selfcheck_reports_all_toolchain_files(self):
        self.assertEqual(inv.selfcheck(), 0)


class ProgressTests(Base):
    def test_a_crawl_that_hits_the_page_limit_resumes_instead_of_restarting(self):
        self.cfg["max_pages"] = 2
        self.reload_cfg()
        s1 = crawler.crawl(self.d)
        self.assertGreater(s1["still_queued"], 0)
        for _ in range(4):
            crawler.crawl(self.d)
        for path in ("/", "/results.html", "/deep1.html", "/deep2.html"):
            self.assertEqual(self.count(path), 1, "%s fetched %d times" % (path, self.count(path)))

    def test_conditional_requests_use_etag_and_unchanged_pages_are_not_reprocessed(self):
        crawler.crawl(self.d)
        self.cfg["recheck_hours"] = 0
        self.reload_cfg()
        s = crawler.crawl(self.d)
        self.assertGreater(len(COND), 0)
        self.assertGreater(s["unchanged"], 0)
        self.assertEqual(s["changed"], [])
        self.assertEqual(s["new"], [])

    def test_state_survives_a_crash_mid_crawl(self):
        calls = []

        def boom(url):
            calls.append(url)
            if len(calls) == 2:
                raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            crawler.crawl(self.d, progress=boom)
        st = json.load(open(os.path.join(self.d, "crawl_state.json")))
        self.assertGreaterEqual(len(st["urls"]), 2)
        self.assertGreater(len(st["pending"]), 0)

    def test_repeated_failures_back_off(self):
        PAGES["/"] = page("Home", "x", ["/gone.html"])
        crawler.crawl(self.d)
        for _ in range(4):
            crawler.crawl(self.d)
        self.assertLessEqual(self.count("/gone.html"), 3)


class AutoModeTests(Base):
    def test_one_pass_crawls_investigates_publishes_and_builds_the_site(self):
        self.assertEqual(crawler.main(["auto", self.d, "--once"]), 0)
        self.assertTrue(os.path.exists(os.path.join(self.d, "public", "feed.json")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "index.html")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "verify.html")))

    def test_no_site_flag_skips_the_website(self):
        crawler.main(["auto", self.d, "--once", "--no-site"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "site")))


class RedirectTests(Base):
    def test_redirect_to_unlisted_host_is_refused_and_logged(self):
        REDIR["/jump"] = "http://other.example/x"
        PAGES["/"] = page("Home", "x", ["/jump"])
        s = crawler.crawl(self.d)
        self.assertEqual(s["redirects_refused"], 1)
        self.assertFalse([p for p in LOG if "other.example" in p])
        _, _, feed = self.run_inv()
        self.assertTrue(any(e["kind"] == "redirect_refused" for e in inv_events(self.d)))

    def test_redirect_into_a_robots_disallowed_path_is_refused(self):
        REDIR["/jump"] = "/private/secret.html"
        PAGES["/"] = page("Home", "x", ["/jump"])
        s = crawler.crawl(self.d)
        self.assertEqual(s["redirects_refused"], 1)
        self.assertNotIn("/private/secret.html", LOG)

    def test_permitted_redirect_is_followed_recorded_and_not_fetched_twice(self):
        REDIR["/old-results"] = "/results.html"
        PAGES["/"] = page("Home", "x", ["/old-results", "/results.html"])
        crawler.crawl(self.d)
        self.assertTrue(any(e["kind"] == "redirect_followed" for e in inv_events(self.d)))
        self.assertLessEqual(self.count("/results.html"), 2)

    def test_https_to_http_downgrade_is_refused(self):
        c = crawler.Crawler({"allowed_hosts": ["example.org"], "allow_http_hosts": ["example.org"], "delay": 0})
        ok, why = c.redirect_ok("https://example.org/a", "http://example.org/a", for_robots=True)
        self.assertFalse(ok)
        self.assertIn("downgrade", why)


def inv_events(d):
    db = inv.open_db(d)
    try:
        return [dict(r) for r in db.execute("SELECT * FROM events").fetchall()]
    finally:
        db.close()


class EvidenceTests(Base):
    def test_every_version_survives_even_when_the_site_changes_twice_between_investigator_runs(self):
        crawler.crawl(self.d)
        self.run_inv()
        shas = {hashlib.sha256(PAGES["/results.html"].encode()).hexdigest()}
        for votes in ("390,500", "391,000"):
            PAGES["/results.html"] = page("2023 presidential results", GOOD.replace("390,000", votes))
            shas.add(hashlib.sha256(PAGES["/results.html"].encode()).hexdigest())
            self.cfg["recheck_hours"] = 0
            self.reload_cfg()
            crawler.crawl(self.d)                      # two crawls, no investigator run in between
        stats, notes, feed = self.run_inv()
        sid = [s for s in feed["sources"] if s["scope"] == "2023 presidential national"][0]
        self.assertEqual({v["sha256"] for v in sid["versions"]}, shas)
        for v in sid["versions"]:
            self.assertTrue(os.path.exists(os.path.join(self.d, "public", v["evidence_path"])))
            self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", v["sha256"] + ".html")))
        kinds = [e["kind"] for e in feed["source_events"]]
        self.assertGreaterEqual(kinds.count("version_archived"), 2)

    def test_objects_are_write_once(self):
        data = b"hello"
        h, p = inv.store_object(self.d, data, ".txt")
        mtime = os.path.getmtime(p)
        h2, p2 = inv.store_object(self.d, data, ".txt")
        self.assertEqual((h, p, mtime), (h2, p2, os.path.getmtime(p2)))


class PrivacyTests(Base):
    def test_voter_roll_found_by_the_crawler_is_not_kept_or_published(self):
        rows = "<br>".join("%d Okafor Chinedu 0803%07d 90F5B8A1B2C3D4E5F6%d M Trader" % (i, i, i % 10) for i in range(1, 40))
        PAGES["/"] = page("Home", "x", ["/roll.html", "/results.html"])
        PAGES["/roll.html"] = page("Voter roll extract", "Registered voters 1,000,000 listed below.<br>" + rows)
        s = crawler.crawl(self.d)
        self.assertEqual(s["quarantined"], 1)
        for root, _, files in os.walk(self.d):
            for f in files:
                if f.endswith((".html", ".txt", ".json")) and "ledger" not in f:
                    with open(os.path.join(root, f), encoding="utf-8", errors="ignore") as fh:
                        self.assertNotIn("Okafor", fh.read(), os.path.join(root, f))
        stats, notes, feed = self.run_inv()
        q = [x for x in feed["sources"] if x["status"] == "quarantined"]
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]["versions"], [])
        self.assertTrue(any(e["kind"] == "private_data_quarantined" for e in feed["source_events"]))
        self.assertNotIn("Okafor", json.dumps(feed))
        self.assertNotIn("0803", json.dumps(feed))
        self.assertTrue(all(f["scope"] != "doc:" + q[0]["id"] for f in feed["findings"]))


class QuestionTests(Base):
    def test_unconfirmed_discrepancy_creates_a_question_that_steers_the_crawl(self):
        PAGES["/results.html"] = page("2023 presidential results", BIG_GAP)
        crawler.crawl(self.d)
        stats, notes, feed = self.run_inv()
        self.assertEqual([f for f in feed["findings"] if f["code"] == "ID-BALLOTS"][0]["evidence_level"], "preliminary")
        db = inv.open_db(self.d)
        qs = crawler.research_questions(db, self.d, self.cfg)
        db.close()
        text = " ".join(q["text"] for q in qs)
        self.assertIn("independent source", text)
        near = crawler.question_boost("https://x.org/valid-votes-rejected-votes-2023-presidential-national.pdf", "", qs)
        far = crawler.question_boost("https://x.org/about-us.html", "about us", qs)
        self.assertGreater(near, far)
        stats, notes, feed = self.run_inv()
        self.assertTrue(any(q["status"] == "open" and "independent source" in q["text"] for q in feed["research_questions"]))

    def test_question_closes_when_the_finding_is_confirmed(self):
        PAGES["/results.html"] = page("2023 presidential results", BIG_GAP)
        crawler.crawl(self.d)
        self.run_inv()
        db = inv.open_db(self.d)
        crawler.research_questions(db, self.d, self.cfg)
        db.close()
        PAGES["/confirm.html"] = page("Independent tally", BIG_GAP)
        PAGES["/"] = page("Home", "x", ["/results.html", "/confirm.html"])
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        for sc in conf["sources"]:
            if sc["scope"] == "2023 presidential national":
                sc["origin_group"] = "Origin one"
        conf["crawl"]["scope_rules"] = [{"pattern": "results|tally", "scope": "2023 presidential national"}]
        json.dump(conf, open(os.path.join(self.d, "sources.json"), "w"))
        self.cfg = conf["crawl"]
        self.cfg["recheck_hours"] = 0
        self.reload_cfg()
        crawler.crawl(self.d)
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        for sc in conf["sources"]:
            if sc["url"].endswith("confirm.html"):
                sc["origin_group"] = "Origin two"
        json.dump(conf, open(os.path.join(self.d, "sources.json"), "w"))
        stats, notes, feed = self.run_inv()
        f = [x for x in feed["findings"] if x["code"] == "ID-BALLOTS" and x["status"] == "published"][0]
        self.assertEqual(f["evidence_level"], "established")
        db = inv.open_db(self.d)
        crawler.research_questions(db, self.d, self.cfg)
        open_q = db.execute("SELECT COUNT(*) FROM questions WHERE status='open' AND text LIKE '%independent source%'").fetchone()[0]
        db.close()
        self.assertEqual(open_q, 0)

    def test_advisory_questions_from_a_file_only_change_order(self):
        with open(os.path.join(self.d, "q.json"), "w") as fh:
            json.dump([{"text": "Look for tribunal exhibits", "terms": ["tribunal", "exhibit"]}], fh)
        self.cfg["extra_questions_file"] = "q.json"
        db = inv.open_db(self.d)
        qs = crawler.research_questions(db, self.d, self.cfg)
        db.close()
        self.assertEqual([q["origin"] for q in qs], ["external-advisory"])
        self.assertGreater(crawler.question_boost("https://x.org/tribunal-exhibit-12.pdf", "", qs), 0)


class MissingRobots(unittest.TestCase):
    def test_only_amazons_answer_for_a_missing_file_counts_as_no_robots(self):
        import crawler as C
        body = b"<Error><Code>AccessDenied</Code></Error>"
        self.assertTrue(C.s3_missing(403, {"server": "AmazonS3"}, body))
        self.assertFalse(C.s3_missing(403, {"server": "cloudflare"}, body)); self.assertFalse(C.s3_missing(403, {"Server": "AmazonS3"}, b""))
        self.assertFalse(C.s3_missing(500, {"Server": "AmazonS3"}, body))


if __name__ == "__main__":
    unittest.main()


class ContextTierTests(Base):
    def setUp(self):
        super().setUp()
        ctx = "http://localhost:%d/" % self.port
        PAGES["/news.html"] = page("A news story", "Registered voters: 9,999,999. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 390,000. Rejected votes: 5,000.",
                                   ["/news2.html"])
        PAGES["/news2.html"] = page("Second news page", "more")
        PAGES["/"] = page("Home", "welcome", ["/results.html", ctx + "news.html"])
        self.cfg["context_hosts"] = ["localhost"]
        self.cfg["allow_http_hosts"] = ["127.0.0.1", "localhost"]
        self.cfg["context_depth"] = 1
        self.reload_cfg()

    def test_context_pages_are_archived_but_never_read_for_figures_or_copied_public(self):
        crawler.crawl(self.d)
        with open(os.path.join(self.d, "sources.json")) as fh:
            reg = {s["url"]: s for s in json.load(fh)["sources"]}
        news = [s for u, s in reg.items() if u.endswith("/news.html")][0]
        self.assertEqual(news["origin_group"], "context:localhost")
        stats, notes, feed = self.run_inv()
        db = inv.open_db(self.d)
        claims = [dict(r) for r in db.execute("SELECT * FROM claims").fetchall()]
        db.close()
        self.assertFalse([c for c in claims if c["value"] == 9999999])
        self.assertTrue(any(c["value"] == 1000000 for c in claims))  # the primary page is still read
        ns = [s for s in feed["sources"] if s["id"] == news["id"]][0]
        self.assertEqual(ns["tier"], "context")
        self.assertTrue(all(v.get("private") and v["evidence_path"] == "" for v in ns["versions"]))
        ev = os.path.join(self.d, "public", "evidence")
        for v in ns["versions"]:
            self.assertFalse(os.path.exists(os.path.join(ev, v["sha256"] + ".html")))
        # the private copy is kept
        self.assertTrue(os.path.exists(os.path.join(self.d, "archive", "objects", ns["sha256"] + ".html")))

    def test_context_depth_and_page_limit(self):
        crawler.crawl(self.d)
        self.assertNotIn("/news2.html", LOG)  # depth 1 from the context seed is the page itself, links from it are not followed
        LOG.clear()
        self.cfg["context_max_pages"] = 0
        self.cfg["recheck_hours"] = 0
        self.reload_cfg()
        crawler.crawl(self.d)
        self.assertNotIn("/news.html", LOG)

    def test_evidence_page_labels_context_and_figures_never_come_from_it(self):
        import civiclens_site as site
        crawler.crawl(self.d)
        self.run_inv()
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "evidence.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("Context from other sources", html)
        self.assertIn("No figure, finding or result on this site comes from them", html)
        self.assertIn("A news story", html)


class LiveWindow(unittest.TestCase):
    def test_live_blogs_are_rechecked_often_only_around_election_day(self):
        import calendar, crawler as C
        cfg = {"recheck_hours": 6, "live_dates": ["2027-01-16"], "live_recheck_hours": 0.5}
        noon = lambda d: calendar.timegm((2027, 1, d, 12, 0, 0))
        self.assertEqual(C.effective_recheck(cfg, noon(16)), 1800)
        self.assertEqual(C.effective_recheck(cfg, noon(17)), 1800)
        self.assertEqual(C.effective_recheck(cfg, noon(10)), 6 * 3600)
        self.assertEqual(C.effective_recheck({"recheck_hours": 6}, noon(16)), 6 * 3600)
