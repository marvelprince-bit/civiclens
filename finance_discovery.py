"""Generate a reviewable allowlisted crawl configuration for public finance sources.
Does not modify the workspace or fetch anything. Operator must approve the output
and the source's reuse terms before running the existing robots-aware crawler.
"""
import argparse,json,copy
from pathlib import Path
from urllib.parse import urlsplit
ROOT=Path(__file__).parent/'research'
def plan(config,registry):
    conf=copy.deepcopy(config);c=conf.setdefault('crawl',{}); seeds=set(c.get('seeds',[]));hosts=set(c.get('allowed_hosts',[]))
    for row in registry['sources']:
        u=urlsplit(row['url']);
        if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443): raise ValueError('invalid registered public source')
        if row['stage']=='methodology':continue
        seeds.add(row['url']);hosts.add(u.hostname)
    c['seeds']=sorted(seeds);c['allowed_hosts']=sorted(hosts)
    # Advisory terms only. Existing crawl budgets, robots rules, and privacy checks remain active.
    c.setdefault('max_pages',300);c.setdefault('max_depth',2);c['delay']=max(2,float(c.get('delay',3)))
    return conf

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('config',type=Path);p.add_argument('output',type=Path);a=p.parse_args();registry=json.loads((ROOT/'finance_sources.json').read_text());out=plan(json.loads(a.config.read_text()),registry);a.output.write_text(json.dumps(out,indent=2)+'\n')
if __name__=='__main__': main()
