"""Election spending research, not a determination of legality. Exact NGN kobo.
Inputs: reviewed structured documentary extracts and explicit source/record references.
No amounts are invented by AI. No automatic publication of transaction-level data.
"""
import argparse, collections, hashlib, json, re
from pathlib import Path
from datetime import date
from decimal import Decimal
ROOT=Path(__file__).parent/'research'
STAGES=('proposal','appropriation','release','reported_balance','award','payment','refund','internal_transfer')
ID=re.compile(r'^[A-Za-z0-9_.:/-]{1,160}$')

def money(s):
    if type(s)!=str or not re.fullmatch(r'(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,2})?',s): raise ValueError('money must be an exact unsigned decimal string, NGN')
    return int(Decimal(s)*100)
def fmt(k): return f'{Decimal(k)/100:,.2f}'
def digest(x): return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def valid_id(x): return type(x)==str and bool(ID.fullmatch(x))
def valid_date(x):
    if type(x)!=str or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',x): raise ValueError('invalid date')
    date.fromisoformat(x)

def audit(data):
    if data.get('currency')!='NGN' or not valid_id(data.get('scope')): raise ValueError('invalid scope/currency')
    if not isinstance(data.get('sources'),dict) or not isinstance(data.get('records'),list): raise ValueError('invalid data')
    sources=data['sources']; groups=collections.defaultdict(list)
    for k,v in sources.items():
        if not valid_id(k) or not isinstance(v,dict) or not isinstance(v.get('url'),str) or not v['url'].startswith('https://') or not v.get('locator'): raise ValueError('invalid evidence reference')
    for r in data['records']:
        if not isinstance(r,dict) or set(r)-{'id','stage','amount','source','locator','as_of','account','contract','category'}: raise ValueError('unknown record field')
        if not valid_id(r.get('id')) or r.get('stage') not in STAGES or r.get('source') not in sources or not r.get('locator'): raise ValueError('invalid record')
        valid_date(r.get('as_of')); money(r.get('amount'))
        for key in ('account','contract','category'):
            if key in r and not valid_id(r[key]): raise ValueError('invalid grouping identifier')
        groups[r['id']].append(r)
    accepted={}; conflicts=[]; duplicate_copies=0
    for id,rows in sorted(groups.items()):
        # Same ID represents the same event; different versions/amounts are not silently merged.
        values={tuple(r.get(k) if k!='amount' else money(r[k]) for k in ('stage','amount','as_of','account','contract','category')) for r in rows}
        if len(values)!=1:
            conflicts.append({'id':id,'observations':rows});continue
        accepted[id]=rows[0];duplicate_copies+=len(rows)-1
    checks=[]
    for c in data.get('checks',[]):
        if set(c)!={'id','left','right'} or not valid_id(c['id']): raise ValueError('invalid check')
        sides=[]
        for side in ('left','right'):
            terms=c[side]
            if not isinstance(terms,list) or not terms: raise ValueError('invalid terms')
            ids=set(); total=0; missing=[]
            for term in terms:
                if type(term)!=list or len(term)!=2: raise ValueError('invalid term')
                rid,sign=term
                if not valid_id(rid) or type(sign)!=int or sign not in (-1,1) or rid in ids: raise ValueError('duplicate/invalid term')
                ids.add(rid)
                if rid not in accepted: missing.append(rid)
                else: total+=sign*money(accepted[rid]['amount'])
            sides.append((total,missing))
        missing=sides[0][1]+sides[1][1]
        delta=None if missing else sides[0][0]-sides[1][0]
        checks.append({'id':c['id'],'status':'undetermined' if missing else 'reconciled' if delta==0 else 'documentary_difference','delta_kobo':delta,'missing_or_conflicting_ids':missing,'formula':{'left':c['left'],'right':c['right']}})
    # No appropriation + release + payment double-count. Only transaction events are used below.
    paid=[r for r in accepted.values() if r['stage']=='payment']; refunds=[r for r in accepted.values() if r['stage']=='refund']
    def total(rows): return sum(money(r['amount']) for r in rows) if rows else None
    p,f=total(paid),total(refunds)
    net=None if p is None else p-(f or 0)
    # A snapshot is not a comprehensive total; unknown transactions and internal transfers excluded.
    contracts=[]
    for contract in sorted({r['contract'] for r in accepted.values() if r.get('contract')}):
        rr=[r for r in accepted.values() if r.get('contract')==contract]
        awards=[r for r in rr if r['stage']=='award']; pp=[r for r in rr if r['stage']=='payment']; ff=[r for r in rr if r['stage']=='refund']; ppv=total(pp); ffv=total(ff)
        excess=None if len(awards)!=1 or ppv is None else max(0,ppv-(ffv or 0)-money(awards[0]['amount']))
        contracts.append({'contract':contract,'award_records':len(awards),'recorded_payment_kobo':ppv,'recorded_refund_kobo':ffv,'apparent_excess_kobo':excess,'note':'Documentary risk indicator only; amendments, scope and timing require review.'})
    # Explicit, reviewer-supplied scenario parameters. Never aggregate overlapping exposure scenarios.
    scenarios=[]
    for s in data.get('scenarios',[]):
        if set(s)!={'id','payment_id','quantity','unit_low','unit_high','benchmark_source','assumptions'} or not valid_id(s['id']) or type(s['quantity'])!=int or not 0<s['quantity']<=10**9 or s['benchmark_source'] not in sources or not isinstance(s['assumptions'],str) or not s['assumptions'].strip(): raise ValueError('invalid estimate scenario')
        low,high=money(s['unit_low']),money(s['unit_high']); r=accepted.get(s['payment_id'])
        if low>high or r is None or r['stage']!='payment': raise ValueError('invalid scenario reference')
        actual=money(r['amount']); q=s['quantity']
        scenarios.append({'id':s['id'],'payment_id':s['payment_id'],'low_excess_kobo':max(0,actual-q*high),'high_excess_kobo':max(0,actual-q*low),'benchmark_cost_kobo':[q*low,q*high],'assumptions':s['assumptions'],'benchmark_source':s['benchmark_source'],'status':'conditional_estimate_not_illegal_spending'})
    # Documentary determinations must be individually mapped to disjoint payment events.
    # This records the cited authority's assessment; it does not authenticate the document or issue a legal opinion.
    determinations=[]; seen=set()
    for x in data.get('determinations',[]):
        if set(x)!={'payment_id','status','amount','source','locator','reviewer','as_of'} or x['status'] not in ('audit_questioned','final_unlawful_determination','compliance_confirmed') or x['source'] not in sources or not all(isinstance(x[k],str) and x[k].strip() for k in ('locator','reviewer')): raise ValueError('invalid reviewed determination')
        valid_date(x['as_of']); r=accepted.get(x['payment_id']); amt=money(x['amount'])
        if not r or r['stage']!='payment' or amt>money(r['amount']) or x['payment_id'] in seen: raise ValueError('missing, overlapping or excess determination')
        seen.add(x['payment_id']);determinations.append(dict(x,amount_kobo=amt))
    def determined(status):
        amounts=[x['amount_kobo'] for x in determinations if x['status']==status]
        return sum(amounts) if amounts else None
    return {'schema':'civiclens.finance.v1','scope':data['scope'],'currency':'NGN','input_digest':digest(data),'records':len(data['records']),'distinct_nonconflicting_records':len(accepted),'duplicate_copies':duplicate_copies,'conflicts':conflicts,'checks':checks,'recorded_payment_kobo':p,'recorded_refund_kobo':f,'recorded_net_payment_kobo':net,'payment_coverage':'unknown','actual_total_spent_kobo':None,'legally_determined_unlawful_spend_kobo':determined('final_unlawful_determination'),'legally_verified_compliant_spend_kobo':determined('compliance_confirmed'),'reported_audit_questioned_kobo':determined('audit_questioned'),'reviewed_determinations':determinations,'contract_checks':contracts,'conditional_exposure_scenarios':scenarios,'limitations':'Secondary/documentary observations only. Amounts allocated, released, awarded and paid are different. No inference of illegality; imported determinations require external authentication. No total of overlapping scenarios, no national spend estimate without coverage evidence. Recorded payment total excludes transfers and conflicting IDs; missing refunds may affect net.'}

