import json,tempfile,unittest,sqlite3,copy,shutil
from pathlib import Path
import finance_audit as F,review_archive as A
class Finance(unittest.TestCase):
 def test_historical(self):
  r=F.historical();self.assertEqual([x['status'] for x in r['checks']],['reconciled']*3+['documentary_difference','reconciled']);self.assertEqual(r['checks'][3]['delta_kobo'],-2000000000000);self.assertIsNone(r['actual_total_spent_kobo']);self.assertIsNone(r['legally_determined_unlawful_spend_kobo']);self.assertIsNone(r['recorded_payment_kobo'])
 def dataset(self):
  return {'scope':'test','currency':'NGN','sources':{'a':{'url':'https://example.org/a','locator':'p1'},'b':{'url':'https://example.org/b','locator':'p2'}},'records':[dict(id=i,stage=s,amount=a,source='a',locator='row 1',as_of='2023-01-01',contract='c') for i,s,a in [('a','award','100.00'),('p','payment','150.00'),('r','refund','10.00'),('t','internal_transfer','1000.00')]]}
 def test_no_double_count_and_scenario(self):
  d=self.dataset();d['records'].append(dict(d['records'][1],source='b'));d['scenarios']=[dict(id='estimate',payment_id='p',quantity=2,unit_low='50',unit_high='60',benchmark_source='b',assumptions='comparable specifications, hypothetical')];r=F.audit(d);self.assertEqual(r['duplicate_copies'],1);self.assertEqual(r['recorded_net_payment_kobo'],14000);self.assertEqual(r['contract_checks'][0]['apparent_excess_kobo'],4000);self.assertEqual(r['conditional_exposure_scenarios'][0]['low_excess_kobo'],3000);self.assertEqual(r['conditional_exposure_scenarios'][0]['high_excess_kobo'],5000);self.assertIsNone(r['legally_determined_unlawful_spend_kobo'])
 def test_conflict_abstain(self):
  d=self.dataset();d['records'].append(dict(d['records'][1],amount='151',source='b'));d['checks']=[dict(id='x',left=[['p',1]],right=[['a',1]])];r=F.audit(d);self.assertEqual(len(r['conflicts']),1);self.assertIsNone(r['recorded_payment_kobo']);self.assertEqual(r['checks'][0]['status'],'undetermined')
 def test_reject_floats_negative_currency(self):
  for x in (1.2,'1.001','-1','1e3','1,000'):
   self.assertRaises(ValueError,F.money,x)
  d=self.dataset();d['currency']='USD';self.assertRaises(ValueError,F.audit,d)
 def test_determinations_do_not_overlap(self):
  d=self.dataset();a=dict(payment_id='p',status='audit_questioned',amount='50',source='a',locator='audit paragraph',reviewer='reviewer',as_of='2023-01-01');d['determinations']=[a];r=F.audit(d);self.assertEqual(r['reported_audit_questioned_kobo'],5000);self.assertIsNone(r['legally_determined_unlawful_spend_kobo']);d['determinations'].append(dict(a,status='final_unlawful_determination'));self.assertRaises(ValueError,F.audit,d)
 def test_csv_import(self):
  import finance_import as I
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'payments.csv';p.write_text('id,stage,amount,date\np,payment,123.45,2023-01-01\n');m={'scope':'test','currency':'NGN','source_id':'a','source':{'url':'https://example.org/a','locator':'p1'},'columns':{'id':'id','stage':'stage','amount':'amount','as_of':'date'}};x=I.load_csv(p,m);self.assertEqual(F.audit(x)['recorded_payment_kobo'],12345);self.assertEqual(len(x['sources']['a']['file_sha256']),64)
 def test_dashboard(self):
  import civiclens_site as S
  from test_site import make
  w=make();self.addCleanup(shutil.rmtree,w.d,True);p=Path(w.d)/'sources.json';cfg=json.loads(p.read_text());cfg['site']['historical_finance']=True;p.write_text(json.dumps(cfg));A.record(w.d,'test','discarded','PRIVATE_SENTINEL');S.build(w.d);site=Path(w.d)/'site';self.assertTrue((site/'historical-finance.html').exists());self.assertNotIn('PRIVATE_SENTINEL',(site/'data/historical-finance.json').read_text());cfg['site']['historical_finance']=False;p.write_text(json.dumps(cfg));S.build(w.d);self.assertFalse((site/'data/historical-finance.json').exists())
class Archive(unittest.TestCase):
 def test_archive_reopen_and_tamper(self):
  with tempfile.TemporaryDirectory() as d:
   i=A.record(d,'council_round','invalid',{'raw':'unparseable'});j=A.review(d,i,'human:reviewer','reopen','check again');self.assertEqual(A.get(d,i)['payload'],{'raw':'unparseable'});self.assertEqual(A.get(d,j)['target'],i);self.assertEqual(len(A.read(d)[0]),2);k=A.attach_ai_review(d,i,'p2','m2','alternative interpretation');self.assertEqual(A.get(d,k)['target'],i);self.assertEqual(A.get(d,k)['reason'],'unverified_second_opinion')
   db=A.connect(d)
   with self.assertRaises(sqlite3.DatabaseError):db.execute('DELETE FROM events')
   db.execute('DROP TRIGGER no_update');db.execute("UPDATE events SET body='{}' WHERE seq=1");db.commit();db.close()
   with self.assertRaises((A.ArchiveError,KeyError)):A.read(d)
 def test_council_preserves_invalid_and_omitted(self):
  import research_lab as R
  r=R.scan(json.loads((R.ROOT/'nigeria_2023_party_cells.json').read_text()))
  class G:
   def __init__(self):self.n=0
   def complete(self,*a,**k):self.n+=1;return 'invalid'+str(self.n),'p'+str(self.n)
  with tempfile.TemporaryDirectory() as d:
   R.council(r,G(),d);events,_=A.read(d);self.assertEqual(len(events),3);self.assertEqual(events[0]['payload']['response'],'invalid1');self.assertEqual(len(events[0]['payload']['unselected']),125)
if __name__=='__main__': unittest.main()
