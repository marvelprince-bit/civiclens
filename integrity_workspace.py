#!/usr/bin/env python3
"""Export neutral ballot-accounting fields from a CivicLens ledger to a private proof.
No network calls, party/candidate fields, voter identities or images. Local directory
coverage is NOT presumed complete. Only current, non-withdrawn results are used.
"""
import argparse
import hashlib
import json
from pathlib import Path
import integrity as I
import results as R
import citizen

METRICS=list(R.NUMERIC)

def build(workspace,election):
    if not (Path(workspace)/'ledger.sqlite').is_file():
        raise ValueError('workspace ledger does not exist')
    db=R.open_results_db(workspace)
    try:
        db.execute('BEGIN')
        units=[{'id':r['pu_code']} for r in db.execute('SELECT pu_code FROM pu_units WHERE election=? ORDER BY pu_code',(election,))]
        # No assumption that an observed local inventory is the official universe.
        data={'schema':I.SCHEMA,'scope':election+' local inventory (aggregate ballot accounting only)','roster_complete':False,'units':units,'metrics':METRICS,'sources':[],'observations':[],'checks':[]}
        for u in units:
            code=u['id']; row,token=citizen.portal_state(db,election,code)
            if row is None: continue
            sid='ledger:'+code
            source={'id':sid,'origin':'ledger result records (acquisition independence unknown)','parents':[],'ledger_version':row['version'],'snapshot_token':token,'note':'Result transcription; not independent verification.'}
            sha=row['form_sha256']
            if isinstance(sha,str) and len(sha)==64 and all(c in '0123456789abcdef' for c in sha):
                source['claimed_object_sha256']=sha
                for obj in (Path(workspace)/'archive'/'objects').glob(sha+'.*'):
                    if obj.is_file() and not obj.is_symlink():
                        with obj.open('rb') as f:
                            h=hashlib.file_digest(f,'sha256').hexdigest()
                        if h==sha:
                            source['sha256']=sha
                            break
            data['sources'].append(source)
            for m in METRICS:
                if row[m] is not None:
                    data['observations'].append({'unit':code,'metric':m,'source':sid,'value':row[m]})
            for name,op,inputs in [('cast','sum_eq',['valid','rejected','votes_cast']),('accreditation','le',['votes_cast','accredited']),('registration','le',['accredited','registered'])]:
                data['checks'].append({'id':code+':'+name,'unit':code,'op':op,'inputs':inputs})
        return data
    finally:
        db.close()

def run(workspace,election,output):
    data=build(workspace,election)
    cert=I.certificate(data)
    I.write(output,cert)
    return {'sha256':cert['sha256'],'units':len(data['units']),'checks':len(cert['result']['checks']),'private_output':str(output)}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('workspace');p.add_argument('election');p.add_argument('output');a=p.parse_args()
    print(json.dumps(run(a.workspace,a.election,a.output),indent=2))
