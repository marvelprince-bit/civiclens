import hashlib
import io
import json
import os
import unittest
import zipfile

import civiclens_site as site
import disclosure as DS
import suspect as S
import verify_chain
from test_reader import EL, U1, U2, Base
from test_suspect import rich


def changelog(d):
    with open(os.path.join(d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
        return fh.read()


def named(**k):
    j = json.loads(rich(**k))
    j["transcript"] = "Presiding officer Jane Doe signed here"
    return json.dumps(j)


class T(Base):
    def setUp(self):
        super().setUp()
        self.run_reader({U1: [named(), named()], U2: [rich(code=U2), rich(code=U2)]})
        sid = [x for x in S.read(self.d) if x["kind"] == "overwriting" and x["pu_code"] == U1][0]["id"]
        S.check(self.d, sid, "Ada Okafor", "seen", "looked at it")
        S.check(self.d, sid, "Bayo Adeyemi", "seen")

    def zip(self, i):
        return zipfile.ZipFile(os.path.join(self.d, "disclosures", i + ".zip"))

    def approve_all(self, i, who="Reviewer One", skip=()):
        for m in DS.status(self.d, i):
            if m not in skip:
                DS.review(self.d, i, who, m, "include")

    def ask(self, **k):
        a = dict(rtype="tribunal", ref="EPT/PRE/2027/01", election=EL, units=[U1])
        a.update(k)
        return DS.request(self.d, a["rtype"], a["ref"], a["election"], a["units"])


class Request(T):
    def test_validation_and_a_public_record_that_names_no_person(self):
        with self.assertRaises(ValueError):
            DS.request(self.d, "spy", "x", EL)
        with self.assertRaises(ValueError):
            DS.request(self.d, "tribunal", " ", EL)
        with self.assertRaises(ValueError):
            DS.request(self.d, "tribunal", "x", EL, ["nonsense"])
        self.ask(ref="EPT/1 call 08031234567")
        t = changelog(self.d)
        self.assertIn("A request for documents was received from a election tribunal or court", t)
        self.assertNotIn("08031234567", t)
        self.assertTrue(verify_chain.check(t)["ok"])


class Package(T):
    def test_it_holds_everything_about_the_named_unit_and_nothing_about_the_other(self):
        i = self.ask()
        r = DS.prepare(self.d, i)
        self.assertEqual(r["status"], "prepared")
        z = self.zip(i)
        names = z.namelist()
        for n in ("manifest.json", "readings.json", "people_entries.json", "private_leads.json", "discrepancies.json", "figures.json", "published_evidence_records.json", "history/changelog.jsonl"):
            self.assertIn(n, names)
        self.assertTrue(any(n.startswith("forms/") for n in names))
        reads = json.loads(z.read("readings.json"))
        self.assertEqual({x["pu_code"] for x in reads}, {U1})
        self.assertEqual({x["pu_code"] for x in json.loads(z.read("figures.json"))}, {U1})
        leads = json.loads(z.read("private_leads.json"))["leads"]
        self.assertTrue(leads and all(l["pu_code"] == U1 for l in leads))
        self.assertTrue(any(l["status"] == "confirmed" for l in leads))
        self.assertTrue(any(l["status"] == "unchecked" for l in leads))                 # nothing hidden

    def test_nothing_personal_transcripts_are_left_out_and_checkers_are_codes(self):
        i = self.ask()
        DS.prepare(self.d, i)
        z = self.zip(i)
        blob = b"".join(z.read(n) for n in z.namelist() if n.endswith((".json", ".jsonl", ".txt"))).decode("utf-8")
        self.assertNotIn("Jane Doe", blob)
        self.assertNotIn("transcript", z.read("readings.json").decode())
        leads = z.read("private_leads.json").decode()
        self.assertNotIn("Ada Okafor", z.read("private_leads.json").decode().replace("history", ""))
        self.assertIn("checker-1", leads)
        key = json.load(open(os.path.join(self.d, "disclosures", i + ".checker_key.json"), encoding="utf-8"))
        self.assertEqual(set(key.values()), {"Ada Okafor", "Bayo Adeyemi"})
        self.assertNotIn("checker_key", " ".join(z.namelist()))

    def test_the_manifest_lets_anyone_check_every_file(self):
        i = self.ask(units=[])
        DS.prepare(self.d, i)
        z = self.zip(i)
        man = json.loads(z.read("manifest.json"))
        self.assertEqual(man["request"]["units"], "all")
        self.assertEqual({x["pu_code"] for x in json.loads(z.read("readings.json"))}, {U1, U2})
        for name, sha in man["sha256_of_each_file"].items():
            self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(), sha, name)
        self.assertIn("never included", man["withheld"]["files_sent_by_the_public"])

    def test_a_package_with_a_phone_number_in_it_is_blocked_and_cannot_be_released(self):
        db = S.open_db(self.d)
        S._add(db, EL, U1, "x" * 64, "ai_concern", {"what": "call 08031234567 about it", "where": "top"}, "leak")
        db.commit(); db.close()
        i = self.ask()
        r = DS.prepare(self.d, i)
        self.assertEqual(r["status"], "blocked")
        self.assertIn("private_leads.json", r["blocked"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "disclosures", i + ".zip")))
        with self.assertRaises(ValueError):
            DS.release(self.d, i, "Chidi")


