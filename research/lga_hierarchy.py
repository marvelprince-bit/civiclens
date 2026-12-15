"""Derived four-party subtotals in source-row order; no raw party counts or voter data."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hierarchy import build,certificate
from integrity import read,write
R=Path(__file__).parent

def run():
    s=read(R/'nigeria_2023_lga_comparison.json'); data={}
    for line in (R/'lga_subtotals_derived.txt').read_text().splitlines():
        k,v=line.split(); data[k]=list(map(int,v.split(',')))
    assert len(data)==37 and sum(map(len,data.values()))==774
    out=[]; metric='four_party_subtotal'; sources=s['sources']
    # Verify every separate group, even if earlier groups contradict.
    for row in s['states']:
        k=row['state']; nums=data[k]; assert len(nums)==row['lga_rows'] and sum(nums)==row['lga_four_party_sum']
        leaves={f'{k}/source-row-{i+1}':{metric:v} for i,v in enumerate(nums)}
        parent={} if row['state_four_party_sum'] is None else {metric:row['state_four_party_sum']}
        d=build(f'2023 historical documentary subtotals: {k}',{k:parent,**leaves},{k:list(leaves)},[metric],sources=sources)
        c=certificate(d);out.append({'state':k,'observed_parent':bool(parent),'proof':c})
    # National hierarchy: source A only and computed parent sums, no external verification.
    rows={}; groups={}
    for k,nums in data.items():
        leaves={f'{k}/source-row-{i+1}':{metric:v} for i,v in enumerate(nums)}
        rows.update(leaves);rows[k]={metric:sum(nums)};groups[k]=list(leaves)
    rows['National']={metric:sum(sum(x) for x in data.values())};groups['National']=list(data)
    c=certificate(build('Source A internal roll-up; parent totals derived, not independent',rows,groups,[metric],sources=sources))
    write(R/'nigeria_lga_group_proofs.json',out);write(R/'nigeria_lga_internal_hierarchy_proof.json',c)
    print('Verified derived dataset:',len(data),sum(map(len,data.values())), 'national internal status:',c['result']['status'])
if __name__=='__main__':run()
