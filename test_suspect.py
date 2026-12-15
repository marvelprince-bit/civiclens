import json
import os
import threading
import unittest
import urllib.parse
import urllib.request

import disc
import live
import reader as RD
import review
import suspect as S
import civiclens_site as site
import test_reader as T
from test_reader import EL, U1, U2, U3, Base, Mock, reply


def rich(code=U1, **k):
    j = json.loads(reply(code=code, **k))
    j["hand"] = {"pen_colour": "blue", "pen_type": "ballpoint", "slant": "right", "style": "print", "distinct_hands_in_figures": 2, "digit_notes": ["7_crossed", "1_with_base", "witchcraft"]}
    j["concerns"] = [{"what": "The totals box looks darker than the rest. Call 08031234567", "where": "bottom"}]
    j["words"] = {"valid": {"text": "two hundred", "value": 200}}
    j["illegible"] = ["AA", "MM", "ZZ"]
    j["observations"] = [{"type": "overwriting", "where": "valid box", "note": "digit looks traced"}, {"type": "signature_missing", "where": "agent 2", "note": ""}]
    return json.dumps(j)


class Validate(unittest.TestCase):
    def test_hand_is_limited_to_the_vocabulary_and_concerns_lose_personal_data(self):
        v = RD.validate(json.loads(rich()))
        self.assertEqual(v["hand"]["digit_notes"], ["1_with_base", "7_crossed"])
        self.assertEqual((v["hand"]["pen_colour"], v["hand"]["slant"]), ("blue", "right"))
        self.assertNotIn("08031234567", v["concerns"][0]["what"])
        w = RD.validate({"hand": {"pen_colour": "purple", "slant": "sideways", "digit_notes": "x"}, "concerns": "x"})
        self.assertEqual((w["hand"]["pen_colour"], w["hand"]["digit_notes"], w["concerns"]), (None, [], []))


class Log(Base):
    def test_every_suspicion_from_every_pass_is_logged_even_when_the_passes_disagree(self):
        a = rich(valid=290, cast=300)
        b = json.loads(rich(valid=280, cast=290))
        b["observations"].append({"type": "strikethrough", "where": "rejected box", "note": ""})
        self.run_reader({U1: [a, json.dumps(b)]})
        self.assertEqual(self.status(U1), "disagree")
        kinds = sorted(x["kind"] for x in S.read(self.d))
        self.assertEqual(kinds, sorted(["overwriting", "signature_missing", "strikethrough", "ai_concern", "words_differ_from_digits", "figures_hands_differ", "many_illegible"]))
        n = len(kinds)
        S.scan_unit(RD.open_db(self.d), EL, U1, self.sha[U1], [RD.validate(json.loads(a))])     # again: nothing new
        self.assertEqual(len(S.read(self.d)), n)
        top = S.read(self.d)[0]
        self.assertEqual(top["kind"], "words_differ_from_digits")                                # highest score first

    def test_the_log_is_private_everywhere_the_public_can_look(self):
        self.run_reader({U1: [rich(), rich()]})
        disc.refresh(self.d)
        site.build(self.d, today="2026-12-11")
        for r, _, fs in os.walk(os.path.join(self.d, "site")):
            for f in fs:
                if f.endswith((".html", ".csv", ".json", ".jsonl", ".txt")):
                    t = open(os.path.join(r, f), encoding="utf-8", errors="replace").read().lower()
                    for w in ("digit looks traced", "agent 2", "totals box looks darker", "signature box that looks empty"):
                                self.assertNotIn(w, t, f)
        pubtext = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read().lower()
        self.assertNotIn("digit looks traced", pubtext)
        self.assertNotIn("suspicions", json.dumps(live.snapshot(self.d)).lower())

    def test_numbers_are_public_by_default_and_carry_no_text_or_codes(self):
        self.run_reader({U1: [rich(), rich()]})
        site = live.snapshot(self.d)["site"]
        s = site["private_leads_by_status"]
        self.assertEqual(sum(s.values()), len(S.read(self.d)))
        n = site["flag_numbers"]
        self.assertEqual(n["flags_total"], len(S.read(self.d)))
        self.assertIn("overwriting", n["by_kind"])
        self.assertNotIn(U1, json.dumps(n))
        self.assertNotIn("traced", json.dumps(n).lower())

    def test_numbers_can_be_switched_off(self):
        self.run_reader({U1: [rich(), rich()]})
        c = json.load(open(os.path.join(self.d, "sources.json")))
        c["suspicions"] = {"public_counts": False}
        json.dump(c, open(os.path.join(self.d, "sources.json"), "w"))
        self.assertNotIn("flag_numbers", live.snapshot(self.d)["site"])


