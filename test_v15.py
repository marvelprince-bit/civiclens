import copy,hashlib,json,tempfile,unittest,shutil
from pathlib import Path
import research_dashboard as D
import archive_coverage as A
import civiclens_site as S
from test_site import make
class V15(unittest.TestCase):
    def test_replay(self):
        s=D.snapshot();self.assertEqual(s['status_counts'],{'reconciles':19,'source_difference':13,'unparsed':5})
    def test_tamper(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'research';shutil.copytree(D.ROOT,r);p=r/'nigeria_2023_lga_comparison.json';x=json.loads(p.read_text());x['states'][0]['lga_four_party_sum']+=1;p.write_text(json.dumps(x));self.assertRaises(ValueError,D.snapshot,r)
    def test_roster(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);b=b'%PDF-1.7 synthetic';(root/'a.pdf').write_bytes(b);(root/'b.pdf').write_bytes(b);(root/'c.pdf').write_bytes(b'version https://git-lfs.github.com/spec/v1'); h=hashlib.sha256(b).hexdigest()
            out=A.check(root,[{'id':'a','path':'a.pdf','sha256':h},{'id':'b','path':'b.pdf'},{'id':'c','path':'c.pdf'},{'id':'d','path':'missing.pdf'}]);self.assertEqual(out['counts'],{'digest_matches':1,'present_unpinned':1,'unsupported_or_missing_payload':1,'missing':1});self.assertEqual(out['duplicate_payload_groups'],1)
            for path in ('../a.pdf','/a.pdf','C:/a.pdf','a\\b'):
                self.assertRaises(ValueError,A.check,root,[{'id':'x','path':path}])
            (root/'link').symlink_to(root/'a.pdf');self.assertRaises(ValueError,A.check,root,[{'id':'x','path':'link'}])
    def test_dashboard_opt_in_and_removal(self):
        w=make();self.addCleanup(shutil.rmtree,w.d,True);p=Path(w.d)/'sources.json';cfg=json.loads(p.read_text());cfg['site']['historical_research']=True;cfg['site']['documentary_summary_election']='synthetic-none';p.write_text(json.dumps(cfg));S.build(w.d);site=Path(w.d)/'site';self.assertIn('Historical documentary verification',(site/'historical-research.html').read_text());self.assertIn('historical-research.html',(site/'index.html').read_text());summary=json.loads((site/'data/documentary-summary.json').read_text());self.assertEqual(summary['status'],'no_local_records');self.assertNotIn('private_output',str(summary));cfg['site']['historical_research']=False;del cfg['site']['documentary_summary_election'];p.write_text(json.dumps(cfg));S.build(w.d);self.assertFalse((site/'historical-research.html').exists());self.assertFalse((site/'data/historical-research.json').exists());self.assertFalse((site/'documentary-summary.html').exists())

class SecurityV15(unittest.TestCase):
    def test_atomic_lock(self):
        import runner,concurrent.futures
        with tempfile.TemporaryDirectory() as t:
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                self.assertEqual(sum(pool.map(lambda _:runner._lock(t),range(50))),1)
            self.assertFalse(runner._lock(t))
    def test_provider_redirect_is_refused(self):
        import http.server,threading,urllib.request,urllib.error,providers
        got=[]
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self,*a): pass
            def do_POST(self):
                got.append(self.path);self.send_response(302);self.send_header('Location','/redirected');self.end_headers()
            def do_GET(self):
                got.append(self.path);self.send_response(200);self.end_headers()
        s=http.server.HTTPServer(('127.0.0.1',0),H); t=threading.Thread(target=s.serve_forever,daemon=True);t.start()
        try:
            req=urllib.request.Request('http://127.0.0.1:%s/start'%s.server_port,data=b'{}',headers={'Authorization':'Bearer synthetic-test-token'})
            with self.assertRaises(urllib.error.HTTPError): providers.provider_open(req,timeout=3)
            self.assertEqual(got,['/start'])
        finally: s.shutdown();s.server_close();t.join()

if __name__=='__main__':unittest.main()
