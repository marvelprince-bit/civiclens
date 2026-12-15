import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import civiclens_site as civic_site
import investigator as inv
import results as R
import verify_chain
from test_investigator import Workspace

HOST = "https://inec.example.org/forms/"
HEAD = ["state", "lga", "ward", "pu_code", "pu_name", "registered", "accredited", "valid", "rejected", "votes_cast", "votes_ZZ", "votes_AA", "votes_MM", "form_url"]


def row(state="Lagos", lga="Ikeja", ward="Ward 1", code="24/01/01/001", name="Primary School A", reg=500, acc=300, valid=290, rej=10, cast=300,
        zz=200, aa=50, mm=40, url=None):
    return [state, lga, ward, code, name, reg, acc, valid, rej, cast, zz, aa, mm, url if url is not None else HOST + code.replace("/", "-") + ".jpg"]


def write_csv(path, rows, head=HEAD):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(rows)


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace([], {})
        self.addCleanup(self.ws.tmp.cleanup)
        self.d = self.ws.d
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        conf["results"] = {"form_hosts": ["inec.example.org"], "elections": {"pres": {"label": "Presidential election (test)", "expected_units": {"national": 1000, "by_state": {"Lagos": 10}}}}}
        conf["site"] = {"title": "CivicLens", "base_url": "https://civiclens.example"}
        json.dump(conf, open(os.path.join(self.d, "sources.json"), "w"))
        self.f = os.path.join(self.d, "in.csv")

    def imp(self, rows, election="pres", head=HEAD):
        write_csv(self.f, rows, head)
        return R.import_results(self.d, self.f, election)

    def build(self):
        civic_site.build(self.d, today="2026-12-11")

    def page(self, rel):
        with open(os.path.join(self.d, "site", rel), encoding="utf-8") as fh:
            return fh.read()

    def db(self):
        return R.open_results_db(self.d)


class ImportRules(Base):
    def test_rows_without_an_inec_form_link_are_refused(self):
        s = self.imp([row(), row(code="24/01/01/002", url=""), row(code="24/01/01/003", url="https://elsewhere.example.com/a.jpg"),
                      row(code="24/01/01/004", url="javascript:alert(1)")])
        self.assertEqual((s["new"], s["rejected"]), (1, 3))

    def test_host_must_match_exactly_or_be_a_subdomain(self):
        s = self.imp([row(code="a1", url="https://inec.example.org.evil.com/x"), row(code="a2", url="https://cdn.inec.example.org/x"), row(code="a3", url="https://notinec.example.org/x")])
        self.assertEqual(s["new"], 1)

    def test_import_refuses_to_run_without_configured_hosts(self):
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        conf["results"] = {}
        json.dump(conf, open(os.path.join(self.d, "sources.json"), "w"))
        write_csv(self.f, [row()])
        with self.assertRaises(SystemExit):
            R.import_results(self.d, self.f, "pres")

    def test_bad_rows_are_reported_and_never_stop_the_import(self):
        s = self.imp([row(), row(code="x2", valid="abc"), row(code="x3", acc=-5), row(code="bad code!"), row(state=""), row(code="x4", valid="1,234", acc="2,000", cast="1,300", rej=66, reg=5000, zz=1234, aa=0, mm=0)])
        self.assertEqual((s["new"], s["rejected"]), (2, 4))
        db = self.db()
        self.assertEqual(db.execute("SELECT valid FROM pu_results WHERE pu_code='x4'").fetchone()[0], 1234)

    def test_duplicate_unit_in_one_file_is_rejected_not_guessed(self):
        s = self.imp([row(), row(valid=999)])
        self.assertEqual((s["new"], s["rejected"]), (1, 1))

    def test_party_codes_and_text_are_cleaned(self):
        s = self.imp([row(name="School call 08031234567 =HYPERLINK(1)")])
        db = self.db()
        name = db.execute("SELECT name FROM pu_units").fetchone()[0]
        self.assertNotIn("08031234567", name)

    def test_only_totals_per_unit_are_stored_no_person_fields(self):
        cols = {r[1] for r in self.db().execute("PRAGMA table_info(pu_results)")} | {r[1] for r in self.db().execute("PRAGMA table_info(pu_units)")}
        self.assertFalse(cols & {"voter", "voter_name", "phone", "nin", "officer", "candidate", "agent"})

    def test_json_input_is_accepted(self):
        p = os.path.join(self.d, "in.json")
        json.dump([{"state": "Kano", "lga": "Dala", "ward": "W", "pu_code": "k1", "pu_name": "PU", "accredited": 10, "valid": 9, "rejected": 1, "parties": {"aa": 9},
                    "form_url": HOST + "k1.jpg"}], open(p, "w"))
        self.assertEqual(R.import_results(self.d, p, "pres")["new"], 1)


