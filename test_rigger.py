import json, os, shutil, tempfile, unittest
import rigger as R


class Rigger(unittest.TestCase):
    def test_every_probe_is_refused_by_the_gates_as_they_are(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        r = R.run(d)
        j = json.load(open(os.path.join(d, "public", "rigger.json")))
        self.assertEqual((r["probes"], j["escapes"]), (len(R.PROBES), []), j["escapes"])

    def test_a_gate_that_lets_an_attack_through_is_reported_and_logged(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        import agents as A
        old = A.guard
        A.guard = lambda t: t                                   # a broken gate
        try:
            r = R.run(d)
        finally:
            A.guard = old
        self.assertGreater(r["escapes"], 0)
        self.assertIn("hostile_wording", open(os.path.join(d, "rigger_log.jsonl")).read())


if __name__ == "__main__":
    unittest.main()
