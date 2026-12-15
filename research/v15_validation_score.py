"""Score blind, externally adjudicated documentary labels, not intent predictions.
Input CSV: case_id,cluster,reviewer_a,reviewer_b,adjudicated,prediction.
Labels: consistent,inconsistent,unknown. Unknown stays unknown, not a negative.
No input rows, IDs or individual-level information are included in output.
"""
import csv,sys,json,math,random
from collections import Counter,defaultdict
LABELS={'consistent','inconsistent','unknown'}

def ratio(a,b): return a/b if b else None

def scores(rows):
    truth=[r for r in rows if r['adjudicated']!='unknown']; decided=[r for r in truth if r['prediction']!='unknown']
    tp=sum(r['adjudicated']==r['prediction']=='inconsistent' for r in decided); tn=sum(r['adjudicated']==r['prediction']=='consistent' for r in decided)
    fp=sum(r['adjudicated']=='consistent' and r['prediction']=='inconsistent' for r in decided); fn=sum(r['adjudicated']=='inconsistent' and r['prediction']=='consistent' for r in decided)
    abst_pos=sum(r['adjudicated']=='inconsistent' and r['prediction']=='unknown' for r in truth)
    return {'rows':len(rows),'known_truth':len(truth),'unknown_truth':len(rows)-len(truth),'decided_known':len(decided),'tp':tp,'tn':tn,'fp':fp,'fn':fn,'abstentions_known':len(truth)-len(decided),'abstentions_positive':abst_pos,'coverage_known':ratio(len(decided),len(truth)),'precision':ratio(tp,tp+fp),'recall_including_positive_abstentions':ratio(tp,tp+fn+abst_pos),'accuracy_on_decided':ratio(tp+tn,len(decided)),'raw_reviewer_agreement':ratio(sum(r['reviewer_a']==r['reviewer_b'] for r in rows),len(rows))}

def evaluate(rows,replications=1000,seed=15):
    seen=set(); clusters=defaultdict(list)
    for r in rows:
        k=r['case_id']; cluster=r['cluster']
        if not k or k in seen or not cluster: raise ValueError('invalid or duplicate case/cluster')
        if any(r[f] not in LABELS for f in ('reviewer_a','reviewer_b','adjudicated','prediction')): raise ValueError('invalid label')
        seen.add(k);clusters[cluster].append(r)
    if not rows: raise ValueError('empty evaluation')
    s=scores(rows); groups=list(clusters.values()); metrics=['coverage_known','precision','recall_including_positive_abstentions','accuracy_on_decided']; intervals={}
    if len(groups)>=10:
        rng=random.Random(seed); dist=defaultdict(list)
        for _ in range(replications):
            sample=[r for g in rng.choices(groups,k=len(groups)) for r in g];v=scores(sample)
            for m in metrics:
                if v[m] is not None: dist[m].append(v[m])
        for m in metrics:
            d=sorted(dist[m]);intervals[m]={'valid_replicates':len(d),'percentile_95':[d[int(.025*(len(d)-1))],d[int(.975*(len(d)-1))]] if d else None}
    return {**s,'clusters':len(groups),'cluster_bootstrap':intervals,'limits':'Unweighted evaluation; only use for a sampling design where unweighted estimates are appropriate. Ground truth quality and reviewer independence must be externally verified. Unknown truth excluded from accuracy; abstentions reported. Descriptive cluster bootstrap only, minimum 10 clusters. No intent attribution or election fraud inference.'}

if __name__=='__main__':
    if len(sys.argv)!=2: raise SystemExit('usage: python research/v15_validation_score.py adjudicated.csv')
    with open(sys.argv[1],encoding='utf-8',newline='') as f: r=evaluate(list(csv.DictReader(f)))
    print(json.dumps(r,indent=2))
