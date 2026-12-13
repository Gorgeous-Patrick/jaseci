"""Fresh JDrive short run: accepted protocol, isolated compiler-only patch."""
import argparse, datetime, hashlib, json, os, shutil, subprocess, sys, time
from pathlib import Path

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
PARENT=REPO/'project-notes/measurements/visitweave-reformulator-suite-20261211/run-v1/source/plan.json'
def ref(p):
 p=Path(p);return {'path':str(p.resolve()),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
def write(p,v):p.write_text(json.dumps(v,indent=2)+'\n')
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args()
root=a.root.resolve()
assert root.is_relative_to(Path('/dev/shm/visitweave-jdrive-reuse-20261213')) and not root.exists()
assert shutil.disk_usage('/dev/shm').free>(400+256)*1024**2
assert shutil.disk_usage(REPO).free>2*1024**3
root.mkdir(parents=True);source=root/'source';source.mkdir()
old=json.loads(PARENT.read_text());prior=json.loads(Path(old['source_freeze']['path']).read_text())
oldroot=Path(old['environment']['TTG_RUNTIME_SOURCE']);runtime=source/'runtime';rows=[];changed=[]
for row in prior['files']:
 live=Path(row['live']['path']);snap=Path(row['snapshot']['path'])
 assert ref(snap)==row['snapshot']
 actual=ref(live)
 if actual!=row['live']:changed.append(str(live.relative_to(REPO/'jac-ttg')))
 target=runtime/snap.relative_to(oldroot);target.parent.mkdir(parents=True,exist_ok=True)
 shutil.copyfile(live,target);rows.append({'live':actual,'snapshot':ref(target)})
assert changed==['jac/jaclang/runtime/ttg_output_tree.py'],changed
freeze=source/'runtime-source.json';write(freeze,{'live_source':str(REPO/'jac-ttg'),'files':rows,'parent':old['source_freeze']})
patch=source/'compiler.patch'
shutil.copyfile(REPO/'project-notes/measurements/visitweave-jdrive-reuse-20261213/compiler-fix-v1/compiler.patch',patch)
old['environment']['TTG_RUNTIME_SOURCE']=str(runtime)
old['source_freeze']=ref(freeze);old['runtime_diff']=ref(patch)
old['compiler_fix_parent']=ref(PARENT);old['compiler_fix_scope']=changed
plan=source/'plan.json';write(plan,old)
harness=[ref(f) for f in sorted(HERE.glob('*.py'))]+[ref(f) for f in sorted((HERE/'js').glob('*.js'))]
write(root/'plan.json',{'parent':ref(PARENT),'runtime_plan':ref(plan),'harness':harness,'runtime_changes':changed,
 'counts':{'pilot_cells':3,'main_cells':9,'main_processes_per_mode':3,'main_per_process':{'cold':1,'warmup':2,'evaluation':3}},
 'resources':{'new_root_bytes_cap':400*1024**2,'tmpfs_free_floor':256*1024**2,'cell_raw_cap':128*1024**2,'cell_archive_cap':32*1024**2},
 'start':now(),'pid':os.getpid(),'tmpfs_free_before':shutil.disk_usage('/dev/shm').free,'DB_host':'clarity1'})
task=root/'native/jdrive';progress=[]
for action in ('prepare','pilot','main'):
 command=[sys.executable,'-B',str(HERE/'experiment.py'),action,'--task',str(task)]
 if action=='prepare':command+=['--case','jdrive255','--runtime-plan',str(plan)]
 with (root/(action+'.log')).open('x') as log:
  proc=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
  row={'stage':action,'pid':proc.pid,'command':command,'started':now(),'log':str(root/(action+'.log'))};progress.append(row);write(root/'progress.json',progress)
  print(json.dumps(row),flush=True)
  while proc.poll() is None:time.sleep(5)
  row.update(exit_code=proc.returncode,finished=now());write(root/'progress.json',progress)
  print(json.dumps(row),flush=True)
  assert proc.returncode==0, 'Stage failed; preserve all evidence'
 assert all(ref(Path(r['live']['path']))==r['live'] and ref(Path(r['snapshot']['path']))==r['snapshot'] for r in rows)
 assert all(ref(Path(r['path']))==r for r in harness)
 assert sum(f.stat().st_size for f in root.rglob('*') if f.is_file())<=400*1024**2
idx=json.loads((task/'main/index.json').read_text());pilot=json.loads((task/'pilot/index.json').read_text())
assert idx['passed'] and idx['source_after_passed'] and len(idx['rows'])==9
assert pilot['passed'] and pilot['source_after_passed'] and len(pilot['rows'])==3
lifecycles=[]
for path in task.glob('lifecycle-*.json'):
 d=json.loads(path.read_text());assert d['stopped']['passed'];state=d['stopped']['after']
 assert state['pg_status']==3 and not state['pidfile_exists'] and state['pid'] is None
 assert d['guard_error'] is None and d['tunnel_exit']==0 and all(c['exit_code']==0 for c in d['children'])
 lifecycles.append(ref(path))
assert len(lifecycles)==3
write(root/'complete.json',{'passed':True,'finished':now(),'source_after_passed':True,'main':ref(task/'main/index.json'),'pilot':ref(task/'pilot/index.json'),'lifecycles':lifecycles,'progress':ref(root/'progress.json')})
print('COMPLETE 12/12 cells; all owned processes and PostgreSQL stopped',flush=True)
