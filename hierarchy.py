#!/usr/bin/env python3
"""Exact integer interval propagation for documentary accounting, not outcome certification.
A contradiction is sound conditional on supplied bounds/rules. A non-contradiction is not feasibility.
Only a complete checked integer witness establishes feasibility of these specific constraints.
"""
import argparse, collections
from integrity import canonical, digest, read, write, count, label
SCHEMA='civiclens.hierarchy.v1'

def model(data):
    if data.get('schema')!=SCHEMA: raise ValueError('schema')
    label(data['scope'])
    variables={}
    for row in data['variables']:
        k=label(row['id']); lo=count(row.get('min',0)); hi=row.get('max')
        if hi is not None: hi=count(hi)
        if k in variables or (hi is not None and lo>hi): raise ValueError('duplicate or invalid bounds')
        variables[k]=(lo,hi)
    if not variables: raise ValueError('empty model')
    rules={}
    for row in data['constraints']:
        k=label(row['id']); terms=row['terms']; op=row['op']; rhs=row.get('rhs',0)
        if k in rules or op not in ('eq','le') or type(rhs) is not int or abs(rhs)>10**15: raise ValueError('invalid rule')
        if not isinstance(terms,dict) or not terms or any(v not in variables or type(c) is not int or c not in (-1,1) for v,c in terms.items()): raise ValueError('invalid terms')
        rules[k]=(terms,op,rhs)
    return variables,rules

def solve(data, max_steps=2000000):
    b,rules=model(data); adj=collections.defaultdict(list)
    for k,(terms,op,rhs) in rules.items():
        for v in terms: adj[v].append(k)
    q=collections.deque(rules); pending=set(rules); steps=0; conflict=None
    while q and steps<max_steps and conflict is None:
        k=q.popleft(); pending.remove(k); steps+=1
        terms,op,rhs=rules[k]
        for sign in (1,-1) if op=='eq' else (1,):
            # sum(sign*c*x) <= sign*rhs; minima of individual terms.
            a={v:sign*c for v,c in terms.items()}; target=sign*rhs
            mins={v:(b[v][0] if c==1 else (None if b[v][1] is None else -b[v][1])) for v,c in a.items()}
            unknown=sum(x is None for x in mins.values()); s=sum(x for x in mins.values() if x is not None)
            if unknown==0 and s>target:
                conflict={'constraint':k,'direction':sign,'minimum_lhs':s,'rhs':target}; break
            for v,c in a.items():
                oldlo,oldhi=b[v]; m=mins[v]
                if unknown-(m is None)>0: continue
                limit=target-s+(m if m is not None else 0)
                lo,hi=(oldlo,limit if oldhi is None else min(oldhi,limit)) if c==1 else (max(oldlo,-limit),oldhi)
                if hi is not None and lo>hi:
                    conflict={'constraint':k,'direction':sign,'variable':v,'derived_min':lo,'derived_max':hi}; break
                if (lo,hi)!=b[v]:
                    b[v]=(lo,hi)
                    for j in adj[v]:
                        if j not in pending: q.append(j); pending.add(j)
            if conflict: break
    witness={v:lo for v,(lo,hi) in b.items()}
    valid=not conflict and check_witness(data,witness)
    status='conditional_inconsistency' if conflict else ('feasible_witness' if valid else 'undetermined')
    return {'status':status,'bounds':{v:list(x) for v,x in b.items()},'conflict':conflict,'witness':witness if valid else None,'steps':steps,'propagation_complete':not q and not conflict,'limits':'Conditional on supplied documentary values, rules and complete scope assertions. Feasibility is not authenticity. No inference of intent or outcome.'}

def check_witness(data,witness):
    b,rules=model(data)
    if set(witness)!=set(b): return False
    for v,(lo,hi) in b.items():
        x=witness[v]
        if type(x) is not int or x<lo or (hi is not None and x>hi): return False
    for terms,op,rhs in rules.values():
        z=sum(c*witness[v] for v,c in terms.items())
        if (op=='eq' and z!=rhs) or (op=='le' and z>rhs): return False
    return True

def certificate(data):
    x={'input':data,'result':solve(data)}; return {**x,'sha256':digest(x)}
def verify(cert,expected=None):
    try: return canonical(certificate(cert['input']))==canonical(cert) and (expected is None or cert['sha256']==expected)
    except (ValueError,TypeError,KeyError,RecursionError): return False

def build(scope, rows, groups, metrics, accounting=True, sources=None):
    """rows maps node -> metric -> exact value or [lo,hi]. groups are explicitly exhaustive.
    No implicit groups. A child cannot belong to multiple groups; cycles rejected.
    """
    if len(metrics)!=len(set(metrics)) or not metrics: raise ValueError('metrics')
    parent={}
    for p,children in groups.items():
        if p not in rows or not children or len(children)!=len(set(children)): raise ValueError('invalid group')
        for child in children:
            if child not in rows or child==p or child in parent: raise ValueError('invalid child')
            parent[child]=p
    for child in parent:
        seen=set(); v=child
        while v in parent:
            if v in seen: raise ValueError('cycle')
            seen.add(v); v=parent[v]
    vs=[]; cs=[]
    def key(n,m): return n+'::'+m
    for n,record in rows.items():
        if '::' in n or any('::' in m for m in metrics): raise ValueError('reserved delimiter')
        if set(record)-set(metrics): raise ValueError('unknown metric')
        for m in metrics:
            val=record.get(m,[0,None]); lo,hi=(val,val) if type(val) is int else val
            vs.append({'id':key(n,m),'min':lo,'max':hi})
        if accounting:
            if {'valid','rejected','cast'}<=set(metrics): cs.append({'id':n+':ballots','op':'eq','terms':{key(n,'valid'):1,key(n,'rejected'):1,key(n,'cast'):-1}})
            for a,b in [('cast','registered'),('cast','accredited'),('accredited','registered'),('collected','registered')]:
                if {a,b}<=set(metrics): cs.append({'id':n+':'+a+'<='+b,'op':'le','terms':{key(n,a):1,key(n,b):-1}})
    for p,children in groups.items():
        for m in metrics: cs.append({'id':p+':sum:'+m,'op':'eq','terms':{key(p,m):-1,**{key(c,m):1 for c in children}}})
    data={'schema':SCHEMA,'scope':scope,'sources':sources or [],'variables':vs,'constraints':cs}; model(data); return data

def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True)
    x=sub.add_parser('prove'); x.add_argument('input'); x.add_argument('output')
    x=sub.add_parser('verify'); x.add_argument('proof'); x.add_argument('--expected-sha256')
    a=p.parse_args()
    if a.cmd=='prove': c=certificate(read(a.input)); write(a.output,c); print(c['result']['status'],c['sha256']); return 0
    ok=verify(read(a.proof),a.expected_sha256); print('Verified' if ok else 'FAILED'); return 0 if ok else 1
if __name__=='__main__': raise SystemExit(main())
