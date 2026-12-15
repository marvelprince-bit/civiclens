import json
import os
import re
import tempfile
import unittest
import urllib.parse

import shutil
import subprocess
import investigator as inv
import verify_chain
import civiclens_site as civic_site
from test_investigator import Workspace, src


def make(extra_docs=None, sources=None, title=None):
    srcs = sources or [src("gap", "2023 presidential national", "Org A", title or "Declaration notice")]
    docs = {"gap": "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 300,000. Rejected votes: 5,000."}
    docs.update(extra_docs or {})
    ws = Workspace(srcs, docs)
    ws.run()
    conf = json.load(open(os.path.join(ws.d, "sources.json")))
    conf["site"] = {"title": "CivicLens", "tagline": "Nigeria 2027", "base_url": "https://civiclens.example",
                    "calendar": [{"label": "Presidential and National Assembly elections", "date": "2027-01-16", "source": "https://guardian.ng/x", "verified": True},
                                 {"label": "Final register published", "date": "2026-12-15", "verified": False}],
                    "highlights": [{"figure": "1,608,660", "title": "Reported invalid registrations", "note": "Previously reported by INEC. Not a new CivicLens discovery.",
                                    "source_title": "Premium Times", "source_url": "https://example.org/x"}]}
    json.dump(conf, open(os.path.join(ws.d, "sources.json"), "w"))
    return ws


