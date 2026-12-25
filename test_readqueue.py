import copy, importlib.util, json, os, shutil, tempfile, threading, unittest
import ai_reader as AI
import autocheck as AC
import autoread as AR
import providers as PV
import readqueue as RQ
import spend
import tabulate as TB
import test_agents as TA
import test_tabulate as TT
from test_agents import png, form

HERE = os.path.dirname(os.path.abspath(__file__))
_s = importlib.util.spec_from_file_location("merge_settings", os.path.join(HERE, "deploy", "merge_settings.py"))
MS = importlib.util.module_from_spec(_s); _s.loader.exec_module(MS)
DEFAULTS = json.load(open(os.path.join(HERE, "deploy", "server_defaults.json")))


class Q(TA.Base):
    put_form = TT.Tabulate.put_form

    def setUp(self):
        super().setUp()
        self.down, self.calls, real = {}, [], PV.Provider.call
        def call(p, image, mime, prompt, max_tokens=6000, system=None):
            self.calls.append(p.model)
            if p.model in self.down:
                raise RuntimeError(self.down[p.model])
            return real(p, image, mime, prompt, max_tokens, system)
        PV.Provider.call = call; self.addCleanup(setattr, PV.Provider, "call", real)
        spend._DOWN.clear(); spend._MEM.clear(); self.addCleanup(spend._DOWN.clear)
        self.waits = (RQ.FIRST_WAIT, RQ.LONGEST_WAIT); self.addCleanup(self.set_waits, *self.waits)
        self.cfg["ai_reader"].pop("arbiter", None); self.save()

    def set_waits(self, a, b):
        RQ.FIRST_WAIT, RQ.LONGEST_WAIT = a, b

    def backup(self):
        b = dict(self.cfg["ai_reader"]["readers"][0], name="spare", model="model-d")
        self.cfg["ai_reader"]["backups"] = [b]; self.save()
        TA.FORM["model-d"] = lambda sha: {"pu_code": "", "parties_printed": [], "words": {}}

    def test_an_outage_never_drops_a_form(self):
        self.put_form("13/02/03/001", 1, png(1), ".png", form())
        self.down["model-a"] = "HTTP 429 from a: quota"
        r = self.run_agent("tabulate")
        self.assertEqual((r["read"], r["failed"]), (0, 1))
        n = len(self.calls)
        self.assertEqual(self.run_agent("tabulate")["failed"], 0); self.assertEqual(len(self.calls), n)          # waits before the next try
        self.set_waits(0, 0)
        for _ in range(8):
            spend._DOWN.clear(); self.run_agent("tabulate")
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM machine_tally").fetchone()[0], 0)                 # still not given up
        self.down.clear(); spend._DOWN.clear()
        self.assertEqual(self.run_agent("tabulate")["read"], 1)
        self.assertEqual(len(TB.tally(self.db())), 1)

    def test_an_unusable_answer_is_given_up_only_after_several_tries(self):
        self.put_form("13/02/03/001", 1, png(1), ".png", form())
        self.set_waits(0, 0)
        self.db().executescript(TB.TSCHEMA)
        real = AI._json; AI._json = lambda raw: AI.require(False, "no JSON"); self.addCleanup(setattr, AI, "_json", real)
        for i in range(RQ.MAX_BAD):
            self.assertEqual(self.db().execute("SELECT COUNT(*) FROM machine_tally").fetchone()[0], 0)
            self.run_agent("tabulate")
        self.assertEqual(self.db().execute("SELECT status FROM machine_tally").fetchone()[0], "failed")

    def test_a_backup_reading_stays_out_of_the_tally_until_the_pair_reads_it(self):
        self.gate(); self.backup(); self.put_form("13/02/03/001", 1, png(1), ".png", dict(form(), **{"TOTAL VALID VOTES": 1}))
        self.down["model-a"] = "HTTP 402 from a: no credit"
        r = self.run_agent("tabulate")
        self.assertEqual((r["read"], r.get("provisional")), (0, 1))
        self.assertIn("model-d", self.calls)
        self.assertEqual(TB.tally(self.db()), []); self.assertEqual(self.published("tabulate"), [])
        self.assertEqual(RQ.waiting(self.db(), "uploaded", set()), {"waiting_for_retry": 1, "provisional_by_backup": 1})
        self.set_waits(0, 0); self.calls.clear(); spend._DOWN.clear()
        self.run_agent("tabulate")
        self.assertEqual(set(self.calls), {"model-a"})                                                            # no second payment to the others
        self.down.clear(); spend._DOWN.clear()
        self.assertEqual(self.run_agent("tabulate")["read"], 1)
        self.assertEqual(TB.tally(self.db())[0]["models"], ["model-a", "model-b"])

    def test_witness_photos_follow_the_same_rules(self):
        self.backup(); self.cap("13/02/03/001", png(1), form()); self.down["model-b"] = "HTTP 503 from b"
        r = AR.once(self.d, self.env)
        self.assertEqual((r["read"], r.get("provisional")), (0, 1))
        self.set_waits(0, 0); self.down.clear()
        self.assertEqual(AR.once(self.d, self.env)["read"], 1)

    def test_forms_dropped_by_the_old_version_come_back(self):
        sha = self.put_form("13/02/03/001", 1, png(1), ".png", form())
        db = self.db(); db.executescript(TB.TSCHEMA)
        db.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,?,?,?,?)", (sha, "pres2027", "13/02/03/001", 1, "2026-12-25T10:00:00+00:00", "failed", None, None, "HTTP 429")); db.commit()
        self.assertEqual(self.run_agent("tabulate")["read"], 1)
        self.assertEqual(self.db().execute("SELECT outcome, error FROM read_attempts WHERE key=?", (sha,)).fetchall()[0][:], ("moved", "HTTP 429"))
        self.cap("13/02/03/002", png(2), form()); db = self.db()
        sid, fs = db.execute("SELECT submission_id, files FROM captures").fetchone()
        db.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,election,pu_code,read_at,status,error,cleared,published) VALUES(?,?,'pres2027','13/02/03/002','2026-12-25T10:00:00+00:00','failed','HTTP 429',0,0)", (sid, json.loads(fs)[0]["sha256"])); db.commit()
        self.assertEqual(AR.once(self.d, self.env)["read"], 1)
        with self.assertRaises(Exception):
            self.db().execute("DELETE FROM ai_form_reads")                                                        # the write-once lock is back

    def test_the_automatic_check_never_certifies_backup_readings(self):
        self.backup(); self.down["model-a"] = "HTTP 429 from a"
        self.cfg["ai_reader"]["autocheck"] = {"min_forms": 1, "min_cell_agreement": 0, "min_fully_read_forms": 0, "max_failing_form_rate": 1}; self.save()
        p = os.path.join(self.d, "x.png"); b = png(1); open(p, "wb").write(b)
        import hashlib; self.figs[hashlib.sha256(b).hexdigest()] = form()
        r = AC.run(self.d, [("x.png", p)], self.cfg["ai_reader"], self.env, 1)
        self.assertEqual((r["passed"], r["measured"]["forms_read"], r["measured"]["forms_read_with_a_backup"]), (False, 1, 1))
        self.down.clear(); spend._DOWN.clear()
        self.assertTrue(AC.run(self.d, [("x.png", p)], self.cfg["ai_reader"], self.env, 1)["passed"])


