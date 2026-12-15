"""Second implementation of historical subtotal checks, without importing the proof engine.
Same supplied data and same operator, so not independent external replication.
"""
import json,hashlib,sys
from pathlib import Path
from collections import Counter
from decimal import Decimal
R=Path(__file__).resolve().parent

def run():
    raw=(R/'lga_subtotals_derived.txt').read_bytes(); comparison=(R/'nigeria_2023_lga_comparison.json').read_bytes()
    groups={}
    for line in raw.decode().splitlines():
        key,values=line.split(); assert key not in groups
        groups[key]=[Decimal(x) for x in values.split(',')]
    src=json.loads(comparison); counts=Counter(); mismatches=[]
    for item in src['states']:
        k=item['state']; a=sum(groups[k]); b=item['state_four_party_sum']; status='unparsed' if b is None else 'reconciles' if a==Decimal(b) else 'source_difference'; counts[status]+=1
        if (len(groups[k]),a,None if b is None else a-Decimal(b),status)!=(item['lga_rows'],item['lga_four_party_sum'],item['delta'],item['status']):mismatches.append(k)
    return {'groups':len(groups),'rows':sum(map(len,groups.values())),'status_counts':dict(counts),'mismatches':mismatches,'input_byte_sha256':[hashlib.sha256(b).hexdigest() for b in (raw,comparison)],'limits':'Independent code path over same derived records; not an independent data source or external researcher.'}
if __name__=='__main__':
    r=run();print(json.dumps(r,indent=2));sys.exit(bool(r['mismatches']))
