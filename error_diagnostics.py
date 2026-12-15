"""Non-causal error diagnostics. Enumerates single-field repair hypotheses, never intent."""
from integrity import count

def diagnose(rows):
    required=('valid','rejected','cast','registered')
    if any(rows.get(k) is None for k in required): return {'status':'insufficient_evidence','repairs':[]}
    v,r,c,n=[count(rows[k]) for k in required]
    if v+r==c and c<=n: return {'status':'arithmetic_reconciles','repairs':[],'intent':'not_inferable'}
    repairs=[]
    for k,x in [('valid',c-r),('rejected',c-v),('cast',v+r),('registered',c)]:
        if x<0 or x==rows[k]: continue
        a={**rows,k:x}
        if a['valid']+a['rejected']==a['cast'] and a['cast']<=a['registered']:
            repairs.append({'field':k,'hypothetical_value':x,'delta':x-rows[k]})
    return {'status':'documentary_inconsistency','repairs':repairs,'intent':'not_inferable','limitation':'Repairs are arithmetic counterexamples, not inferred corrections or probabilities.'}
