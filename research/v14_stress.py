"""Synthetic hierarchical load experiment. No real election records."""
import sys,time,resource
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hierarchy import build,solve
from integrity import write

def run(n=176409):
    t=time.perf_counter(); rows={}; groups={}; states=[]
    # 3 nested levels plus national, synthetic grouping, not Nigerian geography.
    for i in range(n):
        state=f's{i//5000}'; ward=f'w{i//100}'; pu=f'p{i}'
        if state not in rows: rows[state]={'cast':0};states.append(state);groups[state]=[]
        if ward not in rows: rows[ward]={'cast':0};groups[ward]=[];groups[state].append(ward)
        rows[pu]={'cast':10};groups[ward].append(pu);rows[ward]['cast']+=10;rows[state]['cast']+=10
    rows['national']={'cast':n*10};groups['national']=states
    d=build('synthetic single-metric hierarchy',rows,groups,['cast']); t1=time.perf_counter()
    r=solve(d); t2=time.perf_counter()
    out={'synthetic_leaves':n,'nodes':len(rows),'constraints':len(d['constraints']),'status':r['status'],'build_seconds':round(t1-t,3),'solve_seconds':round(t2-t1,3),'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'limitation':'Single offline process; one metric, known exact inputs, no network/OCR/web traffic. Synthetic grouping, not actual geography.'}
    write(Path(__file__).parent/'v14_stress_result.json',out);print(out)
if __name__=='__main__':run(int(sys.argv[1]) if len(sys.argv)>1 else 176409)
