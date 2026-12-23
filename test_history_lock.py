import json, os, shutil, tempfile, threading, unittest
import investigator as inv
import verify_chain


class HistoryLock(unittest.TestCase):
    def test_concurrent_writers_never_fork_the_chain(self):
        out = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, out, True)
        mk = lambda i: {"id": i, "ts": "2026-12-22T00:00:%02d+00:00" % i, "kind": "k", "finding_id": None, "source_id": None, "text": "event %d" % i, "author": "system"}
        errs = []

        def writer(i):
            try:
                for _ in range(3):
                    inv.seal_history(out, [mk(j) for j in range(1, i + 1)], "sha%d" % i, "t", 0, i)
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=writer, args=(i,)) for i in range(1, 13)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(errs, [])
        text = open(os.path.join(out, "changelog.jsonl"), encoding="utf-8").read()
        r = verify_chain.check(text)
        self.assertTrue(r["ok"], r["problems"])
        ns = [json.loads(l)["n"] for l in text.splitlines() if json.loads(l)["n"] is not None]
        self.assertEqual(sorted(ns), list(range(1, 13)))              # each event once

    def test_lock_file_is_reusable(self):
        out = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, out, True)
        with inv.history_lock(out):
            pass
        with inv.history_lock(out):
            pass


if __name__ == "__main__":
    unittest.main()
