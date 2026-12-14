import json,csv,collections,statistics,hashlib
from pathlib import Path
ROOT=Path('/home/baichuan/jaseci');BASE=ROOT/'project-notes/measurements';OUT=BASE/'visitweave-keycloak-direct-adaptive-20261214';studies=['visitweave-keycloak-direct-20261214','visitweave-keycloak-direct-adaptive-20261214'];rows=[]
for study in studies:
 E=BASE/study;folder='analysis-v2' if study=='visitweave-keycloak-direct-20261214' else 'analysis-v1';manifest=json.loads((E/folder/'manifest.json').read_text());analysis=json.loads((E/folder/'phase-analysis.json').read_text())
 for cell in manifest['cells']:
  s=json.loads((Path(cell['directory'])/'summary.json').read_text());a=next(x for x in analysis if x['stage']==cell['stage'] and x['arm']==cell['arm'])
  for phase,ph in a['phases'].items():
   ws=[w for w in s['workflows'] if w['phase']==phase];n=len(ws);ids={r['request_id'] for w in ws for r in w['business_requests']};sql=collections.defaultdict(collections.Counter)
   for r in s['request_role_counts']:
    if r['request_id'] in ids:sql[r['role']].update(r['counts'])
   waits=[r for r in s['block_wait_evidence'] if r['request_id'] in ids];scopes=[r['counts'] for r in s['mechanism']['scopes'] if r['request_id'] in ids]
   row=dict(study=study,stage=cell['stage'],arm=cell['arm'],phase=phase,n_processes=1,n_workflows=n,http_ms=ph['mean_http_ms'],fg_calls=ph['fg_calls_per_wf'],fg_api_wall_ms=ph['fg_per_wf']['wall_ns'],fg_api_thread_cpu_ms=ph['fg_per_wf']['cpu_ns'],fg_recv_wall_ms=ph['fg_per_wf']['recv_wall_ns'],fg_recv30_60=ph['fg_recv30_60_per_wf'],fg_SQL=sql['foreground']['SENT']/n,bg_SQL=sql['background_prefetch']['SENT']/n,fg_Ready=sql['foreground']['Ready']/n,bg_Ready=sql['background_prefetch']['Ready']/n,waits=sum(r['block_wait_count'] for r in waits)/n,wait_ms=sum(r['block_wait_ns'] for r in waits)/n/1e6,enqueued=sum(r['enqueued'] for r in scopes)/n,worker_errors=sum(r['worker_errors'] for r in scopes)/n,drain_wall_ms=sum(r['post_response_drain_wall_ms'] for w in ws for r in w['business_requests'])/n)
   rows.append(row)
with (OUT/'diagnostic-results.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
(OUT/'diagnostic-results.json').write_text(json.dumps({'scope':'Instrumented diagnostic; C1 per mode/stage; phases separate; no primary study replacement. Same fixture semantics, fresh physical IDs. HTTP milliseconds per five-request workflow.','rows':rows},indent=2)+'\n')
for r in rows:
 if r['stage']=='main' and r['phase']=='evaluation':print(json.dumps(r))

main=[r for r in rows if r['stage']=='main' and r['phase']=='evaluation']
assert len(main)==3
import matplotlib;matplotlib.use('Agg');import matplotlib.pyplot as plt
fig,ax=plt.subplots(figsize=(6,3.7))
vals=[r['http_ms']/1000 for r in main]
bars=ax.bar(['Off','Base + wait','Adaptive + wait'],vals,color=['#8794a6','#3277a8','#39855c'])
for b,v in zip(bars,vals):ax.text(b.get_x()+b.get_width()/2,v+.04,f'{v:.3f}s',ha='center')
ax.set_ylim(0,max(vals)*1.2);ax.set_ylabel('HTTP seconds / 5-request workflow');ax.spines[['top','right']].set_visible(False)
fig.text(.5,.01,'Direct TCP to clarity1; C1/mode, 2 evaluation workflows. Sequential diagnostic.',ha='center',fontsize=8)
fig.tight_layout(rect=(0,.05,1,1));fig.savefig(OUT/'direct-three-modes.png',dpi=180);fig.savefig(OUT/'direct-three-modes.pdf');plt.close(fig)
