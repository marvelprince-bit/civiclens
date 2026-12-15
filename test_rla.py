import csv, json, os, random, unittest
import rlacore as R
import rla
import agents as A
import results
import test_agents as TA


def population(seed, share_a, n=400, shift=0):
    rnd = random.Random(seed); units = []; ev = {}
    for i in range(n):
        reg = rnd.randint(300, 1500); used = int(reg * rnd.uniform(.25, .45)); ab = int(used * .9)
        a = int(ab * min(.95, max(.05, rnd.gauss(share_a, .1)))); b = ab - a
        ra, rb = a, b
        if shift and rnd.random() < 0.5:
            mv = min(b, shift); ra, rb = a + mv, b - mv
        units.append({"code": "u%d" % i, "N": reg, "rep_a": ra, "rep_b": rb}); ev["u%d" % i] = (a, b, used)
    return units, ev


class Core(unittest.TestCase):
    def test_draws_are_reproducible_and_proportional(self):
        self.assertEqual(R.uniform("s", 3), R.uniform("s", 3))
        units = [("a", 1), ("b", 3)]
        d = R.pps_draws("seed", units, 4000)
        self.assertEqual(d, R.pps_draws("seed", units, 4000))
        self.assertAlmostEqual(d.count("b") / 4000, 0.75, delta=0.03)

    def test_unit_values(self):
        u = {"N": 1000, "rep_a": 300, "rep_b": 200}
        v = 0.1
        self.assertAlmostEqual(R.unit_value(u, v, 300, 200, 520), 1 / (2 - v))          # evidence matches the report
        self.assertLess(R.unit_value(u, v, 250, 250, 520), 1 / (2 - v))                  # 50 votes moved from B to A in the report
        self.assertAlmostEqual(R.unit_value(u, v, None, None), (1 - 0.55) / (2 - v))     # no evidence: worst case, all cards for B
        self.assertAlmostEqual(R.unit_value(u, v, 300, 200, 1200), R.unit_value(u, v, None, None))   # more ballots than the bound: worst case
        self.assertGreater(R.unit_value(u, v, 350, 150, 520), 1 / (2 - v))               # the report understated A

    def test_every_bet_keeps_the_martingale_positive(self):
        path, lams = R.bets([0, 0, 0, 1.5, 0, 2], prior=0.9)
        self.assertTrue(all(t > 0 for t in path)); self.assertTrue(all(0 <= l <= 0.9 / 0.5 for l in lams))

    def test_risk_is_controlled_when_the_reported_order_is_wrong(self):
        hits = trials = 0
        for s in range(150):
            u, e = population(5000 + s, 0.48, shift=60)
            r = R.audit(u, e, "w%d" % s, 600)
            if "error" in r:
                continue
            trials += 1; hits += r["confirmed"]
        self.assertGreater(trials, 100)
        self.assertLessEqual(hits / trials, 0.05)

    def test_a_correct_order_is_confirmed_with_a_modest_sample(self):
        ok = [R.audit(*population(s, 0.55), "p%d" % s, 400) for s in range(20)]
        self.assertGreaterEqual(sum(r["confirmed"] for r in ok), 19)
        first = sorted(next((x["i"] + 1 for x in r["draws"] if x["T"] >= 20), 10 ** 6) for r in ok)
        self.assertLess(first[10], 400)

    def test_missing_evidence_blocks_confirmation(self):
        u, e = population(7, 0.6)
        r = R.audit(u, {}, "m", 300)
        self.assertFalse(r["confirmed"]); self.assertGreater(len(r["missing_evidence"]), 100)


