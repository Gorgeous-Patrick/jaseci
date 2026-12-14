import json,csv,collections,statistics,hashlib
from pathlib import Path
ROOT=Path('/home/baichuan/jaseci');BASE=ROOT/'project-notes/measurements';OUT=BASE/'visitweave-keycloak-direct-20261214';studies=['visitweave-keycloak-latency-20261214','visitweave-keycloak-quickack-20261214','visitweave-keycloak-splitssh2-20261214','visitweave-keycloak-direct-20261214'];rows=[]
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
try:
 import matplotlib;matplotlib.use('Agg');import matplotlib.pyplot as plt
 fig,axs=plt.subplots(1,2,figsize=(11,3.8));labels=['Shared SSH','Shared + QUICKACK','Split SSH','Direct TCP'];colors=['#8794a6','#3277a8']
 for k,arm in enumerate(['jac-off','jac-base-wait']):
  rr=[next(r for r in rows if r['study']==st and r['stage']=='main' and r['phase']=='evaluation' and r['arm']==arm) for st in studies];xx=[i+(k-.5)*.34 for i in range(4)]
  axs[0].bar(xx,[r['http_ms']/1000 for r in rr],width=.32,label=['Off','Base'][k],color=colors[k]);axs[1].bar(xx,[r['fg_recv30_60'] for r in rr],width=.32,color=colors[k])
  for x,r in zip(xx,rr):axs[0].text(x,r['http_ms']/1000+.2,f"{r['http_ms']/1000:.2f}",ha='center',fontsize=8)
 for ax in axs:ax.set_xticks(range(4),labels);ax.spines[['right','top']].set_visible(False)
 axs[0].set_ylabel('HTTP seconds / workflow');axs[0].legend(frameon=False);axs[0].set_ylim(0,19);axs[1].set_ylabel('Foreground recv stalls / workflow\n(30–60 ms each)',fontsize=10);fig.text(.5,.01,'Diagnostic only: one main process per mode, two evaluation workflows; identical SQL/fixture semantics.',ha='center',fontsize=8);fig.tight_layout(rect=(0,.05,1,1));fig.savefig(OUT/'diagnostic-comparison.png',dpi=180);fig.savefig(OUT/'diagnostic-comparison.pdf');plt.close(fig)
except ImportError as e:(OUT/'plot-unavailable.txt').write_text(str(e))
