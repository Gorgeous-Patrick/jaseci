import os,sys,json,socket,subprocess,time,hashlib,shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2];OWN=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'reproduction/visitweave-cyclic-closure-20261213'))
import remote_owned as remote_module
# Same pinned clarity1 host identity; verified study endpoint avoids prior DNS-only failures.
remote_module.HOST='baichuan@141.212.48.139'
def ssh():return ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=15','-o','StrictHostKeyChecking=yes','-o','HostKeyAlias=clarity1.eecs.umich.edu','-o','UserKnownHostsFile='+str(remote_module.KNOWN),remote_module.HOST]
remote_module.ssh=ssh
OUT=ROOT/'project-notes/measurements/visitweave-jdrive-edge-invalidation-20261214/run-v1';OUT.mkdir(parents=True)
assert not (OUT/'started.json').exists()
assert shutil.disk_usage(ROOT).free>2*1024**3
remote=remote_module.Remote(ROOT/'project-notes/measurements/visitweave-cyclic-closure-20261213/small-check-owner-v1')
plan=json.loads((ROOT/'project-notes/measurements/visitweave-cyclic-closure-20261213/source-v3-wait-default/plan.json').read_text())
with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
secret=json.loads((remote.directory/'credentials.json').read_text());connection=OUT/'private-connection.json'
fd=os.open(connection,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'w') as f:json.dump(dict(host='127.0.0.1',port=port,user=secret['user'],password=secret['password'],database='postgres'),f)
env=os.environ|plan['environment']|dict(CHECK_CONNECTION=str(connection),CHECK_PROJECT=str(OWN),CHECK_RESULT=str(OUT/'result.json'),TTG_RUNTIME_CACHE=str(ROOT/'project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v1/cache'),TTG_CACHE_DIR=str(ROOT/'project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v1/compiler'),PYTHONDONTWRITEBYTECODE='1')
command=plan['launch_argv']+['-B',str(OWN/'bootstrap.py')]
source={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in OWN.iterdir() if p.is_file()}
receipt=dict(passed=False,command=command,started=time.time(),owner=remote.reservation['owner'],source=source)
tunnel=child=None
try:
    before=remote.rpc('status');assert before['pg_status']==3 and not before['pidfile_exists'];receipt['before']=before
    remote.rpc('start')
    with (OUT/'tunnel.log').open('x') as tl,(OUT/'native.log').open('x') as log:
        tunnel=subprocess.Popen(remote.tunnel_argv(port),stdout=tl,stderr=subprocess.STDOUT);receipt['tunnel_pid']=tunnel.pid
        for _ in range(100):
            assert tunnel.poll() is None
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.1)
        else:raise TimeoutError('Tunnel')
        child=subprocess.Popen(command,env=env,cwd=OWN,stdout=log,stderr=subprocess.STDOUT);receipt['child_pid']=child.pid
        (OUT/'started.json').write_text(json.dumps(receipt,indent=2))
        receipt['exit_code']=child.wait(timeout=240)
        assert receipt['exit_code']==0,'Native failure; inspect preserved native.log'
        result=json.loads((OUT/'result.json').read_text());assert result['passed'] and len(result['cases'])==12
        receipt['passed']=True
finally:
    if child and child.poll() is None:
        child.terminate()
        try:child.wait(timeout=10)
        except subprocess.TimeoutExpired:child.kill();child.wait(timeout=10)
    if tunnel and tunnel.poll() is None:tunnel.terminate();tunnel.wait(timeout=10)
    receipt['stopped']=remote.rpc('stop');receipt['children_exited']=all(p is None or p.poll() is not None for p in [child,tunnel]);receipt['finished']=time.time()
    receipt['source_after_passed']=all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in source.items())
    (OUT/'lifecycle.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps({k:receipt[k] for k in ['passed','exit_code','children_exited','source_after_passed']}))
