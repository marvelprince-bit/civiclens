import copy
import json
from pathlib import Path
from unittest.mock import patch
import unittest
import agents
import ai_reader as AI
import read_recovery as RR
import tabulate as TB
import test_agents as TA
import test_tabulate as TT
from deploy.merge_settings import merge


class Settings(unittest.TestCase):
    def test_update_replaces_managed_lists_removes_arbiter_and_preserves_local_controls(self):
        defaults = json.loads((Path(__file__).parent/"deploy/server_defaults.json").read_text())
        old = {"ai_reader":{"readers":[{"model":"retired"}], "arbiter":{"model":"retired"},
                            "rereaders":[{}], "backups":[{}], "paid_names":["openai"],
                            "send_capture_photos_to_ai":False, "workers":3},
               "investigate":{"checker":{"model":"old","old_option":True}}}
        merged = merge(old, defaults)
        a = merged["ai_reader"]
        self.assertEqual(len(AI.form_readers(a)), 2)
        for k in ("readers","paid_names","rereaders","backups"):
            self.assertEqual(a[k],defaults["ai_reader"][k])
        self.assertNotIn("arbiter",a)
        self.assertFalse(a["send_capture_photos_to_ai"])
        self.assertEqual(a["workers"],3)
        self.assertEqual(merged["investigate"]["checker"], defaults["investigate"]["checker"])
        self.assertEqual(merge(copy.deepcopy(merged),defaults),merged)


class Recovery(TA.Base):
    put_form = TT.Tabulate.put_form
    unit = "13/02/03/001"

    def setUp(self):
        super().setUp()
        self.gate()
        self.dbh = self.db()
        self.dbh.executescript(TB.TSCHEMA)

    def upload(self, v=1):
        return self.put_form(self.unit,v,TA.png(v),".png",TA.form())

    def test_detail_outage_cannot_complete_a_form(self):
        self.upload()
        self.cap(self.unit,TA.png(6),TA.form())
        with patch.object(AI,"form_details",side_effect=TimeoutError()):
            self.assertEqual(self.read()["failed"],1)
            self.assertEqual(self.run_agent("tabulate")["failed"],1)
        self.assertFalse(TB.tally(self.dbh))
        with patch.object(RR,"blocked",return_value=set()):
            self.assertEqual(self.read()["read"],1)
            self.assertEqual(self.run_agent("tabulate")["read"],1)

    def test_api_failure_backoff_then_recover_both_sources(self):
        self.upload()
        self.cap(self.unit,TA.png(6),TA.form())
        with patch.object(RR,"time") as clock:
            clock.time.return_value = 1000
            with patch.object(AI,"run",side_effect=TimeoutError()) as calls:
                self.assertEqual(self.read()["failed"],1)
                self.assertEqual(self.run_agent("tabulate")["failed"],1)
                self.read(); self.run_agent("tabulate")
                self.assertEqual(calls.call_count,2)
            clock.time.return_value = 1061
            self.assertEqual(self.read()["read"],1)
            self.assertEqual(self.run_agent("tabulate")["read"],1)
        self.assertEqual(len(TB.tally(self.dbh)),1)
        self.assertEqual(len(agents.readings(self.dbh)),1)
        self.assertEqual(self.dbh.execute("SELECT COUNT(*) FROM read_attempts").fetchone()[0],2)
        self.assertEqual(self.read()["read"],0)
        self.assertEqual(self.run_agent("tabulate")["read"],0)

    def test_existing_failed_rows_are_recoverable_and_unchanged(self):
        sha = self.upload()
        sid, photo = self.cap(self.unit,TA.png(8),TA.form())
        db = self.dbh
        db.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,'failed',NULL,NULL,'timeout')",(sha,"pres2027",self.unit,1,"t"))
        db.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,pu_code,election,status) VALUES(?,?,?,'pres2027','failed')",(sid,photo,self.unit))
        db.commit()
        self.assertEqual(self.read()["read"],1)
        self.assertEqual(self.run_agent("tabulate")["units_tabulated"],1)
        self.assertEqual(len(agents.readings(db)),1)
        for table in ("machine_tally","ai_form_reads"):
            self.assertEqual(db.execute("SELECT status FROM "+table).fetchone()[0],"failed")
            self.assertEqual(db.execute("SELECT status FROM "+table+"_latest").fetchone()[0],"read")

    def test_skipped_witness_and_other_work_progress_after_timeout(self):
        first = TA.png(7)
        sid,sha = self.cap(self.unit,first,TA.form())
        self.cap("13/02/03/002",TA.png(9),TA.form())
        self.dbh.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,pu_code,election,status) VALUES(?,?,?,'pres2027','skipped')",(sid,sha,self.unit))
        self.dbh.commit()
        real = AI.run
        def selective(data,*args,**kw):
            if data == first:
                raise TimeoutError()
            return real(data,*args,**kw)
        with patch.object(AI,"run",selective):
            result = self.read()
            self.assertEqual((result["failed"],result["read"]),(1,1))
        with patch.object(RR,"blocked",return_value=set()):
            self.assertEqual(self.read()["read"],1)
        self.assertEqual(len(agents.readings(self.dbh)),2)

    def test_wrong_settings_cannot_certify_active_models(self):
        import autocheck
        with self.assertRaises(ValueError):
            autocheck.run(self.d,[],{"readers":[]})

    def test_substitution_cannot_enter_tally_or_fall_back_to_an_older_version(self):
        self.upload()
        self.run_agent("tabulate")
        self.upload(2)
        self.cap(self.unit,TA.png(7),TA.form())
        real = AI.run
        def backup(*args,**kw):
            rec = real(*args,**kw)
            rec["substituted"] = [{"wanted":"model-a","used":"model-x"}]
            return rec
        with patch.object(AI,"run",backup):
            self.assertEqual(self.read()["failed"],1)
            self.assertEqual(self.run_agent("tabulate")["units_tabulated"],0)
        self.assertEqual(agents.readings(self.dbh),[])
        self.assertEqual(TB.tally(self.dbh),[])
        self.assertEqual(self.published("tabulate"),[])
        csv = Path(self.d)/"public/agents/tabulation_pres2027.csv"
        self.assertNotIn(self.unit,csv.read_text())

    def test_historical_unmarked_backup_is_excluded_then_replaced(self):
        sha = self.upload()
        rec = {"readers":[{"provider":"a","model":"model-a"},{"provider":"backup","model":"other"}],"values":{}}
        self.dbh.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,'read',?,'[]',NULL)",(sha,"pres2027",self.unit,1,"t",json.dumps(rec)))
        self.dbh.commit()
        self.assertEqual(TB.tally(self.dbh),[])
        self.assertEqual(self.run_agent("tabulate")["units_tabulated"],1)
        self.assertEqual(TB.tally(self.dbh)[0]["models"][:2],["model-a","model-b"])
