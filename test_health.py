import json, os, shutil, tempfile, threading, time, unittest, urllib.error, urllib.request
import capture as CP
import health as H
import investigator as inv


class Health(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True); os.makedirs(self.d + "/public/agents")
        self.conf({}); open(self.d + "/public/agents/status.json", "w").write("{}")

    def conf(self, c):
        json.dump(dict({"publisher": "t", "sources": []}, **c), open(self.d + "/sources.json", "w"))

    def cycle(self, hours):
        t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600)); json.dump([{"finished": t, "failed": []}], open(self.d + "/public/cycles.json", "w"))

    def by(self, today="2026-12-28"):
        return {p["part"]: p for p in H.check(self.d, today)["parts"]}

    def test_a_silent_stop_is_seen(self):
        self.cycle(.2); self.assertTrue(self.by()["Investigator"]["ok"])
        self.cycle(58); p = self.by()["Investigator"]; self.assertFalse(p["ok"]); self.assertIn("Stopped. Last full round 2 days ago", p["says"].replace("58 hours", "2 days"))
        self.assertIn("Something has stopped", H.page(self.d))
        os.utime(self.d + "/public/agents/status.json", (1, 1)); self.assertFalse(self.by()["Checks on result forms"]["ok"])

    def test_election_parts_are_asked_for_only_when_they_should_run(self):
        self.cycle(.1); self.assertNotIn("INEC form collector", self.by()); self.assertFalse(self.by("2027-01-16")["INEC form collector"]["ok"])
        self.conf({"broadcast": {"enabled": True, "days": [["2027-01-16", "2027-01-20"]]}}); self.assertNotIn("Broadcast listener", self.by())
        json.dump({"channels": [{"name": "A", "state": "recording"}, {"name": "B", "state": "trying again", "problem": "404"}], "speech": {}}, open(self.d + "/public/agents/listener_status.json", "w"))
        p = self.by("2027-01-17")["Broadcast listener"]; self.assertTrue(p["ok"]); self.assertIn("1 of 2 channels recording. B: trying again (404)", p["says"])

    def test_a_monitor_gets_503(self):
        srv = CP.Server(("127.0.0.1", 0), self.d, env={CP.KEY_ENV: "5a" * 32}, seal=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown); u = "http://127.0.0.1:%d" % srv.server_address[1]
        self.cycle(.1); self.assertEqual(urllib.request.urlopen(u + "/health").status, 200); self.assertIn("Is CivicLens working", urllib.request.urlopen(u + "/status").read().decode()); self.assertIn("collation ladder", urllib.request.urlopen(u + "/ladder").read().decode())
        self.cycle(58)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(u + "/health")
        self.assertEqual(e.exception.code, 503)


if __name__ == "__main__":
    unittest.main()
