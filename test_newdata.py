import csv
import json
import os
import re
import tempfile
import unittest
from datetime import date

import dates as DT
import declared as DC
import disc
import incidents as IN
import lang as LG
import legal as LE
import pulist as PL
import verify_chain
from test_results import Base, HOST, row


def put(d, name, head, rows):
    p = os.path.join(d, name)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(rows)
    return p


def changelog(d):
    with open(os.path.join(d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
        return fh.read()


# ---------------------------------------------------------------- incidents
IH = ["source_name", "source_type", "source_url", "as_of", "election", "state", "lga", "category", "count", "note", "document"]


def inc(**k):
    d = dict(source_name="Observer A", source_type="observer", source_url="https://obs.example/r1", as_of="2027-01-16 18:00", election="pres", state="Lagos", lga="", category="vote_buying",
             count="12", note="", document="")
    d.update(k)
    return [d[h] for h in IH]


class Incidents(Base):
    def load(self, rows):
        return IN.load(self.d, put(self.d, "i.csv", IH, rows))

    def test_counts_load_with_versions_and_bad_rows_are_refused(self):
        st = self.load([inc(), inc(source_name="Observer B", count="5"), inc(category="coup"), inc(count="x"), inc(lga="Ikeja", state=""), inc(source_type="cult")])
        self.assertEqual((st["new"], len(st["rejected"])), (2, 4))
        self.assertEqual(self.load([inc(), inc(source_name="Observer B", count="5")])["unchanged"], 2)
        self.assertEqual(self.load([inc(count="20", as_of="2027-01-16 21:00")])["changed"], 1)
        x = [r for r in IN.read(self.d) if r["source_name"] == "Observer A"][0]
        self.assertEqual((x["count"], x["version"], [e["count"] for e in x["earlier"]]), (20, 2, [12]))
        t = changelog(self.d)
        self.assertTrue(verify_chain.check(t)["ok"])
        self.assertIn("not verified", t)

    def test_notes_lose_phone_numbers_and_the_page_never_adds_sources_together(self):
        self.load([inc(note="seen near 08031234567"), inc(source_name="Observer B", count="5")])
        self.assertNotIn("08031234567", json.dumps(IN.read(self.d)))
        self.build()
        t = self.page("incidents.html")
        self.assertIn("never added together", t)
        self.assertIn("Observer A", t)
        self.assertIn("Observer B", t)
        self.assertNotIn(">17<", t)                                   # 12 + 5 is never shown
        self.assertIn("not verified by CivicLens", t)
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "data", "results", "incidents.csv")))

    def test_a_document_is_kept_privately_and_only_its_fingerprint_is_public(self):
        doc = os.path.join(self.d, "rep.pdf")
        open(doc, "wb").write(b"%PDF-1.4 report")
        st = self.load([inc(document=doc)])
        self.assertEqual(st["documents_kept"], 1)
        self.build()
        self.assertFalse(os.path.exists(os.path.join(self.d, "site", "rep.pdf")))
        self.assertEqual(len(IN.read(self.d)[0]["doc_sha256"]), 64)


# ---------------------------------------------------------------- announcements
DH = ["election", "level", "state", "lga", "ward", "office", "declared_at", "statement", "party", "votes", "source_url", "note", "document"]


def dec(**k):
    d = dict(election="pres", level="national", state="", lga="", ward="", office="Presidential", declared_at="2027-01-19 14:30", statement="Announcement as published by INEC.", party="",
             votes="", source_url="https://inec.example.org/announce", note="", document="")
    d.update(k)
    return [d[h] for h in DH]


