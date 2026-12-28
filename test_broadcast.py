import json, os, subprocess, tempfile, threading, time, unittest
import http.server
import agents as A
import broadcast as B
import human_queue as HQ
import ladder as L
import reported_totals as RT
import test_ladder as TL
from test_agents import png, form

GBOKO = ("I am the collation officer for Gboko Local Government Area. Registered voters, three thousand six hundred. A P C, seven hundred. L P, two hundred. PDP, eighty. "
         "Total valid votes, nine hundred and eighty. I certify that this is a true record.")


def tone(path, seconds):
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=%s" % seconds, "-ac", "1", "-ar", "16000", "-b:a", "48k", "-y", path], check=True)


class Broadcast(TL.Ladder):
    CH = {"name": "Benue centre", "election": "pres2027", "level": "lga", "state": "Benue", "urls": ["https://tv.example/live.m3u8"], "kind": "livestream"}

    def setUp(self):
        super().setUp(); self.bdb = RT.open_db(self.d); self.addCleanup(self.bdb.close); B.ensure(self.bdb)
        self.bdb.execute("INSERT INTO pu_list VALUES('s1','13/03/01/001','Benue','Katsina-Ala','Ward X','u',900)"); self.bdb.commit(); self.n = 0

    def say(self, *texts, ch=None):
        """Each text is one recorded piece, a minute apart."""
        ch = ch or self.CH
        for t in texts:
            self.n += 1; p = os.path.join(self.d, "p.mp3"); tone(p, 1); open(p, "ab").write(b"\0" * self.n)
            sha = B.LS.store_file(self.d, p)
            self.bdb.execute("INSERT INTO bl_pieces(channel,started,sha256,seconds) VALUES(?,?,?,60)", (ch["name"], "2027-01-17T10:%02d:00Z" % self.n, sha))
            self.bdb.execute("INSERT INTO bl_texts VALUES((SELECT MAX(id) FROM bl_pieces),'t',?)", (t,))
        r = B.digest(self.bdb, self.d, ch); self.bdb.commit(); return r

    def found(self):
        return [(r["lga"] or r["state"], json.loads(r["figures"]), r["outcome"]) for r in self.bdb.execute("SELECT * FROM bl_found ORDER BY id")]

    def test_letters_and_number_words_become_what_would_be_printed(self):
        self.assertEqual(B.spoken("A P C, twelve thousand four hundred and fifty. L.P. nine hundred and two. N N P P, thirty"), "APC, 12450. LP 902. NNPP, 30")

    def test_an_announcement_cut_across_pieces_is_filed_once_when_it_is_finished_and_studio_talk_is_not(self):
        a, b = GBOKO[:120], GBOKO[120:]
        self.assertEqual(self.say("Welcome back to the studio. APC has 21 governors, our analyst says.", a)["filed"], 0)
        self.assertEqual(self.say(b)["filed"], 0)                                     # it may still be going on
        self.assertEqual(self.say("Thank you. We will take a short break.", "Music.")["filed"], 1)
        self.assertEqual(self.say("More talk.", "Still more talk.", "And more.")["filed"], 0)
        self.assertEqual(self.found(), [("Gboko", {"registered": 3600, "votes for APC": 700, "votes for LP": 200, "votes for PDP": 80, "valid": 980}, "filed")])
        rec = self.bdb.execute("SELECT recording_sha256 FROM bl_found").fetchone()[0]
        self.assertGreater(B.seconds_of(os.path.join(self.d, "archive", "objects", rec + ".mp3")), 1.5)    # the pieces joined into one recording

    def test_a_result_only_partly_understood_goes_to_a_person(self):
        self.say("Gboko Local Government. Mumble, seven hundred. LP, two hundred. PDP, eighty. Total valid votes, nine hundred and eighty.", "x", "y")
        self.assertIn("only 2 parties", HQ.waiting(self.bdb, source="announcement")[0]["why"])

    def test_a_number_cut_in_two_by_the_end_of_a_piece_is_put_back_together(self):
        i = GBOKO.index("seven hundred") + 5
        self.say(GBOKO[:i] + ".", GBOKO[i:], "x", "y"); self.assertEqual(self.found()[0][1]["votes for APC"], 700)

    def test_two_places_one_after_the_other(self):
        second = "Next, result for Katsina Ala Local Government. A P C, one hundred. LP, fifty. PDP, thirty. Total valid votes, one hundred and eighty."
        r = self.say(GBOKO + " Thank you. " + second[:second.index("one hun") + 4], second[second.index("one hun") + 4:], "Applause.", "Break.")
        self.assertEqual(r["filed"], 2); self.assertEqual([(x[0], x[1]["valid"]) for x in self.found()], [("Gboko", 980), ("Katsina-Ala", 180)])

    def test_a_place_that_is_not_in_the_list_or_a_figure_said_two_ways_goes_to_a_person(self):
        self.say("Result for Xyzabc Local Government. APC, seven hundred. LP, two hundred. PDP, eighty.", "x", "y")
        self.say(GBOKO.replace("A P C, seven hundred.", "A P C, seven hundred. Sorry. A P C, nine hundred."), "x", "y")
        why = [r["why"] for r in HQ.waiting(self.bdb, source="announcement")]
        self.assertEqual(len(why), 2); self.assertIn("could not be matched", why[0]); self.assertIn("APC was given as 700 and 900", why[1])
        self.assertEqual(self.bdb.execute("SELECT COUNT(*) FROM rt_reports").fetchone()[0], 0)

    def test_the_result_of_another_election_is_not_filed_under_this_one(self):
        self.say("This is the senatorial election. " + GBOKO, "x", "y")
        self.assertEqual(self.bdb.execute("SELECT COUNT(*) FROM rt_reports").fetchone()[0], 0); self.assertEqual(len(HQ.waiting(self.bdb, source="announcement")), 1)

    def test_state_figures_from_the_national_centre(self):
        ch = dict(self.CH, name="National centre", level="state", state=None)
        self.say("Benue State. APC, two hundred thousand and ten. LP, one hundred thousand. PDP, five thousand. Total valid votes, three hundred and five thousand and ten.", "x", "y", ch=ch)
        self.assertEqual(self.found()[0][:2], ("Benue", {"votes for APC": 200010, "votes for LP": 100000, "votes for PDP": 5000, "valid": 305010}))

    def test_nobody_sends_anything_and_the_ladder_shows_the_difference(self):
        """Unit sheets on one side, a broadcast on the other: the local government does not add up."""
        self.gate()
        for i, pu in enumerate(("13/02/03/001", "13/02/03/002", "13/02/04/001", "13/02/04/002")):
            self.unit(i + 1, pu, apc=100, lp=50, pdp=20)
        self.say(GBOKO, "x", "y"); self.bdb.commit()
        _, s = self.go(); a = s["13/02"]
        self.assertEqual(a["status"], L.BREAKS); self.assertIn("The announced figure, from a recording, is 700 for APC; 4 of 4 polling unit sheets add up to 400.", a["say"])

    def test_a_misheard_figure_waits_until_a_person_has_listened(self):
        self.gate()
        for i, pu in enumerate(("13/02/03/001", "13/02/03/002", "13/02/04/001", "13/02/04/002")):
            self.unit(i + 1, pu, apc=100, lp=50, pdp=20)
        self.say("Gboko Local Government. APC, seven hundred. LP, two hundred. PDP, eighty.", "x", "y"); self.bdb.commit()        # no total read out to check it with
        self.assertEqual(self.go()[1]["13/02"]["status"], L.CHECKING)
        w = HQ.waiting(self.bdb, source="announcement"); self.assertEqual(len(w), 1); self.assertTrue(w[0]["sha256"]); self.assertIn("listen to the recording", w[0]["why"])
        HQ.answer(self.bdb, w[0]["key"], "yes", "Ada"); self.bdb.commit(); self.assertEqual(self.go()[1]["13/02"]["status"], L.BREAKS)
        HQ.answer(self.bdb, w[0]["key"], "no", "Ada"); self.bdb.commit(); self.assertEqual(self.go()[1]["13/02"]["status"], L.NONE)

    def test_addresses_that_may_not_be_downloaded_are_refused_and_named(self):
        good, bad = B.channels({"channels": [dict(self.CH), dict(self.CH, name="yt", urls=["https://www.youtube.com/watch?v=1"]), dict(self.CH, name="f", urls=["file:///etc/passwd"])]})
        self.assertEqual([c["name"] for c in good], ["Benue centre"]); self.assertIn("own stream or radio", dict(bad)["yt"]); self.assertIn("http", dict(bad)["f"])

    def test_a_speech_service_that_is_down_loses_nothing_and_the_daily_limit_holds(self):
        self.say("hello"); p = os.path.join(self.d, "q.mp3"); tone(p, 1)
        for i in range(3):
            self.bdb.execute("INSERT INTO bl_pieces(channel,started,sha256,seconds) VALUES('Benue centre',?,?,60)", ("2027-01-17T11:0%d:00Z" % i, B.LS.store_file(self.d, p)))
        env, conf = {"GROQ_API_KEY": "k"}, {"max_minutes_per_day": 2}
        down = lambda *a: (_ for _ in ()).throw(OSError("down"))
        self.assertEqual({k: v for k, v in B.transcribe_waiting(self.bdb, self.d, conf, env, down).items() if k != "problem"}, {"written_down": 0, "waiting": 3})
        r = B.transcribe_waiting(self.bdb, self.d, conf, env, lambda *a: {"text": "x"}); self.assertEqual((r["written_down"], r["waiting"]), (2, 1)); self.assertIn("used up", r["problem"])

    def test_a_real_stream_that_drops_is_recorded_reconnected_and_read(self):
        src = os.path.join(self.d, "src.mp3"); tone(src, 40); data = open(src, "rb").read(); hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                hits.append(self.path); self.send_response(200 if "bad" not in self.path else 404); self.send_header("Content-Type", "audio/mpeg"); self.end_headers()
                if "bad" in self.path: return
                try:
                    for i in range(0, 30000 if len(hits) < 4 else len(data), 6000):        # the first connections are cut after five seconds of sound
                        self.wfile.write(data[i:i + 6000]); time.sleep(.1)
                except OSError:
                    pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d/" % srv.server_address[1]
        cfg = json.load(open(os.path.join(self.d, "sources.json")))
        cfg["broadcast"] = {"enabled": True, "piece_seconds": 2, "max_minutes_per_day": 100, "channels": [dict(self.CH, urls=[base + "bad", base + "live"])]}
        json.dump(cfg, open(os.path.join(self.d, "sources.json"), "w"))
        words = iter([GBOKO[:100], GBOKO[100:]]); t0 = time.time()
        done = lambda: time.time() - t0 > 60 or self.bdb.execute("SELECT COUNT(*) FROM bl_found").fetchone()[0] > 0 and len(hits) > 3
        B.run(self.d, {"GROQ_API_KEY": "k"}, lambda *a: {"text": next(words, "Talk in the studio.")}, stop=done, pause=.2)
        self.assertEqual(self.found()[0][0], "Gboko", hits); self.assertGreater(len(hits), 2); self.assertEqual(hits[0], "/bad")
        st = self.j("listener_status.json"); self.assertEqual(st["channels"][0]["name"], "Benue centre"); self.assertGreaterEqual(st["channels"][0]["announcements"], 1)
        self.assertFalse([x for x in os.listdir(os.path.join(self.d, "recording"))if os.listdir(os.path.join(self.d, "recording", x))])


for n in [n for n in dir(TL.Ladder) if n.startswith("test_")]:     # the ladder's own tests run in test_ladder.py
    setattr(Broadcast, n, None)

if __name__ == "__main__":
    unittest.main()