def need(d, n):
    c = json.load(open(os.path.join(d, "sources.json")))
    c["suspicions"] = {"confirmations_required": n}
    json.dump(c, open(os.path.join(d, "sources.json"), "w"))


class OnePerson(Base):
    def test_default_is_one_person_and_the_public_label_is_preliminary_until_a_second_agrees(self):
        self.run_reader({U1: [rich(), rich()]})
        sid = [x for x in S.read(self.d) if x["kind"] == "overwriting"][0]["id"]
        self.assertEqual(S.threshold(self.d), 1)
        self.assertEqual(S.check(self.d, sid, "Ada", "seen"), "confirmed")
        disc.refresh(self.d)
        o = disc.read(self.d, kind="observation")
        self.assertEqual([(x["detail"]["people_who_saw_it"], x["level"]) for x in o], [("1" and 1, "Preliminary")])
        S.check(self.d, sid, "Bayo", "seen")
        disc.refresh(self.d)
        self.assertEqual(disc.read(self.d, kind="observation")[0]["level"], "Established")

    def test_one_person_not_seeing_it_dismisses_it_and_a_disagreement_is_disputed(self):
        self.run_reader({U1: [rich(), rich()]})
        a, b = [x["id"] for x in S.read(self.d) if x["kind"] in ("overwriting", "ai_concern")][:2]
        self.assertEqual(S.check(self.d, a, "Ada", "not_seen"), "dismissed")
        S.check(self.d, b, "Ada", "seen")
        self.assertEqual(S.check(self.d, b, "Bayo", "not_seen"), "disputed")


class Checks(Base):
    def setUp(self):
        super().setUp()
        need(self.d, 2)
        self.run_reader({U1: [rich(), rich()]})
        self.ow = [x for x in S.read(self.d) if x["kind"] == "overwriting"][0]["id"]

    def test_statuses_follow_what_people_record(self):
        self.assertEqual(S.read(self.d, "open")[0]["status"], "unchecked")
        self.assertEqual(S.check(self.d, self.ow, "Ada", "seen"), "seen_by_one")
        self.assertEqual(S.check(self.d, self.ow, "Ada", "seen"), "seen_by_one")             # the same person twice is still one
        self.assertEqual(S.check(self.d, self.ow, "Bayo", "not_seen"), "disputed")
        self.assertEqual(S.check(self.d, self.ow, "Bayo", "seen"), "confirmed")                # a person may change their mind; their latest word counts
        o = S.check(self.d, [x for x in S.read(self.d) if x["kind"] == "stamp_missing" or x["kind"] == "signature_missing"][0]["id"], "Ada", "not_seen")
        self.assertEqual(o, "not_seen_by_one")
        with self.assertRaises(ValueError):
            S.check(self.d, self.ow, " ", "seen")
        with self.assertRaises(ValueError):
            S.check(self.d, self.ow, "Ada", "guilty")
        with self.assertRaises(ValueError):
            S.check(self.d, "nope", "Ada", "seen")

    def test_one_person_keeps_it_private_two_make_a_neutral_public_observation(self):
        S.check(self.d, self.ow, "Ada", "seen")
        disc.refresh(self.d)
        self.assertEqual(disc.read(self.d, kind="observation"), [])
        S.check(self.d, self.ow, "Bayo", "seen")
        disc.refresh(self.d)
        o = disc.read(self.d, kind="observation")
        self.assertEqual([(x["detail"]["observed"], x["detail"]["people_who_saw_it"], x["level"]) for x in o], [("overwriting", 2, "Established")])
        text = open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8").read().lower()
        self.assertNotIn("digit looks traced", text)

    def test_dismissal_rates_are_known(self):
        S.check(self.d, self.ow, "Ada", "seen"); S.check(self.d, self.ow, "Bayo", "seen")
        other = [x for x in S.read(self.d) if x["kind"] == "ai_concern"][0]["id"]
        S.check(self.d, other, "Ada", "not_seen"); S.check(self.d, other, "Bayo", "not_seen")
        r = S.rates(self.d)
        self.assertEqual((r["overwriting"]["confirmed"], r["ai_concern"]["dismissed"]), (1, 1))

    def test_bundle_carries_the_private_leads_labelled_as_leads(self):
        import zipfile
        disc.refresh(self.d)
        S.check(self.d, self.ow, "Ada", "seen")
        S.check(self.d, self.ow, "Bayo", "seen")
        disc.refresh(self.d)
        i = disc.read(self.d, kind="observation")[0]["id"]
        m = json.loads(zipfile.ZipFile(disc.bundle(self.d, i)).read("manifest.json"))
        self.assertIn("not findings", m["private_leads_note"])
        self.assertTrue(any(l["kind"] == "overwriting" and l["status"] == "confirmed" for l in m["private_leads_about_these_units"]))
        self.assertTrue(any(l["status"] == "unchecked" for l in m["private_leads_about_these_units"]))


