"""Private append-only AI response and review journal. Never publish or execute archived text."""
import argparse, hashlib, json, os, sqlite3, uuid
from datetime import datetime, timezone
from pathlib import Path
class ArchiveError(RuntimeError): pass

def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
def digest(x): return hashlib.sha256(canonical(x).encode()).hexdigest()
SCHEMA='''CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,id TEXT UNIQUE NOT NULL,body TEXT NOT NULL,prev TEXT NOT NULL,sha TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;'''
def connect(workspace):
    root=Path(workspace)/'.civiclens-review'; root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink() or not root.is_dir(): raise ArchiveError('invalid private archive directory')
    root.chmod(0o700); p=root/'archive.sqlite'
    if p.is_symlink(): raise ArchiveError('invalid archive path')
    fd=os.open(p,os.O_CREAT|os.O_RDWR|getattr(os,'O_NOFOLLOW',0),0o600);os.close(fd);p.chmod(0o600)
    db=sqlite3.connect(p,timeout=30);db.row_factory=sqlite3.Row;db.executescript(SCHEMA);return db

def record(workspace,kind,reason,payload,*,provider='',context=None,target=None):
    db=None
    try:
        b={'id':uuid.uuid4().hex,'at':datetime.now(timezone.utc).isoformat(),'kind':kind,'reason':reason,'provider':provider,'context':context or {},'payload':payload,'target':target}
        raw=canonical(b);db=connect(workspace)
        with db:
            db.execute('BEGIN IMMEDIATE')
            if target and not db.execute('SELECT 1 FROM events WHERE id=?',(target,)).fetchone(): raise ArchiveError('unknown review target')
            last=db.execute('SELECT seq,sha FROM events ORDER BY seq DESC LIMIT 1').fetchone();n=last['seq']+1 if last else 1;prev=last['sha'] if last else '0'*64
            db.execute('INSERT INTO events VALUES(?,?,?,?,?)',(n,b['id'],raw,prev,digest([n,prev,b])))
        return b['id']
    except (OSError,sqlite3.Error,ValueError,TypeError) as e: raise ArchiveError('archive write failed: '+type(e).__name__) from e
    finally:
        if db: db.close()

def read(workspace):
    db=connect(workspace)
    try:
        prev='0'*64;out=[]
        for n,r in enumerate(db.execute('SELECT * FROM events ORDER BY seq'),1):
            try:
                b=json.loads(r['body'])
                if r['seq']!=n or r['id']!=b['id'] or r['prev']!=prev or r['sha']!=digest([n,prev,b]): raise ArchiveError('archive chain verification failed')
            except (ValueError,TypeError,KeyError) as exc: raise ArchiveError('archive chain verification failed') from exc
            prev=r['sha'];out.append(b)
        return out,prev
    finally: db.close()
def get(workspace,id):
    for b in read(workspace)[0]:
        if b['id']==id: return b
    raise ArchiveError('unknown ID')
def review(workspace,id,reviewer,decision,note=''):
    if decision not in ('reopen','defer','retain_rejection','request_ai_review','reviewed') or not reviewer.strip(): raise ArchiveError('invalid review')
    get(workspace,id);return record(workspace,'review',decision,{'reviewer':reviewer,'note':note},target=id)
def attach_ai_review(workspace,id,provider,model,response):
    get(workspace,id)
    if not provider.strip() or not model.strip() or not isinstance(response,str): raise ArchiveError('invalid review metadata')
    return record(workspace,'ai_review','unverified_second_opinion',response,provider=provider,context={'model':model},target=id)
def search(workspace,query='',kind=None,limit=100):
    """Private literal search; verify the chain before returning metadata. Use show for payload."""
    if not isinstance(query,str) or len(query)>512 or type(limit)!=int or not 1<=limit<=1000:raise ArchiveError('invalid search')
    rows,_=read(workspace);q=query.casefold();out=[]
    for b in reversed(rows):
        if kind is not None and b['kind']!=kind:continue
        if q not in canonical(b).casefold():continue
        out.append({k:v for k,v in b.items() if k!='payload'})
        if len(out)>=limit:break
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('workspace');s=p.add_subparsers(dest='cmd',required=True);s.add_parser('list');s.add_parser('verify');a=s.add_parser('search');a.add_argument('query',nargs='?',default='');a.add_argument('--kind');a.add_argument('--limit',type=int,default=100);a=s.add_parser('show');a.add_argument('id');a=s.add_parser('review');a.add_argument('id');a.add_argument('--reviewer',required=True);a.add_argument('--decision',required=True);a.add_argument('--note',default='');a=s.add_parser('attach-ai-review');a.add_argument('id');a.add_argument('--provider',required=True);a.add_argument('--model',required=True);a.add_argument('--response-file',required=True);x=p.parse_args()
    if x.cmd=='list': out=[{k:v for k,v in b.items() if k!='payload'} for b in read(x.workspace)[0]]
    elif x.cmd=='verify': rows,head=read(x.workspace);out={'entries':len(rows),'head':head,'valid':True}
    elif x.cmd=='show': out=get(x.workspace,x.id)
    elif x.cmd=='search': out=search(x.workspace,x.query,x.kind,x.limit)
    elif x.cmd=='attach-ai-review': out={'review_id':attach_ai_review(x.workspace,x.id,x.provider,x.model,Path(x.response_file).read_text())}
    else: out={'review_id':review(x.workspace,x.id,x.reviewer,x.decision,x.note)}
    print(json.dumps(out,indent=2,ensure_ascii=True))
if __name__=='__main__':main()
