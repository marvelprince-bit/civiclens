"""Reproducible synthetic task-coverage stress test, no external AI or new evidence."""
import sys,random,collections,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import research_workflow as W

def run():
    r=W.build(); rng=random.Random(172026)
    allowed=[(c['case_id'],t['task']) for c in r['cases'] for t in c['required_tasks']]; expected=set(allowed)
    for i in range(250):
        roles=[]; ref=collections.Counter()
        for name in ('discovery','counterargument','replication'):
            failed=rng.randrange(4)==0
            plans=[] if failed else [{'id':a,'task':b} for a,b in rng.sample(allowed,rng.randrange(21))]
            role={'role':name,'status':'unavailable_or_invalid' if failed else 'proposed','plans':plans}
            if not failed: role['provider']='mock-'+name
            roles.append(role);ref.update((x['id'],x['task']) for x in plans)
        q=W.prioritize(r,{'report_digest':r['audit_digest'],'roles':roles})
        assert len(q)==len(allowed) and {(x['id'],x['task']) for x in q}==expected
        assert all(x['status']=='pending_primary_evidence' and x['proposal_count']==ref[x['id'],x['task']] for x in q)
        assert [x['proposal_count'] for x in q]==sorted((x['proposal_count'] for x in q),reverse=True)
    return {'scenarios':250,'passed':250,'task_placements':250*len(allowed),'seed':172026,'limitations':'Simulated council proposals and failures only; no external AI calls or evidence acquisition.'}
if __name__=='__main__': print(json.dumps(run(),indent=2))
