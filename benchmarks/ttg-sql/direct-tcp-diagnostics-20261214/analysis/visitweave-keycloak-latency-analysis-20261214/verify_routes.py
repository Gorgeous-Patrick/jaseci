"""Report actual routes and overlap; never infer full isolation from configuration."""
import json,collections,hashlib
from pathlib import Path
E=Path('/home/baichuan/jaseci/project-notes/measurements/visitweave-keycloak-splitssh2-20261214');M=json.loads((E/'analysis-v1/manifest.json').read_text());results=[]
for c in M['cells']:
 p=Path(c['directory']);s=json.loads((p/'summary.json').read_text());ids={r['request_id'] for w in s['workflows'] if w['phase']=='evaluation' for r in w['business_requests']};connections={};sql={}
 for f in p.glob('*.connections.jsonl'):
  for r in map(json.loads,f.open()):
   assert r['connection_id'] not in connections,'Object ID reused, route ambiguous';connections[r['connection_id']]=r
 for f in p.glob('*.api.jsonl'):
  for r in map(json.loads,f.open()):sql[hashlib.sha256(r['sql'].encode()).hexdigest()]=r['sql']
 calls=[r for f in p.glob('latency-probe-2-*.jsonl') if '.connections.' not in f.name for r in map(json.loads,f.open())]
 for r in calls:r['peer']=connections[r['connection_id']]['peer_port']
 observed=[r for r in calls if r['origin_request_id'] in ids];counts=collections.Counter((r['role'],r['peer']) for r in observed)
 fg=[r for r in observed if r['role']=='foreground'];bg=[r for r in calls if r['role']=='background_prefetch'];bgpeers={r['peer'] for r in bg if r['origin_request_id'] in ids};shared=[r for r in fg if r['peer'] in bgpeers]
 overlap=[r for r in shared if any(b['peer']==r['peer'] and b['start_ns']<r['end_ns'] and b['end_ns']>r['start_ns'] for b in bg)]
 row=dict(stage=c['stage'],arm=c['arm'],connections=list(connections.values()),calls=[dict(role=r,peer=peer,calls=n) for (r,peer),n in counts.items()],all_foreground_background_peer_sets_disjoint=not shared,shared_foreground_calls=len(shared),shared_sql_counts=dict(collections.Counter(sql[r['sql_sha256']] for r in shared)),shared_foreground_with_overlapping_background_calls=len(overlap))
 if c['arm']=='jac-base-wait':assert any(r['redirected'] for r in connections.values()) and bg,'Diagnostic not exercised'
 results.append(row);print(c['stage'],c['arm'],row['calls'],'shared',row['shared_sql_counts'],'overlaps',len(overlap))
for p in (E/'plan-v1/native/keycloak_attribute_inheritance').glob('lifecycle-*.json'):
 d=json.loads(p.read_text());assert d['background_tunnel_exit'] is not None
(E/'analysis-v1/actual-routing-proof.json').write_text(json.dumps({'mapping_passed':True,'rows':results,'scope':'Actual per-call joins. Full per-role disjointness is a reported boolean, not assumed. Snapshot of pool reuse and overlaps; both transports stopped.'},indent=2)+'\n')