def historical(): return audit(json.loads((ROOT/'nigeria_2023_finance.json').read_text()))
def public_summary():
    data=json.loads((ROOT/'nigeria_2023_finance.json').read_text());r=audit(data)
    vals={x['id']:money(x['amount']) for x in data['records']}
    return {'scope':r['scope'],'approved_budget_kobo':vals['approved-total'],'reported_releases_kobo':vals['release-total'],'reported_table_outstanding_kobo':vals['balance-table'],'reported_narrative_outstanding_kobo':vals['balance-narrative'],'checks':r['checks'],'actual_total_spent_kobo':None,'legally_determined_unlawful_spend_kobo':None,'sources':data['sources'],'limitations':r['limitations']+' Source PDF indexed text inspected; page screenshot unavailable, confirm visually before external publication.'}
def pages(wrap,E,base,title):
    s=public_summary(); body='<h1>Historical election funding reconciliation</h1><p>'+E(s['limitations'])+'</p><table><thead><tr><th>Measure</th><th>NGN</th></tr></thead><tbody>'
    for label,key in [('Approved budget','approved_budget_kobo'),('Reported releases','reported_releases_kobo'),('Table outstanding','reported_table_outstanding_kobo'),('Narrative outstanding','reported_narrative_outstanding_kobo')]: body+='<tr><td>'+E(label)+'</td><td>'+E(fmt(s[key]))+'</td></tr>'
    body+='</tbody></table><p>Actual total paid and legally determined unlawful expenditure: not established.</p><p><a href="data/historical-finance.json">Download calculations and source references</a></p>'
    return {'historical-finance.html':wrap('Historical funding reconciliation',s['limitations'],body,'',base,'historical-finance.html',title),'data/historical-finance.json':json.dumps(s,indent=2)}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,default=ROOT/'nigeria_2023_finance.json');p.add_argument('--output',type=Path);a=p.parse_args();out=json.dumps(audit(json.loads(a.input.read_text())),indent=2)+'\n'
    if a.output: a.output.write_text(out)
    else: print(out,end='')
if __name__=='__main__': main()
