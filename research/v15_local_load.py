"""Loopback-only static staging smoke/load test, no live target or real user data.
Usage: python research/v15_local_load.py OUTPUT.json
"""
import sys,json,time,hashlib,tempfile,threading,concurrent.futures,urllib.request,http.server,shutil,functools,statistics
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_site import make
import civiclens_site as S
from integrity import write
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args): pass

def run(n=600,workers=12):
    ws=make();root=Path(ws.d);cfg=root/'sources.json';c=json.loads(cfg.read_text());c['site']['historical_research']=True;c['site']['documentary_summary_election']='test-no-records';cfg.write_text(json.dumps(c)); S.build(ws.d)
    site=root/'site';paths=['index.html','historical-research.html','data/historical-research.json','documentary-summary.html','data/documentary-summary.json','data/feed.json']; hashes={p:hashlib.sha256((site/p).read_bytes()).hexdigest() for p in paths}
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Quiet,directory=str(site))); t=threading.Thread(target=server.serve_forever,daemon=True); t.start()
    def req(i):
        p=paths[i%len(paths)];start=time.perf_counter()
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d/%s'%(server.server_port,p),timeout=10) as r: data=r.read();ok=r.status==200 and hashlib.sha256(data).hexdigest()==hashes[p]
        except Exception: ok=False
        return ok,(time.perf_counter()-start)*1000
    try:
        start=time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool: results=list(pool.map(req,range(n)))
        elapsed=time.perf_counter()-start
    finally: server.shutdown();server.server_close();t.join()
    backup=root/'backup';shutil.copytree(site,backup);shutil.rmtree(site);shutil.copytree(backup,site); restored=all(hashlib.sha256((site/p).read_bytes()).hexdigest()==v for p,v in hashes.items()); ws.tmp.cleanup()
    ms=sorted(x[1] for x in results)
    return {'requests':n,'workers':workers,'byte_verified_successes':sum(x[0] for x in results),'failed':sum(not x[0] for x in results),'seconds':round(elapsed,3),'requests_per_second':round(n/elapsed,2),'p50_ms':round(statistics.median(ms),2),'p95_ms':round(ms[int(.95*(n-1))],2),'restored_six_sample_files':restored,'limits':'Loopback static files, synthetic workspace. Not public infrastructure, upload throughput, full DB recovery, failover, or DDoS validation.'}
if __name__=='__main__':
    r=run();write(sys.argv[1],r);print(json.dumps(r,indent=2))
