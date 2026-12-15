#!/usr/bin/env python3
"""Generate a deliberately synthetic end-to-end demo; no real election evidence or accounts."""
import io,json,tempfile,argparse
from pathlib import Path
from PIL import Image,ImageDraw
from cryptography.fernet import Fernet
from evidence_workflow import Workflow,stage,sync,html_report

def form(label,reading):
    im=Image.new('RGB',(950,720),'white');d=ImageDraw.Draw(im);d.text((25,20),'SYNTHETIC EXERCISE - NOT AN OFFICIAL FORM',fill='black');d.text((25,55),label,fill='black')
    for i,(k,v) in enumerate([*reading['figures'].items(),*reading['parties'].items()]):d.text((25,90+i*28),f'{k}: {v if v is not None else "unreadable"}',fill='black')
    b=io.BytesIO();im.save(b,'PNG');return b.getvalue()
def figures(n,pu=True):
    f={'registered':n+5,'accredited':n,'rejected':0,'valid_bottom':n,'used':n}
    if pu:f.update(issued=n+5,unused=5,spoiled=0,valid_top=n)
    return {'figures':f,'parties':{'X':n,'Y':0}}

def run(output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        key=Fernet.generate_key();w=Workflow(Path(tmp)/'pilot.sqlite',key,bootstrap=True);tokens={'admin':w.token}
        try:
            for n,r in [('contributor','intake'),('reader','extractor'),('reviewer1','reviewer'),('reviewer2','reviewer'),('judge','adjudicator'),('publisher','publisher'),('auditor','auditor')]:tokens[n]=w.account(n,r)
            def actor(n):w.token=tokens[n];return w
            nodes=[{'id':i,'level':l,'parent':p} for i,l,p in [('PU-01','pu','WARD-01'),('PU-02','pu','WARD-01'),('PU-03','pu','WARD-01'),('PU-04','pu','WARD-01'),('PU-05','pu','WARD-01'),('PU-06','pu','WARD-01'),('WARD-01','ward','LGA-01'),('LGA-01','lga','STATE-01'),('STATE-01','state','NATIONAL'),('NATIONAL','national',None)]]
            w.roster('SYNTHETIC-DEMO','Synthetic exercise only',['X','Y'],nodes,True)
            a=figures(10);bad=figures(12);bad['figures']['valid_top']=13;incomplete=figures(8);incomplete['parties']['Y']=None
            forms=[('one','PU-01',a),('two','PU-02',bad),('three','PU-03',incomplete),('four','PU-04',figures(5)),('four-alt','PU-04',figures(6)),('ward','WARD-01',figures(35,False))]
            for sub,node,r in forms:
                b=form(sub,r);meta={'scope':'SYNTHETIC-DEMO','node':node,'submission':sub,'source':'Synthetic fixture','observed_at':None}
                sync(actor('contributor'),stage(key,meta,b))
                actor('reader').ai_response(sub,'SIMULATED','fixture',json.dumps(r),r,{'not_calibrated':True})
                if sub in ('four','four-alt'):continue
                actor('judge').assign(sub,['reviewer1','reviewer2']);actor('reviewer1').review(sub,r);actor('reviewer2').review(sub,r);actor('judge').decide(sub,r,'Simulated reviewer agreement; not human validation.')
            actor('contributor').unavailable('SYNTHETIC-DEMO','PU-05','Simulated access failure')
            e=actor('reader').ai_response('one','SIMULATED','fixture','invalid JSON',None)['archive'];actor('auditor').archive_review(e,'Retain for later review')
            priv=actor('auditor').summary('SYNTHETIC-DEMO');pub=actor('publisher').summary('SYNTHETIC-DEMO',True);verify=actor('auditor').verify();backup=Path(tmp)/'backup.sqlite';w.backup(backup);restored=Workflow(backup,key,tokens['auditor']);same=restored.verify()==verify;restored.close()
            pub['limits']='SYNTHETIC DEMO ONLY. '+pub['limits']
            (output/'synthetic_coverage.html').write_text(html_report(pub),encoding='utf-8');(output/'synthetic_results.json').write_text(json.dumps({'scope':'synthetic only; no human or live AI review','coverage':pub,'checks':priv['checks'],'status_by_node':priv['status_by_node'],'integrity':verify,'backup_replay_matches':same},indent=2),encoding='utf-8')
            print(json.dumps({'coverage':pub,'integrity':verify,'backup_replay_matches':same},indent=2))
        finally:w.close()
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('output');run(p.parse_args().output)