def read(ws, rel):
    with open(os.path.join(ws.d, "site", rel), encoding="utf-8") as fh:
        return fh.read()


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.ws = make()
        self.res = civic_site.build(self.ws.d, today="2026-12-11")
        self.feed = json.load(open(os.path.join(self.ws.d, "public", "feed.json")))
        self.f = [f for f in self.feed["findings"] if f["code"] == "ID-BALLOTS"][0]

    def test_countdown_matches_the_official_date(self):
        page = read(self.ws, "index.html")
        self.assertIn("36 days", page)
        self.assertIn("from the official calendar", page)
        self.assertIn("to be confirmed against the official calendar", page)   # the unverified date is labelled as such

    def test_every_published_finding_has_a_permanent_page_with_stable_url(self):
        n = self.res["findings"]
        self.assertEqual(n, len([f for f in self.feed["findings"] if f["status"] == "published"]))
        before = sorted(os.listdir(os.path.join(self.ws.d, "site", "f")))
        civic_site.build(self.ws.d, today="2026-12-12")
        self.assertEqual(before, sorted(os.listdir(os.path.join(self.ws.d, "site", "f"))))
        self.assertTrue(os.path.exists(os.path.join(self.ws.d, "site", "f", self.f["id"] + ".html")))

    def test_finding_page_carries_source_date_status_and_limitations_and_reproduction(self):
        p = read(self.ws, "f/%s.html" % self.f["id"])
        for needle in ("PRELIMINARY", "Declaration notice", "Verification status", "First published", "Limitations", "Reproduce the calculation",
                       "395,000 - 305,000 = 90,000", "print(395000 - (300000 + 5000))", self.f["operands"][0]["source_sha256"]):
            self.assertIn(needle, p)
        self.assertIn("Not yet confirmed by a second independent source", p)

    def test_the_printed_check_really_gives_the_stated_difference(self):
        p = read(self.ws, "f/%s.html" % self.f["id"])
        code = re.search(r"<pre>(print\(.*?\))</pre>", p).group(1)
        self.assertEqual(eval(code.replace("print", "")), self.f["values"]["difference"])

    def test_whatsapp_link_and_copy_text_keep_status_source_and_limits(self):
        p = read(self.ws, "f/%s.html" % self.f["id"])
        wa = re.search(r'href="(https://wa\.me/\?text=[^"]+)"', p).group(1)
        text = urllib.parse.unquote(wa.split("text=", 1)[1]).replace("&amp;", "&")
        for needle in ("preliminary", "Declaration notice", "archived", "SHA-256", "Limits:", "https://civiclens.example/f/" + self.f["id"] + ".html"):
            self.assertIn(needle, text)
        self.assertLess(len(text), 900)

    def test_pages_are_light_script_free_and_make_no_third_party_requests(self):
        root = os.path.join(self.ws.d, "site")
        for base, _, files in os.walk(root):
            for name in files:
                if not name.endswith(".html") or base.endswith("evidence"):
                    continue
                path = os.path.join(base, name)
                page = open(path, encoding="utf-8").read()
                self.assertLess(len(page.encode()), 40_000, path)
                if name == "verify.html" and base == root:
                    self.assertEqual(re.findall(r"<script[^>]*>", page.lower()), ['<script src="verify.js">'])
                elif name == "live.html" and base == root:
                    self.assertEqual(re.findall(r"<script[^>]*>", page.lower()), ['<script src="live.js">'])
                elif name == "calculate.html" and base == root:
                    self.assertEqual(re.findall(r"<script[^>]*>", page.lower()), ['<script src="calc.js">'])
                else:
                    self.assertNotIn("<script", page.lower(), path)
                self.assertIn("content-security-policy", page.lower(), path)
                self.assertNotRegex(page, r"(?i)<(img|iframe|link|script)[^>]+(src|href)=[\"']https?://(?!civiclens\.example)", path)
                for m in re.finditer(r'(?:src|href)="(https?://[^"]+)"', page):
                    self.assertTrue(m.group(1).startswith(("https://wa.me/", "https://civiclens.example", "https://guardian.ng", "https://example.org")), m.group(1))

    def test_hostile_titles_cannot_inject_html(self):
        ws = make(sources=[src("gap", "2023 presidential national", "Org A", "<script>alert(1)</script><b>x")])
        civic_site.build(ws.d, today="2026-12-11")
        for base, _, files in os.walk(os.path.join(ws.d, "site")):
            for name in files:
                if name.endswith(".html") and not base.endswith("evidence"):
                    self.assertNotIn("<script>alert", open(os.path.join(base, name), encoding="utf-8").read())

    def test_corrections_and_official_replies_are_shown_beside_the_finding_never_instead(self):
        db = inv.open_db(self.ws.d)
        inv.event(db, "reply", "The 305,000 figure omits 90,000 ballots counted after the cut-off. Supplementary notice attached.", finding_id=self.f["id"], author="INEC press office")
        db.commit()
        inv.publish(db, self.ws.d, "update", "Test Publisher")
        db.close()
        civic_site.build(self.ws.d, today="2026-12-11")
        led = read(self.ws, "corrections.html")
        self.assertIn("INEC press office", led)
        self.assertIn("ballots counted after the cut-off", led)
        page = read(self.ws, "f/%s.html" % self.f["id"])
        self.assertIn("INEC press office", page)
        self.assertIn("395,000 - 305,000 = 90,000", page)          # finding still stands, reply appears beside it

    def test_data_downloads_match_the_feed_and_resist_spreadsheet_formulas(self):
        import csv
        rows = list(csv.DictReader(open(os.path.join(self.ws.d, "site", "data", "findings.csv"), encoding="utf-8")))
        self.assertEqual(len(rows), self.res["findings"])
        self.assertEqual(json.load(open(os.path.join(self.ws.d, "site", "data", "feed.json")))["feed_sha256"], self.feed["feed_sha256"])
        self.assertEqual(civic_site.csv_cell("=HYPERLINK(\"x\")"), "'=HYPERLINK(\"x\")")
        self.assertEqual(civic_site.csv_cell("-5"), "-5")

    def test_evidence_copies_are_published_and_linked(self):
        ev = read(self.ws, "evidence.html")
        sha = self.f["operands"][0]["source_sha256"]
        self.assertIn(sha, ev)
        self.assertTrue(os.path.exists(os.path.join(self.ws.d, "site", self.f["operands"][0]["evidence_path"])))

    def test_planned_features_are_not_presented_as_live(self):
        p = read(self.ws, "index.html")
        self.assertRegex(p, r"Voter register watch</b> <span class=\"b plan\">PLANNED")
        self.assertRegex(p, r"Evidence explorer</b> <span class=\"b established\">LIVE")

    def test_no_voter_level_data_reaches_the_site(self):
        rows = "\n".join("%d  Okafor Chinedu  0803%07d  90F5B8A1B2C3D4E5F6%d  M  Trader" % (i, i, i % 10) for i in range(1, 40))
        ws = make(extra_docs={"roll": "Registered voters 1,000,000.\n" + rows}, sources=[src("gap", "2023 presidential national", "Org A"), src("roll", "Roll", "Org R")])
        civic_site.build(ws.d, today="2026-12-11")
        for base, _, files in os.walk(os.path.join(ws.d, "site")):
            for name in files:
                self.assertNotIn("Okafor", open(os.path.join(base, name), encoding="utf-8", errors="ignore").read())

    def test_sitemap_lists_permanent_pages(self):
        sm = read(self.ws, "sitemap.xml")
        self.assertIn("/f/%s.html" % self.f["id"], sm)


