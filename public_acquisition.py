"""Permission-aware retrieval of selected public procurement snapshots. No logins or bypasses.
Existing crawler checks robots and redirects; only the fixed registry host is approved here.
"""
import argparse,hashlib,json,os
from pathlib import Path
from datetime import datetime,timezone
import crawler
BASE='https://data.open-contracting.org/en/publication/64/download?name='
YEARS=('2021','2022','2023','2024','2025','2026','all')

def acquire(workspace,year,client=None):
    if year not in YEARS:raise ValueError('unsupported export year')
    # All-time filename is not verified; only use the explicit annual links.
    if year=='all':raise ValueError('select a verified annual link')
    url=BASE+year+'.jsonl.gz'; c=client or crawler.Crawler({'allowed_hosts':['data.open-contracting.org'],'delay':3})
    if not c.can_fetch(url):raise ValueError('robots denied; no download attempted')
    status,headers,raw,final,chain=c.get(url,max_bytes=25_000_000)
    if status!=200 or not raw.startswith(b'\x1f\x8b'):raise ValueError('not a successful gzip download')
    root=Path(workspace)/'.civiclens-acquisition';root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink() or not root.is_dir():raise ValueError('invalid archive directory')
    root.chmod(0o700);sha=hashlib.sha256(raw).hexdigest();p=root/(sha+'.jsonl.gz')
    try:
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0),0o600)
        with os.fdopen(fd,'wb') as f:f.write(raw)
    except FileExistsError:
        if p.is_symlink() or hashlib.sha256(p.read_bytes()).hexdigest()!=sha:raise ValueError('existing acquisition digest mismatch')
    result={'source_url':url,'final_url':final,'redirect_chain':chain,'source_sha256':sha,'bytes':len(raw),'acquired_at':datetime.now(timezone.utc).isoformat(),'file':str(p),'scope':'published NOCOPO snapshot; coverage and authenticity not established'}
    import review_archive as AR
    AR.record(workspace,'public_acquisition','downloaded',result)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('workspace',type=Path);p.add_argument('year',choices=YEARS[:-1]);p.add_argument('--confirm-public-reuse',action='store_true',required=True);a=p.parse_args();print(json.dumps(acquire(a.workspace,a.year),indent=2))
if __name__=='__main__':main()
