"""Synthetic engineering benchmark, not a real election or fraud detection test."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import integrity as I

def run(n=176409):
    start=time.perf_counter()
    d={'schema':I.SCHEMA,'scope':'Synthetic engineering benchmark; fictional counts only','roster_complete':True,'sources':[{'id':'fixture','origin':'synthetic'}],'metrics':['count'],'units':[],'observations':[]}
    missing=0; known=0
    for i in range(n):
        k=str(i)
        d['units'].append({'id':k,'caps':{'count':{'max':1000,'source':'fixture'}}})
        if i%10==0: missing+=1
        else:
            v=i%1000;known+=v;d['observations'].append({'unit':k,'metric':'count','value':v,'source':'fixture'})
    t=time.perf_counter();r=I.evaluate(d);elapsed=time.perf_counter()-t
    a=r['aggregate_bounds']['count'];assert a['min']==known and a['max']==known+missing*1000 and a['missing_units']==missing
    return {'synthetic':True,'units':n,'observed_units':n-missing,'missing_units':missing,'expected_bounds_match':True,'evaluation_seconds':round(elapsed,3),'total_seconds':round(time.perf_counter()-start,3),'scope':'One metric, in-memory arithmetic only; not network, OCR, end-to-end, real evidence or fraud detection performance.'}
if __name__=='__main__':
    r=run(int(sys.argv[1]) if len(sys.argv)>1 else 176409); print(json.dumps(r,indent=2))
