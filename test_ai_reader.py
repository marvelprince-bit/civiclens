import base64, hashlib, http.server, io, json, os, re, shutil, tempfile, threading, unittest
from cryptography.fernet import Fernet
from PIL import Image, ImageDraw
import ai_reader as AI
import autoread as AR
import capture as CP
import investigator as inv
import merkle as M

RECEIVED = []          # (model, image sha) for every call
SCRIPT = {}            # model -> function(keys, image_sha) -> {key: value}
FORM = {}              # model -> function(image_sha) -> form-details answer


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = b["model"]
        parts = b["messages"][-1]["content"]
        txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        img = [p["image_url"]["url"] for p in parts if isinstance(p, dict) and p.get("type") == "image_url"][0]
        sha = hashlib.sha256(base64.b64decode(img.split(",", 1)[1])).hexdigest()
        RECEIVED.append((model, sha))
        if "parties_printed" in txt and "keys:" not in txt:
            out = json.dumps({"choices": [{"message": {"content": json.dumps(FORM.get(model, lambda s: {"pu_code": "", "parties_printed": [], "words": {}})(sha))}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
            return
        m = re.search(r"these \d+ keys: (.*)$", txt.strip(), re.S) or re.search(r"exactly as written:\n(.*?)\n", txt, re.S)
        keys = [k.strip() for k in m.group(1).split(", ")]
        out = json.dumps({"choices": [{"message": {"content": json.dumps(dict(FORM.get(model, lambda s: {})(sha) if "parties_printed" in txt else {}, cells=SCRIPT[model](keys, sha)))}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


def png(n):
    """A distinct picture per n (different photos of different sheets differ in framing, not only in the figures)."""
    im = Image.new("RGB", (1300, 900), "white"); d = ImageDraw.Draw(im)
    for k in range(6):
        x, y = (n * 211 + k * 397) % 1100, (n * 157 + k * 263) % 700
        d.rectangle([x, y, x + 180, y + 140], fill=(40 * k % 255, 90, 160))
    for i in range(25):
        d.text((20, 20 + 30 * i), "row %d value %d" % (i, i * 13 + n), fill="black")
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d/v1/chat/completions" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def cfg(self, arbiter=True, **extra):
        p = lambda name, model: {"name": name, "kind": "openai", "model": model, "url": self.url, "accept_images": True}
        c = {"readers": [p("a", "model-a"), p("b", "model-b")]}
        if arbiter:
            c["arbiter"] = p("c", "model-c")
        c.update(extra)
        return c

    def setUp(self):
        RECEIVED.clear(); SCRIPT.clear(); FORM.clear()
        os.environ["CIVICLENS_FAST"] = "1"

    def test_majority_rules(self):
        self.assertEqual(AI.majority(310468, 310648, 310468), 310468)
        self.assertEqual(AI.majority(310468, 310648, 310999), "310??8")
        self.assertIsNone(AI.majority(310468, 31046, 3104))
        self.assertEqual(AI.majority(310468, None, 310468), 310468)
        self.assertIsNone(AI.majority(None, None, 5))
        final, dis = AI.decide_cells({"x": 1661, "y": 5, "z": 7}, {"x": 2661, "y": "?", "z": 7}, {"x": 1661})
        self.assertEqual(final, {"x": 1661, "y": None, "z": 7}); self.assertEqual(dis, ["x"])
        self.assertIsNone(AI.decide_cells({"x": 1661}, {"x": 2661})[0]["x"])

    def test_two_blind_readers_and_a_tie_break_on_disputed_cells_only(self):
        task = {"title": "t", "rows": ["ABIA", "BENUE", "TOTAL"], "cols": ["APC"], "total": "TOTAL"}
        truth = {"ABIA|APC": "8914", "BENUE|APC": "310468", "TOTAL|APC": "319382"}
        SCRIPT["model-a"] = lambda keys, sha: {k: truth[k] for k in keys}
        SCRIPT["model-b"] = lambda keys, sha: {k: ("310648" if k == "BENUE|APC" else truth[k]) for k in keys}
        SCRIPT["model-c"] = lambda keys, sha: {k: truth[k] for k in keys}
        rec = AI.run(png(1), "image/png", task, self.cfg())
        self.assertEqual(rec["values"]["BENUE"]["APC"], 310468)
        self.assertEqual(rec["disputed"], ["BENUE|APC"])
        self.assertEqual(rec["arbiter"]["cells"], ["BENUE|APC"])
        self.assertEqual([m for m, _ in RECEIVED].count("model-c"), 1)
        self.assertEqual(rec["addup"][0]["status"], "adds up")
        SCRIPT["model-c"] = lambda keys, sha: {k: "310999" for k in keys}
        rec = AI.run(png(1), "image/png", task, self.cfg())
        self.assertEqual(rec["values"]["BENUE"]["APC"], "310??8")
        self.assertEqual(rec["addup"][0]["status"], "undetermined")
        rec = AI.run(png(1), "image/png", task, self.cfg(arbiter=False))
        self.assertIsNone(rec["values"]["BENUE"]["APC"])

    def test_a_failed_reader_is_replaced_by_a_backup_and_marked(self):
        task = {"title": "t", "rows": ["ABIA", "TOTAL"], "cols": ["APC"], "total": "TOTAL"}
        truth = {"ABIA|APC": "89", "TOTAL|APC": "89"}
        ok = lambda keys, sha: {k: truth[k] for k in keys}
        def down(keys, sha):
            raise RuntimeError("quota")
        SCRIPT["model-a"] = down; SCRIPT["model-b"] = ok; SCRIPT["model-d"] = ok
        bk = {"name": "d", "kind": "openai", "model": "model-d", "url": self.url, "accept_images": True}
        rec = AI.run(png(1), "image/png", task, self.cfg(arbiter=False, backups=[bk]))
        self.assertEqual([x["model"] for x in rec["readers"]], ["model-d", "model-b"])
        self.assertEqual(rec["substituted"][0]["wanted"], "model-a")
        self.assertEqual(rec["values"]["ABIA"]["APC"], 89)
        with self.assertRaises(Exception):
            AI.run(png(1), "image/png", task, self.cfg(arbiter=False))

    def test_a_cell_the_model_leaves_out_is_unread_not_a_failed_form(self):
        task = {"title": "t", "rows": ["ABIA", "TOTAL"], "cols": ["APC"], "total": "TOTAL"}
        SCRIPT["model-a"] = lambda keys, sha: {"ABIA|APC": "89"}
        SCRIPT["model-b"] = lambda keys, sha: {"ABIA|APC": "89", "TOTAL|APC": "89"}
        rec = AI.run(png(1), "image/png", task, self.cfg(arbiter=False))
        self.assertEqual(rec["values"]["ABIA"]["APC"], 89)
        self.assertEqual(rec["readers"][0]["values"]["TOTAL|APC"], None)

    def test_party_rows_in_another_order_never_pass_the_party_sum(self):
        parties = ["A", "B", "C"]
        vals = {"A": {"FIGURE": 5}, "B": {"FIGURE": 3}, "C": {"FIGURE": 2}, "TOTAL VALID VOTES": {"FIGURE": 10}}
        ok = AR.checks(vals, parties, {"party_order": ["A", "B", "C"]})[0]
        swapped = AR.checks(vals, parties, {"party_order": ["B", "A", "C"]})[0]
        self.assertEqual(ok["status"], "passes")
        self.assertEqual(swapped["status"], "undetermined")
        self.assertIn("different order", swapped["why"])
        self.assertEqual(AR.checks(vals, parties, {"party_order": ["A", "X", "B", "C"]})[0]["status"], "passes")

    def test_readers_must_be_different_models_and_answers_complete(self):
        c = self.cfg(); c["readers"][1]["model"] = "model-a"
        with self.assertRaises(ValueError):
            AI.run(png(1), "image/png", {"title": "t", "rows": ["X", "TOTAL"], "cols": ["V"], "total": "TOTAL"}, c)
        SCRIPT["model-a"] = lambda keys, sha: {}
        SCRIPT["model-b"] = lambda keys, sha: {k: "1" for k in keys}
        with self.assertRaises(ValueError):
            AI.run(png(1), "image/png", {"title": "t", "rows": ["X", "TOTAL"], "cols": ["V"], "total": "TOTAL"}, self.cfg())

    def test_benchmark_and_gate(self):
        rec = {"values": {"A": {"V": 10}, "B": {"V": "2?"}, "C": {"V": None}, "D": {"V": 7}}}
        r = AI.benchmark(rec, {"A": {"V": 10}, "B": {"V": 25}, "C": {"V": 3}, "D": {"V": 8}})
        self.assertEqual((r["right"], r["wrong"], r["abstained"]), (1, 1, 2))
        self.assertFalse(AI.gate(r, {})["passed"])
        big = {"values": {str(i): {"V": i} for i in range(200)}}
        self.assertTrue(AI.gate(AI.benchmark(big, {str(i): {"V": i} for i in range(200)}), {})["passed"])

    def test_vault_machine_decision(self):
        import transcribe as TR
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        w = AI.AIVault(os.path.join(d, "v.sqlite"), Fernet.generate_key(), bootstrap=True); self.addCleanup(w.close)
        adm = w.token; x = w.account("ai", "extractor"); i = w.account("in", "intake"); aud = w.account("aud", "auditor")
        w.token = i; w.document("EV-001", "test", b"%PDF-1.4 test\n%%EOF", {})
        w.token = adm; w.task("T", "EV-001", "2", "t", ["A", "TOTAL"], ["V"], "TOTAL")
        SCRIPT["model-a"] = SCRIPT["model-b"] = lambda keys, sha: {"A|V": "5", "TOTAL|V": "6"}
        rec = AI.run(png(2), "image/png", w._tstate()[1]["tasks"]["T"], self.cfg())
        w.token = x; eid = w.ai_decide("T", rec, cleared=False)
        w.token = aud; rep = w.report("T")
        self.assertEqual(rep["values"]["A"]["V"], 5); self.assertEqual(rep["addup"][0]["status"], "does not add up")
        with self.assertRaises(ValueError):
            w.token = x; w.ai_decide("T", rec, cleared=True)

    def test_election_mode_reads_only_form_photos_publishes_only_after_the_gate(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        parties = ["APC", "LP", "PDP"]
        json.dump({"publisher": "t", "capture": {"elections": {"pres2027": "x"}}, "ai_reader": dict(self.cfg(), parties=parties, send_capture_photos_to_ai=True)}, open(os.path.join(d, "sources.json"), "w"))
        env = {CP.KEY_ENV: "5a" * 32, M.ENV: "6b" * 32}
        def cap(code, n, ctx=False):
            fs = []
            for role, b in [("form", png(n))] + ([("context", png(n + 100))] if ctx else []):
                CP.stage_stream(d, io.BytesIO(b), len(b), hashlib.sha256(b).hexdigest(), 10 ** 8); fs.append({"sha256": hashlib.sha256(b).hexdigest(), "role": role})
            return CP.receive(d, {"receipt_code": code, "election": "pres2027", "pu_code": "13/02/03/%03d" % n, "how_seen": "posted", "files": fs}, env)
        form = {"APC|FIGURE": "120", "LP|FIGURE": "80", "PDP|FIGURE": "40", "REGISTERED|FIGURE": "900", "ACCREDITED|FIGURE": "300", "BALLOTS ISSUED|FIGURE": "?",
                "UNUSED|FIGURE": "?", "SPOILED|FIGURE": "?", "REJECTED|FIGURE": "10", "TOTAL VALID VOTES|FIGURE": "250", "TOTAL USED|FIGURE": "260"}
        SCRIPT["model-a"] = SCRIPT["model-b"] = SCRIPT["model-c"] = lambda keys, sha: {k: form[k] for k in keys}
        r1 = cap("a" * 24, 1, ctx=True)
        res = AR.once(d, env)
        self.assertEqual(res["read"], 1); self.assertFalse(res["cleared"]); self.assertEqual(res["published"], 0)
        sent = {s for _, s in RECEIVED}
        self.assertIn(r1["body"]["files"][0]["sha256"], sent); self.assertNotIn(r1["body"]["files"][1]["sha256"], sent)
        rows = AR.show(d, r1["body"]["submission"])
        st = {c["check"]: c["status"] for c in rows[0]["checks"]}
        self.assertEqual(st["party votes add up to total valid votes"], "fails")
        self.assertEqual(st["total valid + rejected = total used"], "passes")
        self.assertEqual(st["accredited is not more than registered"], "passes")
        self.assertEqual(AR.once(d, env)["read"], 0)
        json.dump({"passed": True, "configured_models": sorted(AI.configured_models(d) or [])}, open(os.path.join(d, "ai_gate.json"), "w"))
        cap("b" * 24, 2)
        res = AR.once(d, env)
        self.assertEqual(res["published"], 1)
        import threading as th
        CP.Sealer(d, th.Lock(), env).once()
        log = open(os.path.join(d, "public", "changelog.jsonl"), encoding="utf-8").read()
        self.assertIn("13/02/03/002", log); self.assertIn("party votes add up to total valid votes", log); self.assertIn("not a statement about cause", log)
        self.assertNotIn("13/02/03/001", log.split("form_check")[0] if "form_check" in log else "")
        self.assertEqual(log.count("form_check"), 1)
        cfg = json.load(open(os.path.join(d, "sources.json"))); cfg["ai_reader"]["send_capture_photos_to_ai"] = False
        json.dump(cfg, open(os.path.join(d, "sources.json"), "w"))
        with self.assertRaises(ValueError):
            AR.once(d, env)


class CertificateFollowsTheModels(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)

    def conf(self, readers, arbiter):
        json.dump({"publisher": "t", "sources": [], "ai_reader": {"readers": [{"name": n, "model": m} for n, m in readers], "arbiter": {"name": "arb", "model": arbiter}}}, open(os.path.join(self.d, "sources.json"), "w"))

    def certify(self, models):
        json.dump({"passed": True, "models": models}, open(os.path.join(self.d, "ai_gate.json"), "w"))

    def test_same_models_keep_the_certificate(self):
        self.conf([("a", "m1"), ("b", "m2")], "m3"); self.certify(["m1", "m2", "m3"])
        self.assertTrue(AI.gate_status(self.d)["passed"])

    def test_a_changed_added_or_removed_model_voids_it_without_editing_the_record(self):
        self.certify(["m1", "m2", "m3"])
        before = open(os.path.join(self.d, "ai_gate.json"), "rb").read()
        for readers, arb in ([("a", "m1"), ("b", "gpt-new")], "m3"), ([("a", "m1"), ("b", "m2"), ("c", "m4")], "m3"), ([("a", "m1")], "m3"), ([("a", "m1"), ("b", "m2")], "other"):
            self.conf(readers, arb)
            g = AI.gate_status(self.d)
            self.assertFalse(g["passed"], (readers, arb))
            self.assertTrue(g["voided"]); self.assertIn("Run the benchmark again", g["reason"])
        self.assertEqual(open(os.path.join(self.d, "ai_gate.json"), "rb").read(), before)       # the benchmark record itself is untouched

    def test_a_certificate_with_no_model_list_does_not_survive_a_configured_reader(self):
        self.conf([("a", "m1"), ("b", "m2")], "m3")
        json.dump({"passed": True}, open(os.path.join(self.d, "ai_gate.json"), "w"))
        self.assertFalse(AI.gate_status(self.d)["passed"])

    def test_a_real_benchmark_record_is_voided_by_a_later_model_change(self):
        self.conf([("a", "m1"), ("b", "m2")], "m3")
        res = {"cells": 152, "right": 150, "wrong": 0, "abstained": 2, "accuracy_when_decided": 1.0, "wrong_rate": 0.0, "coverage": 150 / 152}
        AI._record_gate(self.d, {"models": ["m1", "m2"]}, res, AI.gate(res, {}))      # the arbiter m3 was never called, yet it is part of the certified set
        self.assertTrue(AI.gate_status(self.d)["passed"])
        self.conf([("a", "m1"), ("b", "m2")], "m9")
        self.assertFalse(AI.gate_status(self.d)["passed"])


class FormReaders(unittest.TestCase):
    def test_paid_model_never_reads_forms_even_when_listed_as_a_reader(self):
        import ai_reader as R
        mk = lambda n, m: {"name": n, "kind": "openai", "model": m, "url": "https://x.example/v1", "key_env": "K_" + n.upper(), "accept_images": True}
        cfg = {"readers": [mk("gemini", "g1"), mk("mistral", "m1"), mk("openai", "o1")], "arbiter": mk("groq", "q1")}
        rs, arb = R.providers_from(cfg, {})
        self.assertEqual(([r.model for r in rs], arb.model), (["g1", "m1"], "q1"))
        self.assertEqual([x["model"] for x in R.form_readers(cfg)], ["g1", "m1"])
        self.assertEqual(len(R.form_readers(dict(cfg, paid_names=[]))), 3)
