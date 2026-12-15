"""Shared historical evidence graph. Edges are documentary assertions, not inferred guilt.
No fuzzy person matching; organisation identifiers must be explicit and names alone never merge.
Private graph; public dashboard receives aggregate replay only.
"""
import argparse, collections, json, hashlib
from pathlib import Path
import finance_audit as F
import fund_trace as T
import research_workflow as W
import review_archive as AR
ROOT=Path(__file__).parent/'research'
LIMIT='Documentary links only; shared scope is not a causal or transaction link. Missing evidence is not misconduct. No verified ultimate beneficiaries or actual national spend.'

def load(p): return json.loads(Path(p).read_text(encoding='utf-8'))
class Graph:
    def __init__(self): self.nodes={};self.edges={};self.tasks={}
    def node(self,id,kind,**attrs):
        obj={'id':id,'kind':kind,**attrs}
        if id in self.nodes and self.nodes[id]!=obj: raise ValueError('conflicting node '+id)
        self.nodes[id]=obj;return id
    def edge(self,a,b,rel,**attrs):
        if a not in self.nodes or b not in self.nodes: raise ValueError('unknown edge endpoint')
        x={'from':a,'to':b,'relation':rel,**attrs};self.edges[F.digest(x)]=x
    def task(self,subject,question):
        if subject not in self.nodes: raise ValueError('unknown task subject')
        x={'subject':subject,'question':question,'status':'pending_evidence'};self.tasks[F.digest(x)]=x
    def export(self):
        x={'schema':'civiclens.evidence_graph.v1','nodes':[self.nodes[k] for k in sorted(self.nodes)],'edges':[self.edges[k] for k in sorted(self.edges)],'tasks':[{'id':k,**self.tasks[k]} for k in sorted(self.tasks)],'limitations':LIMIT}
        return {**x,'sha256':F.digest(x)}

def historical(root=ROOT):
    root=Path(root);g=Graph();e23=g.node('election:ng:2023','election_scope',label='Nigeria 2023 general election');e15=g.node('election:ng:2015','election_scope',label='Nigeria 2015 general election');inec=g.node('org:inec','institution',label='INEC')
    for e in (e23,e15):g.edge(e,inec,'administered_by')
    w=W.build(root)
    for c in w['cases']:
        n=g.node('case:'+c['case_id'],'electoral_case',observation=c['observation'],audit_digest=w['audit_digest']);g.edge(n,e23,'shared_election_scope')
        for i,blob in enumerate(c['source_blobs']):
            src=g.node('git:'+blob,'source',git_blob=blob);g.edge(n,src,'derived_from',role=['LGA extract','state extract'][i])
        for t in c['required_tasks']:g.task(n,t['task'])
    data=load(root/'nigeria_2023_finance.json');f=F.audit(data)
    for k,s in data['sources'].items():g.node('finance-source:'+k,'source',**s)
    for r in data['records']:
        n=g.node('finance:'+r['id'],'financial_observation',record=r,amount_kobo=F.money(r['amount']));g.edge(n,e23,'shared_election_scope');g.edge(n,'finance-source:'+r['source'],'derived_from',locator=r['locator'])
    for c in f['checks']:
        n=g.node('finance-check:'+c['id'],'financial_check',result=c);g.edge(n,e23,'shared_election_scope')
        for side in ('left','right'):
            for rid,sign in c['formula'][side]:g.edge(n,'finance:'+rid,'calculation_input',side=side,sign=sign)
        if c['status']!='reconciled':g.task(n,'verify original report, release and recipient ledger')
    d=load(root/'nigeria_2015_special_funds.json');t=T.trace(d)
    for k,s in d['sources'].items():g.node('fund-source:'+k,'source',**s)
    for k,x in d['funds'].items():
        n=g.node('fund:'+k,'earmarked_fund',**x);g.edge(n,'fund-source:'+x['source'],'derived_from')
    for r in d['observations']:
        n=g.node('transfer:'+r['id'],'reported_transfer',record=r,amount_kobo=F.money(r['amount']));g.edge(n,e15,'shared_election_scope');g.edge(n,'fund:'+r['fund'],'reported_funding_source');g.edge(n,'fund-source:'+r['source'],'derived_from',locator=r['locator'])
        if r['recipient']=='INEC':g.edge(n,inec,'reported_recipient')
    for l in t['explicit_links']:g.edge('transfer:'+l['from'],'transfer:'+l['to'],'documented_allocation',amount_kobo=F.money(l['amount']),source=l['source'],locator=l['locator'])
    for c in t['root_cases']:
        for q in c['required_checks']:g.task('transfer:'+c['id'],q['question'])
    return g

