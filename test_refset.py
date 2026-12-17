import csv, hashlib, json, os, shutil, tempfile, unittest
import agents as A
import refset as RS
import test_agents as TA
from test_agents import png, form


class Refset(TA.Base):
    def build(self, n=60):
        folder = os.path.join(self.d, "collected"); os.makedirs(folder)
        truth = {}
        for i in range(n):
            code = "13_02_%02d_%03d" % (i // 20, i)
            open(os.path.join(folder, code + ".png"), "wb").write(png(100 + i))
            truth[code.replace("_", "/")] = form(apc=100 + i, lp=50 + i % 7, pdp=20)
        out = os.path.join(self.d, "refset")
        r = RS.select_folder(folder, out, size=n, seed="t", cfg=os.path.join(self.d, "sources.json"))
        man = json.load(open(os.path.join(out, "manifest.json")))
        for m in man["forms"]:
            self.figs[m["image_sha256"]] = truth[m["pu_code"]]
        return out, man, truth

    def fill(self, out, man, truth, who, slip=None):
        p = os.path.join(out, "transcriber_%s.csv" % who)
        rows = list(csv.reader(open(p, encoding="utf-8")))
        head = rows[0]
        code_of = {m["id"]: m["pu_code"] for m in man["forms"]}
        for r in rows[1:]:
            t = truth[code_of[r[0]]]
            for j, col in enumerate(head):
                if col in t and isinstance(t[col], int):
                    r[j] = str(t[col])
            if slip and r[0] in slip:
                r[head.index("APC")] = "1"
        csv.writer(open(p, "w", newline="", encoding="utf-8")).writerows(rows)

    def test_two_transcribers_a_third_for_disputes_then_the_gate(self):
        out, man, truth = self.build()
        self.assertEqual(len(man["forms"]), 60)
        self.assertTrue(os.path.exists(os.path.join(out, "INSTRUCTIONS.md")))
        self.fill(out, man, truth, "A", slip={"F0001", "F0002"})                    # transcriber A slips on two cells
        self.fill(out, man, truth, "B")
        st = RS.reconcile(out)
        self.assertEqual(st["unsettled"], 2); self.assertTrue(os.path.exists(os.path.join(out, "transcriber_C.csv")))
        c = os.path.join(out, "transcriber_C.csv")
        rows = list(csv.reader(open(c))); head = rows[0]
        code_of = {m["id"]: m["pu_code"] for m in man["forms"]}
        for r in rows[1:]:
            r[head.index("APC")] = str(truth[code_of[r[0]]]["APC"])
        csv.writer(open(c, "w", newline="")).writerows(rows)
        st = RS.reconcile(out)
        self.assertEqual(st["unsettled"], 0)
        res = RS.benchmark(out, os.path.join(self.d, "sources.json"), workspace=self.d, workers=4, env=self.env)
        self.assertTrue(res["gate"]["passed"], res["gate"])
        self.assertTrue(A.gate_ok(self.d))                                             # the gate file is read by every agent

    def test_a_reader_that_cannot_read_fails_the_gate(self):
        out, man, truth = self.build()
        self.fill(out, man, truth, "A"); self.fill(out, man, truth, "B"); RS.reconcile(out)
        for m in ("model-a", "model-b", "model-c"):
            TA.IMG[m] = lambda keys, sha: {k: "?" for k in keys}
        res = RS.benchmark(out, os.path.join(self.d, "sources.json"), workspace=self.d, workers=4, env=self.env)
        self.assertFalse(res["gate"]["passed"]); self.assertFalse(A.gate_ok(self.d))


if __name__ == "__main__":
    unittest.main()


class GateFile(unittest.TestCase):
    def test_a_passed_benchmark_is_read_as_passed(self):
        import ai_reader as AI
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        json.dump({"publisher": "t"}, open(os.path.join(d, "sources.json"), "w"))
        res = {"cells": 152, "right": 150, "wrong": 0, "abstained": 2, "accuracy_when_decided": 1.0, "wrong_rate": 0.0, "coverage": 150 / 152}
        AI._record_gate(d, {"models": ["m"]}, res, AI.gate(res, {}))
        self.assertTrue(AI.gate_status(d)["passed"])