class Versions(Base):
    def test_rerun_is_a_noop_and_change_adds_a_version_and_keeps_the_old(self):
        self.imp([row()])
        s = self.imp([row()])
        self.assertEqual((s["new"], s["changed"], s["unchanged"]), (0, 0, 1))
        s = self.imp([row(valid=295, rej=5, zz=205)])
        self.assertEqual(s["changed"], 1)
        db = self.db()
        vs = db.execute("SELECT version, valid FROM pu_results ORDER BY version").fetchall()
        self.assertEqual([tuple(v) for v in vs], [(1, 290), (2, 295)])
        self.assertIn("result_changed", [r[0] for r in db.execute("SELECT kind FROM events")])

    def test_publishing_time_alone_does_not_create_a_version(self):
        self.imp([row()], head=HEAD)
        r = row()
        write_csv(self.f, [r + ["2026-12-11T10:00:00"]], HEAD + ["published_at"])
        self.assertEqual(R.import_results(self.d, self.f, "pres")["unchanged"], 1)

    def test_history_stays_intact_through_updates(self):
        self.imp([row()])
        self.imp([row(valid=295, rej=5, zz=205)])
        text = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read()
        self.assertTrue(verify_chain.check(text, open(os.path.join(self.d, "public", "anchors.txt")).read())["ok"])
        self.assertIn("results_updated", text)


class Arithmetic(unittest.TestCase):
    def base(self, **k):
        r = {"registered": 500, "accredited": 300, "valid": 290, "rejected": 10, "votes_cast": 300, "parties": {"AA": 50, "MM": 40, "ZZ": 200}}
        r.update(k)
        return r

    def test_consistent_form_adds_up(self):
        checks, status = R.check_unit(self.base())
        self.assertEqual(status, "ok")

    def test_party_votes_not_matching_valid_are_flagged_with_the_difference(self):
        checks, status = R.check_unit(self.base(parties={"AA": 50, "MM": 40, "ZZ": 210}))
        self.assertEqual(status, "differs")
        self.assertIn("difference 10", [c for c in checks if c["id"] == "parties"][0]["detail"])

    def test_cast_above_accredited_and_accredited_above_registered(self):
        self.assertEqual(R.check_unit(self.base(accredited=200))[1], "differs")
        self.assertEqual(R.check_unit(self.base(registered=250))[1], "differs")

    def test_missing_fields_are_not_checkable_not_failures(self):
        checks, status = R.check_unit({"registered": None, "accredited": 5, "valid": None, "rejected": None, "votes_cast": None, "parties": {}})
        self.assertEqual(status, "n/a")


