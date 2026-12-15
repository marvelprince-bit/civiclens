import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from cryptography.fernet import Fernet
import investigator as inv
import merkle as M
import transcribe as TR
import vaultlink as VL

PDF = b"%PDF-1.4\n% synthetic certified copy\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
SEED = "33" * 32


def sheet(rows, vals):
    return "row,APC,LP\n" + "".join("%s,%s,%s\n" % (r, *vals[r]) for r in rows)


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = Path(self.tmp) / "private" / "vault.sqlite"
        self.key = Fernet.generate_key()
        self.w = TR.Vault(self.vault, self.key, bootstrap=True); self.addCleanup(self.w.close)
        self.tok = {"admin": self.w.token}
        for n, r in [("in", "intake"), ("ra", "reviewer"), ("rb", "reviewer"), ("adj", "adjudicator"), ("aud", "auditor")]:
            self.tok[n] = self.w.account(n, r)
        self.rows = ["ABIA", "BENUE", "TOTAL"]

    def as_(self, n):
        self.w.token = self.tok[n]; return self.w

    def setup_task(self):
        r = self.as_("in").document("EV-001", "FOI reply, certified true copy", PDF, {"certified": "INEC HQ, 06 MAR 2024"})
        self.as_("adj").task("T1", "EV-001", "2", "EC8D(A) test", self.rows, ["APC", "LP"], "TOTAL", "read exactly")
        return r

    def test_document_is_encrypted_and_inventory_verifies(self):
        r = self.setup_task()
        self.assertEqual(r["sha256"], TR.sha(PDF))
        self.assertNotIn(b"synthetic certified copy", self.vault.read_bytes())
        self.assertEqual(self.as_("ra").document_bytes("EV-001"), PDF)
        self.assertTrue(self.as_("aud").verify()["valid"])
        import evidence_workflow as EW
        b = EW.Workflow(self.vault, self.key, self.tok["aud"]); self.addCleanup(b.close)
        self.assertTrue(b.verify()["valid"])
        with self.assertRaises(ValueError):
            self.as_("in").document("EV-001", "FOI reply, certified true copy", PDF + b" ", {})

    def test_blind_two_reader_flow_compare_decide_and_addup(self):
        self.setup_task()
        tpl = self.as_("ra").template("T1")
        self.assertTrue(tpl.startswith("row,APC,LP\nABIA,,\n"))
        self.as_("ra").read("T1", sheet(self.rows, {"ABIA": (8914, 10), "BENUE": (310468, 20), "TOTAL": (319382, "?")}))
        self.assertNotIn("readings", self.as_("ra").desk("T1"))
        with self.assertRaises(ValueError):
            self.as_("ra").read("T1", sheet(self.rows, {"ABIA": (1, 1), "BENUE": (1, 1), "TOTAL": (2, 2)}))
        with self.assertRaises(ValueError):
            self.as_("rb").read("T1", "row,APC\nABIA,1\n")
        self.as_("rb").read("T1", sheet(self.rows, {"ABIA": (8914, 10), "BENUE": (310648, 20), "TOTAL": (319382, 30)}))
        self.assertIn("readings", self.as_("ra").desk("T1"))
        c = self.as_("adj").compare("T1")
        self.assertEqual(c["agreed"], 5)
        self.assertEqual({d["cell"] for d in c["disagreed"]}, {"BENUE|APC"})
        self.assertEqual([d["cell"] for d in c["not_fully_read"]], ["TOTAL|LP"])
        self.assertEqual({x["column"]: x["status"] for x in c["addup_on_agreed_cells"]}, {"APC": "undetermined", "LP": "undetermined"})
        with self.assertRaises(ValueError):
            self.as_("adj").decide("T1", {"BENUE|APC": 310468, "TOTAL|LP": 30}, "settles a cell that was not in dispute")
        d = self.as_("adj").decide("T1", {"BENUE|APC": 310468}, "Benue read on the form as 310,468")
        st = {x["column"]: x for x in d["addup"]}
        self.assertEqual(st["APC"]["status"], "adds up"); self.assertEqual(st["LP"]["status"], "undetermined")
        with self.assertRaises(ValueError):
            self.as_("adj").decide("T1", {"BENUE|APC": 310648}, "again")
        self.as_("aud").tchallenge("T1", "second look requested")
        d2 = self.as_("adj").decide("T1", {"BENUE|APC": 310648}, "after challenge")
        self.assertEqual({x["column"]: x for x in d2["addup"]}["APC"]["gap"], 180)
        self.assertEqual(self.as_("aud").report("T1")["values"]["BENUE"]["APC"], 310648)

    def test_digit_level_agreement(self):
        self.assertEqual(TR.merge(310468, "31?468"), ("31?468", False))
        self.assertEqual(TR.merge(310468, 310648), (None, True))
        self.assertEqual(TR.merge(310468, None), (None, False))
        self.assertEqual(TR.merge("3?0468", "31?468"), ("3??468", False))
        self.assertEqual(TR.merge(31046, 310468), (None, True))

    def test_reader_cannot_adjudicate(self):
        self.setup_task()
        self.w.account  # noqa
        self.as_("ra").read("T1", sheet(self.rows, {"ABIA": (1, 1), "BENUE": (1, 1), "TOTAL": (2, 2)}))
        self.as_("rb").read("T1", sheet(self.rows, {"ABIA": (1, 1), "BENUE": (1, 1), "TOTAL": (2, 2)}))
        with self.assertRaises(ValueError):
            self.as_("ra").decide("T1", {}, "x")

    def test_anchor_pack_verify_offline_and_detect_tampering(self):
        self.setup_task()
        self.as_("ra").read("T1", sheet(self.rows, {"ABIA": (8914, 10), "BENUE": (310468, 20), "TOTAL": (319382, 30)}))
        self.as_("rb").read("T1", sheet(self.rows, {"ABIA": (8914, 10), "BENUE": (310468, 20), "TOTAL": (319382, 30)}))
        self.as_("adj").decide("T1", {}, "readers agreed on every cell")
        ws = os.path.join(self.tmp, "ws"); os.makedirs(ws)
        json.dump({"publisher": "test"}, open(os.path.join(ws, "sources.json"), "w"))
        env = {"CIVICLENS_PILOT_KEY": self.key.decode(), "CIVICLENS_PILOT_TOKEN": self.tok["aud"], M.ENV: SEED}
        with self.assertRaises(ValueError):
            VL.pack(ws, self.vault, "T1", os.path.join(self.tmp, "p0"), env=env)
        a = VL.anchor(ws, self.vault, env=env, checkpoint=True)
        self.assertGreater(a["events"], 5)
        self.as_("ra").document_bytes("EV-001")
        out = os.path.join(self.tmp, "pack")
        r = VL.pack(ws, self.vault, "T1", out, include_files=True, env=env)
        self.assertEqual(r["events"], 5)
        ev = json.load(open(os.path.join(out, "events.json")))
        self.assertEqual(sorted(e["kind"] for e in ev), ["document", "tdecision", "treading", "treading", "ttask"])
        log = open(os.path.join(ws, "public", "changelog.jsonl"), encoding="utf-8").read()
        self.assertNotIn("FOI reply", log); self.assertNotIn("310468", log)
        p = subprocess.run([sys.executable, os.path.join(out, "verify_vault_pack.py")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("all checks passed", p.stdout)
        vp = os.path.join(out, "vault_proof.json")
        d = json.load(open(vp)); d["events"][0]["event"]["data"]["note"] = "changed"
        json.dump(d, open(vp, "w"))
        m = os.path.join(out, "manifest.json"); mm = json.load(open(m))
        import hashlib
        mm["files"]["vault_proof.json"] = hashlib.sha256(open(vp, "rb").read()).hexdigest(); json.dump(mm, open(m, "w"))
        p = subprocess.run([sys.executable, os.path.join(out, "verify_vault_pack.py")], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAIL  event", p.stdout)