def build_with(ws, **site_extra):
    conf = json.load(open(os.path.join(ws.d, "sources.json")))
    conf.setdefault("site", {}).update(site_extra)
    with open(os.path.join(ws.d, "sources.json"), "w") as fh:
        json.dump(conf, fh)
    civic_site.build(ws.d, today="2026-12-11")


class VerifyPage(unittest.TestCase):
    def setUp(self):
        self.ws = make()
        civic_site.build(self.ws.d, today="2026-12-11")
        self.feed = json.load(open(os.path.join(self.ws.d, "public", "feed.json")))

    def test_verify_page_and_script_are_published_and_script_is_same_origin_only(self):
        p = read(self.ws, "verify.html")
        for needle in ("fp-file", "fp-hash", "ch-go", "ch-anchors", "script-src 'self'", "connect-src 'self'"):
            self.assertIn(needle, p.replace("&#x27;", "'"))
        js = read(self.ws, "verify.js")
        self.assertNotRegex(js, r"https?://")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("eval(", js)

    def test_history_and_anchors_are_downloadable_from_the_site(self):
        self.assertTrue(os.path.exists(os.path.join(self.ws.d, "site", "data", "anchors.txt")))
        self.assertTrue(verify_chain.check(read(self.ws, "data/changelog.jsonl"), read(self.ws, "data/anchors.txt"))["ok"])

    def test_every_evidence_row_links_to_the_browser_check(self):
        f = [x for x in self.feed["findings"] if x["code"] == "ID-BALLOTS"][0]
        sha = f["operands"][0]["source_sha256"]
        self.assertIn("verify.html#" + sha, read(self.ws, "f/%s.html" % f["id"]))
        self.assertIn("verify.html#" + sha, read(self.ws, "evidence.html"))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class BrowserCodeMatchesPython(unittest.TestCase):
    JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "verify.js")

    def node(self, code):
        r = subprocess.run(["node", "-e", "const V=require(%s);%s" % (json.dumps(self.JS), code)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_sha256_matches_hashlib_for_edge_lengths(self):
        out = self.node("const c=require('crypto');let bad=[];for(const n of [0,1,55,56,63,64,65,1000,70000]){const b=c.randomBytes(n);"
                        "if(V.sha256Bytes(new Uint8Array(b))!==c.createHash('sha256').update(b).digest('hex'))bad.push(n)}console.log(JSON.stringify(bad))")
        self.assertEqual(out, "[]")

    def test_chain_check_agrees_with_python_including_unicode_and_tampering(self):
        ws = make()
        ws.run()
        fid = json.load(open(os.path.join(ws.d, "public", "feed.json")))["findings"][0]["id"]
        inv.main(["correct", ws.d, fid, "\u1ecc m\u1ecd \u00cdb\u00e0d\u00e0n \"quoted\" \U0001F5F3 tab\there"])
        log = open(os.path.join(ws.d, "public", "changelog.jsonl"), encoding="utf-8").read()
        anchors = open(os.path.join(ws.d, "public", "anchors.txt"), encoding="utf-8").read()
        py = verify_chain.check(log, anchors)
        tmp = os.path.join(ws.d, "h.json")
        json.dump({"log": log, "anchors": anchors}, open(tmp, "w", encoding="utf-8"))
        res = json.loads(self.node("const j=JSON.parse(require('fs').readFileSync(%s,'utf8'));console.log(JSON.stringify(V.checkChain(j.log,j.anchors)))" % json.dumps(tmp)))
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual(res["head"], py["head"])
        self.assertEqual(res["length"], py["length"])
        lines = log.splitlines()
        j = json.loads(lines[2]); j["text"] = "changed"; lines[2] = json.dumps(j, ensure_ascii=False)
        bad = "\n".join(lines) + "\n"
        json.dump({"log": bad, "anchors": anchors}, open(tmp, "w", encoding="utf-8"))
        res = json.loads(self.node("const j=JSON.parse(require('fs').readFileSync(%s,'utf8'));console.log(JSON.stringify(V.checkChain(j.log,j.anchors)))" % json.dumps(tmp)))
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["problems"]) > 0, not verify_chain.check(bad, anchors)["ok"])

    def test_lookup_finds_documents_and_findings_by_fingerprint(self):
        ws = make()
        civic_site.build(ws.d, today="2026-12-11")
        feed = json.load(open(os.path.join(ws.d, "public", "feed.json")))
        sha = [f for f in feed["findings"] if f["code"] == "ID-BALLOTS"][0]["operands"][0]["source_sha256"]
        tmp = os.path.join(ws.d, "feed.json")
        out = json.loads(self.node("const f=JSON.parse(require('fs').readFileSync(%s,'utf8'));console.log(JSON.stringify([V.lookup(%s,f),V.lookup('0'.repeat(64),f),V.lookup('zz',f)]))" % (
            json.dumps(tmp.replace("feed.json", "../public/feed.json") if False else os.path.join(ws.d, "public", "feed.json")), json.dumps(sha.upper()))))
        self.assertEqual(out[0]["versions"][0]["source"], "gap")
        self.assertGreaterEqual(len(out[0]["findings"]), 1)
        self.assertEqual(len({x["id"] for x in out[0]["findings"]}), len(out[0]["findings"]))
        self.assertEqual(out[1]["versions"], [])
        self.assertEqual(out[2]["versions"], [])


