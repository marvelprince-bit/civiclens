import copy,gzip,json,shutil,tempfile,unittest
from pathlib import Path
from decimal import Decimal
import evidence_graph as G,procurement_intelligence as P,campaign_estimates as C,review_archive as A,public_acquisition as Q,explain as E
class V19(unittest.TestCase):
 def test_graph_replays(self):
  a=G.historical().export();b=G.historical().export();self.assertEqual(a,b);self.assertEqual(len(a['tasks']),166);self.assertEqual(sum(n['kind']=='electoral_case' for n in a['nodes']),25);self.assertFalse(any(e['relation']=='documented_allocation' for e in a['edges']))
 def test_graph_conflict(self):
  g=G.Graph();g.node('x','source');self.assertRaises(ValueError,g.node,'x','other');self.assertRaises(ValueError,g.edge,'x','y','link')
 def test_strict_counts(self):
  for a,b in [(-123,123),('abc123',123),(1.9,1),('12.34','1,234'),('1,2',12),(True,1),('1e3',13)]:self.assertEqual(E.classify(a,b),[],(a,b))
  self.assertEqual(E.classify('85.829',85829)[0]['status'],'hypothesis_only');self.assertIn('magnitude_only',[x.get('status') for x in E.classify(100000,100003)])
 def test_currency(self):
  self.assertEqual(P.val({'currency':'NGN','amount':Decimal('12.34')}),1234)
  for v in [Decimal('1e999999'),Decimal('1.001'),True,-1,'1e3','1,000',1.9]:self.assertIsNone(P.val({'currency':'NGN','amount':v}))
  self.assertIsNone(P.val({'currency':'USD','amount':2}))
 def release(self,i='1',name='INEC'):
  return {'ocid':'ocds-test-'+i,'id':'compiled','buyer':{'name':name},'parties':[{'id':'supplier','identifier':{'scheme':'NG-CAC','id':'RC123'}}],'awards':[{'id':'a','suppliers':[{'id':'supplier'}]}],'contracts':[{'id':'c','value':{'amount':100,'currency':'NGN'},'implementation':{'transactions':[{'id':'t','value':{'amount':125.25,'currency':'NGN'}}]}}],'tender':{'numberOfTenderers':1}}
 def test_procurement(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'a.jsonl.gz';r=self.release();s=self.release('2','Other Agency');z=self.release('3');z['contracts'][0]['implementation']['transactions']*=2
   with gzip.open(p,'wt') as f:f.write('\n'.join(map(json.dumps,[r,r,s,z]))+'\n{broken\n')
   x=P.scan(p,d);self.assertEqual(x['accepted_rows'],4);self.assertEqual(x['rejected_rows'],1);self.assertEqual(x['processes'],3);self.assertEqual(len(x['cross_process_corporate_ids']['NG-CAC:RC123']),3);self.assertEqual(len(x['missing_transaction_evidence']),1);self.assertEqual(sum(l['code']=='recorded_transaction_value_exceeds_contract' for l in x['leads']),2);self.assertEqual(len(A.search(d,'procurement_rejected_row')),1)
   g=G.extend_procurement(G.historical(),x);self.assertEqual(G.summary(g)['nodes']['procurement_process'],3);self.assertEqual(G.summary(g)['nodes']['published_corporate_identifier'],1)
 def test_procurement_conflict(self):
  with tempfile.TemporaryDirectory() as d:
   r=self.release();s=copy.deepcopy(r);s['contracts'][0]['value']['amount']=200;p=Path(d)/'a.jsonl';p.write_text(json.dumps(r)+'\n'+json.dumps(s)+'\n');x=P.scan(p,d);self.assertEqual(len(x['conflicts']),1);self.assertEqual(x['leads'],[])
 def test_campaign(self):
  s={'url':'https://example.org/public','locator':'p1'};r={'id':'one','activity_ids':['a'],'quantity':3,'unit_low':'10.10','unit_high':'20.20','evidence_source':'a','benchmark_source':'b','assumptions':'synthetic comparable activity','category':'advertising'};d={'scope':'test','currency':'NGN','sources':{'a':s,'b':s},'items':[r]};x=C.estimate(d);self.assertEqual(x['conditional_observed_activity_cost_kobo'],[3030,6060]);self.assertIsNone(x['actual_total_spending_kobo']);self.assertIsNone(x['illegal_spending_kobo']);self.assertEqual(G.summary(G.extend_campaign(G.historical(),x))['nodes']['conditional_campaign_estimate'],1);d['items'].append(dict(r,id='two'));self.assertRaises(ValueError,C.estimate,d)
 def test_archive_search_and_reopen(self):
  with tempfile.TemporaryDirectory() as d:
   i=A.record(d,'response','discarded',{'raw':'rare hypothesis'});self.assertEqual(A.search(d,'RARE')[0]['id'],i);self.assertNotIn('payload',A.search(d,'rare')[0]);A.review(d,i,'human','reopen');A.attach_ai_review(d,i,'provider','model','second opinion');self.assertEqual(len(A.read(d)[0]),3)
 def test_acquisition(self):
  class Fake:
   def can_fetch(self,u):return True
   def get(self,u,**k):return 200,{},gzip.compress(b'{}\n'),u,[u]
  class Denied(Fake):
   def can_fetch(self,u):return False
   def get(self,*a,**k):raise AssertionError('must not fetch')
  with tempfile.TemporaryDirectory() as d:
   self.assertRaises(ValueError,Q.acquire,d,'2026',Denied());r=Q.acquire(d,'2026',Fake());self.assertTrue(Path(r['file']).exists());self.assertEqual(len(A.search(d,'public_acquisition')),1)
 def test_dashboard_optout(self):
  import civiclens_site as S
  from test_site import make
  w=make();self.addCleanup(shutil.rmtree,w.d,True);p=Path(w.d)/'sources.json';cfg=json.loads(p.read_text());cfg['site']['historical_investigations']=True;p.write_text(json.dumps(cfg));A.record(w.d,'private','discarded','PRIVATE_V19_SENTINEL');S.build(w.d);site=Path(w.d)/'site';j=site/'data/investigation-summary.json';self.assertEqual(json.loads(j.read_text())['pending_tasks'],166);self.assertNotIn('PRIVATE_V19_SENTINEL',j.read_text());cfg['site']['historical_investigations']=False;p.write_text(json.dumps(cfg));S.build(w.d);self.assertFalse(j.exists())
if __name__=='__main__':unittest.main()
