"""Post-stop hash-checked diagnostic archives, never reads DB or secrets."""
import hashlib,json,subprocess,shlex,tarfile,time
from pathlib import Path
ROOT=Path('/home/baichuan/jaseci');E=ROOT/'project-notes/measurements/visitweave-keycloak-direct-adaptive-20261214';P=E/'plan-v2/plan.json';plan=json.loads(P.read_text());task=Path(plan['output'])/'keycloak_attribute_inheritance';out=E/'analysis-v1';out.mkdir(exist_ok=False)
def checked(r):
 b=Path(r['path']).read_bytes();assert hashlib.sha256(b).hexdigest()==r['sha256'];return json.loads(b)
for r in checked(plan['source_manifest'])['files']:assert hashlib.sha256(Path(r['path']).read_bytes()).hexdigest()==r['sha256']
life=[]
for p in task.glob('lifecycle-*.json'):
 d=json.loads(p.read_text());s=d['stopped'].get('after',d['stopped']);assert s['pg_status']==3 and not s['pidfile_exists'];assert not d['guard_error'];assert all(c['exit_code']==0 for c in d['children']);assert d['tunnel_exit'] is None;life.append({'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()})
assert len(life)==3
ssh=['ssh','-T','-o','HostName=141.212.48.139','-o','HostKeyAlias=clarity1.eecs.umich.edu','-o','BatchMode=yes','-o','ConnectTimeout=15','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(ROOT/'project-notes/measurements/ttg-deep-remote-20261202/known_hosts'),'baichuan@clarity1.eecs.umich.edu']
cells=[]
for stage in ['pilot','main']:
 idx=json.loads((task/stage/'index.json').read_text());assert idx['passed'] and idx['source_after_passed'];assert len(idx['rows'])==1
 for row in idx['rows']:
  assert row['passed'];a=row['archive_receipt'];assert a['passed'] and a['remote_full_readback']['passed'];status=checked(a['status']);assert status['passed']
  for ph in ['cold','warmup','evaluation']:assert status['phases'].get(ph,{'workflows':0})['workflows']==plan[stage][ph]
  mapping=checked(a['member_map']);arc=a['archive'];dest=out/(stage+'-'+row['cell']['arm']+'.tar.gz')
  with dest.open('xb') as f:subprocess.run(ssh+[shlex.join(['cat',arc['remote_path']])],stdout=f,check=True,timeout=120)
  assert dest.stat().st_size==arc['bytes'] and hashlib.sha256(dest.read_bytes()).hexdigest()==arc['sha256']
  directory=out/(stage+'-'+row['cell']['arm']);directory.mkdir();selected=[]
  with tarfile.open(dest) as t:
   for m in mapping['members']:
    name=m['member']
    if name!='summary.json' and not name.startswith('latency-probe-2-') and not (name.startswith('live-wire-2-') and name.endswith('.api.jsonl')):continue
    data=t.extractfile(name).read();assert len(data)==m['bytes'] and hashlib.sha256(data).hexdigest()==m['sha256'];assert Path(name).name==name
    (directory/name).write_bytes(data);selected.append(m)
  cells.append(dict(stage=stage,arm=row['cell']['arm'],archive=arc,directory=str(directory),selected=selected))
(out/'manifest.json').write_text(json.dumps(dict(passed=True,source_after_passed=True,lifecycles=life,cells=cells,finished=time.time()),indent=2)+'\n');print('PASS two cells, source/lifecycle/archive/member hashes')
