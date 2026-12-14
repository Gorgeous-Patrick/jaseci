import json,hashlib,subprocess,sys,datetime
from pathlib import Path
R=Path('/home/baichuan/jaseci');E=R/'project-notes/measurements/visitweave-deep-direct-20261214';refs=[];native=E/'plan-v1/native';plan=json.loads((E/'plan-v1/plan.json').read_text())
for case in plan['cases']:
 if case['app']=='watershed_reaches':continue # Previously verified interim, reused below.
 p=native/case['app']/'main/index.json'
 if not p.exists():continue
 idx=json.loads(p.read_text())
 if not idx['passed']:continue
 assert idx['source_after_passed'] and len(idx['rows'])==3
 for row in idx['rows']:
  a=row['archive_receipt'];assert row['passed'] and a['remote_full_readback']['passed'];refs.append(dict(app=case['app'],arm=row['cell']['arm'],archive=a['archive'],summary=a['summary_archive']))
code='''import json,tarfile,hashlib,statistics,collections
refs=REFS;result=[]
for ref in refs:
 with tarfile.open(ref['archive']['remote_path']) as t:b=t.extractfile('summary.json').read()
 assert hashlib.sha256(b).hexdigest()==ref['summary']['sha256'] and len(b)==ref['summary']['bytes']
 s=json.loads(b);assert s['passed'] and s['native_and_physical_oracles_passed'];ws=[w for w in s['workflows'] if w['phase']=='evaluation'];assert len(ws)==2;ids={r['request_id'] for w in ws for r in w['business_requests']};q=collections.defaultdict(collections.Counter)
 for r in s['request_role_counts']:
  if r['request_id'] in ids:q[r['role']].update(r['counts'])
 result.append(dict(app=ref['app'],arm=ref['arm'],mean_http_ms=statistics.mean(w['total_http_ms'] for w in ws),http_vector_ms=[w['total_http_ms'] for w in ws],foreground_SQL=q['foreground']['SENT']/len(ws),background_SQL=q['background_prefetch']['SENT']/len(ws),summary_sha256=ref['summary']['sha256'],correctness_passed=True))
print(json.dumps(result,indent=2))
'''.replace('REFS',repr(refs))
sys.path.insert(0,str(R/'reproduction/visitweave-deep-direct-20261214'));from remote_owned import ssh
start=datetime.datetime.now(datetime.timezone.utc).isoformat();proc=subprocess.run(ssh()+['python3 -'],input=code,text=True,capture_output=True,timeout=45);assert proc.returncode==0,proc.stderr
out=E/'user-requested-completed-interim-v1.json';out.write_text(json.dumps(dict(scope='User-requested interim; closed completed-app main summaries only, no active results/SQL reads; full capture remains unchanged',started=start,finished=datetime.datetime.now(datetime.timezone.utc).isoformat(),refs=refs,rows=json.loads(proc.stdout)),indent=2)+'\n');rows=[dict(app='watershed_reaches',**r) for r in json.loads((E/'user-requested-watershed-interim-v1.json').read_text())['rows']]+json.loads(proc.stdout)
for app in dict.fromkeys(r['app'] for r in rows):
 rr={r['arm']:r['mean_http_ms'] for r in rows if r['app']==app};off=rr['jac-off'];base=rr['jac-base-wait'];ad=rr['jac-adaptive-wait'];print(json.dumps(dict(app=app,off_s=off/1000,base_s=base/1000,adaptive_s=ad/1000,base_percent=100*(base/off-1),adaptive_percent=100*(ad/off-1))))
