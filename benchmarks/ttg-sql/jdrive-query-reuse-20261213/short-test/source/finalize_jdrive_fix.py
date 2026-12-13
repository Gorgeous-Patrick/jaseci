import hashlib,json
from pathlib import Path
r=Path('/dev/shm/visitweave-jdrive-reuse-20261213/compiler-fix-short-v1')
def ref(p):return {'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
plan=json.loads((r/'plan.json').read_text());runtime=json.loads(Path(plan['runtime_plan']['path']).read_text());freeze=json.loads(Path(runtime['source_freeze']['path']).read_text())
assert all(ref(Path(x['path']))==x for x in plan['harness'])
assert all(ref(Path(x['live']['path']))==x['live'] and ref(Path(x['snapshot']['path']))==x['snapshot'] for x in freeze['files'])
progress=json.loads((r/'progress.json').read_text());assert len(progress)==3 and all(x['exit_code']==0 for x in progress)
refs=[];children=0
for p in (r/'native/jdrive').glob('lifecycle-*.json'):
 d=json.loads(p.read_text());assert d['stopped']['passed'];state=d['stopped']['after']
 assert state['pg_status']==3 and not state['pidfile_exists'] and state['pid'] is None
 assert d['guard_error'] is None and d['tunnel_exit']==0 and all(x['exit_code']==0 for x in d['children'])
 children+=len(d['children']);refs.append(ref(p))
assert len(refs)==3 and children==37
for stage,n in [('pilot',3),('main',9)]:
 d=json.loads((r/f'native/jdrive/{stage}/index.json').read_text())
 assert d['passed'] and d['source_after_passed'] and len(d['rows'])==n and all(x['passed'] for x in d['rows'])
result={'passed':True,'source_after_passed':True,'lifecycles':refs,'children_all_exit0':children,'stages':progress,
 'closure_reader_note':{'original_wrapper_exit':1,'error':'KeyError pg_status after main exited0; original expected flat stopped, actual schema stopped.after','repair_scope':'Saved metadata only; no capture/source/DB changes or retry'},'reader':ref(Path(__file__))}
assert not (r/'complete.json').exists();(r/'complete.json').write_text(json.dumps(result,indent=2)+'\n')
print('Verified complete: 12 accepted cells, 37 children exit0, PG stopped, sources match')