class SpendingStop(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        spend._DOWN.clear(); self.addCleanup(spend._DOWN.clear)

    def prov(self, cap, tokens=30000):
        p = PV.Provider({"name": "openai", "model": "m", "url": "http://127.0.0.1:1/x", "token_cap": cap}); p.data_dir = self.d
        self.n = 0; lock = threading.Lock()
        def call(*a, **k):
            with lock:
                self.n += 1
            return "{}", tokens, 0
        p.call = call
        return p

    def test_the_cap_holds_across_parallel_workers_and_new_provider_objects(self):
        total = [0]
        def work():
            for _ in range(10):
                p = self.prov2()
                try:
                    AI.ask(p, b"x", "image/png", "q", 10)
                except AI.ReaderUnavailable as e:
                    self.assertIn("spending stop", str(e))
        made = []
        def prov2():
            p = PV.Provider({"name": "openai", "model": "m", "url": "http://127.0.0.1:1/x", "token_cap": 300000}); p.data_dir = self.d
            p.call = lambda *a, **k: (made.append(1), ("{}", 30000, 0))[1]
            return p
        self.prov2 = prov2
        ts = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertTrue(5 <= len(made) <= 10, len(made))
        self.assertLessEqual(spend.used(self.d)[0][2], 300000)
        self.assertEqual(spend.used(self.d)[0][2], 30000 * len(made))

    def test_failed_calls_cost_nothing_and_a_refused_model_rests(self):
        p = self.prov(10 ** 9)
        def bad(*a, **k):
            self.n += 1; raise RuntimeError("HTTP 402 from openai")
        p.call = bad
        for _ in range(5):
            with self.assertRaises(AI.ReaderUnavailable):
                AI.ask(p, b"x", "image/png", "q", 10)
        self.assertEqual(self.n, spend.REST_AFTER)
        self.assertEqual(spend.used(self.d)[0][2], 0)


class Settings(unittest.TestCase):
    def test_old_models_do_not_survive_an_update_and_owner_settings_do(self):
        old = {"publisher": "me", "ai_reader": {"readers": [{"name": "gemini", "model": "gemini-old"}, {"name": "mistral", "model": "mistral-medium-latest"}],
               "arbiter": {"name": "groq", "model": "qwen/qwen3.6-27b"}, "send_capture_photos_to_ai": False}, "investigate": {"checker": {"name": "mistral"}, "publish": False}}
        out, changed = MS.update(copy.deepcopy(old), DEFAULTS)
        self.assertEqual([r["name"] for r in out["ai_reader"]["readers"]], ["gemini", "openai"])
        self.assertNotIn("arbiter", out["ai_reader"]); self.assertNotIn("mistral", json.dumps(out["investigate"]))
        self.assertEqual((out["publisher"], out["ai_reader"]["send_capture_photos_to_ai"], out["investigate"]["publish"]), ("me", False, False))
        self.assertIn("ai_reader.arbiter", changed)
        self.assertEqual(MS.update(copy.deepcopy(out), DEFAULTS), (out, []))                                      # a second update changes nothing
        AI.providers_from(out["ai_reader"], {})

    def test_an_owner_can_keep_his_own_models(self):
        old = {"managed_by_owner": True, "ai_reader": {"readers": [{"name": "x", "model": "x"}]}}
        out, changed = MS.update(copy.deepcopy(old), DEFAULTS)
        self.assertEqual((out["ai_reader"]["readers"], changed), (old["ai_reader"]["readers"], []))


if __name__ == "__main__":
    unittest.main()
