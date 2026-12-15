"""V16 private research laboratory. Offline exact comparisons; optional AI-generated follow-up priorities.
AI can choose from predefined tasks, never execute commands, change data, infer intent or publish.
"""
import argparse, collections, hashlib, json, re
from pathlib import Path
ROOT=Path(__file__).parent/'research'
TASKS=('obtain_primary_collation','check_transcription','check_revision_history','check_scope_definition','check_lga_roster')
PARTIES=('APC','LP','PDP','NNPP')

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def parse_count(s):
    if type(s)!=str or len(s)>32: return None
    return int(s.replace(',','')) if re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)',s) else None

def scan(data):
    if data.get('party_order')!=list(PARTIES): raise ValueError('unexpected party roster')
    seen=set(); out=[]; states=[]
    for state,lga,raw in data['rows']:
        if not re.fullmatch(r'[A-Z]{2,30}',state) or state in seen or len(lga)!=4 or len(raw)!=4: raise ValueError('invalid jurisdiction or fields')
        if any(type(x)!=int or not 0<=x<=10**9 for x in lga): raise ValueError('invalid LGA aggregate')
        seen.add(state); diffs=[]
        for p,a,s in zip(PARTIES,lga,raw):
            b=parse_count(s); d=None if b is None else a-b
            status='unparsed' if d is None else 'equal' if d==0 else 'different'
            out.append({'id':state+':'+p,'state':state,'field':p,'lga_sum':a,'state_raw':s,'state_count':b,'delta':d,'status':status})
            diffs.append(d)
        states.append({'state':state,'subtotal_delta':None if None in diffs else sum(diffs),'field_differences':sum(d not in (None,0) for d in diffs),'unparsed':diffs.count(None),'offsetting_differences':any(d is not None and d>0 for d in diffs) and any(d is not None and d<0 for d in diffs)})
    return {'schema':'civiclens.research_lab.v1','input_digest':digest(data),'sources':data.get('sources',[]),'source_blobs':data.get('source_blobs',[]),'counts':dict(collections.Counter(r['status'] for r in out)),'cells':out,'states':states,'limitations':'Derived secondary source cells; no original form authentication, source independence or causal attribution. All 148 prespecified cells compared; no statistical significance claims.'}

def plan_parse(text, ids):
    if type(text)!=str or len(text)>20000: raise ValueError('invalid response')
    j=json.loads(text)
    if type(j)!=dict or set(j)!={'plans'} or type(j['plans'])!=list or len(j['plans'])>20: raise ValueError('invalid plan envelope')
    out=[]; seen=set()
    for x in j['plans']:
        if type(x)!=dict or set(x)!={'id','task'} or type(x['id'])!=str or x['id'] not in ids or type(x['task'])!=str or x['task'] not in TASKS: raise ValueError('unsupported plan')
        key=(x['id'],x['task'])
        if key in seen: raise ValueError('duplicate plan')
        seen.add(key);out.append(x)
    return out

def council(report,gateway,archive_workspace=None):
    # Structured derived public aggregates only: no source text, images, names, secrets or arbitrary instructions.
    cases=[{k:r[k] for k in ('id','status','delta')} for r in report['cells'] if r['status']!='equal']
    import review_archive as AR
    workspace=archive_workspace if archive_workspace is not None else getattr(gateway,'d',None)
    ids={r['id'] for r in cases}; roles=('discovery','counterargument','replication'); used=[]; results=[]
    for role in roles:
        prompt=json.dumps({'role':role,'cases':cases,'allowed_tasks':TASKS,'format':{'plans':[{'id':'case id','task':'allowed task'}]},'max_plans':20})
        raw=None; provider=""
        try:
            raw,provider=gateway.complete(prompt,'Select documentary follow-up tasks only. Return exact JSON. No claims of wrongdoing, no free text, no additional fields.',avoid=tuple(used),max_tokens=1000)
            if provider in used: raise ValueError('provider already used')
            used.append(provider); plans=plan_parse(raw,ids)
            results.append({'role':role,'provider':provider,'status':'proposed','plans':plans})
        except AR.ArchiveError: raise
        except (ValueError,RuntimeError,TypeError): results.append({'role':role,'status':'unavailable_or_invalid','plans':[]})
        if workspace is not None:
            selected={(p['id'],p['task']) for p in results[-1]['plans']}
            omitted=[{'id':i,'task':t} for i in sorted(ids) for t in TASKS if (i,t) not in selected]
            AR.record(workspace,'council_round',results[-1]['status'],{'response':raw,'selected':results[-1]['plans'],'unselected':omitted},provider=provider,context={'role':role,'audit_digest':digest(report)})
    return {'report_digest':digest(report),'roles':results,'distinct_provider_labels':len(used),'status':'private_research_proposals_only','limitations':'Provider labels do not establish model or researcher independence. No agent can change evidence or publish. External validation required.'}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,default=ROOT/'nigeria_2023_party_cells.json');p.add_argument('--output',type=Path,required=True);p.add_argument('--ai-workspace',help='Opt-in: send derived public discrepancy IDs and deltas to configured providers; keep output private.');a=p.parse_args()
    r=scan(json.loads(a.input.read_text())); result={'audit':r}
    if a.ai_workspace:
        import investigator,providers
        conf=investigator.load_config(a.ai_workspace); gw=providers.Gateway(a.ai_workspace,conf.get('reader') or {},lambda _: '',lambda _:None)
        result['council']=council(r,gw,archive_workspace=a.ai_workspace)
    a.output.write_text(json.dumps(result,indent=2)+'\n')
if __name__=='__main__':main()
