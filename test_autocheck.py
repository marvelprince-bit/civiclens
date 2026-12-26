import json, os, shutil, tempfile, unittest
import ai_reader as AI
import autoread as AR
import autocheck as AC
import test_ai_reader as T


def truth(total_used=None):
    valid = 10 * len(AR.DEFAULT_PARTIES)
    total_used = total_used or valid + 5
    t = {p + "|FIGURE": "10" for p in AR.DEFAULT_PARTIES}
    t.update({"TOTAL VALID VOTES|FIGURE": str(valid), "REJECTED|FIGURE": "5", "TOTAL USED|FIGURE": str(total_used), "ACCREDITED|FIGURE": str(valid + 10),
              "REGISTERED|FIGURE": "500", "BALLOTS ISSUED|FIGURE": "300", "UNUSED|FIGURE": str(300 - 5 - (valid + 5)), "SPOILED|FIGURE": "5"})
    return t


class Auto(T.T):
    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(); self.f = tempfile.mkdtemp()
        for n in range(6):
            open(os.path.join(self.f, "f%d.png" % n), "wb").write(T.png(n))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True); shutil.rmtree(self.f, ignore_errors=True)

    def ws(self, **extra):
        c = self.cfg(**extra)
        json.dump({"ai_reader": c, "sources": []}, open(os.path.join(self.d, "sources.json"), "w"))
        return c

    def test_clean_forms_pass_and_result_is_recorded(self):
        c = self.ws(autocheck={"min_forms": 5})
        SCRIPT = T.SCRIPT
        SCRIPT["model-a"] = lambda keys, sha: {k: truth()[k] for k in keys}
        SCRIPT["model-b"] = lambda keys, sha: {k: truth()[k] for k in keys}
        SCRIPT["model-c"] = lambda keys, sha: {k: truth()[k] for k in keys}
        res = AC.run(self.d, AC.from_folder(self.f, 300), c, {}, 2)
        self.assertTrue(res["passed"]); self.assertEqual(res["measured"]["forms_read"], 6)
        self.assertEqual(res["measured"]["cell_agreement"], 1.0); self.assertEqual(res["measured"]["failing_form_rate"], 0.0)
        self.assertEqual(res["configured_models"], ["model-a", "model-b", "model-c"])
        self.assertTrue(AC.status(self.d)["passed"])

    def test_a_reader_that_disagrees_or_breaks_the_sums_fails(self):
        c = self.ws(autocheck={"min_forms": 5})
        T.SCRIPT["model-a"] = lambda keys, sha: {k: truth()[k] for k in keys}
        T.SCRIPT["model-b"] = lambda keys, sha: {k: ("19" if k == "APC|FIGURE" else truth()[k]) for k in keys}
        T.SCRIPT["model-c"] = lambda keys, sha: {k: truth()[k] for k in keys}
        res = AC.run(self.d, AC.from_folder(self.f, 300), c, {}, 2)
        self.assertLess(res["measured"]["cell_agreement"], 1.0)
        # arbiter settles the dispute, so the sums hold; now break the sums on every form with both readers agreeing on the wrong total
        os.remove(os.path.join(self.d, "reader_cache.db"))                    # same pictures, new made-up answers: forget the kept ones
        T.SCRIPT["model-a"] = lambda keys, sha: {k: truth(999)[k] for k in keys}
        T.SCRIPT["model-b"] = lambda keys, sha: {k: truth(999)[k] for k in keys}
        res = AC.run(self.d, AC.from_folder(self.f, 300), c, {}, 2)
        self.assertEqual(res["measured"]["failing_form_rate"], 1.0); self.assertFalse(res["passed"])

    def test_too_few_forms_never_passes(self):
        c = self.ws()
        T.SCRIPT["model-a"] = T.SCRIPT["model-b"] = T.SCRIPT["model-c"] = lambda keys, sha: {k: truth()[k] for k in keys}
        res = AC.run(self.d, AC.from_folder(self.f, 300), c, {}, 2)
        self.assertFalse(res["passed"])

    def test_gate_follows_autocheck_only_when_the_owner_turned_it_on(self):
        c = self.ws(autocheck={"min_forms": 5})
        T.SCRIPT["model-a"] = T.SCRIPT["model-b"] = T.SCRIPT["model-c"] = lambda keys, sha: {k: truth()[k] for k in keys}
        AC.run(self.d, AC.from_folder(self.f, 300), c, {}, 2)
        self.assertFalse(AI.gate_status(self.d)["passed"])                       # off by default
        c["gate_accepts_autocheck"] = True; self.ws(autocheck={"min_forms": 5}, gate_accepts_autocheck=True)
        g = AI.gate_status(self.d)
        self.assertTrue(g["passed"]); self.assertIn("no human reference", g["basis"])
        c2 = self.cfg(autocheck={"min_forms": 5}, gate_accepts_autocheck=True); c2["readers"][1]["model"] = "model-z"     # models changed: the check is void
        json.dump({"ai_reader": c2, "sources": []}, open(os.path.join(self.d, "sources.json"), "w"))
        self.assertFalse(AI.gate_status(self.d)["passed"])

    def test_folder_sample_is_fixed_by_the_list(self):
        for n in range(6, 40):
            open(os.path.join(self.f, "f%02d.png" % n), "wb").write(T.png(n))
        a = AC.from_folder(self.f, 10); b = AC.from_folder(self.f, 10)
        self.assertEqual(a, b); self.assertEqual(len(a), 10)


if __name__ == "__main__":
    unittest.main()
