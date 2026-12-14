"""After-stop exact archives only; never queries business databases."""
import hashlib,json,subprocess,shlex,tarfile
from pathlib import Path
ROOT=Path('/home/baichuan/jaseci');E=ROOT/'project-notes/measurements/visitweave-deep-direct-20261214';P=E/'plan-v1/plan.json'
def ref(p):return dict(path=str(p.resolve()),sha256=hashlib.sha256(p.read_bytes()).hexdigest())
def checked(r):
 p=Path(r['path']);assert ref(p)['sha256']==r['sha256'];return json.loads(p.read_text())
plan=json.loads(P.read_text());native=Path(plan['output']);index=json.loads((native/'suite-index.json').read_text());assert index['passed'] and index['source_after_passed'];assert len(index['rows'])==30 and all(r['exit_code']==0 for r in index['rows'])
for r in checked(plan['source_manifest'])['files']:assert ref(Path(r['path']))==r
out=E/'analysis-v1';out.mkdir(exist_ok=False)
ssh=['ssh','-T','-o','HostName=141.212.48.139','-o','HostKeyAlias=clarity1.eecs.umich.edu','-o','BatchMode=yes','-o','ConnectTimeout=15','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(ROOT/'project-notes/measurements/ttg-deep-remote-20261202/known_hosts'),'baichuan@clarity1.eecs.umich.edu']
cells=[];life=[];catalogs=[]
for case in plan['cases']:
 task=native/case['app'];cat=json.loads((task/'catalog.json').read_text());assert cat['passed'];catalogs.append(dict(app=case['app'],ref=ref(task/'catalog.json'),business=[dict(walker=r['walker'],sqlblock_templates=len(r['blocks']),sqlregion_templates=len(r['regions'])) for r in cat['walkers'] if r['walker_role']=='business_entry']))
 ls=list(task.glob('lifecycle-*.json'));assert len(ls)==3
 for p in ls:
  d=json.loads(p.read_text());s=d['stopped'].get('after',d['stopped']);assert s['pg_status']==3 and not s['pidfile_exists'];assert not d['guard_error'];assert all(c['exit_code']==0 for c in d['children']);assert d['tunnel_exit'] is None;life.append(ref(p))
 for stage in ['pilot','main']:
  idx=json.loads((task/stage/'index.json').read_text());assert idx['passed'] and idx['source_after_passed'];assert len(idx['rows'])==3
  for row in idx['rows']:
   a=row['archive_receipt'];assert row['passed'] and a['passed'] and a['remote_full_readback']['passed'];status=checked(a['status']);assert status['passed'];mapping=checked(a['member_map']);arc=a['archive'];label=case['app']+'-'+stage+'-'+row['cell']['arm'];dest=out/(label+'.tar.gz')
   for ph in ['cold','warmup','evaluation']:assert status['phases'].get(ph,{'workflows':0})['workflows']==plan[stage][ph]
   with dest.open('xb') as f:subprocess.run(ssh+[shlex.join(['cat',arc['remote_path']])],stdout=f,check=True,timeout=120)
   assert dest.stat().st_size==arc['bytes'] and ref(dest)['sha256']==arc['sha256']
   directory=out/label;directory.mkdir();selected=[]
   with tarfile.open(dest) as t:
    for m in mapping['members']:
     name=m['member']
     if name!='summary.json' and not (name.startswith('latency-probe-2-') and ('.connections.' in name or '.startup.' in name)):continue
     data=t.extractfile(name).read();assert len(data)==m['bytes'] and hashlib.sha256(data).hexdigest()==m['sha256'];assert Path(name).name==name
     (directory/name).write_bytes(data);selected.append(m)
   summary=json.loads((directory/'summary.json').read_text());assert summary['passed'] and summary['native_and_physical_oracles_passed'];assert not summary['cleanup_errors']
   connections=[json.loads(ln) for f in directory.glob('*.connections.jsonl') for ln in f.read_text().splitlines()];assert connections and all(r['peer_ip']=='141.212.48.139' and r['peer_port']==55436 and r['local_ip']=='141.212.48.138' for r in connections)
   if row['cell']['arm']!='jac-off':assert all(r['block_wait_enabled'] for r in summary['block_wait_evidence'])
   cells.append(dict(app=case['app'],case_id=case['case_id'],stage=stage,arm=row['cell']['arm'],archive=arc,directory=str(directory),summary=ref(directory/'summary.json'),selected=selected,connections=connections))
 print(json.dumps(dict(app=case['app'],archives_checked=len(cells))),flush=True)
assert len(cells)==60
(out/'manifest.json').write_text(json.dumps(dict(passed=True,plan=ref(P),sources_verified=True,lifecycles=life,catalogs=catalogs,cells=cells),indent=2)+'\n')
print('PASS: 60 cells, 30 lifecycles, exact archives and direct peer evidence')
