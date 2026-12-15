"""Restricted documentary fund-flow investigation. No automatic legal conclusions.
Exact NGN kobo; explicit links only, never infer tracing through pooled money.
"""
import argparse, json, collections
from pathlib import Path
from finance_audit import money, valid_id, digest, valid_date
ROOT=Path(__file__).parent/'research'
KINDS={'fund_release','onward_transfer','final_payment','repayment'}
EVIDENCE={'official_audit','official_ledger','payment_record','other_document'}
QUESTIONS=('original appropriation and purpose','transfer or virement authority','CBN or treasury settlement confirmation','recipient receipt and ledger entry','onward payments and ultimate institutional recipients','contract delivery and expenditure evidence','repayment or recovery records','audit response and final disposition')

def trace(data):
    if data.get('currency')!='NGN' or not valid_id(data.get('scope')): raise ValueError('invalid scope/currency')
    src=data['sources']; funds=data['funds']; records=data['observations']; links=data.get('links',[])
    for k,s in src.items():
        if not valid_id(k) or not s['url'].startswith('https://') or s['type'] not in EVIDENCE or not s['locator']: raise ValueError('invalid source')
    for k,f in funds.items():
        if not valid_id(k) or not f['name'] or not f['intended_purpose'] or f['source'] not in src: raise ValueError('invalid fund')
    groups=collections.defaultdict(list)
    for r in records:
        if set(r)!={'id','kind','fund','sender','recipient','amount','purpose','mandate','date_literal','source','locator','authorization','audit_position'}: raise ValueError('unexpected observation fields')
        if not valid_id(r['id']) or r['kind'] not in KINDS or r['fund'] not in funds or r['source'] not in src: raise ValueError('invalid observation')
        if not all(isinstance(r[k],str) and r[k].strip() for k in ('sender','recipient','purpose','mandate','date_literal','locator','authorization','audit_position')): raise ValueError('missing documentary attribute')
        money(r['amount']);groups[r['id']].append(r)
    accepted={};conflicts=[]
    for rid,rows in sorted(groups.items()):
        fields=('kind','fund','sender','recipient','amount','purpose','mandate','date_literal','authorization','audit_position')
        if len({tuple(money(r[k]) if k=='amount' else r[k] for k in fields) for r in rows})!=1: conflicts.append({'id':rid,'observations':rows});continue
        accepted[rid]=rows[0]
    # A mandate may fund multiple different accounts; do not assume uniqueness by mandate alone.
    # Duplicate or ambiguous event identities within a fund must be resolved before counting.
    signatures=collections.defaultdict(list)
    for rid,r in accepted.items(): signatures[(r['fund'],r['kind'],r['mandate'],r['sender'],r['recipient'],money(r['amount']))].append(rid)
    for ids in signatures.values():
        if len(ids)>1:
            conflicts.append({'ambiguous_event_ids':ids,'observations':[accepted.pop(i) for i in ids]})
    incoming=collections.defaultdict(int); outgoing=collections.defaultdict(int);edges=collections.defaultdict(list);seen=set()
    for l in links:
        if set(l)!={'from','to','amount','source','locator'} or l['source'] not in src or not l['locator']: raise ValueError('invalid explicit allocation evidence')
        a,b=l['from'],l['to']; v=money(l['amount'])
        if a not in accepted or b not in accepted or a==b or (a,b) in seen or v<=0: raise ValueError('invalid or ambiguous link')
        p,q=accepted[a],accepted[b]
        if p['kind'] not in ('fund_release','onward_transfer') or q['kind']=='fund_release' or p['fund']!=q['fund'] or p['recipient']!=q['sender']: raise ValueError('incompatible funds or institutional flow')
        seen.add((a,b));incoming[b]+=v;outgoing[a]+=v;edges[a].append(b)
        if incoming[b]>money(q['amount']) or outgoing[a]>money(p['amount']): raise ValueError('allocation exceeds documentary amount')
    visiting=set();done=set()
    def visit(n):
        if n in visiting: raise ValueError('circular allocation')
        if n in done:return
        visiting.add(n)
        for child in edges[n]:visit(child)
        visiting.remove(n);done.add(n)
    for n in accepted:visit(n)
    # Only root releases count as reported source transfers. Downstream payments cannot be added to them.
    roots=[r for r in accepted.values() if r['kind']=='fund_release'];byfund=collections.defaultdict(int);byrecipient=collections.defaultdict(int)
    cases=[]
    for r in roots:
        rid=r['id'];amt=money(r['amount']);byfund[r['fund']]+=amt;byrecipient[r['recipient']]+=amt
        cases.append({'id':rid,'fund':r['fund'],'reported_recipient':r['recipient'],'reported_release_kobo':amt,'explicitly_linked_next_step_kobo':outgoing[rid],'untraced_next_step_kobo':amt-outgoing[rid],'required_checks':[{'question':q,'status':'pending_review'} for q in QUESTIONS]})
    # Downstream links are not proof of actual bank settlement or full ultimate allocation.
    # Never label untraced balance loss, stolen money, or outstanding debt.
    return {'schema':'civiclens.fund_trace.v1','scope':data['scope'],'input_digest':digest(data),'source_count':len(src),'reported_root_transfer_kobo':sum(byfund.values()) if roots else None,'reported_by_fund_kobo':dict(byfund),'reported_by_recipient_kobo':dict(byrecipient),'root_cases':cases,'conflicts':conflicts,'explicit_links':links,'recorded_final_payment_kobo':sum(money(r['amount']) for r in accepted.values() if r['kind']=='final_payment') if any(r['kind']=='final_payment' for r in accepted.values()) else None,'recorded_repayment_kobo':sum(money(r['amount']) for r in accepted.values() if r['kind']=='repayment') if any(r['kind']=='repayment' for r in accepted.values()) else None,'actual_total_spending_kobo':None,'legally_established_unlawful_kobo':None,'limitations':'Reported observations, not independently authenticated transactions. Unknown downstream links and repayment are not proof of loss. No inference through pooled accounts. No claim of completeness, personal liability, or legality. All required checks remain pending independent review.'}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,default=ROOT/'nigeria_2015_special_funds.json');p.add_argument('--output',type=Path);a=p.parse_args();out=json.dumps(trace(json.loads(a.input.read_text())),indent=2)+'\n'
    if a.output:a.output.write_text(out)
    else:print(out,end='')
if __name__=='__main__':main()
