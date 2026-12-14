"""Process-level short diagnostic, with raw workflow vectors and all phases."""
import json,csv,hashlib,statistics,collections
from pathlib import Path
ROOT=Path('/home/baichuan/jaseci');E=ROOT/'project-notes/measurements/visitweave-deep-direct-20261214';m=json.loads((E/'analysis-v1/manifest.json').read_text());assert m['passed'];rows=[]
for c in m['cells']:
 p=Path(c['summary']['path']);assert hashlib.sha256(p.read_bytes()).hexdigest()==c['summary']['sha256'];s=json.loads(p.read_text())
 for ph in ['cold','warmup','evaluation']:
  ws=[w for w in s['workflows'] if w['phase']==ph]
  if not ws:continue
  n=len(ws);ids={r['request_id'] for w in ws for r in w['business_requests']};sql=collections.defaultdict(collections.Counter)
  for r in s['request_role_counts']:
   if r['request_id'] in ids:sql[r['role']].update(r['counts'])
  waits=[r for r in s['block_wait_evidence'] if r['request_id'] in ids];scopes=[r['counts'] for r in s['mechanism']['scopes'] if r['request_id'] in ids]
  row=dict(app=c['app'],case_id=c['case_id'],stage=c['stage'],arm=c['arm'],phase=ph,n_processes=1,n_workflows=n,http_ms=statistics.mean(w['total_http_ms'] for w in ws),http_vector_ms=[w['total_http_ms'] for w in ws],foreground_SQL=sql['foreground']['SENT']/n,background_SQL=sql['background_prefetch']['SENT']/n,foreground_Ready=sql['foreground']['Ready']/n,background_Ready=sql['background_prefetch']['Ready']/n,waits=sum(r['block_wait_count'] for r in waits)/n,wait_ms=sum(r['block_wait_ns'] for r in waits)/n/1e6,enqueued=sum(r['enqueued'] for r in scopes)/n,worker_errors=sum(r['worker_errors'] for r in scopes)/n,drain_wall_ms=sum(r['post_response_drain_wall_ms'] for w in ws for r in w['business_requests'])/n,summary_sha256=c['summary']['sha256'])
  assert row['worker_errors']==0
  rows.append(row)
(E/'phase-results.json').write_text(json.dumps(rows,indent=2)+'\n')
with (E/'phase-results.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
main=[r for r in rows if r['stage']=='main' and r['phase']=='evaluation'];assert len(main)==30
apps=list(dict.fromkeys(r['app'] for r in main));comparison=[]
for app in apps:
 rr={r['arm']:r for r in main if r['app']==app};off=rr['jac-off']['http_ms'];base=rr['jac-base-wait']['http_ms'];ad=rr['jac-adaptive-wait']['http_ms']
 cat=next(c for c in m['catalogs'] if c['app']==app)
 comparison.append(dict(app=app,off_ms=off,base_ms=base,adaptive_ms=ad,base_vs_off_percent=100*(base/off-1),adaptive_vs_off_percent=100*(ad/off-1),adaptive_vs_base_percent=100*(ad/base-1),business_catalog=cat['business'],all_entry_one_block=bool(cat['business']) and all(c['sqlblock_templates']==1 for c in cat['business'])))
(E/'comparison.json').write_text(json.dumps(comparison,indent=2)+'\n')
with (E/'comparison.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=list(comparison[0]));w.writeheader();w.writerows(comparison)
import matplotlib;matplotlib.use('Agg');import matplotlib.pyplot as plt
fig,ax=plt.subplots(figsize=(12,4.9));xx=list(range(len(apps)))
for k,(arm,label,color) in enumerate([('off_ms','Off','#8794a6'),('base_ms','Base + wait','#3277a8'),('adaptive_ms','Adaptive + wait','#39855c')]):
 ax.bar([x+(k-1)*.26 for x in xx],[r[arm]/1000 for r in comparison],width=.25,label=label,color=color)
ax.set_xticks(xx,[a.replace('_','\n',1) for a in apps],fontsize=8);ax.set_ylabel('HTTP seconds / 3-request workflow');ax.spines[['top','right']].set_visible(False);ax.legend(frameon=False)
fig.text(.5,.01,'Direct TCP to clarity1. Short diagnostic: C1 per mode/app, 2 evaluation workflows; cold/warmup excluded.',ha='center',fontsize=9);fig.tight_layout(rect=(0,.04,1,1));fig.savefig(E/'deep-direct-comparison.png',dpi=180);fig.savefig(E/'deep-direct-comparison.pdf');plt.close(fig)
for r in comparison:print(json.dumps(r))
