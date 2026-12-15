"""Conditional cost ranges for documented public campaign activities, not actual expenditure."""
import argparse,json
from pathlib import Path
import finance_audit as F

def estimate(data):
    if data.get('currency')!='NGN' or not F.valid_id(data.get('scope')):raise ValueError('invalid scope')
    sources=data['sources'];seen=set();covered=set();out=[]
    for r in data['items']:
        if set(r)!={'id','activity_ids','quantity','unit_low','unit_high','evidence_source','benchmark_source','assumptions','category'}:raise ValueError('invalid fields')
        if not F.valid_id(r['id']) or r['id'] in seen:raise ValueError('duplicate item')
        seen.add(r['id']);ids=r['activity_ids'];q=r['quantity']
        if not isinstance(ids,list) or not ids or any(not F.valid_id(i) for i in ids) or len(set(ids))!=len(ids) or covered.intersection(ids):raise ValueError('overlapping or missing activity identities')
        covered.update(ids)
        if type(q)!=int or not 0<q<=10**9 or not isinstance(r['assumptions'],str) or not r['assumptions'].strip():raise ValueError('missing quantity/assumptions')
        if r['category'] not in ('advertising','venue','transport','printing','staffing','public_resource_use','other'):raise ValueError('invalid category')
        lo,hi=F.money(r['unit_low']),F.money(r['unit_high'])
        if lo>hi:raise ValueError('invalid bounds')
        for k in ('evidence_source','benchmark_source'):
            s=sources.get(r[k]);
            if not isinstance(s,dict) or not isinstance(s.get('url'),str) or not s['url'].startswith('https://') or not s.get('locator'):raise ValueError('missing source reference')
        out.append({'id':r['id'],'category':r['category'],'estimated_kobo':[q*lo,q*hi],'activity_ids':ids,'evidence_source':r['evidence_source'],'benchmark_source':r['benchmark_source'],'assumptions':r['assumptions']})
    return {'schema':'civiclens.campaign_estimates.v1','scope':data['scope'],'input_sha256':F.digest(data),'items':out,'conditional_observed_activity_cost_kobo':[sum(x['estimated_kobo'][i] for x in out) for i in (0,1)] if out else None,'actual_total_spending_kobo':None,'illegal_spending_kobo':None,'limitations':'Conditional estimate of operator-declared nonoverlapping documented activities only. Not actual expenditure, a lower bound on total spending, or evidence of illegality.'}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('input',type=Path);p.add_argument('output',type=Path);a=p.parse_args();a.output.write_text(json.dumps(estimate(json.loads(a.input.read_text())),indent=2)+'\n')
if __name__=='__main__':main()
