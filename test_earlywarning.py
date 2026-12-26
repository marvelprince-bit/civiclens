import json, os, unittest
import earlywarning as E
import test_reported_totals as TR

PAGE = "The Federal Government has approved the release of N45 billion for a cash transfer to households. The weather was fine."
PAGE2 = "Minister said the project cost ₦2,500,000 only. Contract awarded for ₦1.2 trillion road works."


class Warn(TR.Base):
    def setUp(self):
        super().setUp(); self.cn = E.open_db(self.d)
        self.cn.execute("INSERT OR IGNORE INTO sources(id,title,url) VALUES('g1','t','https://budgetoffice.gov.ng/a')")
        self.cn.execute("INSERT OR IGNORE INTO sources(id,title,url) VALUES('n1','t','https://www.punchng.com/b')")

    def page(self, sid, text, day):
        sha = self.store(text)
        self.cn.execute("INSERT INTO versions VALUES(?,?,'.txt',1,?)", (sid, sha, day + "T00:00:00Z")); self.cn.commit()

    def test_amounts_and_categories_are_read_by_fixed_rules(self):
        it = E.items_in(PAGE + " " + PAGE2)
        self.assertEqual(sorted(round(a) for a, c, s in it), [2500000, 45000000000, 1200000000000])
        self.assertTrue(any(c == "cash transfer or palliative" for a, c, s in it))

    def test_only_government_pages_are_read_each_once_and_the_note_is_neutral(self):
        self.page("g1", "Published: 5 January 2027. " + PAGE, "2027-01-06"); self.page("n1", PAGE2, "2027-01-05")
        json.dump({"publisher": "t", "sources": [], "earlywarning": {"election_dates": {"pres2027": "2027-01-16"}}}, open(self.d + "/sources.json", "w"))
        r = E.run(self.d, db=self.cn); self.assertEqual((r["pages"], r["items"]), (1, 1))
        self.assertEqual(E.run(self.d, db=self.cn)["pages"], 0)
        j = json.load(open(os.path.join(self.d, "public", "early_warning.json")))
        e = j["by_election"]["pres2027"]
        self.assertEqual((e["items_in_window"], e["largest"][0]["days_before_election"]), (1, 11))
        self.assertIn("not a statement about cause", e["largest"][0]["note"])
        self.assertNotIn("fraud", json.dumps(j).lower())

    def test_an_old_page_seen_late_is_not_counted_as_announced_now(self):
        self.page("g1", "Published: 3 March 2019. " + PAGE, "2027-01-05")
        self.page("g1", PAGE + " No date is written here.", "2027-01-06")
        json.dump({"publisher": "t", "sources": [], "earlywarning": {"election_dates": {"pres2027": "2027-01-16"}}}, open(self.d + "/sources.json", "w"))
        E.run(self.d, db=self.cn)
        e = json.load(open(os.path.join(self.d, "public", "early_warning.json")))["by_election"]["pres2027"]
        self.assertEqual((e["items_in_window"], e["undated_items_first_seen_in_window"]), (0, 1))
        self.assertIn("First seen by CivicLens", e["undated"][0]["note"])

    def test_a_week_is_a_spike_only_when_it_is_several_times_the_recent_median(self):
        wk = {"2027-W01": {"items": 2, "naira": 1}, "2027-W02": {"items": 3, "naira": 1}, "2027-W03": {"items": 2, "naira": 1}, "2027-W04": {"items": 12, "naira": 9}, "2027-W05": {"items": 4, "naira": 1}}
        s = E.spikes(wk)
        self.assertEqual([x["week"] for x in s], ["2027-W04"])


if __name__ == "__main__":
    unittest.main()
