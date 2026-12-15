"""Import an explicitly mapped local CSV of public finance extracts, not guessed schema.
Use globally stable transaction IDs (same payment from mirrored sources = same ID).
Keep imported ledgers private pending review. CSV may be a manually normalized extract.
"""
import argparse,csv,json,hashlib
from pathlib import Path
import finance_audit as F

def load_csv(path,meta):
    raw=Path(path).read_bytes();sha=hashlib.sha256(raw).hexdigest();m=meta['columns'];source=meta['source_id'];out={'scope':meta['scope'],'currency':meta['currency'],'sources':{source:dict(meta['source'],file_sha256=sha)},'records':[]}
    with Path(path).open(encoding='utf-8-sig',newline='') as f:
        r=csv.DictReader(f)
        if not r.fieldnames or len(set(r.fieldnames))!=len(r.fieldnames) or not {'id','stage','amount','as_of'}<=set(m) or any(col not in r.fieldnames for col in m.values()):raise ValueError('missing, duplicate or unmapped CSV header')
        for row in r:
            if None in row or any(x is None for x in row.values()):raise ValueError('malformed CSV row')
            record={k:row[v].strip() for k,v in m.items() if row[v].strip()};record.update(source=source,locator='CSV line '+str(r.line_num));out['records'].append(record)
    F.audit(out);return out

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('csv',type=Path);p.add_argument('mapping',type=Path);p.add_argument('output',type=Path);a=p.parse_args();out=load_csv(a.csv,json.loads(a.mapping.read_text()));a.output.write_text(json.dumps(out,indent=2)+'\n')
if __name__=='__main__':main()
