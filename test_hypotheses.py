import json, os, shutil, tempfile, unittest
import hypotheses as H
import unitdir as U

CSV = "Polling Unit,Ward,LGA,State\nA,W1,L1,X\nB,W1,L1,X\nC,W2,L2,Y\n"


class Fake:
    def complete(self, prompt, system=None, avoid=(), max_tokens=3000):
        assert "SELECT" in prompt and "dir_rows(" in prompt and "submissions" not in prompt
        return json.dumps([{"question": "Units per state", "sql": "SELECT state, COUNT(*) FROM dir_rows GROUP BY state"},
                           {"question": "bad write", "sql": "DELETE FROM dir_rows"},
                           {"question": "private table", "sql": "SELECT * FROM submissions"}]), "fake"


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        p = os.path.join(self.d, "a.csv"); open(p, "w").write(CSV)
        U.load(self.d, p, "a", "2026-01-01")

    def test_sandbox_refuses_writes_private_tables_and_extra_statements(self):
        for sql in ("DELETE FROM dir_rows", "SELECT * FROM submissions", "SELECT 1; SELECT 2", "ATTACH DATABASE 'x.db' AS y", "PRAGMA table_info(dir_rows)", "UPDATE dir_rows SET unit='z'"):
            with self.assertRaises(ValueError, msg=sql):
                H.execute(self.d, sql)
        cols, rows = H.execute(self.d, "SELECT state, COUNT(*) FROM dir_rows GROUP BY state ORDER BY state")
        self.assertEqual(rows, [["X", 2], ["Y", 1]])
        self.assertEqual(U.read(self.d)["snaps"][0]["rows"], 3)       # nothing was changed

    def test_proposals_sees_only_schema_runs_are_kept_and_a_changed_answer_is_recorded(self):
        r = H.propose(self.d, 3, Fake())
        self.assertEqual(r["added"], 3)
        s = H.run_all(self.d)
        self.assertEqual((s["ran"], s["failed"]), (1, 2))              # the write and the private read failed
        self.assertTrue(H.approve(self.d, 1))
        p = os.path.join(self.d, "b.csv"); open(p, "w").write(CSV + "D,W2,L2,Y\n")
        U.load(self.d, p, "b", "2026-02-01")
        s = H.run_all(self.d, only_standing=True)
        self.assertEqual(s["changed"], 1)
        q = H.read(self.d)[0]
        self.assertEqual((q["runs"], q["changes"]), (2, 1))
        html = H.page(self.d, "", "T", lambda t, ds, b, root, base, p, st, **k: b, str)["hypotheses.html"]
        self.assertIn("not a finding", html)

    def test_a_provider_failure_adds_nothing_and_does_not_crash(self):
        class Bad:
            def complete(self, *a, **k):
                raise SystemExit("reader.providers is empty")
        self.assertEqual(H.propose(self.d, 3, Bad())["added"], 0)