class TimeMachine(unittest.TestCase):
    def setUp(self):
        self.ws = make()
        self.ws.write("gap", "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 300,000. Rejected votes: 5,000.\n"
                             "Contact the returning officer at officer@example.org for queries.")
        self.ws.run()
        self.ws.write("gap", "Registered voters: 1,010,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 300,000. Rejected votes: 5,000.\n"
                             "Contact the returning officer at officer@example.org for queries.\nA supplementary notice was added.")
        self.ws.run()
        civic_site.build(self.ws.d, today="2026-12-11")

    def test_changed_document_gets_a_page_showing_changed_figures_and_lines(self):
        p = read(self.ws, "changes/gap.html")
        self.assertIn("3 versions seen", p)
        self.assertIn("1,000,000", p)
        self.assertIn("1,010,000", p)
        self.assertIn("A supplementary notice was added.", p)
        self.assertIn("registered", p)
        feed = json.load(open(os.path.join(self.ws.d, "public", "feed.json")))
        for v in feed["sources"][0]["versions"]:
            self.assertIn(v["sha256"], p)
            self.assertIn(v["evidence_path"], p)

    def test_personal_data_is_redacted_in_the_displayed_difference(self):
        p = read(self.ws, "changes/gap.html")
        self.assertNotIn("officer@example.org", p)

    def test_index_lists_changed_documents_and_says_when_nothing_changed(self):
        self.assertIn("changes/gap.html", read(self.ws, "changes.html"))
        ws = make()
        civic_site.build(ws.d, today="2026-12-11")
        self.assertIn("No document has changed", read(ws, "changes.html"))

    def test_page_does_not_claim_who_or_why(self):
        p = read(self.ws, "changes/gap.html")
        self.assertIn("does not say who changed what or why", p)


