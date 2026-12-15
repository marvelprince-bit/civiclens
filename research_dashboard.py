"""Opt-in historical research page. Never publishes raw archives or private proofs.
All bundled certificates must replay before data is published. Fixed release inputs only.
"""
from pathlib import Path
from collections import Counter
import json
import hierarchy
from integrity import read, digest
ROOT=Path(__file__).resolve().parent/'research'
LIMIT='Historical secondary-source documentary checks only. Differences are not proof of misconduct. Unparsed parent totals are not independently verified. No election outcome or legal conclusion. Source independence and original images not established.'

def snapshot(root=ROOT):
    root=Path(root)
    rows=read(root/'nigeria_2023_lga_comparison.json')
    proofs=read(root/'nigeria_lga_group_proofs.json')
    by={p['state']:p for p in proofs}
    if len(by)!=len(proofs) or len(rows['states'])!=37 or len(by)!=37: raise ValueError('unexpected group count')
    clean=[]; seen=set()
    for r in rows['states']:
        k=r['state']; p=by[k]; c=p['proof']
        if k in seen or not k.isascii() or not k.isalpha() or not k.isupper(): raise ValueError('invalid state')
        seen.add(k)
        if not hierarchy.verify(c): raise ValueError('certificate replay failed: '+k)
        metric='::four_party_subtotal'; parent=k+metric
        vs={v['id']:v for v in c['input']['variables']}
        if parent not in vs: raise ValueError('missing parent')
        children=[v for i,v in vs.items() if i!=parent]
        if any(v['min']!=v['max'] for v in children): raise ValueError('non-exact child')
        a=sum(v['min'] for v in children); b=vs[parent]['min'] if p['observed_parent'] else None
        if p['observed_parent'] and vs[parent]['max']!=b: raise ValueError('non-exact parent')
        if not p['observed_parent'] and (vs[parent]['min']!=0 or vs[parent]['max'] is not None): raise ValueError('unexpected missing-parent bounds')
        status='unparsed' if b is None else 'reconciles' if a==b else 'source_difference'
        expected='conditional_inconsistency' if status=='source_difference' else 'feasible_witness'
        if c['result']['status']!=expected: raise ValueError('unexpected proof status')
        for field,val in [('lga_rows',len(children)),('lga_four_party_sum',a),('state_four_party_sum',b),('delta',None if b is None else a-b),('status',status)]:
            if r[field]!=val: raise ValueError('comparison differs from certificate: '+k+' '+field)
        clean.append({'state':k,'lga_rows':len(children),'lga_four_party_sum':a,'state_four_party_sum':b,'delta':None if b is None else a-b,'status':status,'proof_sha256':c['sha256']})
    if sum(r['lga_rows'] for r in clean)!=774: raise ValueError('unexpected LGA count')
    other=[]
    for key in ('canada_2021','australia_2022','nigeria_2023'):
        c=read(root/(key+'_hierarchy_proof.json'))
        if not hierarchy.verify(c): raise ValueError('certificate replay failed: '+key)
        other.append({'dataset':key,'status':c['result']['status'],'constraints':len(c['input']['constraints']),'proof_sha256':c['sha256']})
    x={'schema':'civiclens.research_dashboard.v1','historical':True,'states':clean,'status_counts':dict(Counter(r['status'] for r in clean)),'lga_rows':774,'comparative':other,'limitations':LIMIT,'sources':rows['sources']}
    return {**x,'sha256':digest(x)}

def pages(wrap,E,base,title):
    s=snapshot()
    def num(v): return 'Unparsed' if v is None else format(v,',')
    tbl=''.join('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'%(E(r['state']),num(r['lga_rows']),num(r['lga_four_party_sum']),num(r['state_four_party_sum']),num(r['delta']),E(r['status'].replace('_',' '))) for r in s['states'])
    comp=''.join('<li>%s: %s (%d supplied constraints).</li>'%(E(r['dataset']),E(r['status']),r['constraints']) for r in s['comparative'])
    src=''.join('<li>%s — Git blob <code>%s</code></li>'%(E(x['repo']),E(x['git_blob_sha'])) for x in s['sources'])
    body='<h1>Historical documentary verification</h1><p>%s</p><p>774 LGA rows, 37 jurisdictions. Four-party subtotals only.</p><p>%s</p><div class=w><table><tr><th>Jurisdiction</th><th>LGA rows</th><th>LGA subtotal</th><th>State subtotal</th><th>Difference</th><th>Status</th></tr>%s</table></div><h2>Comparative research</h2><ul>%s</ul><h2>Sources</h2><ul>%s</ul><p><a href="data/historical-research.json">Download aggregate calculations and certificate digests</a>. Full proof replay is available in the source release.</p>'%(E(LIMIT),E(str(s['status_counts'])),tbl,comp,src)
    import research_workflow as W
    workflow=W.public_summary(W.build())
    body+='<h2>Field-level verification and open research cases</h2><p>%s</p><p>Matching fields: %d; numerical differences: %d; malformed fields: %d. Open cases: %d; pending documentary checks: %d.</p><p><a href="data/historical-research-workflow.json">Download aggregate research status</a>.</p>'%(E(workflow['limitations']),workflow['counts'].get('equal',0),workflow['counts'].get('different',0),workflow['counts'].get('unparsed',0),workflow['open_cases'],workflow['pending_checks'])
    return {'data/historical-research-workflow.json':json.dumps(workflow,indent=2),'historical-research.html':wrap('Historical verification',LIMIT,body,'',base,'historical-research.html',title),'data/historical-research.json':json.dumps(s,indent=2,ensure_ascii=False)}

def live_summary(workspace,election):
    """Rebuild from current local ledger. Explicit publication opt-in; only aggregate status counts.
    No per-unit values, raw proofs, provider data or source paths leave the workspace.
    """
    import integrity_workspace as IW
    import integrity as I
    if not isinstance(election,str) or not election.strip() or len(election)>100: raise ValueError('invalid configured election')
    model=IW.build(workspace,election)
    if not model['units']:
        return {'schema':'civiclens.live_documentary_summary.v1','status':'no_local_records','units':0,'checks':{},'roster_complete':False,'limitation':LIMIT}
    cert=I.certificate(model)
    if not I.verify(cert): raise ValueError('proof replay failed')
    x={'schema':'civiclens.live_documentary_summary.v1','status':'local_documentary_checks','units':len(model['units']),'checks':dict(Counter(r['status'] for r in cert['result']['checks'])),'roster_complete':False,'private_proof_sha256':cert['sha256'],'limitation':'Current local ledger only; no claim of nationwide coverage, authenticity, independence, misconduct or election outcome. Digest references an unpublished proof, not public independent replication.'}
    return {**x,'sha256':digest(x)}