class Declared(Base):
    def load(self, rows):
        return DC.load(self.d, put(self.d, "d.csv", DH, rows))

    def test_loads_and_rejects_bad_dates_and_places(self):
        st = self.load([dec(), dec(declared_at="19/01/2027"), dec(declared_at="2027-02-30"), dec(level="state"), dec(level="town"), dec(office=""), dec(votes="12k")])
        self.assertEqual((st["new"], len(st["rejected"])), (1, 6))

    def test_a_changed_record_is_a_new_version_and_the_old_one_stays(self):
        self.load([dec()])
        self.assertEqual(self.load([dec(declared_at="2027-01-20 02:00")])["changed"], 1)
        x = DC.read(self.d)[0]
        self.assertEqual((x["declared_at"], x["version"], x["earlier"][0]["declared_at"]), ("2027-01-20 02:00", 2, "2027-01-19 14:30"))
        self.assertIn("changed", changelog(self.d))

    def test_page_records_the_statement_and_only_compares_with_confirmed_forms(self):
        self.imp([row(code="24/01/01/001"), row(code="24/01/01/002", valid=100, zz=60, aa=30, mm=10, cast=110, acc=110, rej=10)])
        self.load([dec(level="state", state="Lagos", office="Governorship", party="zz", votes="260")])
        self.build()
        t = self.page("announced.html")
        self.assertIn("does not make, confirm or dispute any declaration", t)
        self.assertIn("Confirmed forms loaded here so far: 260 votes for ZZ from 2 units", t)
        self.assertIn("Not a comparison", t)
        self.assertNotRegex(re.sub(r"<[^>]+>", " ", t).lower(), r"\bwinner\b|\bwon\b")

    def test_an_ai_read_form_is_not_counted_in_the_comparison(self):
        self.imp([row(code="24/01/01/001")])
        db = self.db()
        db.execute("UPDATE pu_results SET source='inec-form-ai'")
        db.commit(); db.close()
        self.load([dec(level="state", state="Lagos", office="Governorship", party="zz", votes="200")])
        self.build()
        self.assertIn("No confirmed forms loaded here for this place", self.page("announced.html"))


# ---------------------------------------------------------------- legal text
LH = ["topic", "instrument", "provision", "text", "source_url", "source_name", "as_of", "confirmed_by", "confirmed_on", "note", "document"]


def leg(**k):
    d = dict(topic="transmission", instrument="Test Act", provision="s.1(1)", text="Exact words copied from the source.", source_url="https://gazette.example/act.pdf", source_name="Gazette",
             as_of="2026-03-02", confirmed_by="", confirmed_on="", note="", document="")
    d.update(k)
    return [d[h] for h in LH]


class Legal(Base):
    def load(self, rows):
        return LE.load(self.d, put(self.d, "l.csv", LH, rows))

    def test_rules_for_loading(self):
        st = self.load([leg(), leg(provision="s.2", text=""), leg(provision="s.3", confirmed_by="A. Lawyer", confirmed_on="2026-12-01", text=""), leg(provision="s.4", confirmed_by="A. Lawyer"),
                        leg(provision="s.5", source_url=""), leg(provision="s.6", topic="gossip"), leg(provision="s.7", confirmed_by="A. Lawyer", confirmed_on="1 Dec")])
        self.assertEqual((st["new"], len(st["rejected"])), (2, 5))
        states = {r["provision"]: r["state"] for r in LE.read(self.d)}
        self.assertEqual(states, {"s.1(1)": "to be confirmed", "s.2": "to be read"})

    def test_a_confirmation_does_not_survive_a_change_of_text(self):
        self.load([leg(confirmed_by="A. Lawyer", confirmed_on="2026-12-01")])
        self.assertEqual(LE.read(self.d)[0]["state"], "confirmed")
        self.load([leg(text="Different words.", confirmed_by="A. Lawyer", confirmed_on="2026-12-01")])
        r = LE.read(self.d)[0]
        self.assertEqual((r["state"], r["confirmed_by"]), ("to be confirmed", ""))
        self.assertIn("confirmation applied to the earlier text", changelog(self.d))

    def test_other_pages_show_only_confirmed_text_unless_you_switch_it_on(self):
        self.imp([row()])
        self.load([leg(confirmed_by="A. Lawyer", confirmed_on="2026-12-01", text="CONFIRMED WORDS"), leg(provision="s.9", text="UNCONFIRMED WORDS")])
        self.build()
        irev = self.page("live.html")
        self.assertIn("CONFIRMED WORDS", irev)
        self.assertNotIn("UNCONFIRMED WORDS", irev)
        legal_page = self.page("legal.html")
        self.assertIn("UNCONFIRMED WORDS", legal_page)
        self.assertIn("not yet confirmed by a lawyer", legal_page)
        self.assertIn("does not write, summarise or interpret the law", legal_page)
        c = json.load(open(os.path.join(self.d, "sources.json")))
        c["legal"] = {"show_unconfirmed_on_pages": True}
        json.dump(c, open(os.path.join(self.d, "sources.json"), "w"))
        self.build()
        self.assertIn("UNCONFIRMED WORDS", self.page("live.html"))

    def test_the_starter_list_loads_and_has_no_copied_text_so_nothing_is_invented(self):
        here = os.path.dirname(os.path.abspath(__file__))
        st = LE.load(self.d, os.path.join(here, "legal.starter.csv"))
        self.assertEqual(st["rejected"], [])
        self.assertGreaterEqual(st["new"], 8)
        self.assertTrue(all(r["state"] == "to be read" and r["text"] == "" for r in LE.read(self.d)))


