import copy, io, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet,InvalidToken
from PIL import Image
from evidence_workflow import Workflow,stage,sync,html_report,FIELDS,COLLATION

NODES=[{'id':i,'level':l,'parent':p} for i,l,p in [('P1','pu','W1'),('P2','pu','W1'),('W1','ward','L1'),('L1','lga','S1'),('S1','state','N'),('N','national',None)]]
def image(n=1):
    b=io.BytesIO();Image.new('RGB',(16,16),(n,n,n)).save(b,'PNG');return b.getvalue()
def reading(n=10,pu=True):
    f={'registered':n+2,'accredited':n,'rejected':0,'valid_bottom':n,'used':n}
    if pu:f.update(issued=n+2,unused=2,spoiled=0,valid_top=n)
    return {'figures':f,'parties':{'A':n,'B':0}}

class Pilot(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'pilot.sqlite';self.key=Fernet.generate_key();self.w=Workflow(self.path,self.key,bootstrap=True);self.tokens={'admin':self.w.token}
        for name,role in [('i','intake'),('x','extractor'),('r1','reviewer'),('r2','reviewer'),('r3','reviewer'),('j','adjudicator'),('p','publisher'),('u','auditor')]:self.tokens[name]=self.w.account(name,role)
        self.w.roster('SYNTHETIC-TEST','fixture roster',['A','B'],NODES,True)
    def tearDown(self): self.w.close();self.temp.cleanup()
    def as_(self,name):self.w.token=self.tokens[name];return self.w
    def cap(self,sub='s1',node='P1',n=1):return self.as_('i').capture('SYNTHETIC-TEST',node,sub,'PRIVATE source marker',image(n))
    def reviewed(self,sub='s1',node='P1',n=10,img=1,record=None):
        self.cap(sub,node,img);r=record or reading(n,node.startswith('P'))
        self.as_('j').assign(sub,['r1','r2']);self.as_('r1').review(sub,r);self.as_('r2').review(sub,r);self.as_('j').decide(sub,r,'Adjudicated fixture');return r
    def summary(self):return self.as_('u').summary('SYNTHETIC-TEST')
    def test_encrypted_intake_and_audit(self):
        self.cap();self.assertEqual(self.as_('r1').original('s1')[0],image());self.assertNotIn(b'PRIVATE source marker',self.path.read_bytes());self.assertNotIn(image(),self.path.read_bytes());self.assertTrue(self.as_('u').verify()['valid'])
    def test_offline_idempotency(self):
        meta={'scope':'SYNTHETIC-TEST','node':'P1','submission':'offline','source':'fixture','observed_at':'2026-12-15T10:00:00Z'};packet=stage(self.key,meta,image());w=self.as_('i');self.assertEqual(sync(w,packet),'offline');self.assertEqual(sync(w,packet),'offline');self.assertEqual(self.as_('u').verify()['objects'],1)
        with self.assertRaises(InvalidToken):sync(self.as_('i'),packet[:-1]+b'X')
        with self.assertRaises(ValueError):sync(self.as_('i'),stage(self.key,meta,image(2)))
    def test_access_denied(self):
        self.cap()
        for actor,method,args in [('i','original',('s1',)),('p','desk',('s1',)),('x','decide',('s1',reading(),'note')),('r1','summary',('SYNTHETIC-TEST',)),('u','summary',('SYNTHETIC-TEST',True))]:
            with self.assertRaises(ValueError):getattr(self.as_(actor),method)(*args)
    def test_blind_review(self):
        self.cap();self.as_('j').assign('s1',['r1','r2']);self.as_('x').ai_response('s1','fake','v','secret raw',reading())
        self.as_('r1').review('s1',reading());self.assertNotIn('reviews',self.as_('r2').desk('s1'));self.assertNotIn('ai_readings',self.as_('r2').desk('s1'))
        with self.assertRaises(ValueError):self.as_('r1').review('s1',reading())
        with self.assertRaises(ValueError):self.as_('r3').review('s1',reading())
        with self.assertRaises(ValueError):self.as_('j').decide('s1',reading(),'too early')
        self.as_('r2').review('s1',reading(9));self.assertEqual(len(self.as_('r2').desk('s1')['reviews']),2);self.as_('j').decide('s1',reading(),'adjudication');self.assertEqual(self.summary()['status_by_node']['P1'],'reviewed_reconciled')
    def test_archive_invalid_and_second_opinion(self):
        self.cap();e=self.as_('x').ai_response('s1','fake','v','',{})['archive'];self.assertEqual(self.as_('u').archived(e)['data']['raw'],'');self.assertEqual(self.as_('u').archive_search('fake')[0]['id'],e);self.as_('u').archive_review(e,'reopen',{'reviewer_model':'second','opinion':'unverified'});self.assertEqual(self.as_('u').archived(e)['data']['raw'],'')
    def test_mocked_ocr(self):
        self.cap();cfg={'name':'fixture','kind':'openai','model':'fixture','url':'http://localhost:1234','accept_images':True};w=self.as_('x')
        with self.assertRaises(ValueError):w.extract('s1',cfg)
        with patch('providers.Provider.call',return_value=(json.dumps(reading()),10,20)):
            out=w.extract('s1',cfg,True)
        self.assertEqual(out['status'],'candidate_only');self.assertEqual(self.summary()['status_by_node']['P1'],'awaiting_review')
    def test_missing_values_not_zero(self):
        r=reading();r['parties']['B']=None;self.reviewed(record=r);self.assertEqual(self.summary()['status_by_node']['P1'],'reviewed_incomplete')
    def test_conflicting_valid_boxes(self):
        r=reading();r['figures']['valid_top']=11;self.reviewed(record=r);s=self.summary();self.assertEqual(s['status_by_node']['P1'],'reviewed_inconsistent');self.assertTrue(any(c['check']=='valid_boxes' and c['status']=='inconsistent' and c['hypotheses'] for c in s['checks']))
    def test_invalid_numbers(self):
        self.cap();r=reading();r['figures']['used']=1.5
        with self.assertRaises(ValueError):self.as_('r1').review('s1',r)
        r['figures']['used']=True
        with self.assertRaises(ValueError):self.as_('r1').review('s1',r)
    def test_conflicting_versions_and_cross_unit_duplicates(self):
        self.reviewed();self.cap('s2','P1',2);self.assertEqual(self.summary()['status_by_node']['P1'],'conflicting_submissions');self.cap('s3','P2',1);self.assertEqual(self.summary()['status_by_node']['P2'],'conflicting_submissions')
    def test_missing_and_unavailable(self):
        self.as_('i').unavailable('SYNTHETIC-TEST','P1','not accessible');s=self.summary()['status_by_node'];self.assertEqual(s['P1'],'unavailable_reported');self.assertEqual(s['P2'],'missing')
    def test_joint_hierarchy(self):
        self.reviewed('s1','P1',10,1);self.reviewed('s2','P2',10,2);self.reviewed('s3','W1',21,3);self.reviewed('s4','L1',21,4);self.reviewed('s5','S1',21,5);self.reviewed('s6','N',21,6)
        c=self.summary()['checks'];self.assertTrue(any(x['node']=='W1' and x['check']=='collation:valid_bottom' and x['status']=='inconsistent' for x in c));self.assertTrue(any(x['node']=='N' and x['check']=='collation:valid_bottom' and x['status']=='reconciled' for x in c))
    def test_missing_children_never_assumed_zero(self):
        self.reviewed();self.reviewed('s3','W1',10,3);self.assertTrue(all(c['status']=='undetermined' for c in self.summary()['checks'] if c['check'].startswith('collation:')))
    def test_challenge_and_public_correction(self):
        self.reviewed();a=self.as_('p').summary('SYNTHETIC-TEST',True);self.as_('r1').challenge('s1','please revisit');self.assertEqual(self.summary()['status_by_node']['P1'],'challenged');self.as_('j').decide('s1',reading(),'second adjudication');b=self.as_('p').summary('SYNTHETIC-TEST',True);self.assertEqual(b['supersedes_publication'],a['publication_id']);self.assertEqual(len(self.as_('u').publication_history('SYNTHETIC-TEST')),2);self.assertNotIn('PRIVATE source marker',html_report(b));self.assertNotIn('s1',json.dumps(b))
    def test_backup_restore_and_tamper(self):
        self.cap();b=Path(self.temp.name)/'backup.sqlite';self.as_('u').backup(b);other=Workflow(b,self.key,self.tokens['u']);self.assertEqual(other.verify(),self.w.verify());other.close()
        self.w.db.execute('DROP TRIGGER event_no_update');self.w.db.execute("UPDATE events SET digest='x' WHERE seq=1")
        with self.assertRaises(ValueError):self.w.verify()
    def test_bad_file_and_roster(self):
        with self.assertRaises(Exception):self.as_('i').capture('SYNTHETIC-TEST','P1','bad','fixture',b'not an image')
        with self.assertRaises(ValueError):self.as_('admin').roster('OTHER','fixture',['A'],NODES[:-1],True)

if __name__=='__main__':unittest.main()