class Review(T):
    def test_a_part_one_person_excludes_is_removed_and_the_withholding_is_public(self):
        i = self.ask()
        DS.prepare(self.d, i)
        self.approve_all(i, skip=("private_leads.json", "forms/"))
        DS.review(self.d, i, "Reviewer One", "private_leads.json", "exclude", "not needed for this case")
        DS.review(self.d, i, "Reviewer One", "forms/", "exclude")
        sha = DS.release(self.d, i, "Chidi")
        z = self.zip(i)
        names = z.namelist()
        self.assertNotIn("private_leads.json", names)
        self.assertFalse(any(n.startswith("forms/") for n in names))
        man = json.loads(z.read("manifest.json"))
        self.assertEqual(sorted(man["withheld_by_human_review"]["parts"]), ["forms/", "private_leads.json"])
        self.assertNotIn("private_leads.json", man["sha256_of_each_file"])
        for n, h in man["sha256_of_each_file"].items():
            self.assertEqual(hashlib.sha256(z.read(n)).hexdigest(), h)
        self.assertEqual(hashlib.sha256(open(os.path.join(self.d, "disclosures", i + ".zip"), "rb").read()).hexdigest(), sha)
        self.assertIn("2 parts withheld by that review", changelog(self.d))

    def test_two_reviewers_can_be_required_and_one_exclusion_beats_an_inclusion(self):
        import json as _j
        c = _j.load(open(os.path.join(self.d, "sources.json")))
        c["disclosure"] = {"reviewers_required": 2}
        _j.dump(c, open(os.path.join(self.d, "sources.json"), "w"))
        i = self.ask()
        DS.prepare(self.d, i)
        self.approve_all(i, "Reviewer One")
        with self.assertRaises(ValueError):
            DS.release(self.d, i, "Chidi")                                              # one reviewer is not enough now
        self.approve_all(i, "Reviewer Two")
        DS.review(self.d, i, "Reviewer Two", "figures.json", "exclude")
        self.assertEqual(DS.status(self.d, i)["figures.json"]["state"], "excluded")
        DS.review(self.d, i, "Reviewer Two", "figures.json", "include")                  # a person may change their word
        self.assertEqual(DS.status(self.d, i)["figures.json"]["state"], "included")

    def test_review_needs_a_name_a_real_part_and_a_prepared_package(self):
        i = self.ask()
        with self.assertRaises(ValueError):
            DS.review(self.d, i, "A", "figures.json", "include")                        # not prepared
        DS.prepare(self.d, i)
        for args in (("", "figures.json", "include"), ("A", "nope.json", "include"), ("A", "figures.json", "maybe")):
            with self.assertRaises(ValueError):
                DS.review(self.d, i, *args)


class Release(T):
    def test_release_needs_a_prepared_package_and_a_named_approver_and_is_logged_with_the_fingerprint(self):
        i = self.ask()
        with self.assertRaises(ValueError):
            DS.release(self.d, i, "Chidi")                                              # not prepared yet
        sha = DS.prepare(self.d, i)["sha256"]
        with self.assertRaises(ValueError):
            DS.release(self.d, i, " ")
        with self.assertRaises(ValueError) as cm:
            DS.release(self.d, i, "Chidi")                                              # no person has looked yet
        self.assertIn("every part must be reviewed by a person", str(cm.exception))
        self.approve_all(i)
        self.assertEqual(DS.release(self.d, i, "Chidi"), sha)
        t = changelog(self.d)
        self.assertIn(sha, t)
        self.assertIn("were released in answer to the request", t)
        self.assertNotIn("Chidi", t)
        self.assertTrue(verify_chain.check(t)["ok"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "public", "disclosures", i + ".zip")))
        with self.assertRaises(ValueError):
            DS.release(self.d, i, "Chidi")                                              # only once

    def test_a_tampered_package_file_is_refused(self):
        i = self.ask()
        DS.prepare(self.d, i)
        self.approve_all(i)
        with open(os.path.join(self.d, "disclosures", i + ".zip"), "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(ValueError):
            DS.release(self.d, i, "Chidi")

    def test_public_flag_publishes_the_package_and_the_page_lists_it_without_naming_anyone(self):
        i = self.ask()
        sha = DS.prepare(self.d, i)["sha256"]
        self.approve_all(i)
        DS.release(self.d, i, "Chidi", public=True)
        j = self.ask(ref="EPT/GOV/2027/09", rtype="party")
        DS.decline(self.d, j, "Chidi", "Asked for voter level data, which is not held")
        site.build(self.d, today="2026-12-11")
        t = open(os.path.join(self.d, "site", "disclosures.html"), encoding="utf-8").read()
        self.assertIn("Every request and every release is listed here", t)
        self.assertIn(sha, t)
        self.assertIn("EPT/PRE/2027/01", t)
        self.assertIn("Declined", t)
        self.assertIn("Asked for voter level data", t)
        self.assertNotIn("Chidi", t)
        self.assertTrue(os.path.exists(os.path.join(self.d, "site", "data", "disclosures", i + ".zip")))
        self.assertIn('href="disclosures.html"', open(os.path.join(self.d, "site", "index.html"), encoding="utf-8").read())
        self.assertIn("The package is public", changelog(self.d))


if __name__ == "__main__":
    unittest.main()
