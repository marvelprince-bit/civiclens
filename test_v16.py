import unittest,json,copy
from pathlib import Path
import research_lab as R
class ResearchLab(unittest.TestCase):
    def setUp(self): self.data=json.loads((R.ROOT/'nigeria_2023_party_cells.json').read_text());self.report=R.scan(self.data)
    def test_real_cells(self):
        self.assertEqual(self.report['counts'],{'equal':123,'different':19,'unparsed':6});self.assertEqual(len(self.report['cells']),148);self.assertEqual({x['state'] for x in self.report['states'] if x['offsetting_differences']},{'AKWAIBOM','EBONYI'})
    def test_cancelled_deltas(self):
        d=copy.deepcopy(self.data);d['rows']=[['TEST',[10,20,30,40],['12','18','30','40']]];r=R.scan(d);self.assertEqual(r['states'][0]['subtotal_delta'],0);self.assertEqual(r['states'][0]['field_differences'],2)
    def test_partial(self):
        d=copy.deepcopy(self.data);d['rows']=[['TEST',[10,20,30,40],['1.0','18','30','40']]];r=R.scan(d);self.assertIsNone(r['states'][0]['subtotal_delta']);self.assertEqual(r['states'][0]['field_differences'],1)
    def test_bad_counts(self):
        for x in ('-1','12.0','1e3','1, 000','1,00','١٢','',True,100,'9'*33): self.assertIsNone(R.parse_count(x))
    def test_bad_roster(self):
        for bad in ([['TEST',[True,2,3,4],['1','2','3','4']]],[self.data['rows'][0]]*2):
            d=copy.deepcopy(self.data);d['rows']=bad;self.assertRaises(ValueError,R.scan,d)
    def test_plans_strict(self):
        ids={'TEST:APC'};p={'id':'TEST:APC','task':R.TASKS[0]};self.assertEqual(R.plan_parse(json.dumps({'plans':[p]}),ids),[p])
        for bad in ([dict(p,command='anything')],[dict(p,id='invented')],[dict(p,task='publish')],[p,p],[None],[dict(p,id=[])], [dict(p,task={})]):
            self.assertRaises(ValueError,R.plan_parse,json.dumps({'plans':bad}),ids)
        self.assertRaises(ValueError,R.plan_parse,'prefix {"plans":[]}',ids)
    def test_council(self):
        class Fake:
            def complete(self,p,s,avoid,max_tokens):
                x=json.loads(p); self.last=x; assert 'state_raw' not in p;return json.dumps({'plans':[{'id':x['cases'][0]['id'],'task':R.TASKS[0]}]}),'mock'+str(len(avoid))
        f=Fake();before=R.digest(self.report);r=R.council(self.report,f);self.assertEqual(r['distinct_provider_labels'],3);self.assertTrue(all(x['status']=='proposed' for x in r['roles']));self.assertEqual(before,R.digest(self.report));self.assertEqual(r['report_digest'],before)
    def test_repeated_provider(self):
        class Fake:
            def complete(self,*a,**k):return '{"plans":[]}','same'
        r=R.council(self.report,Fake());self.assertEqual(r['distinct_provider_labels'],1);self.assertEqual(sum(x['status']=='proposed' for x in r['roles']),1)
    def test_invalid_agent(self):
        class Fake:
            def complete(self,*a,**k):return '{"plans":[{"id":"invented","task":"publish"}]}','same'
        r=R.council(self.report,Fake());self.assertTrue(all(not x['plans'] for x in r['roles']))
if __name__=='__main__':unittest.main()
