import json,collections
from pathlib import Path
E=Path('/home/baichuan/jaseci/project-notes/measurements/visitweave-keycloak-splitssh2-20261214');M=json.loads((E/'analysis-v1/manifest.json').read_text());results=[]
for c in M['cells']:
 p=Path(c['directory']);s=json.loads((p/'summary.json').read_text());ids={r['request_id'] for w in s['workflows'] if w['phase']=='evaluation' for r in w['business_requests']};connections={}
 for f in p.glob('*.connections.jsonl'):
  for line in f.open():
   r=json.loads(line);assert r['connection_id'] not in connections,'Object ID reused, route ambiguous';connections[r['connection_id']]=r
 counters=collections.Counter();roles=collections.defaultdict(set)
 for f in p.glob('latency-probe-2-*.jsonl'):
  if '.connections.' in f.name:continue
  for line in f.open():
   r=json.loads(line)
   if r['origin_request_id'] not in ids:continue
   conn=connections[r['connection_id']];k=(r['role'],conn['redirected']);counters[k]+=1;roles[r['role']].add(r['connection_id'])
 row=dict(stage=c['stage'],arm=c['arm'],connections=list(connections.values()),calls=[dict(role=r,redirected=d,calls=n) for (r,d),n in counters.items()],cross_role_connection_ids=sorted(roles['foreground']&roles['background_prefetch']))
 if c['arm']=='jac-base-wait':assert counters['background_prefetch',True]>0
 results.append(row);print(c['stage'],c['arm'],row['calls'],'cross',row['cross_role_connection_ids'])
for p in (E/'plan-v1/native/keycloak_attribute_inheritance').glob('lifecycle-*.json'):
 d=json.loads(p.read_text());assert d['background_tunnel_exit'] is not None
(E/'analysis-v1/actual-routing-proof.json').write_text(json.dumps({'passed':True,'rows':results,'scope':'Actual evaluation per-call connection joins; no inferred per-role routing. Both transport processes stopped.'},indent=2)+'\n')
