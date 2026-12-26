"""What keeps form reading cheap, and that cheap never means less checked."""
import collections, copy, json, os, shutil, tempfile, threading, unittest
from types import SimpleNamespace
from unittest.mock import patch
import ai_reader as AI
import autoread as AR
import formvision as FV
import providers as PV
import read_recovery as RR
import spend
import tabulate as TB
import test_agents as TA
import test_tabulate as TT
from test_agents import png, form

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = json.load(open(os.path.join(HERE, "deploy", "server_defaults.json")))


class Reading(TA.Base):
    put_form = TT.Tabulate.put_form

    def setUp(self):
        super().setUp()
        self.down, self.calls, real = {}, collections.Counter(), PV.Provider.call
        def call(p, image, mime, prompt, max_tokens=6000, system=None):
            self.calls[p.model] += 1
            if p.model in self.down:
                raise RuntimeError(self.down[p.model])
            return real(p, image, mime, prompt, max_tokens, system)
        PV.Provider.call = call; self.addCleanup(setattr, PV.Provider, "call", real)
        spend._DOWN.clear(); self.addCleanup(spend._DOWN.clear)
        self.cfg["ai_reader"].pop("arbiter", None)
        self.cfg["ai_reader"].update(single_call=True, enhanced_retry=True); self.save()
        self.words(None)

    def words(self, w):
        for m in ("model-a", "model-b"):
            TA.FORM[m] = lambda sha: {"pu_code": "13/02/03/001", "parties_printed": ["APC", "LP", "PDP"], "words": w or {}}
            self.addCleanup(TA.FORM.pop, m, None)

    def go(self):
        with patch.object(RR, "blocked", return_value=set()):
            return self.run_agent("tabulate")

    def test_one_call_per_reader_and_the_form_facts_are_still_checked(self):
        self.gate(); self.words({"APC": "one hundred and thirty"})
        self.put_form("13/02/03/001", 1, png(1), ".png", form())
        self.assertEqual(self.go()["read"], 1)
        self.assertEqual((self.calls["model-a"], self.calls["model-b"]), (1, 1))
        rec = json.loads(self.db().execute("SELECT record FROM machine_tally").fetchone()[0])
        self.assertEqual((rec["form"]["pu_code"], rec["form"]["words"]["APC"], rec["pipeline"]), ("13/2/3/1", 130, "enhanced-v2+single"))
        ch = {c["check"]: c["status"] for c in json.loads(self.db().execute("SELECT checks FROM machine_tally").fetchone()[0])}
        self.assertEqual(ch["figure and words agree for APC"], "fails")

    def test_an_answer_already_paid_for_is_reused_when_the_other_reader_comes_back(self):
        self.put_form("13/02/03/001", 1, png(1), ".png", form())
        spare = dict(self.cfg["ai_reader"]["readers"][0], name="spare", model="model-d")
        self.cfg["ai_reader"]["backups"] = [spare]; self.save(); TA.FORM["model-d"] = TA.FORM["model-a"]; TA.IMG["model-d"] = TA.IMG["model-a"]
        self.down["model-a"] = "HTTP 503 from a"
        for _ in range(6):
            self.assertEqual(self.go()["read"], 0)
        self.assertEqual(self.calls["model-b"], 1)                                                    # six rounds of outage, one paid call
        self.assertEqual(TB.tally(self.db()), [])
        self.down.clear()
        self.assertEqual(self.go()["read"], 1)
        self.assertEqual(self.calls["model-b"], 1)
        self.assertEqual(sum(r["reused"] for r in spend.used(self.d) if r["model"] == "model-b"), 6)

    def test_a_refused_model_is_not_asked_for_every_form(self):
        for i in range(1, 9):
            self.put_form("13/02/03/00%d" % i, 1, png(i), ".png", form())
        self.down["model-a"] = "HTTP 429 from a: quota"
        self.cfg.setdefault("agents", {}).setdefault("tabulate", {})["workers"] = 1; self.save()
        self.go()
        self.assertLessEqual(self.calls["model-a"], spend.REST_AFTER)

    def test_the_cap_holds_on_ordinary_days_and_not_on_election_days(self):
        for i in range(1, 6):
            self.put_form("13/02/03/00%d" % i, 1, png(i), ".png", form())
        self.cfg["ai_reader"]["readers"][1]["token_cap"] = 1; self.cfg["ai_reader"]["no_cap_days"] = [["2027-01-16", "2027-01-19"]]; self.save()
        with patch.object(spend, "today", return_value="2027-01-15"):
            self.assertEqual(self.go()["read"], 0); self.assertEqual(self.calls["model-b"], 0)
        with patch.object(spend, "today", return_value="2027-01-16"):
            self.assertEqual(self.go()["read"], 5)

    def test_a_challenge_is_a_new_reading(self):
        p = PV.Provider(self.cfg["ai_reader"]["readers"][0]); p.data_dir = self.d
        self.put_form("13/02/03/001", 1, png(1), ".png", form()); task = AR.task_for(["APC", "LP", "PDP"])
        AI.read_cells(p, png(1), "image/png", task); AI.read_cells(p, png(1), "image/png", task); self.assertEqual(self.calls["model-a"], 1)
        AI.read_cells(p, png(1), "image/png", task, fresh=True); self.assertEqual(self.calls["model-a"], 2)

    def test_an_answer_that_cannot_be_used_is_not_kept(self):
        p = PV.Provider(self.cfg["ai_reader"]["readers"][0]); p.data_dir = self.d
        self.put_form("13/02/03/001", 1, png(1), ".png", form())
        for _ in range(2):
            with self.assertRaises(ValueError):
                AI.ask(p, png(1), "image/png", "these 1 keys: APC|FIGURE", 10, lambda raw: AI.require(False, "unusable"))
        self.assertEqual(self.calls["model-a"], 2)


