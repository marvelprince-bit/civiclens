import json, os, unittest
import listener as L
import reported_totals as RT
import test_reported_totals as TR

SPOKEN = ("Ward A in Gboko. APC four hundred and fifty votes, LP three hundred votes and PDP one hundred and twenty votes, "
          "with total valid votes of nine hundred, the returning officer said.")


class Words(unittest.TestCase):
    def test_number_words_become_digits_and_everything_else_is_left_alone(self):
        self.assertIn("APC 450 votes", L.digits_form(SPOKEN)); self.assertIn("120 votes", L.digits_form(SPOKEN)); self.assertIn("900,", L.digits_form(SPOKEN))
        self.assertEqual(L.digits_form("one ward and a half"), "one ward and a half")           # a lone 'one' or 'a' is not turned into a figure


class Listen(TR.Base):
    def setUp(self):
        super().setUp(); self.db = self.units(); RT.open_db(self.d)

    def test_a_transcript_is_filed_as_reported_and_listed_for_an_ear_check(self):
        n = L.ingest(self.db, self.d, "pres2027", "https://tv.example/stream1", "livestream", transcript=SPOKEN)
        self.assertEqual(n["added"], 1)
        s = RT.status(self.db, "pres2027", "ward", "Benue", "Gboko", "Ward A")
        self.assertEqual((s["status"], s["sets"][0]["totals"]["votes for APC"], s["sets"][0]["totals"]["valid"]), ("reported", 450, 900))
        chk = json.load(open(os.path.join(self.d, "public", "listener_checks.json")))["items"][0]
        self.assertIn("ear check", chk["status"]); self.assertEqual(chk["reports_filed"], 1)

    def test_transcription_is_off_by_default_and_capped_when_on(self):
        rec = os.path.join(self.d, "a.mp3"); open(rec, "wb").write(b"audio")
        with self.assertRaises(RuntimeError): L.ingest(self.db, self.d, "pres2027", "u", "radio", recording=rec, minutes=5, env={"OPENAI_API_KEY": "k"})
        json.dump({"publisher": "t", "sources": [], "listener": {"enabled": True, "max_minutes_per_day": 10}}, open(self.d + "/sources.json", "w"))
        calls = []
        def fake(url, headers, body, timeout=300):
            calls.append(url); return {"text": SPOKEN}
        n = L.ingest(self.db, self.d, "pres2027", "https://radio.example/1", "radio", recording=rec, minutes=6, env={"OPENAI_API_KEY": "k"}, http=fake)
        self.assertEqual((n["added"], len(calls)), (1, 1))
        with self.assertRaises(RuntimeError): L.ingest(self.db, self.d, "pres2027", "https://radio.example/2", "radio", recording=rec, minutes=6, env={"OPENAI_API_KEY": "k"}, http=fake)
        self.assertEqual(len(calls), 1)                                                         # over the daily limit: no second paid call
        with self.assertRaises(RuntimeError): L.transcribe(rec, {}, http=fake)                  # no key, no call


if __name__ == "__main__":
    unittest.main()