import itertools
COMBOS = list(itertools.combinations(RD.DIGITS, 3))


class Clusters(Base):
    def put(self, n, special_units, common=100):
        db = RD.open_db(self.d)
        for i in range(n):
            code = "99/%02d/00/%03d" % (i % 90, i)
            h = {"pen_colour": "blue", "pen_type": "ballpoint", "slant": "upright", "style": "print", "digit_notes": ["1_plain", "7_plain"]}
            if i < common:
                pass
            elif i in special_units:
                h = {"pen_colour": "black", "pen_type": "marker", "slant": "left", "style": "mixed", "digit_notes": ["4_open", "7_crossed", "9_loop"]}
            else:
                h = {"pen_colour": ["blue", "black", "red"][i % 3], "pen_type": ["ballpoint", "marker", "pencil"][i % 3], "slant": ["left", "upright", "right"][(i // 3) % 3], "style": ["print", "cursive", "mixed"][i % 3],
                     "digit_notes": list(COMBOS[i])}
            j = {"form_type": "EC8A", "header": {}, "figures": dict.fromkeys(RD.FIG), "parties": {}, "words": {}, "observations": [], "illegible": [], "transcript": "", "hand": dict(h, distinct_hands_in_figures=1), "concerns": []}
            db.execute("INSERT INTO form_reads VALUES(?,?,?,?,?,?,?,?,?,?,?)", (EL, code, "s%d" % i, 0, "mock", "2026-12-11", 1, json.dumps(j), None, 0, 0))
        db.commit()
        db.close()

    def test_a_rare_style_on_several_units_is_logged_but_a_common_one_is_not_and_small_samples_are_not_judged(self):
        self.put(60, {150})
        self.assertEqual(S.scan_clusters(self.d), 0)                                             # fewer than 200 forms: rarity cannot be judged
        db = RD.open_db(self.d); db.execute("DELETE FROM form_reads"); db.commit(); db.close()
        self.put(400, {150, 233, 311, 390}, common=100)
        self.assertEqual(S.scan_clusters(self.d), 1)
        self.assertEqual(S.scan_clusters(self.d), 0)                                             # not logged twice
        c = S.read(self.d, kind="handwriting_cluster")[0]
        self.assertEqual((c["detail"]["unit_count"], c["score"]), (4, 2))
        self.assertIn("proves nothing alone", c["detail"]["note"])
        self.assertTrue(all("blue|ballpoint|upright|print" not in x["detail"].get("style", "") for x in S.read(self.d, kind="handwriting_cluster")))

    def test_two_units_are_not_a_cluster(self):
        self.put(400, {150, 233}, common=100)
        self.assertEqual(S.scan_clusters(self.d), 0)


class Desk(Base):
    def setUp(self):
        super().setUp()
        self.run_reader({U1: [rich(), rich()]})
        self.srv = review.Desk(self.d, 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.t = self.srv.token

    def req(self, path, data=None, follow=True):
        class NoR(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = urllib.request.build_opener(*([] if follow else [NoR]))
        try:
            with op.open(urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")) as r:
                return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def test_needs_the_token_and_the_queue_page_and_checking_work(self):
        self.assertEqual(self.req("/suspicions")[0], 403)
        self.assertEqual(self.req("/check", data=b"t=bad&id=x&checker=a&verdict=seen")[0], 403)
        code, html, _ = self.req("/suspicions?t=%s" % self.t)
        self.assertIn("Private. Nothing on this page is published", html)
        self.assertIn("overwriting", html)
        sid = [x for x in S.read(self.d) if x["kind"] == "overwriting"][0]["id"]
        code, page, h = self.req("/suspicion?id=%s&t=%s" % (sid, self.t))
        self.assertEqual(code, 200)
        self.assertIn("/formimg?", page)
        self.assertIn("img-src 'self'", h["Content-Security-Policy"])
        for who in ("Ada", "Bayo"):
            data = urllib.parse.urlencode({"t": self.t, "id": sid, "checker": who, "verdict": "seen", "note": "call 08031234567"}).encode()
            self.assertEqual(self.req("/check", data=data, follow=False)[0], 303)
        self.assertEqual(S.read(self.d, "confirmed")[0]["id"], sid)
        self.assertNotIn("08031234567", json.dumps(S.read(self.d)))
        self.assertEqual(len(disc.read(self.d, kind="observation")), 1)
        self.assertIn("Suspicions (private)", self.req("/?t=%s" % self.t)[1])

    def test_the_form_page_stays_blind_and_shows_the_leads_only_after_you_enter(self):
        page = self.req("/form?e=%s&u=%s&t=%s" % (EL, urllib.parse.quote(U1), self.t))[1]
        self.assertNotIn("Private leads", page)
        page = self.req("/form?e=%s&u=%s&t=%s&done=1" % (EL, urllib.parse.quote(U1), self.t))[1]
        self.assertIn("Private leads the AI logged", page)

    def test_a_cluster_page_shows_the_forms_side_by_side(self):
        db = S.open_db(self.d)
        S._add(db, EL, U1, self.sha[U1], "handwriting_cluster", {"style": "x", "units": [U1, U2, U3], "unit_count": 3, "forms_read": 500, "share_of_forms_percent": 0.6, "note": "n"}, "x")
        db.commit(); db.close()
        sid = S.read(self.d, kind="handwriting_cluster")[0]["id"]
        page = self.req("/suspicion?id=%s&t=%s" % (sid, self.t))[1]
        self.assertEqual(page.count("/formimg?"), 3)


if __name__ == "__main__":
    unittest.main()


class PublicFlags(Base):
    def test_off_by_default_and_when_on_carries_no_free_text(self):
        self.run_reader({U1: [rich(), rich()]})
        self.assertEqual(S.public_rows(self.d), [])
        c = json.load(open(os.path.join(self.d, "sources.json")))
        c["suspicions"] = {"public_flags": True}
        json.dump(c, open(os.path.join(self.d, "sources.json"), "w"))
        rows = S.public_rows(self.d)
        self.assertTrue(rows)
        self.assertTrue(all(r["flag"] in S.TEXT.values() for r in rows))
        blob = json.dumps(rows).lower()
        for w in ("traced", "agent 2", "darker", "handwriting"):
            self.assertNotIn(w, blob)
        kinds = {k for k, v in S.TEXT.items() if v in {r["flag"] for r in rows}}
        self.assertTrue(kinds <= set(S.OBJECTIVE))
        sid = [x for x in S.read(self.d) if x["kind"] == "overwriting"][0]["id"]
        S.check(self.d, sid, "Ada", "not_seen")
        self.assertNotIn("overwriting", {r["flag"] for r in S.public_rows(self.d)})
