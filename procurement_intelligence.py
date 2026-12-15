"""Private public OCDS JSONL import and exact-value screening. No automated legal findings."""
import argparse,collections,gzip,hashlib,json,re
from decimal import Decimal,InvalidOperation
from pathlib import Path
import finance_audit as F
import review_archive as AR
MAX_LINE=8*1024*1024
LIMIT='Documentary leads only; shared published corporate identifiers do not establish misconduct. Awards are not payments; no private banking information or identity inference.'

def val(x):
    if not isinstance(x,dict) or x.get('currency')!='NGN':return None
    v=x.get('amount')
    if type(v) not in (int,Decimal,str):return None
    try:
        if type(v)==Decimal and (not v.is_finite() or v<0 or v>=10**18 or v.as_tuple().exponent < -2):return None
        return F.money(format(v,'f') if type(v)==Decimal else str(v))
    except (ValueError,InvalidOperation):return None

def org(p):
    i=p.get('identifier') or {}
    if not isinstance(i,dict):return None
    s,k=i.get('scheme'),i.get('id')
    if s in ('NG-CAC','NG-CAC-RC') and isinstance(k,str) and re.fullmatch(r'[A-Za-z0-9 -]{1,80}',k):return s+':'+k
    return None

def unique(pairs):
    d={}
    for k,v in pairs:
        if k in d:raise ValueError('duplicate JSON key')
        d[k]=v
    return d

def scan(path,workspace):
    path=Path(path);h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1<<20),b''):h.update(block)
    sha=h.hexdigest();groups=collections.defaultdict(list);bad=0
    with (gzip.open if path.suffix=='.gz' else open)(path,'rb') as f:
        n=0
        while True:
            raw=f.readline(MAX_LINE+1)
            if not raw:break
            n+=1
            if len(raw)>MAX_LINE:raise ValueError('oversized line; import aborted, retain original file')
            try:
                r=json.loads(raw,parse_float=Decimal,object_pairs_hook=unique,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite')))
                if not isinstance(r,dict) or not F.valid_id(r.get('ocid')) or not F.valid_id(r.get('id')):raise ValueError('missing release identity')
                if any(not isinstance(r.get(k,[]),list) or any(not isinstance(x,dict) for x in r.get(k,[])) for k in ('awards','contracts','parties')):raise ValueError('malformed collection')
            except (ValueError,UnicodeError,TypeError,InvalidOperation) as exc:
                AR.record(workspace,'procurement_rejected_row',type(exc).__name__,{'raw_hex':raw.hex(),'source_sha256':sha,'line':n});bad+=1;continue
            groups[r['ocid']].append((n,hashlib.sha256(raw).hexdigest(),r))
    leads=[];links=[];scope=[];conflicts=[];missing=[]
    for ocid,versions in sorted(groups.items()):
        if len({v[1] for v in versions})!=1:conflicts.append({'ocid':ocid,'lines':[v[0] for v in versions]});continue
        n,_,r=versions[0];ps=r.get('parties',[]);ids=[p.get('id') for p in ps]; awards=r.get('awards',[]);contracts=r.get('contracts',[])
        def valid_ids(ids):return all(F.valid_id(i) for i in ids) and len(set(ids))==len(ids)
        if not all(valid_ids(v) for v in (ids,[a.get('id') for a in awards],[c.get('id') for c in contracts])):conflicts.append({'ocid':ocid,'reason':'ambiguous record identifiers'});continue
        parties=dict(zip(ids,ps));buyer=r.get('buyer') or {};name=buyer.get('name','') if isinstance(buyer,dict) else ''
        bc='INEC_name_candidate' if isinstance(name,str) and name.strip().casefold() in ('inec','independent national electoral commission') else 'other_or_unknown'
        scope.append({'ocid':ocid,'line':n,'buyer_class':bc})
        def lead(code,**fields):leads.append({'ocid':ocid,'line':n,'code':code,**fields,'status':'review_required'})
        tender=r.get('tender') or {}
        if isinstance(tender,dict) and type(tender.get('numberOfTenderers')) is int and tender['numberOfTenderers']==1:lead('single_recorded_tenderer')
        for a in awards:
            ss=a.get('suppliers') or []
            if not isinstance(ss,list):continue
            for s in ss:
                if not isinstance(s,dict) or not F.valid_id(s.get('id')):continue
                o=org(parties.get(s['id'],{}))
                if o:links.append({'ocid':ocid,'award_id':a['id'],'corporate_id':o,'buyer_class':bc,'line':n})
        for c in contracts:
            cv=val(c.get('value'));impl=c.get('implementation') or {};tx=impl.get('transactions',[]) if isinstance(impl,dict) else None
            if not isinstance(tx,list) or not tx or any(not isinstance(t,dict) for t in tx):missing.append({'ocid':ocid,'contract_id':c['id'],'reason':'no usable transaction list'});continue
            amounts=[val(t.get('value')) for t in tx]
            if not valid_ids([t.get('id') for t in tx]) or cv is None or any(a is None for a in amounts):missing.append({'ocid':ocid,'contract_id':c['id'],'reason':'ambiguous transaction identity, currency or amount'});continue
            if sum(amounts)>cv:lead('recorded_transaction_value_exceeds_contract',contract_id=c['id'],contract_kobo=cv,transactions_kobo=sum(amounts),difference_kobo=sum(amounts)-cv)
    by=collections.defaultdict(set)
    for l in links:by[l['corporate_id']].add(l['ocid'])
    return {'schema':'civiclens.procurement_intelligence.v1','source_sha256':sha,'accepted_rows':sum(map(len,groups.values())),'rejected_rows':bad,'processes':len(groups),'conflicts':conflicts,'scope':scope,'corporate_links':links,'cross_process_corporate_ids':{k:sorted(v) for k,v in by.items() if len(v)>1},'leads':leads,'missing_transaction_evidence':missing,'limitations':LIMIT}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('workspace',type=Path);p.add_argument('file',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--confirm-public-reuse',action='store_true',required=True);a=p.parse_args();a.output.write_text(json.dumps(scan(a.file,a.workspace),indent=2)+'\n')
if __name__=='__main__':main()
