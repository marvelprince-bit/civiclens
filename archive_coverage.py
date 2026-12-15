"""Private, local archive reconciliation against an externally supplied expected document roster.
No downloads, no publication, no inference of authenticity. Manifest paths are relative and explicit.
"""
import argparse,hashlib,stat,re
from collections import Counter
from pathlib import Path,PurePosixPath
from integrity import read,write,digest

def check(root,roster):
    root=Path(root).resolve(strict=True)
    if not root.is_dir(): raise ValueError('archive root must be a directory')
    if not isinstance(roster,list) or not roster: raise ValueError('expected roster must be a nonempty list')
    seen=set(); paths=set(); rows=[]; hashes=Counter()
    for item in roster:
        key=item['id']; name=item['path']; sha=item.get('sha256')
        if not isinstance(key,str) or not key.strip() or len(key)>250 or key in seen: raise ValueError('invalid/duplicate document id')
        if not isinstance(name,str) or '\\' in name or '\x00' in name or ':' in name: raise ValueError('unsafe path')
        rel=PurePosixPath(name)
        if rel.is_absolute() or not rel.parts or '..' in rel.parts or rel.as_posix()!=name or name in paths: raise ValueError('invalid/duplicate relative path')
        if sha is not None and (not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha)): raise ValueError('invalid digest')
        seen.add(key);paths.add(name);p=root
        for part in rel.parts:
            p=p/part
            if p.is_symlink(): raise ValueError('symlink in archive path')
        if not p.exists(): status='missing'; actual=None
        elif not p.is_file(): raise ValueError('nonregular file')
        else:
            with p.open('rb') as f:
                prefix=f.read(100);f.seek(0);actual=hashlib.file_digest(f,'sha256').hexdigest()
            plausible=(prefix.startswith((b'%PDF-',b'\xff\xd8\xff',b'\x89PNG\r\n\x1a\n',b'II*\x00',b'MM\x00*')))
            if not plausible: status='unsupported_or_missing_payload'
            elif sha is not None and sha!=actual: status='digest_mismatch'
            elif sha is None: status='present_unpinned'
            else: status='digest_matches'
            if plausible: hashes[actual]+=1
        rows.append({'id':key,'path':name,'sha256':actual,'status':status})
    x={'expected_documents':len(rows),'counts':dict(Counter(r['status'] for r in rows)),'duplicate_payload_groups':sum(n>1 for n in hashes.values()),'rows':rows,'roster_digest':digest(roster),'limits':'Checks expected paths, file signatures and hashes only; not image decodability, identity, correctness, independence, or official roster completeness. Duplicate bytes require review. Keep private.'}
    return {**x,'sha256':digest(x)}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root');p.add_argument('roster');p.add_argument('output');a=p.parse_args(); root=Path(a.root).resolve();out=Path(a.output).resolve();
    if out.is_relative_to(root): raise ValueError('output must be outside archive')
    result=check(root,read(a.roster));write(out,result);print(result['counts']); return 0 if result['counts']=={'digest_matches':result['expected_documents']} and not result['duplicate_payload_groups'] else 2
if __name__=='__main__': raise SystemExit(main())