class RegisterWatch(unittest.TestCase):
    BRIDGE = {"title": "Demo roll-forward", "start": {"label": "Final register 2023", "value": 1000, "date": "2023-02-01", "source_title": "Demo", "source_url": "https://example.org/a"},
              "steps": [{"label": "New registrations", "value": 120, "date": "2026-10-06", "source_title": "Demo", "source_url": "https://example.org/b"},
                        {"label": "Removals from the old register", "value": None, "note": "not yet published"},
                        {"label": "Invalid records removed", "value": -20, "date": "2026-11-09"}],
              "reported_total": {"label": "Reported total", "value": 1130, "date": "2026-10-06", "source_title": "Demo", "source_url": "https://example.org/c"}}

    def test_empty_state_before_the_final_register(self):
        ws = make()
        civic_site.build(ws.d, today="2026-12-11")
        p = read(ws, "register.html")
        self.assertIn("Nothing is shown until the figures can be traced to a document", p)
        self.assertIn("planned", read(ws, "index.html").lower())

    def test_difference_is_computed_labelled_and_reproducible(self):
        ws = make()
        build_with(ws, register_bridge=self.BRIDGE)
        p = read(ws, "register.html")
        self.assertIn("Difference not explained by the steps above", p)
        self.assertIn("+30", p)  # 1130 - (1000 + 120 - 20)
        code = re.search(r"<pre>(print\(.*?\))</pre>", p).group(1)
        self.assertEqual(eval(code.replace("print", "")), 30)
        self.assertIn("Removals from the old register", p)
        self.assertIn("NOT YET PUBLISHED", p)
        self.assertIn("dated differently", p)
        self.assertIn("A difference is not an error and does not point to anyone", p)

    def test_unarchived_figures_make_the_page_preliminary(self):
        ws = make()
        build_with(ws, register_bridge=self.BRIDGE)
        p = read(ws, "register.html")
        self.assertIn("NOT ARCHIVED", p)
        self.assertIn("Preliminary.", p)

    def test_archived_source_shows_fingerprint_and_no_preliminary_label(self):
        ws = make()
        feed = json.load(open(os.path.join(ws.d, "public", "feed.json")))
        b = json.loads(json.dumps(self.BRIDGE))
        b["start"]["source_id"] = "gap"
        for x in b["steps"]:
            x["source_id"] = "gap"
        b["steps"] = [x for x in b["steps"] if x["value"] is not None]
        b["reported_total"]["source_id"] = "gap"
        build_with(ws, register_bridge=b)
        p = read(ws, "register.html")
        self.assertIn("Built only from archived documents.", p)
        self.assertIn("verify.html#" + feed["sources"][0]["sha256"], p)

    def test_zero_difference_and_negative_difference(self):
        ws = make()
        b = json.loads(json.dumps(self.BRIDGE)); b["reported_total"]["value"] = 1100
        build_with(ws, register_bridge=b)
        self.assertIn("<span class=amt>0</span>", read(ws, "register.html").replace('class="amt"', "class=amt"))
        b["reported_total"]["value"] = 1000
        build_with(ws, register_bridge=b)
        self.assertIn("-100", read(ws, "register.html"))

    def test_hostile_labels_and_urls_cannot_inject(self):
        ws = make()
        b = json.loads(json.dumps(self.BRIDGE))
        b["start"]["label"] = "<script>alert(1)</script>"
        b["start"]["source_url"] = "javascript:alert(1)"
        build_with(ws, register_bridge=b)
        p = read(ws, "register.html")
        self.assertNotIn("<script>alert", p)
        self.assertNotIn("javascript:", p)

    def test_no_report_total_shows_inputs_but_no_difference(self):
        ws = make()
        b = json.loads(json.dumps(self.BRIDGE)); b.pop("reported_total")
        build_with(ws, register_bridge=b)
        p = read(ws, "register.html")
        self.assertNotIn("Difference not explained", p)
        self.assertIn("Waiting for a reported total", p)


if __name__ == "__main__":
    unittest.main()
