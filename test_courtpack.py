import json, os, shutil, subprocess, sys, tempfile, unittest
import courtpack as C
import intake as I
import merkle as M
import investigator as inv

SEED = "22" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        json.dump({"publisher": "x"}, open(os.path.join(self.d, "sources.json"), "w"))
        r, fp = I.receive(self.d, {"election": "pres2027", "pu_code": "13/02/03/005", "category": "posted_copy", "description": "form"}, [JPEG])
        self.fp = fp
        M.checkpoint(self.d, {M.ENV: SEED}, "2026-12-14T00:00:00Z")

    def test_pack_verifies_offline_and_detects_tampering(self):
        out = os.path.join(self.d, "pack")
        r = C.build(self.d, 1, out)
        self.assertFalse(r["files_included"])
        self.assertFalse(os.path.exists(os.path.join(out, "originals")))
        p = subprocess.run([sys.executable, os.path.join(out, "verify_pack.py")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("all checks passed", p.stdout)
        rec = os.path.join(out, "record.json")
        d = json.load(open(rec)); d["pu_code"] = "99/99/99/999"; json.dump(d, open(rec, "w"))
        p = subprocess.run([sys.executable, os.path.join(out, "verify_pack.py")], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAIL  file unchanged: record.json", p.stdout)

    def test_files_only_with_the_flag_and_a_record_not_yet_checkpointed_is_refused(self):
        out = os.path.join(self.d, "pack2")
        C.build(self.d, 1, out, include_files=True)
        self.assertEqual(len(os.listdir(os.path.join(out, "originals"))), 1)
        I.receive(self.d, {"election": "pres2027", "pu_code": "13/02/03/006", "category": "posted_copy"}, [JPEG + b"x"])
        with self.assertRaises(SystemExit):
            C.build(self.d, 2, os.path.join(self.d, "pack3"))
