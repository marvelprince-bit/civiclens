import json
import os
import tempfile
import unittest

import investigator as inv
import verify_chain
import ec8a_audit as e


def src(i, scope, group, title=None):
    return {"id": i, "title": title or i, "url": None, "origin_group": group, "scope": scope, "as_of": "2000-01-01"}


class Workspace:
    def __init__(self, sources, docs, publisher="Test Publisher"):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        os.makedirs(os.path.join(self.d, "archive"))
        json.dump({"publisher": publisher, "sources": sources}, open(os.path.join(self.d, "sources.json"), "w"))
        for k, v in docs.items():
            self.write(k, v)

    def write(self, sid, text):
        with open(os.path.join(self.d, "archive", sid + ".txt"), "w") as fh:
            fh.write(text)

    def run(self, phase="before"):
        stats, notes, feed = inv.run_once(self.d, phase, False)
        return stats, notes, feed

    def finding(self, feed, code, scope):
        return [f for f in feed["findings"] if f["code"] == code and f["scope"] == scope]


class Extraction(unittest.TestCase):
    def test_high_confidence_pairs(self):
        c = inv.extract_claims("The total valid votes was 24,025,940, while total rejected votes was 939,278. Registered: 93,469,008")
        d = {(x["metric"], x["value"]): x["confidence"] for x in c}
        self.assertEqual(d[("valid_votes", 24025940)], "high")
        self.assertEqual(d[("rejected_votes", 939278)], "high")
        self.assertEqual(d[("registered", 93469008)], "high")

    def test_ambiguous_sentence_is_low_confidence(self):
        c = inv.extract_claims("INEC said 87,209,007 out of 93,469,008 registered voters collected their PVCs.")
        self.assertTrue(all(x["confidence"] == "low" for x in c))

    def test_uncollected_not_confused_with_collected(self):
        c = inv.extract_claims("Uncollected PVCs: 149,500. PVCs collected: 1,850,000.")
        d = {x["metric"]: x["value"] for x in c if x["confidence"] == "high"}
        self.assertEqual(d["pvc_uncollected"], 149500)
        self.assertEqual(d["pvc_collected"], 1850000)

    def test_years_and_percentages_ignored(self):
        self.assertEqual(inv.extract_claims("In 2023 turnout was 27.05 percent of registered voters."), [])


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(
            [src("a1", "Test election", "Org A"), src("a2", "Test election", "Org B"),
             src("p1", "Test PVC", "Org A"),
             src("c1", "Conflict", "Org A"), src("c2", "Conflict", "Org B"),
             src("g1", "Big gap", "Org G"), src("g2", "Big gap", "Org G")],
            {"a1": "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000. Valid votes: 390,000. Rejected votes: 5,000.",
             "a2": "Registered voters 1,000,000. Accredited voters 400,000. Votes cast 395,000. Valid votes 390,000. Rejected votes 5,000.",
             "p1": "Registered voters 2,000,000. PVCs collected 1,850,000. Uncollected PVCs 149,500.",
             "c1": "Registered voters 3,000,000.", "c2": "Registered voters were 3,001,000.",
             "g1": "Votes cast 500,000. Valid votes 300,000. Rejected votes 10,000.",
             "g2": "Votes cast 500,000. Valid votes 300,000. Rejected votes 10,000."})
        self.addCleanup(self.ws.tmp.cleanup)

    def test_reconciling_and_independence(self):
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "ID-BALLOTS", "Test election")[0]
        self.assertEqual(f["status"], "published")
        self.assertTrue(f["reconciles"])
        self.assertEqual(f["independent_groups"], 2)
        self.assertTrue(f["operands"][0]["source_sha256"])

    def test_small_gap_published_not_hidden(self):
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "ID-PVC", "Test PVC")[0]
        self.assertEqual((f["status"], f["values"]["difference"]), ("published", 500))
        self.assertIn("Difference: 500", f["statement"])

    def test_conflict_between_sources(self):
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "CF", "Conflict")[0]
        self.assertEqual(f["values"]["difference"], 1000)
        self.assertEqual(len(f["operands"]), 2)

    def test_large_single_origin_gap_is_published_as_preliminary_not_withheld(self):
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "ID-BALLOTS", "Big gap")[0]
        self.assertEqual(f["status"], "published")
        self.assertEqual(f["evidence_level"], "preliminary")
        self.assertEqual(f["independent_groups"], 1)
        self.assertTrue(any("second independent source" in l["task"] for l in feed["open_leads"]))
        self.assertTrue(any("preliminary" in x for x in feed["digest"]))

    def test_independent_confirmation_upgrades_to_established_and_closes_the_lead(self):
        self.ws.run()
        d = self.ws.d
        reg = json.load(open(os.path.join(d, "sources.json")))
        reg["sources"].append(src("g3", "Big gap", "Org H"))
        json.dump(reg, open(os.path.join(d, "sources.json"), "w"))
        self.ws.write("g3", "Votes cast 500,000. Valid votes 300,000. Rejected votes 10,000.")
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "ID-BALLOTS", "Big gap")[0]
        self.assertEqual(f["evidence_level"], "established")
        self.assertTrue(any(h["kind"] == "upgraded" for h in f["history"]))
        self.assertFalse(any("second independent source" in l["task"] and l["finding_id"] == f["id"] for l in feed["open_leads"]))

    def test_evidence_copies_are_published_and_linked_from_each_operand(self):
        _, _, feed = self.ws.run()
        f = self.ws.finding(feed, "ID-BALLOTS", "Big gap")[0]
        for o in f["operands"]:
            self.assertTrue(os.path.exists(os.path.join(self.ws.d, "public", o["evidence_path"])), o["evidence_path"])
            self.assertIn(o["source_sha256"], o["evidence_path"])
        with open(os.path.join(self.ws.d, "public", "index.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn("evidence/", page)
        self.assertIn("PRELIMINARY", page)

    def test_voter_level_document_is_quarantined_automatically_and_never_published(self):
        rows = "\n".join("%d  Okafor Chinedu  0803%07d  90F5B8A1B2C3D4E5F6%d  M  Trader" % (i, i, i % 10) for i in range(1, 40))
        ws = Workspace([src("roll", "Roll", "Org R")], {"roll": "Registered voters 1,000,000 in this extract.\n" + rows})
        stats, notes, feed = ws.run()
        row = [s for s in feed["sources"] if s["id"] == "roll"][0]
        self.assertEqual(row["status"], "quarantined")
        self.assertEqual(row["versions"], [])
        self.assertFalse(os.path.exists(os.path.join(ws.d, "public", "evidence")) and os.listdir(os.path.join(ws.d, "public", "evidence")))
        self.assertEqual(feed["findings"], [])
        blob = json.dumps(feed)
        self.assertNotIn("Okafor", blob)
        self.assertNotIn("0803", blob)
        self.assertTrue(any(e["kind"] == "private_data_quarantined" for e in feed["source_events"]))
        self.assertTrue(os.path.exists(os.path.join(ws.d, "quarantine", "roll.txt")))
        stats2, notes2, feed2 = ws.run()                       # stable on the next run
        self.assertEqual(len([e for e in feed2["source_events"] if e["kind"] == "private_data_quarantined"]), 1)

    def test_identifiers_in_ordinary_documents_are_redacted_from_excerpts(self):
        ws = Workspace([src("a", "Notice", "Org A")], {"a": "Registered voters 1,000,000. Contact the press office on 08031234567 or press@example.org."})
        _, _, feed = ws.run()
        blob = json.dumps(feed)
        self.assertNotIn("08031234567", blob)
        self.assertNotIn("press@example.org", blob)

    def test_aggregates_are_not_mistaken_for_personal_data(self):
        import privacy
        v = privacy.scan("Registered voters 93,469,008. Accredited voters 24,965,218. Votes cast 24,025,940. PVCs collected 87,209,007.")
        self.assertFalse(v["voter_level"])
        self.assertEqual(sum(v["counts"].values()), 0)

    def test_signed_off_by_publisher_and_idempotent(self):
        _, _, feed1 = self.ws.run()
        _, _, feed2 = self.ws.run()
        self.assertEqual(feed1["published_by"], "Test Publisher")
        ids1 = [f["id"] for f in feed1["findings"]]
        self.assertEqual(ids1, [f["id"] for f in feed2["findings"]])
        f = self.ws.finding(feed2, "ID-PVC", "Test PVC")[0]
        signed = [h for h in f["history"] if h["kind"] == "signed_off"]
        self.assertEqual(len(signed), 1)
        self.assertEqual(signed[0]["author"], "Test Publisher")
        self.assertEqual(f["first_published"], self.ws.finding(feed1, "ID-PVC", "Test PVC")[0]["first_published"])

    def test_silent_source_change_is_published_and_findings_superseded(self):
        self.ws.run()
        self.ws.write("p1", "Registered voters 2,000,000. PVCs collected 1,850,500. Uncollected PVCs 149,500.")
        _, _, feed = self.ws.run()
        self.assertTrue(any(e["kind"] == "source_changed" and e["source_id"] == "p1" for e in feed["source_events"]))
        fs = self.ws.finding(feed, "ID-PVC", "Test PVC")
        self.assertEqual(sorted(f["status"] for f in fs), ["published", "superseded"])
        new = [f for f in fs if f["status"] == "published"][0]
        self.assertEqual(new["values"]["difference"], 1000 - 1000)

    def test_corrections_and_replies_append_never_delete(self):
        _, _, feed = self.ws.run()
        fid = self.ws.finding(feed, "CF", "Conflict")[0]["id"]
        inv.main(["correct", self.ws.d, fid, "Source c2 was a draft; ignore."])
        inv.main(["reply", self.ws.d, fid, "We confirm the revised figure.", "--author", "Press office"])
        feed = json.load(open(os.path.join(self.ws.d, "public", "feed.json")))
        f = [x for x in feed["findings"] if x["id"] == fid][0]
        kinds = [h["kind"] for h in f["history"]]
        self.assertEqual(kinds[-2:], ["correction", "reply"])
        self.assertEqual(f["status"], "published")
        lines = open(os.path.join(self.ws.d, "public", "changelog.jsonl")).read().strip().splitlines()
        ns = [json.loads(l)["n"] for l in lines if json.loads(l)["n"] is not None]
        self.assertEqual(len(ns), len(set(ns)))

    def test_digest_states_what_documents_show_without_allegation(self):
        _, _, feed = self.ws.run()
        text = " ".join(feed["digest"])
        self.assertIn("reconcile exactly", text)
        self.assertIn("not allegations", text)
        self.assertIn("reported differently", text)
        for banned in ("fraud", "rigged", "stolen", "guilty"):
            self.assertNotIn(banned, json.dumps(feed["digest"]).lower())

    def test_html_escapes_titles(self):
        ws = Workspace([src("x", "S", "G", title="<script>alert(1)</script>")], {"x": "Registered voters 1,000,000."})
        self.addCleanup(ws.tmp.cleanup)
        ws.run()
        page = open(os.path.join(ws.d, "public", "index.html")).read()
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)

    def test_missing_document_reported_not_silent(self):
        ws = Workspace([src("m", "S", "G")], {})
        self.addCleanup(ws.tmp.cleanup)
        _, notes, feed = ws.run()
        self.assertTrue(any("no document archived" in n for n in notes))
        self.assertEqual(feed["sources"][0]["status"], "missing")


class AuditImport(unittest.TestCase):
    def test_import_verified_and_tampered(self):
        ws = Workspace([], {})
        self.addCleanup(ws.tmp.cleanup)
        forms = e.make_world(300, 5)
        rep, _ = e.build_report(forms, list(forms[0]["votes"]), [], {}, "SYNTHETIC test", "x", e.SIM_CLOSE)
        p = os.path.join(ws.d, "r.json")
        json.dump(rep, open(p, "w"))
        db = inv.open_db(ws.d)
        fid = inv.import_audit(db, ws.d, p)
        self.assertTrue(fid.startswith("F-"))
        rep["tier1_flagged_forms"] += 5
        json.dump(rep, open(p, "w"))
        with self.assertRaises(ValueError):
            inv.import_audit(db, ws.d, p)
        db.close()


class HistoryChain(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace([src("a1", "Test election", "Org A")],
                            {"a1": "Registered voters: 1,000,000. Accredited voters: 400,000. Votes cast: 395,000."})
        self.addCleanup(self.ws.tmp.cleanup)
        self.pub = os.path.join(self.ws.d, "public")

    def log(self):
        with open(os.path.join(self.pub, "changelog.jsonl"), encoding="utf-8") as fh:
            return fh.read()

    def anchors(self):
        with open(os.path.join(self.pub, "anchors.txt"), encoding="utf-8") as fh:
            return fh.read()

    def test_history_is_chained_anchored_and_reported_in_feed(self):
        _, _, feed = self.ws.run()
        r = verify_chain.check(self.log(), self.anchors())
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual(feed["integrity"]["chain_head"], r["head"])
        self.assertTrue(feed["integrity"]["chain_ok"])
        self.assertIn("release", self.log())

    def test_rerun_without_change_adds_nothing(self):
        self.ws.run()
        before, anchors = self.log(), self.anchors()
        self.ws.run()
        self.assertEqual(self.log(), before)
        self.assertEqual(self.anchors(), anchors)

    def test_editing_a_line_is_detected(self):
        self.ws.run()
        lines = self.log().splitlines()
        j = json.loads(lines[1])
        j["text"] = "something else"
        lines[1] = json.dumps(j)
        r = verify_chain.check("\n".join(lines) + "\n")
        self.assertFalse(r["ok"])
        self.assertTrue(any("edited" in p for p in r["problems"]), r["problems"])

    def test_removing_a_line_is_detected(self):
        self.ws.run()
        lines = self.log().splitlines()
        del lines[1]
        r = verify_chain.check("\n".join(lines) + "\n")
        self.assertFalse(r["ok"])

    def test_full_rewrite_with_recomputed_hashes_is_caught_by_saved_anchors(self):
        self.ws.run()
        saved = self.anchors()
        rewritten, prev = [], verify_chain.GENESIS
        for line in self.log().splitlines():
            j = json.loads(line)
            j["text"] = j["text"] + " (quietly changed)"
            j["prev"] = prev
            j["hash"] = verify_chain.link(prev, j)
            prev = j["hash"]
            rewritten.append(json.dumps(j, ensure_ascii=False))
        text = "\n".join(rewritten) + "\n"
        self.assertTrue(verify_chain.check(text)["ok"])  # internally consistent
        r = verify_chain.check(text, saved)
        self.assertFalse(r["ok"])
        self.assertTrue(any("rewritten" in p for p in r["problems"]), r["problems"])

    def test_truncated_history_is_caught_by_saved_anchors(self):
        self.ws.run()
        saved = self.anchors()
        lines = self.log().splitlines()[:-1]
        r = verify_chain.check("\n".join(lines) + "\n", saved)
        self.assertFalse(r["ok"])

    def test_older_unchained_lines_are_kept_and_chain_continues(self):
        os.makedirs(self.pub)
        with open(os.path.join(self.pub, "changelog.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"n": 1, "ts": "2026-01-01T00:00:00+00:00", "kind": "new_document", "finding_id": None,
                                 "source_id": "a1", "text": "old", "author": "system"}) + "\n")
        self.ws.run()
        r = verify_chain.check(self.log(), self.anchors())
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual(r["legacy"], 1)

    def test_correction_changes_chain_and_stays_intact(self):
        _, _, feed = self.ws.run()
        head = feed["integrity"]["chain_head"]
        fid = [f for f in feed["findings"]][0]["id"]
        inv.main(["correct", self.ws.d, fid, "Figure restated by the publisher."])
        r = verify_chain.check(self.log(), self.anchors())
        self.assertTrue(r["ok"])
        self.assertNotEqual(r["head"], head)
        self.assertEqual(inv.main(["verify", self.ws.d]), 0)

    def test_unicode_survives_hashing(self):
        self.ws.run()
        fid = json.load(open(os.path.join(self.pub, "feed.json")))["findings"][0]["id"]
        inv.main(["correct", self.ws.d, fid, "Ọmọ Ìbàdàn \u2014 \"quoted\" \U0001F5F3"])
        self.assertTrue(verify_chain.check(self.log(), self.anchors())["ok"])


if __name__ == "__main__":
    unittest.main()
