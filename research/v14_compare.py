"""Manually transcribed aggregate public numeric facts, not original downloaded artifacts."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hierarchy import build,certificate
from integrity import read,write
R=Path(__file__).parent
MET=['registered','valid','rejected','cast']
def make(name,raw,sources):
    rows={r[0]:dict(zip(MET,r[1:])) for r in raw}; children=[k for k in rows if k!='National']
    data=build(name,rows,{'National':children},MET,sources=sources)
    write(R/(name+'_hierarchy.json'),data); c=certificate(data); write(R/(name+'_hierarchy_proof.json'),c)
    return {'scope':name,'regions':len(children),'constraints':len(data['constraints']),'status':c['result']['status'],'digest':c['sha256']}
CA=[('NL',418226,217916,2715,220631),('PE',118964,84462,815,85277),('NS',779247,488907,3833,492740),('NB',622974,397801,3100,400901),('QC',6508575,4053241,79026,4132267),('ON',10492441,6454558,51011,6505569),('MB',931927,573170,4407,577577),('SK',808175,515824,3089,518913),('AB',3033419,1943089,11821,1954910),('BC',3713048,2264585,15376,2279961),('YT',30482,19406,142,19548),('NT',30519,14095,155,14250),('NU',21499,7189,78,7267),('National',27509496,17034243,175568,17209811)]
AU=[('NSW',5467993,4650940,308644,4959584),('VIC',4339960,3746433,185174,3931607),('QLD',3501287,2958026,128732,3086758),('WA',1772065,1473225,86057,1559282),('SA',1270400,1097786,59222,1157008),('TAS',401852,349698,21734,371432),('ACT',314025,281997,7116,289113),('NT',145851,100937,5658,106595),('National',17213433,14659042,802337,15461379)]
def run():
    out=[make('canada_2021',CA,[{'url':'https://www.elections.ca/res/rep/off/ovr2021app/53/table3E.html','locator':'Table 3','origin':'Elections Canada','capture':'manual web transcription'}]),make('australia_2022',AU,[{'url':'https://results.aec.gov.au/27966/Website/HouseTurnoutByState-27966.htm','origin':'AEC','capture':'manual web transcription'},{'url':'https://results.aec.gov.au/27966/website/HouseInformalByState-27966.htm','origin':'AEC','capture':'manual web transcription'}])]
    old=read(R/'nigeria_2023_pvc_table.json'); rows={u['id']:{} for u in old['units']}
    for o in old['observations']: rows[o['unit']][o['metric']]=o['value']
    print('Nigeria metrics',old['metrics'], 'totals',old['totals'])
    metrics=old['metrics']; totals={t['metric']:t['value'] for t in old['totals'] if t['source']=='table'}; children=list(rows); rows['National']=totals
    d0=build('Nigeria 2023 PVC table totals',rows,{'National':children},metrics,sources=old['sources']); c0=certificate(d0); write(R/'nigeria_2023_table_hierarchy_proof.json',c0); out.append({'scope':'nigeria_2023_table','regions':len(children),'constraints':len(d0['constraints']),'status':c0['result']['status'],'digest':c0['sha256']})
    rows['National']={**totals,**{t['metric']:t['value'] for t in old['totals'] if t['source']=='prose'}}
    data=build('Nigeria 2023 PVC table vs narrative',rows,{'National':children},metrics,sources=old['sources']); c=certificate(data)
    write(R/'nigeria_2023_hierarchy.json',data); write(R/'nigeria_2023_hierarchy_proof.json',c); out.append({'scope':'nigeria_2023','regions':len(children),'constraints':len(data['constraints']),'status':c['result']['status'],'digest':c['sha256']})
    write(R/'v14_comparative_results.json',out); print(out)
if __name__=='__main__': run()
