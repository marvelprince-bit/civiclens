import copy,itertools,random,tempfile,unittest
from pathlib import Path
from hierarchy import build,solve,certificate,verify,check_witness
from archive_manifest import inventory
from error_diagnostics import diagnose
from integrity import read
class V14(unittest.TestCase):
    def test_joint_contradiction(self):
        # Marginal sums alone are compatible; local cast cap makes joint model inconsistent.
        d=build('synthetic',{'n':{'valid':10,'rejected':2,'cast':12,'registered':15},'w':{'valid':10,'rejected':2,'cast':[0,15],'registered':15},'p':{'valid':10,'rejected':2,'cast':[0,11],'registered':15}}, {'n':['w'],'w':['p']},['valid','rejected','cast','registered'])
        self.assertEqual(solve(d)['status'],'conditional_inconsistency')
    def test_missing(self):
        d=build('synthetic',{'n':{'cast':10},'a':{'cast':3},'b':{'cast':[0,20]}},{'n':['a','b']},['cast'])
        r=solve(d); self.assertEqual(r['bounds']['b::cast'],[7,7]); self.assertTrue(check_witness(d,r['witness']))
    def test_undetermined(self):
        d=build('synthetic',{'n':{'cast':10},'a':{},'b':{}},{'n':['a','b']},['cast']); self.assertEqual(solve(d)['status'],'undetermined')
    def test_tamper(self):
        d=build('synthetic',{'x':{'cast':3}},{},['cast']); c=certificate(d); self.assertTrue(verify(c,c['sha256'])); c['result']['status']='wrong'; self.assertFalse(verify(c))
    def test_cycle(self):
        with self.assertRaises(ValueError): build('x',{'a':{},'b':{}},{'a':['b'],'b':['a']},['cast'])
    def test_archive(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a';p.write_text('version https://git-lfs.github.com/spec/v1\n'); m=inventory(d);self.assertEqual(m['lfs_pointers'],1);p.write_text('changed');self.assertNotEqual(m['sha256'],inventory(d)['sha256']); (Path(d)/'link').symlink_to(p);self.assertRaises(ValueError,inventory,d)
    def test_error(self):
        r=diagnose({'valid':8,'rejected':2,'cast':11,'registered':20});self.assertEqual(len(r['repairs']),3);self.assertEqual(r['intent'],'not_inferable');self.assertEqual(diagnose({})['status'],'insufficient_evidence')
    def test_exhaustive_small_oracle(self):
        rng=random.Random(14)
        for _ in range(300):
            bounds=[sorted([rng.randrange(5),rng.randrange(5)]) for i in range(3)]
            d=build('synthetic',{'n':{'cast':bounds[0]},'a':{'cast':bounds[1]},'b':{'cast':bounds[2]}},{'n':['a','b']},['cast']);r=solve(d)
            feasible=[x for x in itertools.product(*(range(a,b+1) for a,b in bounds)) if x[0]==x[1]+x[2]]
            if r['status']=='conditional_inconsistency': self.assertFalse(feasible)
            if r['status']=='feasible_witness': self.assertTrue(feasible);self.assertTrue(check_witness(d,r['witness']))
            if feasible:
                for i,k in enumerate(['n','a','b']):
                    lo,hi=r['bounds'][k+'::cast'];self.assertTrue(all(lo<=x[i]<=hi for x in feasible))
    def test_historical(self):
        for n in ['canada_2021','australia_2022','nigeria_2023']:
            c=read(Path(__file__).parent/'research'/(n+'_hierarchy_proof.json'));self.assertTrue(verify(c))
    def test_lga_proofs(self):
        root=Path(__file__).parent/'research'
        rows=read(root/'nigeria_lga_group_proofs.json'); self.assertEqual(len(rows),37)
        for r in rows: self.assertTrue(verify(r['proof']))
        self.assertEqual(sum(r['proof']['result']['status']=='conditional_inconsistency' for r in rows),13)
        self.assertEqual(sum(not r['observed_parent'] for r in rows),5)
        self.assertTrue(verify(read(root/'nigeria_lga_internal_hierarchy_proof.json')))
if __name__=='__main__': unittest.main()
