import copy
import itertools
import unittest
from pathlib import Path
import integrity as I


def example():
    return {'schema':I.SCHEMA,'scope':'fictional count accounting','roster_complete':True,'metrics':['count'],'sources':[{'id':'a','origin':'a'},{'id':'copy','parents':['a']},{'id':'b','origin':'b'}],'units':[{'id':'u1'},{'id':'u2','caps':{'count':{'max':5,'source':'b'}}}],'observations':[{'unit':'u1','metric':'count','value':7,'source':'a'}],'totals':[{'metric':'count','value':10,'source':'b'}]}

class Integrity(unittest.TestCase):
    def test_bounds_match_exhaustive(self):
        for cap in range(7):
            for a in range(5):
                d=example();d['observations'][0]['value']=a;d['units'][1]['caps']['count']['max']=cap
                r=I.evaluate(d)['aggregate_bounds']['count']; enumerated=[a+x for x in range(cap+1)]
                self.assertEqual((r['min'],r['max']),(min(enumerated),max(enumerated)))
    def test_missing_not_zero(self):
        d=example();d['units'][1].pop('caps');r=I.evaluate(d)
        self.assertIsNone(r['aggregate_bounds']['count']['max']);self.assertEqual(r['reconciliations'][0]['status'],'compatible_not_verified')
    def test_complete_scope_required(self):
        d=example();d['roster_complete']=False;d['totals'][0]['value']=0
        self.assertEqual(I.evaluate(d)['reconciliations'][0]['status'],'undetermined')
    def test_outside_bounds(self):
        d=example();d['totals'][0]['value']=13
        self.assertEqual(I.evaluate(d)['reconciliations'][0]['status'],'outside_conditional_bounds')
    def test_conflict_with_bound_never_forces_false_precision(self):
        d=example();d['observations'].append({'unit':'u2','metric':'count','source':'b','value':9});r=I.evaluate(d)
        self.assertIsNone(r['aggregate_bounds']['count']['max']);self.assertTrue(r['conflicts'][0]['cap_conflict'])
    def test_conflict_not_averaged(self):
        d=example();d['observations'].append({'unit':'u1','metric':'count','source':'b','value':8});r=I.evaluate(d)
        self.assertEqual(r['aggregate_bounds']['count']['conflicting_units'],1);self.assertEqual(r['aggregate_bounds']['count']['min'],0)
    def test_lineage_and_identical_hash(self):
        d=example();d['sources'][0]['sha256']='a'*64;d['sources'][2]['sha256']='a'*64
        r=I.evaluate(d)['declared_provenance_roots'];self.assertEqual(r['a'],r['b']);self.assertEqual(r['a'],r['copy'])
    def test_unattributed_roots_not_separate(self):
        self.assertEqual(I.provenance([{'id':'x'},{'id':'y'}]),{'x':['unknown'],'y':['unknown']})
    def test_cycle_and_missing_parent(self):
        for p in ['x','y']:
            with self.assertRaises(ValueError): I.provenance([{'id':'x','parents':[p]}])
    def test_bad_count_and_duplicate_units(self):
        for v in [True,-1,1.2,'2']:
            d=example();d['observations'][0]['value']=v
            with self.assertRaises(ValueError): I.evaluate(d)
        d=example();d['units'].append(d['units'][0]);self.assertRaises(ValueError,I.evaluate,d)
    def test_wrong_scope(self):
        d=example();d['observations'][0]['unit']='unknown';self.assertRaises(ValueError,I.evaluate,d)
    def test_tampering_and_external_digest(self):
        d=example();c=I.certificate(d);self.assertTrue(I.verify(c,c['sha256']))
        modified=copy.deepcopy(c);modified['result']['aggregate_bounds']['count']['min']=42;self.assertFalse(I.verify(modified))
        d['observations'][0]['value']=42;self.assertFalse(I.verify(I.certificate(d),c['sha256']))
    def test_real_documentary_example(self):
        p=Path(__file__).parent/'research'/'nigeria_2023_declaration.json';r=I.evaluate(I.read(p));v={c['id']:c for c in r['checks']}
        self.assertEqual(v['turnout_printed_denominator']['computed_scaled'],2900)
        self.assertEqual(v['alternative_registered_denominator']['computed_scaled'],2705)
        self.assertEqual(v['ballot_accounting']['computed'],24965218)
    def test_zero_denominator(self):
        self.assertIsNone(I.fraction_round_percent(0,0,2))

class Workspace(unittest.TestCase):
    def test_workspace_integration(self):
        import tempfile
        import results as R
        import integrity_workspace as W
        with tempfile.TemporaryDirectory() as d:
            db=R.open_results_db(d)
            db.execute('INSERT INTO pu_units VALUES(?,?,?,?,?,?)',('fixture','01','S','L','W','N'))
            db.execute('INSERT INTO pu_results VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('fixture','01',1,'now',None,100,90,80,5,85,'{}','',None,'fixture','[]','ok'));db.commit();db.close()
            data=W.build(d,'fixture');r=I.evaluate(data)
            self.assertFalse(r['roster_complete_declared']);self.assertEqual(len(r['checks']),3);self.assertTrue(all(c['status']=='arithmetic_reconciles' for c in r['checks']))
            self.assertNotIn('parties',data['metrics'])