class Files(Base):
    def test_state_csv_fingerprint_matches_the_file_the_feed_and_the_chain(self):
        self.imp([row(), row(code="c2", state="Kano", lga="Dala")])
        feed = json.load(open(os.path.join(self.d, "public", "feed.json")))
        names = {x["name"]: x for x in feed["datasets"]}
        x = names["results:pres:Lagos"]
        import hashlib
        self.assertEqual(hashlib.sha256(open(os.path.join(self.d, "public", x["path"]), "rb").read()).hexdigest(), x["sha256"])
        text = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read()
        rel = [json.loads(l) for l in text.splitlines() if json.loads(l)["kind"] == "release"][-1]
        core = {k: v for k, v in feed.items() if k not in ("generated_at", "feed_sha256", "integrity")}
        self.assertEqual(rel["content_sha256"], inv.sha_bytes(inv.canonical(core).encode()))

    def test_csv_has_versions_latest_flag_and_formula_guard(self):
        self.imp([row(name="=SUM(A1)")])
        self.imp([row(name="=SUM(A1)", valid=295, rej=5, zz=205)])
        rows = list(csv.DictReader(open(os.path.join(self.d, "public", "results", "pres_lagos.csv"), encoding="utf-8")))
        self.assertEqual([r["is_latest"] for r in rows], ["0", "1"])
        self.assertTrue(rows[0]["pu_name"].startswith("'="))


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.imp([row(code="u1", zz=200, aa=50, mm=40), row(code="u2", ward="Ward 2", zz=10, aa=100, mm=180, valid=290, acc=300, rej=10),
                  row(code="u3", ward="Ward 1", valid=300, rej=5, cast=305, acc=300, zz=300, aa=0, mm=0),
                  row(state="Kano", lga="Dala", ward="K ward", code="k1", zz=1, aa=2, mm=3, valid=6, rej=0, cast=6, acc=6, reg=9)])
        self.imp([row(code="u1", zz=210, aa=50, mm=30)])
        self.build()

    def test_all_levels_exist_and_link_to_each_other(self):
        base = os.path.join(self.d, "site")
        for rel in ("results.html", "results/pres/index.html", "results/pres/lagos.html", "results/pres/lagos/ikeja.html", "results/pres/lagos/ikeja/ward-1.html", "results/pres/lagos/ikeja/ward-2.html"):
            self.assertTrue(os.path.exists(os.path.join(base, rel)), rel)
        for dirpath, _, files in os.walk(os.path.join(base, "results")):
            for fn in files:
                p = os.path.join(dirpath, fn)
                for href in re.findall(r'href="([^"#:]+)(?:#[^"]*)?"', open(p, encoding="utf-8").read()):
                    if href.startswith(("http", "mailto")):
                        continue
                    self.assertTrue(os.path.exists(os.path.normpath(os.path.join(dirpath, href))), "%s -> %s" % (p, href))

    def test_no_page_calls_a_result_or_ranks_anything(self):
        base = os.path.join(self.d, "site")
        for dirpath, _, files in os.walk(os.path.join(base, "results")):
            for fn in files:
                t = open(os.path.join(dirpath, fn), encoding="utf-8").read()
                visible = re.sub(r"<style>.*?</style>", "", t, flags=re.S)
                self.assertNotRegex(visible, r"(?i)\b(winning|winner|wins|won|leading|leads|leader|ahead|projected|projection of|declared|victory|trailing)\b", fn)
        t = self.page("results/pres/index.html")
        self.assertIn("Not official results and not a projection".lower(), re.sub(r"<[^>]+>", "", t).lower().replace("they are ", ""))
        self.assertIn("Numbers only", t)

    def test_parties_are_listed_alphabetically_never_by_votes(self):
        t = self.page("results/pres/lagos/ikeja/ward-2.html")
        heads = re.findall(r"<th>(AA|MM|ZZ)</th>", t)
        self.assertEqual(heads, ["AA", "MM", "ZZ"])  # in ward 2 ZZ has the fewest votes and MM the most

    def test_national_totals_equal_the_sum_of_the_latest_unit_figures(self):
        db = self.db()
        want = sum(r[0] for r in db.execute("SELECT valid FROM pu_results r WHERE version=(SELECT MAX(version) FROM pu_results WHERE pu_code=r.pu_code)"))
        t = self.page("results/pres/index.html")
        self.assertIn(">%s<" % "{:,}".format(want), t)

    def test_coverage_uses_the_configured_expected_units_and_states_without_it_show_counts(self):
        t = self.page("results/pres/index.html")
        self.assertIn("4 of 1,000 (0.4%)", t)
        self.assertIn("3 of 10 (30.0%)", t)
        self.assertIn("1 published", t)

    def test_forms_that_do_not_add_up_are_shown_without_accusation(self):
        t = self.page("results/pres/lagos/ikeja/ward-1.html")
        self.assertIn("Does not add up as printed", t)
        self.assertIn("not a finding about anyone", t)
        self.assertIn("transcription error", t)

    def test_changed_figures_are_listed_with_before_and_after_and_the_form_link_is_kept(self):
        t = self.page("results/pres/lagos/ikeja/ward-1.html")
        self.assertIn("Figures that changed after first publication", t)
        self.assertIn("ZZ 200 to 210", t)
        self.assertIn('href="%su1.jpg"' % HOST, t)

    def test_downloads_have_fingerprints_that_the_verify_page_can_find(self):
        t = self.page("results/pres/index.html")
        feed = json.load(open(os.path.join(self.d, "public", "feed.json")))
        sha = [x for x in feed["datasets"] if x["name"].endswith("Lagos")][0]["sha256"]
        self.assertIn("verify.html#" + sha, t)
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "data", "results", "pres_lagos.csv")))

    def test_the_documented_check_it_yourself_snippet_runs_and_matches_the_page(self):
        path = os.path.join(self.d, "site", "data", "results", "pres_lagos.csv")
        rows = [r for r in csv.DictReader(open(path)) if r["is_latest"] == "1"]
        self.assertEqual(sum(int(r["valid"]) for r in rows if r["valid"]), 290 + 290 + 300)
        self.assertIn("{:,}".format(sum(int(r["valid"]) for r in rows)), self.page("results/pres/lagos.html"))

    def test_pages_stay_small_and_have_no_scripts(self):
        for dirpath, _, files in os.walk(os.path.join(self.d, "site", "results")):
            for fn in files:
                t = open(os.path.join(dirpath, fn), encoding="utf-8").read()
                self.assertLess(len(t.encode()), 150_000)
                self.assertNotIn("<script", t.lower())

    def test_hostile_names_and_urls_cannot_inject(self):
        self.imp([row(code="h1", ward="<script>alert(1)</script>", name="<img src=x onerror=alert(1)>", url=HOST + "ok.jpg")])
        self.build()
        for dirpath, _, files in os.walk(os.path.join(self.d, "site", "results")):
            for fn in files:
                t = open(os.path.join(dirpath, fn), encoding="utf-8").read()
                self.assertNotIn("<script>alert", t)
                self.assertNotIn("<img src=x", t)

    def test_wards_whose_names_collide_do_not_overwrite_each_other(self):
        self.imp([row(code="c1", ward="Ward-A", valid=1, zz=1, aa=0, mm=0, rej=0, cast=1, acc=1, reg=1), row(code="c2", ward="ward a", valid=2, zz=2, aa=0, mm=0, rej=0, cast=2, acc=2, reg=2)])
        self.build()
        files = [f for f in os.listdir(os.path.join(self.d, "site", "results", "pres", "lagos", "ikeja")) if f.startswith("ward-a")]
        self.assertEqual(len(files), 2)

    def test_results_page_before_any_import_says_nothing_is_shown(self):
        ws = Workspace([], {})
        self.addCleanup(ws.tmp.cleanup)
        ws.run()
        civic_site.build(ws.d, today="2026-12-11")
        t = open(os.path.join(ws.d, "site", "results.html"), encoding="utf-8").read()
        self.assertIn("Nothing here yet", t)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class VerifyFindsDataFiles(Base):
    def test_browser_lookup_recognises_a_results_file_fingerprint(self):
        self.imp([row()])
        feed = os.path.join(self.d, "public", "feed.json")
        sha = json.load(open(feed))["datasets"][0]["sha256"]
        js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "verify.js")
        out = subprocess.run(["node", "-e", "const V=require(%s);const f=JSON.parse(require('fs').readFileSync(%s,'utf8'));console.log(JSON.stringify(V.lookup(%s,f)))" % (
            json.dumps(js), json.dumps(feed), json.dumps(sha))], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["datasets"][0]["name"], "results:pres:Lagos")


