import csv
import json
import os
import unittest

import civiclens_site as site
import crawler
import investigator as inv
import test_crawler as TC
import triage as T

C = {"keep_threshold": 6, "trusted_hosts": []}
RELEVANT_TEXT = ("INEC has published the EC8A forms for polling unit 13/02/03/005. A discrepancy was reported between the figures on the form and the IReV upload. "
                 "The 2027 election register of voters and the governorship election were discussed in Nigeria. " * 2)
GOSSIP = "Celebrity lifestyle news. Buy now. Football transfer news and fashion tips. Subscribe for more. " * 4


class Score(unittest.TestCase):
    def test_a_relevant_page_is_kept_and_every_point_is_explained(self):
        r = T.score("https://news.example/a", "INEC forms and a discrepancy", RELEVANT_TEXT, C)
        self.assertEqual(r["decision"], "keep")
        self.assertEqual(r["score"], sum(x["points"] for x in r["reasons"]))
        names = {x["signal"] for x in r["reasons"]}
        self.assertTrue({"polling unit code", "INEC named", "result form or portal", "discrepancy language"} <= names)

    def test_entertainment_and_thin_pages_are_left(self):
        self.assertEqual(T.score("https://x.example/", "Celebrity gossip", GOSSIP, C)["decision"], "left")
        r = T.score("https://x.example/", "Election", "short", C)
        self.assertEqual(r["decision"], "left")
        self.assertIn("almost no text", {x["signal"] for x in r["reasons"]})

    def test_matches_are_capped_so_repetition_cannot_inflate_a_score(self):
        r = T.score("https://x.example/", "t", ("13/02/03/005 " * 500) + "x" * 300, C)
        self.assertEqual([x for x in r["reasons"] if x["signal"] == "polling unit code"][0]["points"], 9)

    def test_trusted_host_adds_points_the_same_way_everywhere(self):
        c = {"keep_threshold": 6, "trusted_hosts": ["observers.example"]}
        a = T.score("https://reports.observers.example/x", "Statement", "text " * 100 + "election Nigeria", c)
        b = T.score("https://other.example/x", "Statement", "text " * 100 + "election Nigeria", c)
        self.assertEqual(a["score"] - b["score"], 5)

    def test_the_same_page_always_gets_the_same_score(self):
        a = T.score("https://x.example/a", "t", RELEVANT_TEXT, C)
        b = T.score("https://x.example/a", "t", RELEVANT_TEXT, C)
        self.assertEqual(a, b)


class CrawlTriage(TC.Base):
    def setUp(self):
        super().setUp()
        ctx = "http://localhost:%d/" % self.port
        TC.PAGES["/news.html"] = TC.page("INEC forms discrepancy", RELEVANT_TEXT, ["/more.html"])
        TC.PAGES["/gossip.html"] = TC.page("Celebrity lifestyle", GOSSIP, ["/after.html"])
        TC.PAGES["/"] = TC.page("Home", "welcome", ["/results.html", ctx + "news.html", ctx + "gossip.html"])
        self.cfg["context_hosts"] = ["localhost"]
        self.cfg["allow_http_hosts"] = ["127.0.0.1", "localhost"]
        self.cfg["context_depth"] = 1
        self.reload_cfg()
        self.set_triage({"enabled": True, "keep_threshold": 6})

    def reload_cfg(self):
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["crawl"] = self.cfg
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)

    def set_triage(self, t):
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["triage"] = t
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)

    def objects(self):
        p = os.path.join(self.d, "archive", "objects")
        return os.listdir(p) if os.path.exists(p) else []

    def test_relevant_context_page_is_kept_and_gossip_is_left_without_storing_its_bytes(self):
        st = crawler.crawl(self.d)
        self.assertEqual((st["context_kept"], st["left"]), (1, 1))
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            urls = [s["url"] for s in json.load(fh)["sources"]]
        self.assertTrue(any(u.endswith("/news.html") for u in urls))
        self.assertFalse(any(u.endswith("/gossip.html") for u in urls))
        gossip_sha = inv.sha_bytes(TC.PAGES["/gossip.html"].encode())
        self.assertFalse(any(o.startswith(gossip_sha) for o in self.objects()))
        s = T.read_summary(self.d)
        left = [r for r in s["rows"] if r["decision"] == "left"][0]
        self.assertEqual(left["sha256"], gossip_sha)
        self.assertTrue(left["reasons"])

    def test_inec_pages_are_never_triaged(self):
        crawler.crawl(self.d)
        hosts = {r["host"] for r in T.read_summary(self.d)["rows"]}
        self.assertEqual(hosts, {"localhost"})
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            self.assertTrue(any(s["url"].endswith("/results.html") for s in json.load(fh)["sources"]))

    def test_the_decisions_are_published_as_a_fingerprinted_file_and_an_event(self):
        crawler.crawl(self.d)
        with open(os.path.join(self.d, "public", "results", "triage.csv"), encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(sorted(r["decision"] for r in rows), ["keep", "left"])
        self.assertIn("INEC named", [r for r in rows if r["decision"] == "keep"][0]["reasons"])
        db = inv.open_db(self.d)
        try:
            self.assertTrue(db.execute("SELECT 1 FROM events WHERE kind='triage'").fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM datasets WHERE name='triage'").fetchone())
        finally:
            db.close()

    def test_operator_can_overrule_a_left_page_and_it_is_kept_next_crawl(self):
        crawler.crawl(self.d)
        url = "http://localhost:%d/gossip.html" % self.port
        T.set_override(self.d, url, "keep")
        self.cfg["recheck_hours"] = 0
        self.reload_cfg()
        st = crawler.crawl(self.d)
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            urls = [s["url"] for s in json.load(fh)["sources"]]
        self.assertTrue(any(u.endswith("/gossip.html") for u in urls))
        self.assertTrue(any(o.startswith(inv.sha_bytes(TC.PAGES["/gossip.html"].encode())) for o in self.objects()))
        final = [r for r in T.read_summary(self.d)["rows"] if r["url"] == url][0]
        self.assertEqual(final["decision"], "keep")
        self.assertIn("overridden by the operator", [x["signal"] for x in final["reasons"]])

    def test_off_by_default_everything_is_kept_as_before(self):
        self.set_triage({"enabled": False})
        st = crawler.crawl(self.d)
        self.assertEqual(st["left"], 0)
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            urls = [s["url"] for s in json.load(fh)["sources"]]
        self.assertTrue(any(u.endswith("/gossip.html") for u in urls))

    def test_evidence_page_lists_what_was_left_and_why(self):
        crawler.crawl(self.d)
        db = inv.open_db(self.d)
        try:
            inv.publish(db, self.d, "election", "Test")
        finally:
            db.close()
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "evidence.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("Pages looked at and left", html)
        self.assertIn("Celebrity lifestyle", html)
        self.assertIn("shop or entertainment", html)
        self.assertIn("not whether it is true", html)


if __name__ == "__main__":
    unittest.main()
