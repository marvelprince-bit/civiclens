#!/usr/bin/env python3
"""Local read-only archive inventory: checks bytes, not authenticity. No network or PII export."""
import argparse, hashlib, os, stat
from pathlib import Path
from integrity import digest, read, write

def inventory(root):
    root=Path(root).resolve(strict=True)
    if not root.is_dir(): raise ValueError('directory required')
    files=[]
    for dirpath,dirs,names in os.walk(root,followlinks=False):
        dirs.sort(); names.sort()
        for name in dirs:
            if (Path(dirpath)/name).is_symlink(): raise ValueError('symlink directory')
        for name in names:
            p=Path(dirpath)/name
            if p.is_symlink() or not p.is_file(): raise ValueError('nonregular archive member')
            h=hashlib.sha256(); size=0; prefix=b''
            with p.open('rb') as f:
                for block in iter(lambda:f.read(1024*1024),b''):
                    if size==0: prefix=block[:100]
                    size+=len(block); h.update(block)
            kind='git_lfs_pointer' if prefix.startswith(b'version https://git-lfs.github.com/spec/v1') else ('pdf' if prefix.startswith(b'%PDF-') else 'other')
            files.append({'path':p.relative_to(root).as_posix(),'size':size,'sha256':h.hexdigest(),'kind':kind})
    if not files: raise ValueError('empty archive')
    payload={'files':files,'file_count':len(files),'bytes':sum(f['size'] for f in files),'lfs_pointers':sum(f['kind']=='git_lfs_pointer' for f in files),'limitation':'Local byte inventory only; not source authenticity, legal permission or completeness. Keep private until privacy reviewed.'}
    return {**payload,'sha256':digest(payload)}
def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('directory'); p.add_argument('manifest'); p.add_argument('--verify',action='store_true'); a=p.parse_args()
    root=Path(a.directory).resolve(); target=Path(a.manifest).resolve()
    if target.is_relative_to(root): raise ValueError('manifest must be outside archive')
    m=inventory(root)
    if a.verify: ok=m==read(target); print('Verified' if ok else 'FAILED'); return 0 if ok else 1
    write(target,m); print(m['file_count'],m['lfs_pointers'],m['sha256']); return 0
if __name__=='__main__': raise SystemExit(main())