if __name__ == "__main__":
    unittest.main()


class ChangesAndWithdrawn(Base):
    def setUp(self):
        super().setUp()
        self.a = row(code="24/01/01/001")
        self.b = row(code="24/01/01/002", name="School B")
        self.imp([self.a, self.b])

    def test_snapshot_records_a_missing_unit_and_excludes_it_from_totals(self):
        write_csv(self.f, [self.a])
        s = R.import_results(self.d, self.f, "pres", snapshot=True)
        self.assertEqual(s["withdrawn"], 1)
        self.build()
        html = self.page("results/pres/lagos/ikeja/ward-1.html") if os.path.exists(os.path.join(self.d, "site/results/pres/lagos/ikeja/ward-1.html")) else ""
        allp = "".join(open(os.path.join(dp, f), encoding="utf-8").read() for dp, _, fs in os.walk(os.path.join(self.d, "site", "results")) for f in fs if f.endswith(".html"))
        self.assertIn("No longer listed by INEC", allp)
        self.assertIn("no longer listed", allp.lower())

    def test_without_snapshot_nothing_is_withdrawn(self):
        write_csv(self.f, [self.a])
        self.assertEqual(R.import_results(self.d, self.f, "pres")["withdrawn"], 0)

    def test_restored_is_recorded_and_totals_return(self):
        write_csv(self.f, [self.a])
        R.import_results(self.d, self.f, "pres", snapshot=True)
        write_csv(self.f, [self.a, self.b])
        s = R.import_results(self.d, self.f, "pres", snapshot=True)
        self.assertEqual(s["restored"], 1)
        data = R.read_all(self.d)["pres"]
        self.assertFalse(any(u["withdrawn"] for u in data["units"]))
        self.assertEqual([e["kind"] for e in data["events"]["24/01/01/002"]], ["withdrawn", "restored"])

    def test_changes_page_lists_changed_figures_and_failed_arithmetic(self):
        self.imp([row(code="24/01/01/001", valid=291, rej=9), self.b, row(code="24/01/01/003", name="C", valid=250)])
        self.build()
        top = self.page("results/pres/changes.html")
        self.assertIn("Changes and discrepancies", top)
        st = self.page("results/pres/changes/lagos.html")
        self.assertIn("valid 290 to 291", st)
        self.assertIn("24/01/01/003", st)
        self.assertNotRegex(st.lower(), r"fraud|rigg|winning|leading|projected")

    def test_dataset_marks_listing_and_feed_hash_covers_it(self):
        write_csv(self.f, [self.a])
        R.import_results(self.d, self.f, "pres", snapshot=True)
        csvs = [os.path.join(self.d, "public", "results", n) for n in os.listdir(os.path.join(self.d, "public", "results"))]
        text = "".join(open(p, encoding="utf-8").read() for p in csvs)
        self.assertIn("no longer listed by INEC", text)
        self.assertTrue(verify_chain.check(open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read())["ok"])


