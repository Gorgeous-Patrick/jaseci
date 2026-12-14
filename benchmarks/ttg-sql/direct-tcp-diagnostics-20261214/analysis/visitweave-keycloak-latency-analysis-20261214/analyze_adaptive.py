import json,hashlib,statistics,collections
from pathlib import Path
E=Path('/home/baichuan/jaseci/project-notes/measurements/visitweave-keycloak-direct-adaptive-20261214/analysis-v1');m=json.loads((E/'manifest.json').read_text());out=[]
def stats(v):
 v=sorted(v);return dict(n=len(v),sum=sum(v),mean=statistics.mean(v),median=statistics.median(v),p95=v[int((len(v)-1)*.95)],max=max(v))
for cell in m['cells']:
 d=Path(cell['directory']);s=json.loads((d/'summary.json').read_text());req={r['request_id']:(w['phase'],r['operation_id']) for w in s['workflows'] for r in w['business_requests']};sql={}
 for p in d.glob('live-wire-2-*.api.jsonl'):
  for line in p.open():
   r=json.loads(line);sql[hashlib.sha256(r['sql'].encode()).hexdigest()]=r['sql']
 rows=[json.loads(line) for p in d.glob('latency-probe-2-*.jsonl') if '.connections.' not in p.name for line in p.open()];groups=collections.defaultdict(list)
 for r in rows:
  if r['origin_request_id'] not in req:continue
  assert not r.get('error_type');phase,op=req[r['origin_request_id']]
  groups[phase,r['role'],r['sql_sha256']].append(r)
 result=dict(stage=cell['stage'],arm=cell['arm'],phases={},groups=[])
 for ph in ['cold','warmup','evaluation']:
  ws=[w for w in s['workflows'] if w['phase']==ph]
  if not ws:continue
  rs=[r for r in rows if r.get('origin_request_id') in req and req[r['origin_request_id']][0]==ph and r['role']=='foreground']
  result['phases'][ph]=dict(workflows=len(ws),http_ms=[w['total_http_ms'] for w in ws],mean_http_ms=statistics.mean(w['total_http_ms'] for w in ws),fg_calls_per_wf=len(rs)/len(ws),fg_recv_ge20_per_wf=sum(r['recv_ge20ms'] for r in rs)/len(ws),fg_recv30_60_per_wf=sum(r['recv_30_60ms'] for r in rs)/len(ws),fg_per_wf={k:sum(r.get(k,0) for r in rs)/len(ws)/1e6 for k in ['wall_ns','cpu_ns','pre_send_wall_ns','pre_send_cpu_ns','send_wall_ns','recv_wall_ns','recv_cpu_ns']})
 for (ph,role,sha),rs in groups.items():
  result['groups'].append(dict(phase=ph,role=role,sql_sha=sha,sql=sql.get(sha),calls=len(rs),recv_ge20=sum(r['recv_ge20ms'] for r in rs),recv30_60=sum(r['recv_30_60ms'] for r in rs),**{k:stats([r.get(k,0)/1e6 for r in rs]) for k in ['wall_ns','cpu_ns','pre_send_wall_ns','send_wall_ns','recv_wall_ns','recv_cpu_ns','max_recv_ns']}))
 out.append(result)
 print(cell['stage'],cell['arm'],json.dumps(result['phases']['evaluation']))
(E/'phase-analysis.json').write_text(json.dumps(out,indent=2)+'\n')
for c in out:
 if c['stage']!='main':continue
 print('\nTOP',c['arm'])
 for g in sorted([g for g in c['groups'] if g['phase']=='evaluation' and g['role']=='foreground'],key=lambda g:g['wall_ns']['sum'],reverse=True)[:4]:print(g['sql'][:90],g['calls'],{k:g[k] for k in ['wall_ns','recv_wall_ns','cpu_ns','recv30_60']})
