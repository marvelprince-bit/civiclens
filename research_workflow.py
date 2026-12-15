"""V17: reproducible historical case register. No autonomous publication or source authentication.
Only fixed release-derived historical aggregates are eligible for the public summary.
"""
import argparse, json
from pathlib import Path
from collections import Counter
import research_lab as R

LIMIT='Historical comparisons of secondary transcriptions, not verified primary results. All unresolved fields require primary-source review. Proposed tasks are not completed investigations, proof of intent, or election outcome determinations.'

def build(root=R.ROOT):
    import research_dashboard as D
    root=Path(root)
    data=json.loads((root/'nigeria_2023_party_cells.json').read_text())
    audit=R.scan(data)
    published=json.loads((root/'v16_cell_audit.json').read_text())
    if published.get('audit')!=audit: raise ValueError('V16 audit does not replay')
    prior=D.snapshot(root)
    expected={r['state']:r for r in prior['states']}
    if len(audit['states'])!=37 or len(audit['cells'])!=148 or set(expected)!={s['state'] for s in audit['states']}: raise ValueError('incomplete historical roster')
    if list(zip(audit['sources'],audit['source_blobs']))!=[(s['repo'],s['git_blob_sha']) for s in prior['sources']]: raise ValueError('source reference mismatch')
    if len(audit['sources'])!=2 or len(audit['source_blobs'])!=2: raise ValueError('invalid source roster')
    for s in audit['states']:
        rows=[c for c in audit['cells'] if c['state']==s['state']]
        p=expected[s['state']]
        b=None if any(c['state_count'] is None for c in rows) else sum(c['state_count'] for c in rows)
        if sum(c['lga_sum'] for c in rows)!=p['lga_four_party_sum'] or b!=p['state_four_party_sum'] or s['subtotal_delta']!=p['delta']: raise ValueError('field totals differ from V14 certificates')
    cases=[]
    for row in audit['cells']:
        if row['status']=='equal': continue
        tasks=[{'task':t,'status':'pending_primary_evidence'} for t in R.TASKS]
        cases.append({'case_id':row['id'],'observation':row,'status':'open','required_tasks':tasks,'source_blobs':audit['source_blobs'],'audit_digest':R.digest(audit)})
    payload={'schema':'civiclens.research_workflow.v1','audit_digest':R.digest(audit),'historical_snapshot_digest':prior['sha256'],'counts':audit['counts'],'cases':cases,'task_counts':dict(Counter(t['status'] for c in cases for t in c['required_tasks'])),'limitations':LIMIT}
    return {**payload,'sha256':R.digest(payload)}

def verify(record,root=R.ROOT):
    """Replay both releases. Hash alone would not detect a rewritten payload."""
    try: return record==build(root)
    except (ValueError,TypeError,KeyError,OSError): return False

def public_summary(record,root=R.ROOT):
    if not verify(record,root): raise ValueError('workflow replay failed')
    return {'schema':'civiclens.research_workflow.public.v1','historical':True,'counts':record['counts'],'open_cases':len(record['cases']),'pending_checks':record['task_counts'].get('pending_primary_evidence',0),'workflow_sha256':record['sha256'],'limitations':LIMIT}

def prioritize(record,council,root=R.ROOT):
    """Optional private ranking signals. Mandatory tasks cannot be removed or marked complete by AI."""
    if not verify(record,root): raise ValueError('workflow replay failed')
    if type(council)!=dict or council.get('report_digest')!=record['audit_digest']: raise ValueError('stale research proposals')
    roles=council.get('roles')
    if type(roles)!=list or len(roles)!=3 or {r.get('role') for r in roles if type(r)==dict}!={'discovery','counterargument','replication'}: raise ValueError('invalid role roster')
    allowed={c['case_id'] for c in record['cases']}; signals=Counter(); providers=set()
    for role in roles:
        if role.get('status')!='proposed':
            if role.get('plans')!=[]: raise ValueError('invalid unsuccessful role')
            continue
        p=role.get('provider')
        if type(p)!=str or not p or p in providers: raise ValueError('invalid provider label')
        providers.add(p)
        plans=R.plan_parse(json.dumps({'plans':role.get('plans')}),allowed)
        for x in plans: signals[x['id'],x['task']]+=1
    queue=[{'id':c['case_id'],'task':t['task'],'status':t['status'],'proposal_count':signals[c['case_id'],t['task']]} for c in record['cases'] for t in c['required_tasks']]
    return sorted(queue,key=lambda x:(-x['proposal_count'],x['id'],x['task']))

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--council',type=Path,help='Optional private V16 output; never published');a=p.parse_args()
    r=build();out={'registry':r}
    if a.council: out['private_queue']=prioritize(r,json.loads(a.council.read_text())['council'])
    a.output.write_text(json.dumps(out,indent=2)+'\n')
if __name__=='__main__':main()
