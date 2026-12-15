import copy,json,unittest
from fund_trace import trace,ROOT
class TestFundTrace(unittest.TestCase):
 def setUp(self): self.d=json.loads((ROOT/'nigeria_2015_special_funds.json').read_text())
 def test_real(self):
  a=trace(self.d);self.assertEqual(a['reported_root_transfer_kobo'],4792242978200);self.assertEqual(len(a['root_cases']),5);self.assertEqual(sum(len(c['required_checks']) for c in a['root_cases']),40);self.assertIsNone(a['actual_total_spending_kobo']);self.assertIsNone(a['legally_established_unlawful_kobo'])
 def test_duplicate(self):
  self.d['observations'].append(copy.deepcopy(self.d['observations'][0]));self.assertEqual(trace(self.d)['reported_root_transfer_kobo'],4792242978200)
 def test_conflict(self):
  r=copy.deepcopy(self.d['observations'][0]);r['amount']='1';self.d['observations'].append(r);self.assertEqual(len(trace(self.d)['conflicts']),1)
 def test_duplicate_identity(self):
  r=copy.deepcopy(self.d['observations'][0]);r['id']='duplicate';self.d['observations'].append(r);self.assertEqual(len(trace(self.d)['conflicts']),1)
 def downstream(self):
  r=copy.deepcopy(self.d['observations'][0]);r.update(id='payment',kind='final_payment',sender='INEC',recipient='Example institution',amount='100',mandate='synthetic');self.d['observations'].append(r);self.d['links']=[{'from':'brown2015','to':'payment','amount':'100','source':'augf2014','locator':'synthetic test only'}]
 def test_link(self):
  self.downstream();a=trace(self.d);self.assertEqual(a['recorded_final_payment_kobo'],10000);self.assertEqual(a['reported_root_transfer_kobo'],4792242978200);self.assertEqual(next(c for c in a['root_cases'] if c['id']=='brown2015')['explicitly_linked_next_step_kobo'],10000)
 def test_overallocation(self):
  self.downstream();self.d['links'][0]['amount']='101';self.assertRaises(ValueError,trace,self.d)
 def test_wrong_fund(self):
  self.downstream();self.d['links'][0]['from']='ciss2015';self.assertRaises(ValueError,trace,self.d)
 def test_missing_link(self):
  self.downstream();self.d['links'][0]['to']='missing';self.assertRaises(ValueError,trace,self.d)
if __name__=='__main__':unittest.main()