def extend_procurement(g,report):
    """Attach privately imported documentary claims, not inferred finance flows."""
    if report.get('schema')!='civiclens.procurement_intelligence.v1':raise ValueError('unexpected report')
    sha=report['source_sha256']
    if len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha):raise ValueError('invalid source hash')
    src=g.node('ocds:'+sha,'source',file_sha256=sha)
    for r in report['scope']:
        n=g.node('procurement:'+sha+':'+r['ocid'],'procurement_process',observation=r);g.edge(n,src,'derived_from',line=r['line'])
        if r['buyer_class']=='INEC_name_candidate':
            g.edge(n,'org:inec','buyer_name_candidate_not_verified');g.task(n,'verify institutional identity, budget and election scope')
    for r in report['corporate_links']:
        n='procurement:'+sha+':'+r['ocid'];o=g.node('corporate:'+r['corporate_id'],'published_corporate_identifier',identifier=r['corporate_id']);g.edge(n,o,'reported_award_supplier_identifier',award_id=r['award_id'],line=r['line']);g.task(n,'verify registration, award, recipient ledger and delivery')
    for r in report['leads']+report['missing_transaction_evidence']:
        n='procurement:'+sha+':'+r['ocid'];case=g.node('procurement-lead:'+F.digest([sha,r]),'procurement_research_case',observation=r);g.edge(case,n,'requires_review_of');g.task(case,'verify complete underlying contract, amendments, transaction scope and delivery')
    return g

def extend_campaign(g,report):
    if report.get('schema')!='civiclens.campaign_estimates.v1':raise ValueError('unexpected estimate')
    n=g.node('campaign:'+report['input_sha256'],'conditional_campaign_estimate',scope=report['scope'],range_kobo=report['conditional_observed_activity_cost_kobo'])
    for r in report['items']:
        i=g.node('campaign-item:'+F.digest([report['input_sha256'],r]),'conditional_cost_observation',record=r);g.edge(i,n,'estimate_component');g.task(i,'verify observed activity, unit benchmark, payer and actual payment')
    return g

def summary(g):
    x=g.export();return {'schema':'civiclens.evidence_graph.summary.v1','nodes':dict(collections.Counter(n['kind'] for n in x['nodes'])),'edges':dict(collections.Counter(e['relation'] for e in x['edges'])),'pending_tasks':len(x['tasks']),'graph_sha256':x['sha256'],'limitations':LIMIT}

def pages(wrap,E,base,title):
    s=summary(historical());body='<h1>Historical election and financial investigations</h1><p>'+E(LIMIT)+'</p><p>Documentary nodes: '+E(str(s['nodes']))+'</p><p>Pending checks: '+str(s['pending_tasks'])+'</p><p><a href="data/investigation-summary.json">Download aggregate research status</a>.</p>'
    return {'investigations.html':wrap('Historical investigations',LIMIT,body,'',base,'investigations.html',title),'data/investigation-summary.json':json.dumps(s,indent=2)}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--summary',action='store_true');p.add_argument('--procurement',type=Path);p.add_argument('--campaign',type=Path);a=p.parse_args();g=historical();
    if a.procurement:extend_procurement(g,load(a.procurement))
    if a.campaign:extend_campaign(g,load(a.campaign))
    a.output.write_text(json.dumps(summary(g) if a.summary else g.export(),indent=2)+'\n')
if __name__=='__main__':main()
