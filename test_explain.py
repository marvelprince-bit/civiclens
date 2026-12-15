import json, os, tempfile, unittest
import explain as E


def kinds(a, b):
    return {x["kind"] for x in E.classify(a, b)}


class T(unittest.TestCase):
    def test_each_ordinary_pattern(self):
        self.assertEqual(kinds("8, 442", 8442), {"formatting"})
        self.assertEqual(kinds("85.829", 85829), {"formatting"})
        self.assertIn("one digit", kinds(1661, "2,661"))
        self.assertIn("thousands", E.classify(1661, 2661)[0]["detail"])
        self.assertIn("transposition", kinds(4356, 4365))
        self.assertIn("digit added", kinds(1234, 12345))
        self.assertIn("small", kinds(100000, 100003))
        self.assertIn("scale", kinds(1500, 150))
        self.assertEqual(kinds(5, 5), {"equal"})

    def test_spaced_thousands_with_a_different_digit_is_still_compared(self):
        self.assertIn("one digit", kinds(375181, "375, 183"))

    def test_gaps_with_no_simple_pattern_have_no_explanation_and_are_kept(self):
        self.assertEqual(E.classify(47347, "44,405"), [])
        self.assertEqual(E.classify(160070, "160,620"), [])

    def test_cells_file_keeps_unexplained_rows(self):
        d = {"audit": {"cells": [
            {"id": "A", "status": "different", "lga_sum": 1661, "state_raw": "2,661", "delta": -1000},
            {"id": "B", "status": "different", "lga_sum": 47347, "state_raw": "44,405", "delta": 2942},
            {"id": "C", "status": "unparsed", "lga_sum": 8442, "state_raw": "8, 442", "delta": None},
            {"id": "D", "status": "equal", "lga_sum": 5, "state_raw": "5", "delta": 0}]}}
        p = os.path.join(tempfile.mkdtemp(), "c.json"); json.dump(d, open(p, "w"))
        r = E.classify_cells(p)
        self.assertEqual([x["id"] for x in r], ["A", "B", "C"])
        self.assertTrue(r[0]["explanations"] and not r[1]["explanations"] and r[2]["explanations"])
