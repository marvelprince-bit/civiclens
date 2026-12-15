import copy,json,tempfile,shutil,unittest
from pathlib import Path
import research_workflow as W
import research_lab as R
import research_dashboard as D
class V17(unittest.TestCase):
    def setUp(self): self.r=W.build()
    def test_replay_and_coverage(self):
        self.assertTrue(W.verify(self.r)); self.assertEqual(len(self.r['cases']),25);self.assertEqual(self.r['task_counts'],{'pending_primary_evidence':125});self.assertEqual(len({c['case_id'] for c in self.r['cases']}),25)
        self.assertTrue(all(len(c['required_tasks'])==5 and c['status']=='open' for c in self.r['cases']))
    def test_tamper_and_rehash(self):
        x=copy.deepcopy(self.r);x['cases'].pop();x.pop('sha256');x['sha256']=R.digest(x);self.assertFalse(W.verify(x));self.assertRaises(ValueError,W.public_summary,x)
    def test_cross_certificate_mismatch(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)/'research';shutil.copytree(R.ROOT,root);p=root/'nigeria_2023_party_cells.json';x=json.loads(p.read_text());x['rows'][0][1][0]+=1;p.write_text(json.dumps(x));(root/'v16_cell_audit.json').write_text(json.dumps({'audit':R.scan(x)}));self.assertRaises(ValueError,W.build,root)
    def test_ai_cannot_close_or_drop(self):
        c=self.r['cases'][0]['case_id'];roles=[{'role':n,'provider':n,'status':'proposed','plans':[{'id':c,'task':R.TASKS[0]}]} for n in ('discovery','counterargument','replication')];p={'report_digest':self.r['audit_digest'],'roles':roles};q=W.prioritize(self.r,p);self.assertEqual(len(q),125);self.assertEqual(q[0]['proposal_count'],3);self.assertTrue(all(x['status']=='pending_primary_evidence' for x in q));p['roles'][0]['plans'][0]['task']='publish';self.assertRaises(ValueError,W.prioritize,self.r,p)
    def test_stale_and_duplicate_proposals(self):
        p={'report_digest':'stale','roles':[]};self.assertRaises(ValueError,W.prioritize,self.r,p)
        p={'report_digest':self.r['audit_digest'],'roles':[{'role':n,'provider':'same','status':'proposed','plans':[]} for n in ('discovery','counterargument','replication')]};self.assertRaises(ValueError,W.prioritize,self.r,p)
    def test_public_summary_no_private_case_data(self):
        x=W.public_summary(self.r);self.assertEqual(x['open_cases'],25);self.assertEqual(x['pending_checks'],125);self.assertNotIn('cases',x);self.assertNotIn('provider',json.dumps(x));self.assertNotIn('state_raw',json.dumps(x))
    def test_dashboard_optout(self):
        import civiclens_site as S
        from test_site import make
        w=make();self.addCleanup(shutil.rmtree,w.d,True);p=Path(w.d)/'sources.json';cfg=json.loads(p.read_text());cfg['site']['historical_research']=True;p.write_text(json.dumps(cfg));S.build(w.d);site=Path(w.d)/'site';self.assertIn('Field-level verification',(site/'historical-research.html').read_text());self.assertEqual(json.loads((site/'data/historical-research-workflow.json').read_text())['open_cases'],25);cfg['site']['historical_research']=False;p.write_text(json.dumps(cfg));S.build(w.d);self.assertFalse((site/'data/historical-research-workflow.json').exists())
    def test_text_cap(self):
        from test_gateway import Gateway
        import providers
        w=Gateway();w.setUp();self.addCleanup(w.doCleanups);g=w.mk([('a','openai',[200])]);p=g.providers[0];p.token_cap=12;g.complete('test',max_tokens=100);self.assertEqual(p.used,12);self.assertEqual(w.srvs[0][0][1]['max_tokens'],12);self.assertRaises(RuntimeError,g.complete,'test');self.assertEqual(len(w.srvs[0]),1)
if __name__=='__main__':unittest.main()
