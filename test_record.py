import csv, io, json, os, random, shutil, subprocess, sys, tempfile, unittest, zipfile
import agents as A
import capture as CP
import merkle as M
import pulist
import record
import results
import test_agents as TA
import verify_record as VR
from test_agents import png, form


class Record(TA.Base):
    def build(self):
        self.gate()
        db = self.db(); db.executescript(results.RSCHEMA + pulist.SCHEMA)
        db.execute("INSERT INTO pu_snapshots VALUES('s1','pres2027','list','t','t','',NULL,60)")
        rnd = random.Random(9); truth = {}
        for i in range(60):
            code = "13/02/%02d/%03d" % (i // 20, i)
            reg = rnd.randint(400, 900); used = int(reg * .4); apc = int(used * .56); lp = used - apc - 10
            db.execute("INSERT INTO pu_list VALUES('s1',?,?,?,?,?,?)", (code, "Benue" if i < 40 else "Kano", "L%d" % (i // 20), "Ward %d" % (i // 20), "u", reg))
            db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
                       "VALUES('pres2027',?,1,'t','t',?,?,?,10,?,?,'',NULL,'inec','[]','ok')", (code, reg, used, used - 10, used, json.dumps({"APC": apc, "LP": lp})))
            truth[code] = (apc, lp, used, reg)
        db.execute("INSERT INTO agg_totals VALUES('pres2027','ward','Benue','L0','Ward 0',1,'t',NULL,NULL,10,NULL,NULL,?,NULL,NULL)", (json.dumps({"APC": 5}),))
        db.commit()
        for i, code in enumerate(list(truth)[:3]):
            a, b, used, reg = truth[code]
            self.cap(code, png(60 + i), form(apc=a, lp=b, pdp=0, reg=reg, acc=used, rej=10))
        self.read()
        os.makedirs(os.path.join(self.d, "public", "agents", "rla"), exist_ok=True)
        with open(os.path.join(self.d, "public", "agents", "rla", "ctc_pres2027.csv"), "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(["code", "party", "low", "high", "used"])
            for code, (a, b, used, reg) in list(truth.items())[3:]:
                w.writerow([code, "APC", a, a, used]); w.writerow([code, "LP", b, b, used])
        self.cfg["agents"] = {"audit": {"min_units": 10, "randomness": "checkpoint", "settle_hours": 0}, "coverage": {"sample_size": 12, "seed": "s"}}; self.save()
        self.changelog(); M.checkpoint(self.d, self.env)
        A.run_once(self.d, self.env)
        A.run_once(self.d, self.env)
        self.changelog(); M.checkpoint(self.d, self.env)
        out = os.path.join(self.d, "record.zip")
        env = dict(self.env)
        db = A.open_db(self.d)
        import rla
        rla.audit(self.d, db, env); record.record(self.d, db, env); db.commit(); db.close()
        self.changelog(); M.checkpoint(self.d, self.env)
        return record.export(self.d, out, {"CIVICLENS_SIGNING_KEY": self.env[M.ENV]})

    def test_record_verifies_and_every_kind_of_tampering_is_caught(self):
        r = self.build()
        self.assertTrue(r["signed"])
        p = subprocess.run([sys.executable, "-I", "-c", "import zipfile,sys,os,tempfile; t=tempfile.mkdtemp(); zipfile.ZipFile(sys.argv[1]).extractall(t); os.chdir(t); "
                            "sys.path.insert(0, os.path.join(t,'verifier')); import verify_record; sys.exit(verify_record.main([t]))", r["file"]], capture_output=True, text=True, cwd="/")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for want in ("manifest signature verifies", "hash chain intact", "checkpoints:", "audit pres2027:APC:LP", "coverage sample pres2027: redrawn", "collation bounds:", "wording: no automatic"):
            self.assertIn(want, p.stdout)
        import verify_record as VR2
        self.assertEqual(VR2.main([r["file"], "--key", "00" * 16]), 1)                     # a key nobody published is refused
        VR2.PINNED = None
        def tampered(fn):
            t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, t, True)
            zipfile.ZipFile(r["file"]).extractall(t)
            fn(t)
            return VR.check(t).problems
        def edit_reading(t):
            f = os.path.join(t, "record", "agents", "readings_pres2027.csv")
            rows = list(csv.reader(open(f, newline="")))
            v = json.loads(rows[1][2]); v["APC"] = v["APC"] + 1000; rows[1][2] = json.dumps(v, sort_keys=True)
            csv.writer(open(f, "w", newline="")).writerows(rows)
        probs = tampered(edit_reading)
        self.assertTrue(any("manifest" in x for x in probs)); self.assertTrue(any("evidence that does not match" in x or "collation" in x for x in probs), probs)
        def edit_history(t):
            f = os.path.join(t, "record", "changelog.jsonl")
            lines = open(f).read().splitlines(); j = json.loads(lines[1]); j["text"] = "changed"; lines[1] = json.dumps(j); open(f, "w").write("\n".join(lines) + "\n")
        probs = tampered(edit_history)
        self.assertTrue(any("history line 2" in x for x in probs)); self.assertTrue(any("checkpoint" in x for x in probs))
        def edit_risk(t):
            d_ = os.path.join(t, "record", "agents", "rla")
            f = [os.path.join(d_, x) for x in os.listdir(d_) if x.endswith(".json")][0]
            j = json.load(open(f)); j["measured_risk"] = 0.001; json.dump(j, open(f, "w"))
        probs = tampered(edit_risk)
        self.assertTrue(any("measured risk differ" in x for x in probs), probs)


if __name__ == "__main__":
    unittest.main()