class Agent(TA.Base):
    def load(self, n=120):
        db = self.db(); db.executescript(results.RSCHEMA)
        rnd = random.Random(3); truth = {}
        for i in range(n):
            code = "13/02/03/%03d" % i
            reg = rnd.randint(400, 900); used = int(reg * .4); apc = int(used * .55); lp = used - apc - 10
            db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                       "VALUES('pres2027',?,1,'t','t',?,?,?,10,?,?,'',NULL,'inec','[]','ok')", (code, reg, used, used - 10, used, json.dumps({"APC": apc, "LP": lp})))
            truth[code] = (apc, lp, used)
        db.commit()
        return truth

    def test_audit_agent_freezes_figures_publishes_seed_and_uses_certified_copies(self):
        truth = self.load()
        self.cfg["agents"] = {"audit": {"min_units": 10, "randomness": "checkpoint", "settle_hours": 0}}; self.save()
        r = self.run_agent("audit")
        self.assertEqual(r["started"], 1); self.assertEqual(r["confirmed"], 0)
        kinds = [p["kind"] for p in self.published("audit")]
        self.assertIn("audit_started", kinds)
        j = json.load(open(os.path.join(self.d, "public", "agents", "rla", [f for f in os.listdir(os.path.join(self.d, "public", "agents", "rla")) if f.endswith(".json")][0])))
        self.assertGreater(len(j["missing_evidence"]), 0)
        with open(os.path.join(self.d, "public", "agents", "rla", "ctc_pres2027.csv"), "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(["code", "party", "low", "high", "used"])
            for code, (a, b, used) in truth.items():
                w.writerow([code, "APC", a, a, used]); w.writerow([code, "LP", b, b, used])
        r = self.run_agent("audit")
        self.assertEqual(r["confirmed"], 1)
        texts = [p["text"] for p in self.published("audit")]
        self.assertTrue(any("supports the reported order" in t for t in texts))
        for t in texts:
            A.guard(t)
        units = [f for f in os.listdir(os.path.join(self.d, "public", "agents", "rla")) if f.startswith("units_")][0]
        p = os.path.join(self.d, "public", "agents", "rla", units)
        open(p, "a").write("tampered\n")
        with self.assertRaises(ValueError):
            self.run_agent("audit")


if __name__ == "__main__":
    unittest.main()


class Safeguards(Agent):
    def test_gate_refuses_a_reader_that_mostly_abstains(self):
        import ai_reader as AI
        res = {"cells": 152, "right": 2, "wrong": 0, "abstained": 150, "accuracy_when_decided": 1.0, "wrong_rate": 0.0, "coverage": 2 / 152}
        self.assertFalse(AI.gate(res, {})["passed"])
        res.update(right=150, abstained=2, coverage=150 / 152)
        self.assertTrue(AI.gate(res, {})["passed"])

    def test_audit_waits_for_complete_settled_figures(self):
        self.load(n=50)
        db = self.db(); db.executescript(__import__("pulist").SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,100)")
        for i in range(100):
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", ("13/02/03/%03d" % i, "Benue", "L", "W", "u", 900))
        db.commit()
        self.cfg["agents"] = {"audit": {"min_units": 10, "randomness": "checkpoint", "settle_hours": 0}}; self.save()
        self.assertEqual(self.run_agent("audit")["started"], 0)          # 50 of 100 listed units: not complete
        self.cfg["agents"]["audit"]["min_list_coverage"] = 0.5; self.cfg["agents"]["audit"]["settle_hours"] = 6; self.save()
        self.assertEqual(self.run_agent("audit")["started"], 0)          # complete enough, but seen_at cannot show the figures have settled

    def test_drand_commitment_comes_before_the_seed(self):
        import http.server, threading, time as T
        state = {"round": 0}
        class B(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path == "/info":
                    body = {"period": 30, "genesis_time": int(T.time()) - 30 * 100}
                elif self.path.startswith("/public/"):
                    r = int(self.path.rsplit("/", 1)[1]) if self.path[-1].isdigit() else 101
                    if r > state["round"]:
                        self.send_response(404); self.end_headers(); return
                    body = {"round": r, "randomness": "ab" * 32}
                out = json.dumps(body).encode(); self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), B); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.shutdown)
        self.load()
        self.cfg["agents"] = {"audit": {"min_units": 10, "settle_hours": 0, "drand_urls": ["http://127.0.0.1:%d" % srv.server_address[1]], "rounds_ahead": 5}}; self.save()
        state["round"] = 101
        self.assertEqual(self.run_agent("audit")["started"], 0)
        com = self.db().execute("SELECT source, round FROM rla_commitments").fetchone()
        self.assertEqual(tuple(com), ("drand", 106))
        self.assertIn("audit_commitment", [p["kind"] for p in self.published("audit")])
        state["round"] = 106
        self.assertEqual(self.run_agent("audit")["started"], 1)
        seed_src = self.db().execute("SELECT checkpoint_root FROM rla_audits").fetchone()[0]
        self.assertEqual(seed_src, "drand:106:" + "ab" * 32)