# ---------------------------------------------------------------- key dates
KH = ["election", "kind", "area", "on_date", "source_name", "source_url", "confirmed", "note", "document"]


def kd(**k):
    d = dict(election="pres", kind="election_day", area="Presidential and National Assembly", on_date="2027-01-16", source_name="INEC timetable", source_url="https://inec.example.org/t", confirmed="yes", note="", document="")
    d.update(k)
    return [d[h] for h in KH]


class Dates(Base):
    def load(self, rows):
        return DT.load(self.d, put(self.d, "k.csv", KH, rows))

    def test_loads_and_refuses_bad_dates(self):
        st = self.load([kd(), kd(on_date="16 Jan"), kd(on_date="2027-13-01"), kd(kind="party"), kd(confirmed="maybe"), kd(area="")])
        self.assertEqual((st["new"], len(st["rejected"])), (1, 5))

    def test_deadlines_are_computed_from_declarations_filings_and_judgments(self):
        DC.load(self.d, put(self.d, "d.csv", DH, [dec(declared_at="2027-01-19 14:30"), dec(level="ward", state="Lagos", lga="Ikeja", ward="W1", office="Ward note", declared_at="2027-01-17")]))
        self.load([kd(kind="petition_filed", area="Presidential Election Petition Court", on_date="2027-02-01"), kd(kind="tribunal_judgment", area="Presidential Election Petition Court", on_date="2027-07-01")])
        items = DT.timeline(self.d, date(2027, 1, 20))
        by = {(i["kind"], i["area"]): i for i in items}
        self.assertEqual(by[("petition_deadline", "Presidential, national")]["on"], date(2027, 2, 9))
        self.assertEqual(by[("tribunal_judgment_deadline", "Presidential Election Petition Court")]["on"], date(2027, 7, 31))
        self.assertEqual(by[("appeal_notice", "Presidential Election Petition Court")]["on"], date(2027, 7, 22))
        self.assertEqual(by[("appeal_deadline", "Presidential Election Petition Court")]["on"], date(2027, 8, 30))
        self.assertEqual(by[("petition_deadline", "Presidential, national")]["days_left"], 20)
        self.assertFalse([i for i in items if i["kind"] == "petition_deadline" and "Ward" in i["area"]])      # a ward declaration does not start a petition clock
        self.assertTrue(all(i["computed"] and not i["confirmed"] for i in items if i["kind"].endswith(("deadline", "notice"))))

    def test_page_labels_computed_dates_cites_the_rule_and_asks_for_a_lawyer(self):
        DC.load(self.d, put(self.d, "d.csv", DH, [dec(declared_at="2027-01-19")]))
        self.load([kd()])
        self.build()
        t = self.page("dates.html")
        self.assertIn("2027-02-09", t)
        self.assertIn("computed", t)
        self.assertIn("s.285(5)", t)
        self.assertIn("a lawyer must confirm any computed date", t)
        self.assertIn("2027-01-16", t)

    def test_a_changed_date_is_a_new_version_in_the_public_history(self):
        self.load([kd()])
        self.load([kd(on_date="2027-01-23")])
        self.assertIn("changed from 2027-01-16 to 2027-01-23", changelog(self.d))


# ---------------------------------------------------------------- polling unit list
PH = ["state", "lga", "ward", "pu_code", "name", "registered"]


def pu(code, name="School A", ward="Ward 1", lga="Ikeja", state="Lagos", reg="500"):
    return [state, lga, ward, code, name, reg]


