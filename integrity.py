#!/usr/bin/env python3
"""CivicLens v13: offline, conditional documentary reconciliation.

Only aggregate public counts. No outcome calls, fraud inference or legal certification.
Certificates reproduce arithmetic and the supplied provenance declarations, not truth.
"""
import argparse
import hashlib
import json
import re
from fractions import Fraction
from pathlib import Path

SCHEMA = 'civiclens.integrity.v1'
LIMITS = [
    'All conclusions are conditional on supplied records, scope, units and assumptions.',
    'Provenance roots are declared, not authenticated. Distinct roots do not prove independent acquisition.',
    'A digest proves content consistency only; externally retained digests are required to detect wholesale replacement.',
    'Missing or conflicting observations are unknown, never assumed zero.',
    'No conclusion about intent, electoral outcome, legal compliance or physical ballots is made.'
]

def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')

def digest(x):
    return hashlib.sha256(canonical(x)).hexdigest()

def count(x):
    if type(x) is not int or not 0 <= x <= 10**15:
        raise ValueError('expected a nonnegative integer count <= 10^15')
    return x

def label(x):
    if not isinstance(x, str) or not x.strip() or len(x) > 250:
        raise ValueError('invalid label')
    return x

def index(rows, key='id'):
    out = {}
    for r in rows:
        k = label(r[key])
        if k in out:
            raise ValueError('duplicate identifier: ' + k)
        out[k] = r
    return out

def provenance(nodes):
    """Declared lineage, merged for equal object hashes even across publishers."""
    n = index(nodes)
    roots, active = {}, set()
    def visit(k):
        if k in active:
            raise ValueError('provenance cycle')
        if k in roots:
            return roots[k]
        if k not in n:
            raise ValueError('unknown provenance node: ' + k)
        active.add(k)
        row = n[k]
        h = row.get('sha256')
        if h is not None and (not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}', h)):
            raise ValueError('invalid object hash')
        parents = row.get('parents', [])
        if not isinstance(parents, list) or len(set(parents)) != len(parents):
            raise ValueError('invalid parents')
        if parents:
            r = set().union(*(visit(p) for p in parents))
        else:
            # Unspecified origin is not counted as separate corroboration.
            origin = row.get('origin')
            r = {'declared:' + label(origin)} if origin else {'unknown'}
        roots[k] = r
        active.remove(k)
        return r
    for k in n:
        visit(k)
    # Same bytes are shared evidence; propagate linkage through descendants.
    byhash = {}
    for k, v in n.items():
        if v.get('sha256'):
            byhash.setdefault(v['sha256'], []).append(k)
    # Union-find over labels, identical bytes imply shared documentary lineage.
    uf = {}
    def find(k):
        while k in uf:
            k = uf[k]
        return k
    for ids in byhash.values():
        allroots = sorted(set().union(*(roots[k] for k in ids)), key=lambda k:(k != "unknown",k))
        if allroots:
            first = find(allroots[0])
            for x in allroots[1:]:
                other = find(x)
                if other != first:
                    uf[other] = first
    return {k: sorted({find(x) for x in v}) for k,v in sorted(roots.items())}

def fraction_round_percent(n, d, decimals):
    if d == 0:
        return None
    # Exact rational arithmetic; nonnegative round-half-up.
    v = Fraction(n * 100 * 10**decimals, d)
    return (2*v.numerator + v.denominator) // (2*v.denominator)

