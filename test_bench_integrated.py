import os, shutil, tempfile, unittest
import bench_integrated as B


class Integrated(unittest.TestCase):
    def test_small_synthetic_election_every_planted_problem_found_nothing_false_record_verifies(self):
        out = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, out, True)
        r = B.run(out, n=120, error=0.02, unclear=0.03, seed=3)
        self.assertEqual(r["found_total"], r["planted_total"], r["planted"])
        self.assertEqual((r["false_unit_findings"], r["false_area_findings"], r["reused_photo_leaks"]), (0, 0, 0), r["false_examples"])
        self.assertEqual(r["independent_verifier"]["exit_code"], 0, r["independent_verifier"])
        self.assertGreaterEqual(r["combined_reading_accuracy"]["accuracy_when_read"], 0.999)

    def test_real_2023_collation_gap(self):
        out = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, out, True)
        r = B.real2023(out)
        self.assertEqual(r["by_party"]["APC"]["difference_total_minus_sum"], -10929)
        self.assertEqual([r["by_party"][p]["difference_total_minus_sum"] for p in ("LP", "NNPP", "PDP")], [0, 0, 0])


if __name__ == "__main__":
    unittest.main()