class PuList(Base):
    def load(self, rows, label, **k):
        return PL.load(self.d, put(self.d, label.replace(" ", "_") + ".csv", PH, rows), label, **k)

    def test_first_version_has_no_changes_and_the_same_content_twice_is_not_a_new_version(self):
        a = self.load([pu("24/01/01/001"), pu("24/01/01/002")], "Nov list")
        self.assertEqual((a["new_snapshot"], a["changes"]), (True, {}))
        self.assertEqual(self.load([pu("24/01/01/002"), pu("24/01/01/001")], "Nov list again")["new_snapshot"], False)

    def test_every_kind_of_change_is_logged_with_before_and_after(self):
        self.load([pu("24/01/01/001"), pu("24/01/01/002"), pu("24/01/01/003"), pu("24/01/01/004", reg="100"), pu("24/01/01/005")], "Nov list")
        st = self.load([pu("24/01/01/001", name="School A (renamed)"), pu("24/01/01/002", ward="Ward 2"), pu("24/01/01/004", reg="150"), pu("24/01/01/005"), pu("24/01/01/006")], "Dec list", as_of="2026-12-10")
        self.assertEqual(st["changes"], {"renamed": 1, "moved": 1, "registered_changed": 1, "removed": 1, "added": 1})
        ch = {c["pu_code"]: c for c in PL.read(self.d)["changes"]}
        self.assertEqual((ch["24/01/01/004"]["before"], ch["24/01/01/004"]["after"]), ("100", "150"))
        self.assertIn("Ward 1", ch["24/01/01/002"]["before"])
        self.assertIn("Ward 2", ch["24/01/01/002"]["after"])
        self.assertEqual(ch["24/01/01/003"]["change"], "removed")
        t = changelog(self.d)
        self.assertTrue(verify_chain.check(t)["ok"])
        self.assertIn("not findings about why", t)
        with open(os.path.join(self.d, "public", "results", "pu_list_changes.csv"), encoding="utf-8") as fh:
            self.assertEqual(len(list(csv.DictReader(fh))), 5)

    def test_whitespace_and_case_alone_are_not_a_change(self):
        self.load([pu("24/01/01/001", name="School A")], "A")
        self.assertEqual(self.load([pu("24/01/01/001", name="  school   a "), pu("24/01/01/002")], "B")["changes"], {"added": 1})

    def test_bad_rows_are_refused_with_a_reason(self):
        st = self.load([pu("24/01/01/001"), pu("nonsense"), pu("24/01/01/001"), pu("24/01/01/009", reg="many")], "A")
        self.assertEqual((st["rows"], len(st["rejected"])), (1, 3))

    def test_a_form_for_a_unit_missing_from_the_latest_list_is_logged_and_clears_when_the_list_has_it(self):
        self.imp([row(code="24/01/01/001"), row(code="24/01/01/002", name="B")])
        self.load([pu("24/01/01/001")], "List 1")
        disc.refresh(self.d)
        x = disc.read(self.d, kind="unit_not_in_list")
        self.assertEqual([(i["detail"]["unit"], i["level"]) for i in x], [("24/01/01/002", "Established")])
        self.load([pu("24/01/01/001"), pu("24/01/01/002")], "List 2")
        disc.refresh(self.d)
        self.assertEqual(disc.read(self.d, kind="unit_not_in_list", status="open"), [])
        self.assertEqual(len(disc.read(self.d, kind="unit_not_in_list", status="cleared")), 1)

    def test_no_list_loaded_means_no_such_discrepancy(self):
        self.imp([row()])
        disc.refresh(self.d)
        self.assertEqual(disc.read(self.d, kind="unit_not_in_list"), [])

    def test_page_shows_versions_and_changes_and_says_a_change_is_not_a_finding(self):
        self.load([pu("24/01/01/001")], "Nov list", source_url="https://inec.example.org/pu.csv")
        self.load([pu("24/01/01/001"), pu("24/01/01/002")], "Dec list")
        self.build()
        t = self.page("pulist.html")
        self.assertIn("Nov list", t)
        self.assertIn("Dec list", t)
        self.assertIn("Added to the list", t)
        self.assertIn("not a finding about why it changed", t)


