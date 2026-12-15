import json
import os
import random
import shutil
import tempfile
import unittest

import civiclens_site as S
import ed25519
import merkle as M


class Ed(unittest.TestCase):
    def test_rfc8032_vector_1(self):
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(ed25519.public_key(seed).hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = ed25519.sign(seed, b"")
        self.assertEqual(sig.hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(ed25519.verify(ed25519.public_key(seed), b"", sig))
        self.assertFalse(ed25519.verify(ed25519.public_key(seed), b"x", sig))

    def test_rfc8032_vector_2(self):
        seed = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        self.assertEqual(ed25519.public_key(seed).hex(), "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        self.assertEqual(ed25519.sign(seed, bytes.fromhex("72")).hex(), "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")


class Tree(unittest.TestCase):
    def test_consistency_and_inclusion_for_many_sizes(self):
        rng = random.Random(1)
        data = [leaf for leaf in (M.leaf(bytes([rng.randrange(256)]) + str(i).encode()) for i in range(40))]
        for n in range(1, 41):
            rn = M.root(data[:n])
            for m in range(1, n + 1):
                pr = M.consistency(m, data[:n])
                self.assertTrue(M.verify_consistency(m, n, M.root(data[:m]), rn, pr), (m, n))
                if m < n:
                    self.assertFalse(M.verify_consistency(m, n, M.root(data[:m]), M.root(data[1:n + 1]) if n < 40 else b"x" * 32, pr))
            for i in range(n):
                self.assertTrue(M.verify_inclusion(i, n, data[i], M.inclusion(i, data[:n]), rn), (i, n))
        self.assertFalse(M.verify_inclusion(3, 10, data[4], M.inclusion(3, data[:10]), M.root(data[:10])))


class Files(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, "public"))
        self.env = {M.ENV: "11" * 32}

    def log(self, lines, mode="w"):
        with open(os.path.join(self.d, "public", "changelog.jsonl"), mode, encoding="utf-8") as fh:
            for x in lines:
                fh.write(json.dumps({"n": x}) + "\n")

    def test_grow_sign_and_verify(self):
        self.log(range(5))
        c1 = M.checkpoint(self.d, self.env, "2027-01-01T00:00:00Z")
        self.assertEqual(c1["size"], 5)
        self.assertIsNone(M.checkpoint(self.d, self.env))
        self.log(range(5, 12), "a")
        c2 = M.checkpoint(self.d, self.env, "2027-01-02T00:00:00Z")
        self.assertEqual(c2["prev"], c1["root"])
        v = M.verify(self.d)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["unsigned_tail_lines"], 0)

    def test_rewriting_history_is_detected(self):
        self.log(range(8))
        M.checkpoint(self.d, self.env)
        self.log([0, 1, 2, 99, 4, 5, 6, 7])
        v = M.verify(self.d)
        self.assertFalse(v["ok"])
        self.assertTrue(any("history was changed" in p for p in v["problems"]))

    def test_deleting_lines_is_detected(self):
        self.log(range(8))
        M.checkpoint(self.d, self.env)
        self.log(range(5))
        self.assertFalse(M.verify(self.d)["ok"])

    def test_forged_checkpoint_and_key_change_are_refused(self):
        self.log(range(4))
        M.checkpoint(self.d, self.env)
        cp = os.path.join(self.d, "public", "checkpoints.jsonl")
        c = json.loads(open(cp).read())
        c["size"] = 3
        open(cp, "w").write(json.dumps(c) + "\n")
        self.assertFalse(M.verify(self.d)["ok"])
        open(cp, "w").write("")
        self.log(range(6), "w")
        M.checkpoint(self.d, self.env)
        self.log(range(9), "w")
        with self.assertRaises(SystemExit):
            M.checkpoint(self.d, {M.ENV: "22" * 32})

    def test_key_must_come_from_the_environment(self):
        self.log(range(2))
        with self.assertRaises(SystemExit):
            M.checkpoint(self.d, {})

    def test_page_reports_status(self):
        self.log(range(3))
        M.checkpoint(self.d, self.env)
        html = M.page(self.d, "", "T", lambda t, ds, b, r, base, p, st, **k: b, S.E if hasattr(S, "E") else str)["checkpoints.html"]
        self.assertIn("all signatures and extensions verify", html)
        self.assertNotIn("11" * 32, html)