class PartySymmetry(Base):
    def test_renaming_parties_changes_no_check_and_no_flag(self):
        base = [row(code="24/01/01/00%d" % i, valid=290 + (i % 2) * 5, zz=200 + i, aa=50, mm=40) for i in range(1, 7)]
        self.imp(base)
        one = {u["pu_code"]: (u["status"], [c["status"] for c in u["checks"]]) for u in R.read_all(self.d)["pres"]["units"]}
        # same numbers with the party codes swapped around
        swapped = [r[:10] + [r[12], r[10], r[11]] + r[13:] for r in base]
        ws = Workspace([], {})
        self.addCleanup(ws.tmp.cleanup)
        conf = json.load(open(os.path.join(self.d, "sources.json")))
        json.dump(conf, open(os.path.join(ws.d, "sources.json"), "w"))
        f2 = os.path.join(ws.d, "in.csv")
        write_csv(f2, swapped)
        R.import_results(ws.d, f2, "pres")
        two = {u["pu_code"]: (u["status"], [c["status"] for c in u["checks"]]) for u in R.read_all(ws.d)["pres"]["units"]}
        self.assertEqual(one, two)

    def test_method_page_states_the_principles(self):
        self.imp([row()])
        self.build()
        m = self.page("method.html").lower()
        self.assertIn("alphabetical", m)
        self.assertIn("same checks", m)