class SecondLook(unittest.TestCase):
    def look(self, final, first, answers, skip=()):
        seen = []
        def read(p, image, mime, task, keys=None):
            seen.append((p.model, list(keys))); return {k: answers[p.model].get(k) for k in keys}, "raw", "prompt"
        import io
        from PIL import Image
        b = io.BytesIO(); Image.new("RGB", (60, 60), "white").save(b, "PNG")
        log = FV.retry(b.getvalue(), {}, [SimpleNamespace(model="free"), SimpleNamespace(model="paid")], first, final, read, skip)
        return seen, final, log

    def test_the_paid_reader_is_asked_only_where_the_free_one_sees_a_number(self):
        seen, final, _ = self.look({"A": None, "B": None, "C": None}, [{}, {}], {"free": {"A": 42, "B": None}, "paid": {"A": 42}})
        self.assertEqual(seen, [("free", ["A", "B", "C"]), ("paid", ["A"])]); self.assertEqual(final["A"], 42)
        seen, final, log = self.look({"A": None}, [{}, {}], {"free": {}, "paid": {"A": 9}})
        self.assertEqual(len(seen), 1); self.assertIsNone(final["A"]); self.assertEqual(log["recovered"], [])

    def test_empty_boxes_and_rows_no_check_needs_get_no_second_look(self):
        self.assertEqual(self.look({"A": None}, [{}, {}], {}, {"A"})[0], [])
        self.assertEqual(AI.blanks('{"cells": {"A": "-", "B": "?", "C": "", "D": "12", "E": null}}'), {"A", "C"})


class Spend(unittest.TestCase):
    def test_parallel_workers_cannot_pass_the_cap_together_and_the_cost_is_reported(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True); made = []
        def work():
            for i in range(8):
                p = PV.Provider({"name": "openai", "model": "m", "url": "http://127.0.0.1:1/x", "token_cap": 60000, "price_in": 0.10, "price_out": 0.50}); p.data_dir = d
                p.call = lambda *a, **k: (made.append(1), ("{}", 5000, 1000))[1]
                try:
                    AI.ask(p, b"x", "image/png", "q%s-%d" % (threading.get_ident(), i), 10, lambda t: t)
                except AI.ReaderUnavailable as e:
                    self.assertIn("spending stop", str(e))
        ts = [threading.Thread(target=work) for _ in range(6)]; [t.start() for t in ts]; [t.join() for t in ts]
        u = spend.used(d)[0]
        self.assertLessEqual(u["tokens_in"] + u["tokens_out"], 60000); self.assertGreaterEqual(len(made), 3)
        self.assertAlmostEqual(u["cost"], len(made) * (5000 * 0.10 + 1000 * 0.50) / 1e6, 6)


class Defaults(unittest.TestCase):
    def test_no_reader_is_shut_down_before_the_elections_and_nothing_points_at_a_moving_or_dead_model(self):
        s = json.dumps({k: v for k, v in DEFAULTS["ai_reader"].items() if k != "_note"}) + json.dumps(DEFAULTS["investigate"])
        for dead in ("gpt-4o-mini", "mistral", "-latest"):
            self.assertNotIn(dead, s)
        a = DEFAULTS["ai_reader"]
        self.assertEqual(a["readers"][1]["token_param"], "max_completion_tokens")
        self.assertTrue(spend.uncapped(a["no_cap_days"], "2027-01-16") and spend.uncapped(a["no_cap_days"], "2027-02-06")); self.assertFalse(spend.uncapped(a["no_cap_days"], "2027-01-10"))
        AI.providers_from(a, {})

    def test_the_way_of_reading_is_part_of_the_certificate(self):
        a = copy.deepcopy(DEFAULTS["ai_reader"]); one = AI.pipeline_name(a)
        a["single_call"] = False; self.assertNotEqual(AI.pipeline_name(a), one)
        a["readers"][1]["extra"] = {"reasoning_effort": "low"}; self.assertIn("openai:low", AI.pipeline_name(a))


if __name__ == "__main__":
    unittest.main()
