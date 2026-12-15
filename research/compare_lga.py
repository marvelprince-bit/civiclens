#!/usr/bin/env python3
"""Replicate state-level four-party subtotal comparison from locally acquired CSVs.
Do not infer election outcomes. No implicit normalization of malformed counts.
"""
import argparse,csv,json,re,hashlib
from collections import defaultdict,Counter
from pathlib import Path
PARTIES=('APC','LP','PDP','NNPP')
def norm(s):
    s=re.sub('[^A-Z]','',s.upper())
    return 'FCT' if s in ('ABUJAFCT','FCTABUJA','FEDERALCAPITALTERRITORY','ABUJA') else s
def n(s):
    s=s.strip()
    if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)',s): return None
    return int(s.replace(',',''))
def table(p):
    with open(p,encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))
def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def compare(a,b):
    groups=defaultdict(list);seen=set()
    for r in table(a):
        k=norm(r['State']); ident=(k,r['LGA'].strip().upper())
        if ident in seen: raise ValueError('duplicate LGA label: '+str(ident))
        seen.add(ident);v=[n(r[p]) for p in PARTIES];groups[k].append(None if None in v else sum(v))
    rows=[];used=set()
    for r in table(b):
        k=norm(r['STATE'])
        if k=='AGGREGATE': continue
        if k in used: raise ValueError('duplicate state: '+k)
        used.add(k); v=[n(r[p]) for p in PARTIES];t=None if None in v else sum(v)
        g=groups.get(k,[]); l=sum(g) if g and None not in g else None
        status='unparsed' if l is None or t is None else 'reconciles' if l==t else 'source_difference'
        rows.append({'state':k,'lga_rows':len(g),'lga_four_party_sum':l,'state_four_party_sum':t,'delta':None if l is None or t is None else l-t,'status':status})
    return {'sha256':[sha(a),sha(b)],'lga_rows':len(seen),'unmatched_states':sorted(set(groups)-used),'states':rows,'status_counts':dict(Counter(r['status'] for r in rows)),'limitations':'Documentary subtotals only. No conclusion about intent or outcome.'}
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('lga_csv');p.add_argument('state_csv');p.add_argument('output');a=p.parse_args();Path(a.output).write_text(json.dumps(compare(a.lga_csv,a.state_csv),indent=2)+'\n')