def evaluate(data):
    if data.get('schema') != SCHEMA:
        raise ValueError('unsupported schema')
    label(data['scope'])
    roots = provenance(data['sources'])
    units = index(data['units'])
    if not units:
        raise ValueError('empty roster')
    metrics = data['metrics']
    if not metrics or len(set(metrics)) != len(metrics):
        raise ValueError('invalid metrics')
    for m in metrics:
        label(m)
    observations = {}
    for u, row in units.items():
        for m, bound in row.get('caps', {}).items():
            if m not in metrics or bound['source'] not in roots:
                raise ValueError('unrecognized cap metric or source')
            count(bound['max'])
    for o in data['observations']:
        k = (o['unit'],o['metric'])
        if k[0] not in units or k[1] not in metrics or o['source'] not in roots:
            raise ValueError('out of scope observation')
        count(o['value'])
        observations.setdefault(k, []).append(o)
    intervals, conflicts, aggregates = {}, [], {}
    for m in sorted(metrics):
        lo, hi, exact, missing, disputed = 0, 0, 0, 0, 0
        for u, row in sorted(units.items()):
            obs = observations.get((u,m), [])
            values = sorted({o['value'] for o in obs})
            cap = row.get('caps',{}).get(m,{}).get('max')
            # A contradictory bound cannot be used to narrow anything.
            cap_conflict = cap is not None and any(v > cap for v in values)
            if len(values)==1 and not cap_conflict:
                a=b=values[0]; exact+=1; status='reported_exact'
            else:
                a,b=0,(None if cap_conflict else cap)
                status='conflicting' if len(values)>1 or cap_conflict else 'missing'
                if status=='conflicting':
                    disputed+=1
                    conflicts.append({'unit':u,'metric':m,'values':values,'cap':cap,'cap_conflict':cap_conflict})
                else:
                    missing+=1
            intervals[(u,m)] = (a,b)
            lo+=a
            hi=None if hi is None or b is None else hi+b
        aggregates[m]={'min':lo,'max':hi,'reported_exact_units':exact,'missing_units':missing,'conflicting_units':disputed}
    reconciliations=[]
    for t in data.get('totals',[]):
        m=t['metric']; v=count(t['value'])
        if m not in aggregates or t['source'] not in roots:
            raise ValueError('unknown total metric or source')
        a,b=aggregates[m]['min'],aggregates[m]['max']
        # A roster must be explicitly declared complete before comparing whole-scope totals.
        status='undetermined'
        if data.get('roster_complete') is True:
            if v<a or (b is not None and v>b): status='outside_conditional_bounds'
            elif a==b==v: status='arithmetic_reconciles'
            else: status='compatible_not_verified'
        reconciliations.append({'metric':m,'source':t['source'],'reported':v,'min':a,'max':b,'status':status})
    checks=[]
    for c in data.get('checks',[]):
        cid=label(c['id']); u=c['unit']; op=c['op']
        if u not in units:
            raise ValueError('unknown check unit')
        def val(m):
            if m not in metrics: raise ValueError('unknown check metric')
            a,b=intervals[(u,m)]
            return a if a==b else None
        operands=[val(m) for m in c['inputs']]
        if op in ('sum_eq','le'):
            if (op=='sum_eq' and len(operands)<3) or (op=='le' and len(operands)!=2):
                raise ValueError('wrong operand count')
            actual=None if None in operands else (sum(operands[:-1]) if op=='sum_eq' else operands[0])
            expected=operands[-1]
            status='undetermined' if actual is None or expected is None else ('arithmetic_reconciles' if (actual==expected if op=='sum_eq' else actual<=expected) else 'documentary_inconsistency')
            result={'computed':actual,'reported_or_limit':expected}
        elif op=='percent_eq':
            if len(operands)!=2 or type(c['decimals']) is not int or not 0<=c['decimals']<=6: raise ValueError('invalid percent check')
            expected=count(c['reported_scaled'])
            actual=None if None in operands else fraction_round_percent(*operands,c['decimals'])
            status='undetermined' if actual is None else ('arithmetic_reconciles' if actual==expected else 'documentary_inconsistency')
            result={'computed_scaled':actual,'reported_scaled':expected,'decimals':c['decimals']}
        else: raise ValueError('unknown operation')
        checks.append({'id':cid,'unit':u,'op':op,'input_metrics':c['inputs'],'operands':operands,'status':status,**result})
    index(checks)
    return {'scope':data['scope'],'roster_complete_declared':data.get('roster_complete') is True,'units':len(units),'declared_provenance_roots':roots,'aggregate_bounds':aggregates,'conflicts':conflicts,'reconciliations':reconciliations,'checks':checks,'limitations':LIMITS}

def certificate(data):
    content={'schema':SCHEMA,'input':data,'result':evaluate(data)}
    return {**content,'sha256':digest(content)}

def verify(cert, expected=None):
    try:
        rebuilt=certificate(cert['input'])
        return canonical(rebuilt)==canonical(cert) and (expected is None or rebuilt['sha256']==expected)
    except (KeyError,TypeError,ValueError,RecursionError):
        return False

def read(path):
    # Reject duplicate JSON keys rather than silently replacing them.
    def pairs(items):
        d={}
        for k,v in items:
            if k in d: raise ValueError('duplicate JSON key: '+k)
            d[k]=v
        return d
    return json.loads(Path(path).read_text(encoding='utf-8'),object_pairs_hook=pairs)

def write(path,obj):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(p.suffix+'.tmp'); tmp.write_text(json.dumps(obj,indent=2,ensure_ascii=False,allow_nan=False)+'\n',encoding='utf-8'); tmp.replace(p)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    s=p.add_subparsers(dest='cmd',required=True)
    a=s.add_parser('prove'); a.add_argument('input'); a.add_argument('output')
    a=s.add_parser('verify'); a.add_argument('certificate'); a.add_argument('--expected-sha256')
    args=p.parse_args()
    if args.cmd=='prove':
        c=certificate(read(args.input)); write(args.output,c); print(c['sha256']); return 0
    ok=verify(read(args.certificate),args.expected_sha256); print('Arithmetic and package consistent' if ok else 'Verification FAILED'); return 0 if ok else 1

if __name__=='__main__':
    raise SystemExit(main())
