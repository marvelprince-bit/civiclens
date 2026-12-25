import hashlib, json, os, shutil, tempfile, unittest
import holdings as H
import investigate as IV

DOC = "The Resident Electoral Commissioner, Dr Amina Yusuf, said the Presiding Officer Mr Chinedu Okafor reached Gboko Ward A late. Call 0803 111 2222 for help."


class Fake:
    model = "fake"
    def __init__(self, r): self.r = r
    def call(self, *a, **k): return self.r, 1, 1


class Store(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "t", "sources": [], "named_cases": {"approvers": ["Emmanuel Ikeme"]}}, open(self.d + "/sources.json", "w"))
        self.sha = hashlib.sha256(DOC.encode()).hexdigest()
        od = os.path.join(self.d, "archive", "objects"); os.makedirs(od)
        open(os.path.join(od, self.sha + ".txt"), "w").write(DOC)
        self.db = H.open_db(self.d)

    def test_names_are_collected_privately_with_their_sentence_and_nothing_is_public_until_approved(self):
        n = H.collect_text(self.db, self.d, self.sha, "https://x.gov/n", DOC)
        self.assertGreaterEqual(n["stored"], 2)
        names = {r[0] for r in self.db.execute("SELECT value FROM hd_items")}
        self.assertIn("Dr Amina Yusuf", names); self.assertIn("Mr Chinedu Okafor", names)
        self.assertEqual(H.export(self.db, self.d), 0)
        self.assertEqual(json.load(open(os.path.join(self.d, "public", "holdings_summary.json")))["items_held_privately"], n["stored"])

    def test_only_a_configured_approver_can_publish_and_the_decision_is_recorded_and_can_change(self):
        H.collect_text(self.db, self.d, self.sha, "https://x.gov/n", DOC)
        i = self.db.execute("SELECT id FROM hd_items WHERE value='Dr Amina Yusuf'").fetchone()[0]
        with self.assertRaises(Exception): H.decide(self.db, self.d, i, "approve", "someone else")
        H.decide(self.db, self.d, i, "approve", "Emmanuel Ikeme")
        self.assertEqual(H.export(self.db, self.d), 1)
        pub = json.load(open(os.path.join(self.d, "public", "holdings_approved.json")))["items"][0]
        self.assertEqual((pub["name"], pub["source_sha256"]), ("Dr Amina Yusuf", self.sha))
        H.decide(self.db, self.d, i, "withhold", "Emmanuel Ikeme", "changed my mind")
        self.assertEqual(H.export(self.db, self.d), 0)
        with self.assertRaises(Exception): self.db.execute("DELETE FROM hd_decisions")

    def test_reporters_and_witnesses_can_be_held_but_never_approved(self):
        i = H.add_item(self.db, self.d, {"kind": "person", "value": "Ngozi Eze", "category": "witness", "state": "Benue", "source_url": "", "source_sha256": "", "quote": "photo from polling unit 13/02/03/001"}, "intake")
        with self.assertRaises(Exception): H.decide(self.db, self.d, i, "approve", "Emmanuel Ikeme")
        self.assertEqual(H.export(self.db, self.d), 0)

    def test_numbers_that_look_like_phone_or_id_and_anything_about_a_minor_are_refused_and_quotes_must_be_in_the_source(self):
        with self.assertRaises(Exception): H.add_item(self.db, self.d, {"kind": "person", "value": "0803 111 2222"}, "x")
        with self.assertRaises(Exception): H.add_item(self.db, self.d, {"kind": "person", "value": "A Child", "minor": True}, "x")
        with self.assertRaises(Exception): H.add_item(self.db, self.d, {"kind": "person", "value": "Dr Amina Yusuf", "source_sha256": self.sha, "quote": "words that are not in the page"}, "x")

    def test_ai_items_are_kept_only_if_their_sentence_is_in_the_page(self):
        good = {"items": [{"kind": "person", "value": "Dr Amina Yusuf", "role": "REC", "quote": "The Resident Electoral Commissioner, Dr Amina Yusuf, said the Presiding Officer Mr Chinedu Okafor reached Gboko Ward A late."},
                          {"kind": "person", "value": "Invented Person", "quote": "A sentence that is not in the page at all."}]}
        n = H.collect_text(self.db, self.d, self.sha, "https://x.gov/n", DOC, prov=Fake(json.dumps(good)))
        self.assertEqual((n["found"], n["stored"], n["refused"]), (2, 1, 1))


if __name__ == "__main__":
    unittest.main()