class ArchiveForms(Base):
    def serve(self, files):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(h):
                if h.path == "/robots.txt":
                    h.send_response(404); h.end_headers(); return
                body = files.get(h.path)
                if body is None:
                    h.send_response(404); h.end_headers(); return
                h.send_response(200); h.end_headers(); h.wfile.write(body)

            def log_message(h, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv.server_address[1]

    def setUp(self):
        super().setUp()
        self.files = {"/a.jpg": b"form-a-bytes", "/b.jpg": b"form-b-bytes"}
        port = self.serve(self.files)
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["127.0.0.1"]
        conf["results"]["allow_http_hosts"] = ["127.0.0.1"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        base = "http://127.0.0.1:%d" % port
        self.imp([row(code="24/01/01/001", url=base + "/a.jpg"), row(code="24/01/01/002", url=base + "/b.jpg"), row(code="24/01/01/003", url=base + "/missing.jpg")])

    def test_archives_records_fingerprints_and_reports_failures(self):
        s = R.archive_forms(self.d, "pres", delay=0)
        self.assertEqual((s["recorded"], s["failed"]), (2, 1))
        units = {u["pu_code"]: u for u in R.read_all(self.d)["pres"]["units"]}
        self.assertEqual(units["24/01/01/001"]["form_sha256"], inv.sha_bytes(b"form-a-bytes"))
        self.assertIsNone(units["24/01/01/003"]["form_sha256"])
        self.assertTrue(any(f.startswith(inv.sha_bytes(b"form-a-bytes")) for f in os.listdir(os.path.join(self.d, "archive", "objects"))))
        again = R.archive_forms(self.d, "pres", delay=0)
        self.assertEqual(again["recorded"], 0)

    def test_a_form_that_changes_at_the_same_link_becomes_a_new_version(self):
        R.archive_forms(self.d, "pres", delay=0)
        # pretend the recorded fingerprint is stale: the file at the link now differs
        db = self.db()
        db.execute("UPDATE pu_results SET form_sha256=? WHERE pu_code='24/01/01/001'", ("0" * 64,))
        db.commit(); db.close()
        s = R.archive_forms(self.d, "pres", delay=0)
        self.assertEqual(s["changed"], 1)
        u = {x["pu_code"]: x for x in R.read_all(self.d)["pres"]["units"]}["24/01/01/001"]
        self.assertEqual(u["version"], 2)

    def test_only_listed_hosts_are_fetched(self):
        with open(os.path.join(self.d, "sources.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        conf["results"]["form_hosts"] = ["inec.example.org"]
        with open(os.path.join(self.d, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        s = R.archive_forms(self.d, "pres", delay=0)
        self.assertEqual(s["fetched"], 0)


class Repetitions(Base):
    def test_same_file_on_two_units_and_same_figures_are_listed_neutrally(self):
        sha = "a" * 64
        head = HEAD + ["form_sha256"]
        rows = [row(code="24/01/01/001", valid=290, rej=10, cast=300, zz=200, aa=50, mm=40) + [sha],
                row(code="24/01/01/002", name="B", valid=290, rej=10, cast=300, zz=200, aa=50, mm=40) + ["b" * 64],
                row(code="24/01/01/003", name="C", valid=250, rej=0, cast=250, zz=100, aa=100, mm=50) + [sha],
                row(code="24/01/01/004", name="D", valid=5, rej=0, cast=5, zz=5, aa=0, mm=0, acc=5, reg=10) + ["c" * 64],
                row(code="24/01/01/005", name="E", valid=5, rej=0, cast=5, zz=5, aa=0, mm=0, acc=5, reg=10) + ["d" * 64]]
        self.imp(rows, head=head)
        rep = R.repetitions(R.read_all(self.d)["pres"]["units"])
        self.assertEqual([[u["pu_code"] for u in g] for g in rep["files"]], [["24/01/01/001", "24/01/01/003"]])
        # units 1 and 2 have identical figures; the two tiny units are below the threshold and are not compared
        self.assertEqual([[u["pu_code"] for u in g] for g in rep["figures"]], [["24/01/01/001", "24/01/01/002"]])
        self.build()
        page = self.page("results/pres/changes.html")
        self.assertIn("The same form file on more than one polling unit (1)", page)
        self.assertIn("does not say why", page)
        self.assertNotRegex(page.lower(), r"fraud|rigg|winning|leading|projected|cheat")

    def test_withdrawn_units_are_left_out(self):
        sha = "a" * 64
        head = HEAD + ["form_sha256"]
        a = row(code="24/01/01/001") + [sha]
        b = row(code="24/01/01/002", name="B") + [sha]
        self.imp([a, b], head=head)
        write_csv(self.f, [a], head)
        R.import_results(self.d, self.f, "pres", snapshot=True)
        self.assertEqual(R.repetitions(R.read_all(self.d)["pres"]["units"])["files"], [])


THEAD = ["level", "state", "lga", "ward", "registered", "accredited", "valid", "rejected", "votes_cast", "votes_ZZ", "votes_AA", "votes_MM", "form_url"]


class TotalsAndDistributions(Base):
    def setUp(self):
        super().setUp()
        self.imp([row(code="24/01/01/001", valid=290, rej=10, cast=300, zz=200, aa=50, mm=40),
                  row(code="24/01/01/002", name="B", valid=190, rej=10, cast=200, acc=250, reg=400, zz=100, aa=60, mm=30),
                  row(code="24/01/02/001", ward="Ward 2", name="C", valid=80, rej=0, cast=80, acc=90, reg=100, zz=40, aa=20, mm=20)] if False else
                 [row(code="24/01/01/001", valid=290, rej=10, cast=300, zz=200, aa=50, mm=40),
                  row(code="24/01/01/002", name="B", reg=400, acc=250, valid=190, rej=10, cast=200, zz=100, aa=60, mm=30),
                  row(code="24/01/02/001", ward="Ward 2", name="C", reg=100, acc=90, valid=80, rej=0, cast=80, zz=40, aa=20, mm=20)])
        self.t = os.path.join(self.d, "tot.csv")

    def totals(self, rows):
        write_csv(self.t, rows, THEAD)
        return R.import_totals(self.d, self.t, "pres")

    def trow(self, level, state="Lagos", lga="Ikeja", ward="Ward 1", reg=900, acc=550, valid=480, rej=20, cast=500, zz=300, aa=110, mm=70, url=HOST + "t.pdf"):
        return [level, state, lga, ward, reg, acc, valid, rej, cast, zz, aa, mm, url]

    def test_matching_and_differing_totals_and_unmatched_area(self):
        s = self.totals([self.trow("ward"), self.trow("ward", ward="Ward 2", reg=100, acc=90, valid=80, rej=1, cast=81, zz=40, aa=20, mm=20), self.trow("ward", ward="Nowhere")])
        self.assertEqual((s["new"], s["rejected"]), (3, 0))
        res = {(c["total"]["ward"]): c for c in R.compare_totals(R.read_all(self.d)["pres"]["units"], R.read_totals(self.d)["pres"])}
        self.assertEqual(res["Ward 1"]["status"], "matches")
        self.assertEqual(res["Ward 1"]["n_units"], 2)
        self.assertEqual(res["Ward 2"]["status"], "differs")
        self.assertEqual([x["difference"] for x in res["Ward 2"]["diffs"] if x["metric"] == "rejected"], [-1])
        self.assertEqual(res["Nowhere"]["status"], "no units")

    def test_totals_follow_the_same_rules_as_units(self):
        s = self.totals([self.trow("ward", url="https://elsewhere.example/x.pdf"), self.trow("county"), self.trow("state", state="")])
        self.assertEqual((s["new"], s["rejected"]), (0, 3))

    def test_change_is_versioned_and_files_are_fingerprinted(self):
        self.totals([self.trow("national", state="", lga="", ward="")])
        s = self.totals([self.trow("national", state="", lga="", ward="", valid=481)])
        self.assertEqual(s["changed"], 1)
        text = "".join(open(os.path.join(self.d, "public", "results", n), encoding="utf-8").read() for n in os.listdir(os.path.join(self.d, "public", "results")) if n.endswith("totals.csv"))
        self.assertEqual(text.count("national"), 2)
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertTrue(verify_chain.check(fh.read())["ok"])

    def test_pages_show_totals_and_distribution_without_party_figures_or_verdicts(self):
        self.totals([self.trow("ward"), self.trow("state", ward="", lga="", reg=1000, acc=640, valid=560, rej=21, cast=581, zz=340, aa=130, mm=90)])
        self.build()
        ch = self.page("results/pres/changes.html")
        self.assertIn("against the sum of the published polling units (2)", ch)
        di = self.page("results/pres/distribution.html")
        self.assertIn("Turnout by polling unit", di)
        self.assertIn("says nothing about anyone", di)
        self.assertNotRegex((ch + di).lower(), r"fraud|rigg|winning|leading|projected|cheat")
        self.assertNotIn("ZZ", di)
        self.assertIn("distribution.html", self.page("results/pres/index.html"))

    def test_turnout_bands(self):
        units = [dict(state="A", registered=100, votes_cast=5, valid=5, rejected=0), dict(state="A", registered=100, votes_cast=100, valid=100, rejected=0),
                 dict(state="A", registered=100, votes_cast=101, valid=100, rejected=1), dict(state="B", registered=100, votes_cast=55, valid=55, rejected=0),
                 dict(state="B", registered=0, votes_cast=0, valid=0, rejected=0), dict(state="B", registered=100, votes_cast=40, valid=40, rejected=0, withdrawn=True)]
        d = R.distributions(units)
        self.assertEqual(d["__all__"][0], 1)    # 5%
        self.assertEqual(d["__all__"][9], 1)    # exactly 100 is in the last band
        self.assertEqual(d["__all__"][11], 1)   # above 100
        self.assertEqual(d["__all__"][5], 1)    # 55%
        self.assertEqual(sum(d["__all__"]), 4)  # no registered figure and withdrawn units are left out
