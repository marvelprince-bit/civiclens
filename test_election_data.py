import csv
import io
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile

import election_data as E


def w(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def build(root):
    w(root, "05_Ready_to_Import/2011_NBS_state_election_baseline.csv",
      "year,office,state,registered,valid,rejected,reported_total,reported_turnout_pct,a,b,source_file,pdf_page,provenance\n"
      "2011,president,ABIA,1000,600,50,650,65.0,0,0,x.pdf,8,p\n"
      "2011,president,KANO,2000,1000,100,1111,55.0,0,0,x.pdf,8,p\n")      # Kano: valid plus rejected is 1100, printed total 1111
    maps = ("Region Name,Winning Party,People's Democratic Party,All Progressives Congress,New Nigeria People's Party,Labour Party,Other Parties\n"
            "Abia,Labour Party,10,20,30,40,5\nKano,x,100,200,300,400,50\nFederal Capital Territory (FCT),x,1,2,3,4,5\n")
    for y in (2015, 2019, 2023):
        w(root, "03_Secondary_Datasets/Stears/nigeria-map-%d.csv" % y, maps)
    w(root, "03_Secondary_Datasets/Electoral_Geography/2015_table_1.csv", "State,Total,Buhari,,Jonathan,\nAbia,105,20,19%,10,9%\n")
    w(root, "03_Secondary_Datasets/Electoral_Geography/2011_table_1.csv", ",Jonathan (PDP),Buhari (CPC)\n1. Abuja,63.66%,33.05%\n")
    w(root, "03_Secondary_Datasets/Historical_presidential_national_1979_2019.csv", 'year,candidate,rank,vote,percentage,party,image\n2019,A B,1,"1,000",50,APC,u\n')
    w(root, "03_Secondary_Datasets/Stears/nigeria-voter-metrics.csv", "Year,r,s,c,s2,p\n2019,5000,x,100,x,2\n")
    w(root, "04_2023_Polling_Unit_Research/CCIJ/LGALevelResult.csv", "State,S/N,LGA,APC,LP,PDP,NNPP\nAbia,1,ABA NORTH,100,50,30,5\nAbia,2,ABA SOUTH,10,10,10,10\n")
    head = "State,LGA,Ward,PU-Code,PU-Name,Accredited_Voters,Registered_Voters,Results_Found,Transcription_Count,Result_Sheet_Stamped,Result_Sheet_Corrected,Result_Sheet_Invalid,Result_Sheet_Unclear,Result_Sheet_Unsigned,APC,LP,PDP,NNPP,Results_File\n"
    ok = (head + "ABIA,ABA NORTH,EZIAMA,01-01-01-001,SCHOOL I,100,500,TRUE,0,TRUE,FALSE,FALSE,FALSE,FALSE,60,20,10,5,u\n"
                 "ABIA,ABA NORTH,EZIAMA,01-01-01-002,SCHOOL II,50,500,TRUE,0,TRUE,FALSE,FALSE,FALSE,FALSE,40,40,10,5,u\n"      # 95 votes, 50 accredited
                 "ABIA,ABA NORTH,EZIAMA,01-01-01-004,SCHOOL IV,80,500,TRUE,0,TRUE,FALSE,FALSE,FALSE,FALSE,30,20,20,5,u\n")
    nf = head + "ABIA,ABA NORTH,EZIAMA,01-01-01-003,SCHOOL III,0,0,0,0,1,0,1,1,0,0,0,0,0,\n"
    ann = 'STATE,APC,PDP,LP,NNPP\nABIA,"1,000","10 ,0",85.829,"5"\n'
    zp = io.BytesIO()
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("data-ng-election-2023-main/2023_data/ABIA_crosschecked.csv", ok)
        z.writestr("data-ng-election-2023-main/2023_data/ABIA_notfound.csv", nf)
        z.writestr("data-ng-election-2023-main/presidential-elections-results-inec-announced.csv", ann)
    os.makedirs(os.path.join(root, "04_2023_Polling_Unit_Research"), exist_ok=True)
    open(os.path.join(root, "04_2023_Polling_Unit_Research/data-ng-election-2023.zip"), "wb").write(zp.getvalue())
    w(root, "04_2023_Polling_Unit_Research/CCIJ/AllPollingUnitsInfo.csv",
      "polling_unit_code,status,state_code,lga_code,ward_code,pu_code,lat,lng,state_name,lga_name,ward_name,unit_name,Document Name,id,URL\n"
      "01/01/01/003,exist and not blur,1,1,1,3,5.1,7.3,ABIA,ABA NORTH,EZIAMA,SCHOOL III,d,1,u\n"
      "01/01/01/001,exist and not blur,1,1,1,1,5.1,7.3,ABIA,ABA NORTH,EZIAMA,SCHOOL I,d,2,u\n")
    w(root, "03_Secondary_Datasets/Geography/Historical_polling_unit_directory.csv",
      "name,ward_name,local_government_name,state_name,location.latitude,location.longitude\nA,EZIAMA,ABA NORTH,ABIA,5.1,7.3\nB,EZIAMA,ABA NORTH,ABIA,43.4,-80.5\nC,EZIAMA,ABA NORTH,ABIA,5.1,7.3\n")
    w(root, "file_inventory.csv", "path,bytes,sha256,type,pages,container_check\n02_Observer_Reports/x.pdf,10,%s,pdf,1,ok\n" % ("ab" * 32))


class Basics(unittest.TestCase):
    def test_names(self):
        self.assertEqual(E.canon_state("Federal Capital Territory (FCT)"), "FCT")
        self.assertEqual(E.canon_state("1. Abuja"), "FCT")
        self.assertEqual(E.canon_state("Nassarawa"), "NASARAWA")
        self.assertEqual(E.canon_state("akwa-ibom"), "AKWA IBOM")
        self.assertEqual(E.canon_pu("01/01/01/001"), "01-01-01-001")
        self.assertEqual(E.canon_name("Aba North LGA"), "ABA NORTH")

    def test_numbers(self):
        self.assertEqual(E.to_int("1,234"), (1234, "as_printed"))
        self.assertEqual(E.to_int("8, 442"), (8442, "repaired"))
        self.assertEqual(E.to_int("85.829"), (85829, "repaired"))
        self.assertEqual(E.to_int(""), (None, "missing"))
        self.assertEqual(E.to_int("abc"), (None, "unreadable"))


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.d = tempfile.mkdtemp(), tempfile.mkdtemp()
        build(cls.root)
        cls.ing = E.ingest(cls.d, cls.root)
        cls.out = E.analyse(cls.d, publish_findings=False)
        cls.db = E.open_db(cls.d)

    def cases(self, kind, **where):
        q = "SELECT * FROM ed_cases WHERE kind=?" + "".join(" AND %s=?" % k for k in where)
        return self.db.execute(q, (kind,) + tuple(where.values())).fetchall()

    def test_ingest_counts_and_keys(self):
        self.assertEqual(self.ing["polling_units"], 4)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ed_pu_doc").fetchone()[0], 2)
        fct = self.db.execute("SELECT value FROM ed_obs WHERE source_id='stears2023' AND state='FCT' AND party='PDP'").fetchone()
        self.assertEqual(fct[0], 1)                      # the FCT row is read, not dropped
        self.assertEqual(self.db.execute("SELECT quality FROM ed_obs WHERE source_id='nigeria2_announced' AND party='LP'").fetchone()[0], "announced_repaired")
        self.assertEqual(self.db.execute("SELECT category FROM ed_sources WHERE source_id='stears2023'").fetchone()[0], "secondary_grouped")

    def test_repeat_ingest_changes_nothing(self):
        before = self.db.execute("SELECT COUNT(*) FROM ed_obs").fetchone()[0], self.db.execute("SELECT COUNT(*) FROM ed_pu").fetchone()[0]
        E.ingest(self.d, self.root)
        self.assertEqual((self.db.execute("SELECT COUNT(*) FROM ed_obs").fetchone()[0], self.db.execute("SELECT COUNT(*) FROM ed_pu").fetchone()[0]), before)

    def test_tables_are_write_once(self):
        with self.assertRaises(sqlite3.DatabaseError):
            self.db.execute("UPDATE ed_obs SET value=0")
        with self.assertRaises(sqlite3.DatabaseError):
            self.db.execute("DELETE FROM ed_cases")

    def test_arithmetic_total_from_the_2011_table(self):
        c = self.cases("arithmetic", state="KANO", etype="president", metric="total_cast")
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["value_a"], c[0]["value_b"], c[0]["year"], c[0]["country"]), (1100, 1111, 2011, "NG"))
        self.assertEqual(self.cases("arithmetic", state="ABIA", year=2011), [])

    def test_polling_unit_votes_above_accredited(self):
        c = self.cases("arithmetic", pu_code="01-01-01-002")
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["value_a"], c[0]["value_b"], c[0]["level"], c[0]["lga"]), (95, 50, "pu", "ABA NORTH"))
        self.assertEqual(self.cases("arithmetic", pu_code="01-01-01-001"), [])        # 95 of 100 accredited is fine

    def test_level_totals_polling_units_against_lga(self):
        c = self.cases("level_totals", level="lga", party="APC")
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["value_a"], c[0]["value_b"]), (130, 100))                # 60+40+30 added up, above the LGA's 100

    def test_pdp_also_exceeds(self):
        self.assertEqual(len(self.cases("level_totals", level="lga", party="PDP")), 1)      # 10+10+20 = 40 against 30

    def test_dataset_vs_announced_uses_repaired_figures(self):
        a = self.cases("dataset_vs_announced", metric="party_votes", state="ABIA", party="LP")
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["value_a"], a[0]["value_b"]), (40, 85829))              # 85.829 read as 85,829 and said so
        self.assertEqual(self.cases("dataset_vs_announced", metric="party_votes", state="ABIA", party="PDP"), [])      # "10 ,0" is unreadable, so it is never read as a number

    def test_polling_unit_counts_against_the_directory(self):
        c = self.cases("dataset_vs_announced", metric="polling_units", state="ABIA")
        self.assertEqual(len(c), 2)                                                     # 4 and 2 against the directory's 3

    def test_index_contradiction_for_unambiguous_codes(self):
        c = self.cases("sheets", pu_code="01-01-01-003")
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["source_a"], c[0]["source_b"], c[0]["value_a"], c[0]["value_b"]), ("nigeria2", "ccij_docs", 0, 1))
        self.assertEqual(self.cases("sheets", pu_code="01-01-01-001"), [])

    def test_everything_open_was_re_derived(self):
        self.assertEqual(self.out["verify"]["failed"], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ed_cases").fetchone()[0], self.out["verify"]["verified"])
        for c in self.db.execute("SELECT id FROM ed_cases"):
            self.assertEqual(E.status_of(self.db, c[0]), "verified")

    def test_a_changed_row_fails_verification(self):
        d2 = tempfile.mkdtemp()
        E.ingest(d2, self.root)
        E.analyse(d2, publish_findings=False)
        db = E.open_db(d2)
        cid = db.execute("SELECT id FROM ed_cases WHERE kind='arithmetic' AND pu_code='01-01-01-002'").fetchone()[0]
        db.execute("DROP TRIGGER ed_cases_no_update")
        db.execute("UPDATE ed_cases SET value_a=1 WHERE id=?", (cid,))
        c = dict(db.execute("SELECT * FROM ed_cases WHERE id=?", (cid,)).fetchone())
        self.assertFalse(E.recompute(db, c)[0])

    def test_public_files_and_wording(self):
        p = os.path.join(self.d, "public", "structured_cases.json")
        j = json.load(open(p))
        self.assertIn("not a statement about cause", j["note"])
        self.assertTrue(all(c["country"] == "NG" and "status" in c for c in j["cases"]))
        txt = open(p).read().lower()
        for bad in ("fraud", "rigged", "winner", "stolen"):
            self.assertNotIn(bad, txt)
        s = json.load(open(os.path.join(self.d, "public", "election_data_summary.json")))
        self.assertGreater(s["polling_unit_records"], 0)

    def test_publish_goes_through_the_guard_and_ends_with_the_note(self):
        d = tempfile.mkdtemp()
        E.ingest(d, self.root)
        out = E.analyse(d, publish_findings=True)
        self.assertGreater(out["publish"]["published"], 0)
        import investigate as iv
        db = iv.open_db(d)
        rows = db.execute("SELECT text FROM agent_published WHERE kind='structured_difference'").fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertTrue(r[0].rstrip().endswith("not a statement about cause."), r[0])
        self.assertTrue(any("Either figure may hold a transcription error" in r[0] or "may be transcription errors" in r[0] for r in rows))

    def test_second_analysis_pass_opens_nothing_new(self):
        again = E.analyse(self.d, publish_findings=False)
        for kind in ("dataset_vs_announced", "level_totals", "arithmetic", "turnout_change", "sheets"):
            for k, v in again[kind].items():
                if isinstance(v, int) and k not in ("unmatched_lgas", "compared_lgas", "pu_ignored_zero_rows", "ambiguous_codes_skipped"):
                    self.assertEqual(v, 0, (kind, k))

    def test_no_data_no_crash(self):
        self.assertEqual(list(E.analyse(tempfile.mkdtemp()).keys()), ["skipped"])


if __name__ == "__main__":
    unittest.main()