# ---------------------------------------------------------------- languages and light pages
class Languages(Base):
    def test_every_language_has_every_text_with_the_same_placeholders_and_no_dashes(self):
        for code, t in LG.BUILTIN.items():
            self.assertEqual(set(t), set(LG.ORDER), code)
            for k in LG.ORDER:
                self.assertEqual(set(LG.PH.findall(t[k])), set(LG.PH.findall(LG.EN[k])), (code, k))
                self.assertNotIn("—", t[k])
                self.assertNotIn("–", t[k])
        for k in LG.ORDER:
            self.assertNotIn("—", LG.EN[k])

    def test_no_text_names_a_winner_or_a_forecast(self):
        bad = re.compile(r"(?i)\b(winner|winning|won|wins|ahead|projected|forecast|rigged|fraud|stolen)\b")
        for t in list(LG.BUILTIN.values()) + [LG.EN]:
            for k in LG.ORDER:
                self.assertIsNone(bad.search(t[k]), (k, t[k]))

    def test_pages_say_draft_until_a_named_speaker_checks_and_a_later_edit_undoes_the_check(self):
        self.imp([row()])
        self.build()
        for c in LG.LANGS:
            t = self.page(c + ".html")
            self.assertIn("lang=%s" % c, t)
            self.assertIn("Draft translation", t)
            self.assertIn(LG.BUILTIN[c]["draft"], t)
        LG.review(self.d, "ha", "Amina Bello", "2026-12-12")
        self.build()
        self.assertIn("Checked by Amina Bello on 2026-12-12", self.page("ha.html"))
        self.assertNotIn("Draft translation", self.page("ha.html"))
        self.assertIn("Draft translation", self.page("yo.html"))
        p = os.path.join(self.d, "fix.csv")
        put(self.d, "fix.csv", ["id", "english", "translation"], [["data", "x", "Za ka iya sauke duk alkaluman kyauta."]])
        LG.import_csv(self.d, "ha", p)
        self.assertFalse(LG.status(self.d, "ha")["reviewed"])
        self.build()
        self.assertIn("Draft translation", self.page("ha.html"))
        self.assertIn("Za ka iya sauke duk alkaluman kyauta.", self.page("ha.html"))
        self.assertIn("was checked by Amina Bello", changelog(self.d))

    def test_import_refuses_a_changed_placeholder_an_unknown_id_and_unknown_language(self):
        p = put(self.d, "bad.csv", ["id", "english", "translation"], [["stats", "x", "Zuwa yanzu {confirmed} cikin {listed}"], ["nope", "x", "y"]])
        with self.assertRaises(ValueError) as cm:
            LG.import_csv(self.d, "ha", p)
        self.assertIn("placeholders must be exactly", str(cm.exception))
        self.assertIn("unknown id", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.d, "translations", "ha.json")))
        with self.assertRaises(ValueError):
            LG.import_csv(self.d, "fr", p)
        with self.assertRaises(ValueError):
            LG.review(self.d, "ha", "  ")

    def test_export_gives_translators_the_english_beside_the_current_text(self):
        paths = LG.export(self.d)
        self.assertEqual(len(paths), 4)
        rows = list(csv.DictReader(open(paths[0], encoding="utf-8")))
        self.assertEqual([r["id"] for r in rows], LG.ORDER)
        self.assertEqual(rows[0]["english"], LG.EN["tagline"])

    def test_the_stats_line_uses_the_real_confirmed_figures(self):
        self.imp([row(code="24/01/01/001"), row(code="24/01/01/002", name="B")])
        self.build()
        t = self.page("pcm.html")
        self.assertIn("So far, na 2 polling units numbers don confirm", t)

    def test_every_page_links_the_four_languages_with_the_right_relative_path(self):
        self.imp([row()])
        self.build()
        self.assertIn('href="ha.html" hreflang="ha" lang="ha"', self.page("index.html"))
        t = self.page("results/pres/index.html")
        self.assertIn('href="../../ha.html"', t)

    def test_pages_stay_light_for_poor_mobile_data(self):
        self.imp([row(code="24/01/01/%03d" % i, name="U%d" % i) for i in range(1, 60)])
        self.build()
        big = []
        for dp, _, fs in os.walk(os.path.join(self.d, "site")):
            for f in fs:
                if f.endswith(".html"):
                    n = os.path.getsize(os.path.join(dp, f))
                    if n > 60 * 1024:
                        big.append((f, n))
        self.assertEqual(big, [])
        for c in LG.LANGS:
            self.assertLess(os.path.getsize(os.path.join(self.d, "site", c + ".html")), 16 * 1024)
        self.assertLess(os.path.getsize(os.path.join(self.d, "site", "live.js")), 40 * 1024)
        t = open(os.path.join(self.d, "site", "live.js"), encoding="utf-8").read()
        self.assertIn("saveData", t)
        self.assertIn("document.hidden", t)
        self.assertNotIn("http://", self.page("ha.html").replace("http://www.w3.org", "").replace('href="http', ""))


class Site(Base):
    def test_new_pages_are_in_the_nav_and_every_link_works(self):
        self.imp([row()])
        self.build()
        for p in ("announced.html", "pulist.html", "incidents.html", "dates.html", "legal.html", "ha.html", "yo.html", "ig.html", "pcm.html"):
            t = self.page(p)
            self.assertIn("<h1>", t, p)
            for href in re.findall(r'href="([^"#:]+)(?:#[^"]*)?"', t):
                if not href.startswith(("http", "mailto")):
                    self.assertTrue(os.path.exists(os.path.join(self.d, "site", href)), (p, href))

    def test_the_method_page_no_longer_says_english_only(self):
        self.imp([row()])
        self.build()
        self.assertNotIn("English only for now", self.page("method.html"))
        self.assertIn("ha.html", self.page("method.html"))


if __name__ == "__main__":
    unittest.main()
