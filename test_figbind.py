import unittest
import figbind as F


class Bind(unittest.TestCase):
    def test_polling_units_are_not_votes(self):
        for q in ("APC won 12 polling units while LP won 3", "APC won 12 polling units; LP won 3",
                  "APC won 12 polling units\nwhile LP won 3",
                  "APC won 12 PUs and LP 3", "APC and LP won 12 and 3 polling units respectively",
                  "APC won 12 wards while LP won 3", "APC won 12 of the 15 polling units, LP 3"):
            self.assertEqual(F.bind(q),{},q)
        self.assertEqual(F.bind("APC got 450 votes in 12 polling units while LP got 300 votes"),{"APC":{450},"LP":{300}})
        self.assertEqual(F.bind("APC won 12 polling units while LP won 3. APC 450, LP 300"),{"APC":{450},"LP":{300}})

    def test_respectively_pairs_complete_lists_only(self):
        q = "APC and LP got 450 and 300 votes respectively"
        self.assertEqual(F.bind(q),{"APC":{450},"LP":{300}})
        self.assertFalse(F.says(q,"votes for LP",450))
        self.assertEqual(F.bind("LP, APC and PDP polled 1,450, 300 and 0 votes, respectively."),
                         {"LP":{1450},"APC":{300},"PDP":{0}})
        for bad in ("APC and LP got 450 votes respectively", "APC and LP got 450 and 300 and 5 votes respectively",
                    "APC and LP got 450 and 300", "APC and APC got 10 and 30 votes respectively"):
            self.assertEqual(F.bind(bad),{},bad)
    def test_each_number_goes_to_its_own_name(self):
        for q, want in (("APC 450, LP 300, valid votes 900", {"APC": {450}, "LP": {300}, "valid": {900}}),
                        ("450 votes for APC and 300 for NDC", {"APC": {450}, "NDC": {300}}),
                        ("A: 1,689 APC: 1,193 Rejected votes: 88", {"A": {1689}, "APC": {1193}, "rejected": {88}}),
                        ("4,706 \u2013 Number of Registered Voters 1,974 \u2013 Number of Accredited Voters", {"registered": {4706}, "accredited": {1974}})):
            self.assertEqual(F.bind(q), want, q)

    def test_a_number_printed_for_someone_else_is_not_accepted(self):
        q = "APC 450, LP 300"
        self.assertTrue(F.says(q, "votes for APC", 450)); self.assertFalse(F.says(q, "votes for APC", 300))

    def test_a_broken_number_is_not_read_as_part_of_itself(self):
        self.assertNotIn(926, F.bind("4.926 \u2013 Number of Registered Voters").get("registered", set()))


class RowsAndCounts(unittest.TestCase):
    def test_a_named_area_after_a_number_is_the_next_row_not_a_count(self):
        import figbind as FB
        for q in ("Ward A, Gboko: APC 450; LP 300; valid 900 Ward B, Gboko: APC 410", "Ward A: APC 450, LP 300 Ward B: APC 410", "Ward A: APC 3, LP 1 Ward B: APC 5"):
            self.assertFalse(FB.UNIT_COUNT.search(q), q); self.assertIn("LP", FB.bind(q))
        for q in ("APC won 12 polling units while LP won 3 polling units", "APC won 1 ward and LP won 12 of 15 wards", "APC took 12 wards"):
            self.assertTrue(FB.UNIT_COUNT.search(q), q); self.assertEqual(FB.bind(q), {})


if __name__ == "__main__":
    unittest.main()
