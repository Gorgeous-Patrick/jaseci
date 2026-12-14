"""Serial, task-owned comparison controller. No old DB or result mutation."""
import argparse, datetime, hashlib, json, os, secrets, shutil, socket
import subprocess, sys, threading, time, traceback, uuid
from pathlib import Path
import jac_side as jac
from remote_owned import Remote

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
E=ROOT/'project-notes/measurements/visitweave-keycloak-splitssh2-20261214'
ARMS=['jac-off','jac-base-wait']
DEPENDENCIES=ROOT/'reproduction/visitweave-reformulator-20261211/js/node_modules'

def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2)+'\n')
def private(path,value):
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as f:json.dump(value,f)
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def stamp():return datetime.datetime.now(datetime.timezone.utc).isoformat()

class Controller:
    def __init__(self, task):
        self.task=Path(task).resolve();self.remote=Remote(self.task/'remote')
        self.children=[];self.error=None;self.active=None;self.deadline=None;self.sample=None;self.sample_lock=threading.Lock()
        self.done=threading.Event();self.route=dict(local_port=port(),owner=self.remote.reservation['owner'])
        self.tunnel=None;self.bg_tunnel=None
    def query(self, database, sql, params=None):
        p=subprocess.run(['node',str(HERE/'js/admin.js')],input=json.dumps(dict(sql=sql,params=params or [])),
          env=dict(os.environ,NODE_PATH=str(DEPENDENCIES),DATABASE_URL=self.remote.connection_url(self.route['local_port'],database)),
          text=True,capture_output=True,timeout=60)
        if p.returncode:
            with (self.task/'admin-failures.jsonl').open('a') as f:f.write(json.dumps(dict(utc=stamp(),sql=sql,error=p.stderr))+'\n')
            raise RuntimeError('Task admin query failed: '+p.stderr[-500:])
        return json.loads(p.stdout)
    def admin(self, action, database, logfile):
        assert database.startswith('vwref_') and database.replace('_','').isalnum()
        self.check()
        result=self.query('postgres' if action=='create' else database,
                          'CREATE DATABASE '+database if action=='create' else 'ANALYZE')
        write(logfile,result)
    def start(self):
        log=(self.task/('tunnel-'+uuid.uuid4().hex[:8]+'.log')).open('x')
        self.tunnel=subprocess.Popen(self.remote.tunnel_argv(self.route['local_port']),stdout=log,stderr=subprocess.STDOUT)
        self.tunnel_log=log
        self.route['background_local_port']=port()
        self.bg_log=(self.task/('background-tunnel-'+str(os.getpid())+'.log')).open('x')
        self.bg_tunnel=subprocess.Popen(self.remote.tunnel_argv(self.route['background_local_port']),stdout=self.bg_log,stderr=subprocess.STDOUT)
        os.environ['VW_DIAGNOSTIC_BG_PORT']=str(self.route['background_local_port'])
        time.sleep(.3);assert self.tunnel.poll() is None and self.bg_tunnel.poll() is None
        write(self.task/('controller-'+str(os.getpid())+'.json'),dict(pid=os.getpid(),argv=sys.argv,started_utc=stamp(),route=self.route))
        self.monitor_log=(self.task/('db-monitor-'+str(os.getpid())+'.jsonl')).open('x')
        self.monitor=subprocess.Popen(['node',str(HERE/'js/monitor.js')],
            env=dict(os.environ,NODE_PATH=str(DEPENDENCIES),DATABASE_URL=self.remote.connection_url(self.route['local_port'],'postgres')),
            stdout=self.monitor_log,stderr=subprocess.STDOUT)
        self.thread=threading.Thread(target=self.watch,daemon=True);self.thread.start()
    def check(self):
        if self.error:raise RuntimeError(self.error)
        if self.bg_tunnel is not None:assert self.bg_tunnel.poll() is None,'Background transport exited'
        if self.deadline is not None and time.monotonic()>self.deadline:raise TimeoutError('Pilot-derived cell deadline')
        assert shutil.disk_usage(self.task).free>2*1024**3,'Local 2GiB free floor'
        with self.sample_lock:
            if self.sample and self.sample.exists():
                assert sum(p.stat().st_size for p in self.sample.rglob('*') if p.is_file())<=512*1024**2,'New cell raw cap; preserve failure'
        available=next(int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
        assert available>2*1024**3,'Host memory reserve'
    def watch(self):
        while not self.done.wait(5):
            try:
                self.check()
                processes=[]
                for p in self.children:
                    if p.poll() is None:
                        status=Path(f'/proc/{p.pid}/status').read_text()
                        fields={line.split(':')[0]:line.split(':',1)[1].strip() for line in status.splitlines() if line.startswith(('VmRSS:','Threads:','State:'))}
                        stat=Path(f'/proc/{p.pid}/stat').read_text().split();fields['cpu_user_ticks']=int(stat[13]);fields['cpu_system_ticks']=int(stat[14])
                        processes.append(dict(pid=p.pid,**fields))
                with (self.task/'supervision.jsonl').open('a') as f:
                    f.write(json.dumps(dict(utc=stamp(),active=self.active,disk_free=shutil.disk_usage(self.task).free,processes=processes))+'\n')
            except Exception as error:
                self.error=str(error)
                for p in self.children:
                    if p.poll() is None:p.terminate()
                return
    def close(self):
        self.done.set()
        if hasattr(self,'thread'):self.thread.join(timeout=6)
        alive=[]
        for p in self.children:
            if p.poll() is None:
                p.terminate()
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=10)
            alive.append(dict(pid=p.pid,exit_code=p.poll()))
        state=self.remote.rpc('stop')
        if hasattr(self,'monitor'):
            self.monitor.terminate();self.monitor.wait(timeout=10);self.monitor_log.close()
        if self.bg_tunnel is not None:
            self.bg_tunnel.terminate();self.bg_tunnel.wait(timeout=15);self.bg_log.close()
        if self.tunnel is not None:
            self.tunnel.terminate();self.tunnel.wait(timeout=15);self.tunnel_log.close()
        write(self.task/('lifecycle-'+uuid.uuid4().hex[:8]+'.json'),dict(utc=stamp(),children=alive,
             background_tunnel_exit=self.bg_tunnel.returncode if self.bg_tunnel else None,stopped=state,tunnel_exit=self.tunnel.returncode if self.tunnel else None,guard_error=self.error))

def validate_physical_modules(rows,case_id):
    # Deep's independently verified fixture has exactly one actor-entry edge.
    # It is a built-in GenericEdge, not an application-defined edge type.
    declared=jac.CASE_REGISTRY[case_id]
    generic_edges=declared.get('builtin_generic_edges',1 if case_id.startswith('deep/') else 0)
    for r in rows:
        builtin=r['arch_type']=='Root' or (generic_edges and r['arch_type']=='GenericEdge')
        assert r['arch_module']==('jaclang.runtime.archetype' if builtin else 'server'),r
        if r['arch_type']=='GenericEdge':
            assert generic_edges and r['kind']=='EdgeAnchor' and r['n']==generic_edges,r

def prepare(task,case_id,runtime_plan,study_plan):
    task=Path(task).resolve();assert not task.exists();task.mkdir(parents=True)
    remote=Remote.initialize(task/'remote')
    control=Controller(task)
    try:
        control.start()
        prepared=jac.prepare_case(case_id,task/'formal-fixture-app')
        declared=jac.CASE_REGISTRY[case_id]
        assert len(prepared.operations)==declared['operations'], 'Declared operation count mismatch'
        parent=Path(runtime_plan).resolve()
        old=json.loads(parent.read_text());runtime=Path(old['environment']['TTG_RUNTIME_SOURCE'])
        freeze=json.loads(Path(old['source_freeze']['path']).read_text())
        assert all(jac.ref(r['live']['path'])==r['live'] and jac.ref(r['snapshot']['path'])==r['snapshot'] for r in freeze['files'])
        cache=task.parent/'compiler-cache'
        version=jac.make_version_plan(old,runtime,cache)
        version['environment']['NODE_PATH']=str(DEPENDENCIES)
        for name in ('runtime','compiler','tmp'):(cache/name).mkdir(parents=True,exist_ok=True)
        write(task/'version.json',version)
        cfg=task/'private';cfg.mkdir(mode=0o700)
        secret=secrets.token_hex(32);configs={}
        for mode in ('off','base-wait','adaptive-wait'):
            configs[mode]=str(jac.write_mode_config(cfg/(mode+'.toml'),mode,secret))
        auth=dict(username='vwref_'+uuid.uuid4().hex,password=secrets.token_hex(24))
        private(cfg/'auth.json',dict(auth=auth,jwt_secret=secret))
        jac.activate_config(prepared.source_dir,configs['off'],configs.values())
        catalog=jac.compile_catalog(prepared,version,task/'catalog.json',timeout=300,check=control.check)
        database='vwref_'+uuid.uuid4().hex[:24]
        context=jac.provision(remote,version,prepared,task/'formal-provision-app',database,
            route=control.route,children=control.children,version_plan_ref=jac.ref(task/'version.json'),
            configs=configs,auth=auth,admin=control.admin,check=control.check)
        private(cfg/'context.json',context)
        # Physical data verification precedes ordinary view installation.
        remote.rpc('start')
        physical=control.query(database,"SELECT kind,arch_type,arch_module,count(*)::int AS n FROM anchors GROUP BY 1,2,3 ORDER BY 1,2,3")
        write(task/'physical-types.json',physical)
        validate_physical_modules(physical['rows'],case_id)
        assert control.query(database,"SELECT count(*)::int AS n FROM anchors WHERE kind IN ('NodeAnchor','EdgeAnchor') AND arch_type NOT IN ('Root') AND root_id IS DISTINCT FROM $1::uuid",[str(uuid.UUID(context['root']))])['rows'][0]['n']==0
        schema=control.query(database,"SELECT json_build_object('version',version(),'indexes',(SELECT json_agg(row_to_json(x)) FROM (SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY tablename,indexname)x),'columns',(SELECT json_agg(row_to_json(x)) FROM (SELECT table_name,column_name,data_type FROM information_schema.columns WHERE table_schema='public' ORDER BY table_name,ordinal_position)x)) AS schema")
        write(task/'database-schema.json',schema)
        write(task/'fixture-state-before.json',control.query(database,'SELECT * FROM anchors ORDER BY id'))
        remote.rpc('stop')
        config=dict(case_id=case_id,database=database,prepared=prepared.public_metadata(),catalog=catalog,
           configs=configs,version=jac.ref(task/'version.json'),fixture_seed=42,visitweave_commit=old['visitweave_commit'],runtime_diff=old['runtime_diff'],
           arms=study_plan['arms'],main_counts={p:study_plan['main'][p] for p in ('cold','warmup','evaluation')},
           pilot_counts={p:study_plan['pilot'][p] for p in ('cold','warmup','evaluation')},
           repeats=study_plan['main']['repeats'],pilot_repeats=study_plan['pilot']['repeats'],
           case_registry=study_plan['cases'],
           cache='New application/model/pool per cell; same fixture DB; task PG restart per cell; OS cache not flushed',
           runtime_freeze=old['source_freeze'],created=stamp())
        write(task/'prepared.json',config)
        print(json.dumps(dict(prepared=True,task=str(task),database=database)),flush=True)
    finally:control.close()

def load_prepared(task,config):
    from adapters import Prepared
    if config['case_id'] in ('jdrive255', 'daytrader/holdings100'):
        first = jac._module('_original_two_app_controller', ROOT / 'reproduction/visitweave-reformulator-20261211/experiment.py')
        return first.load_prepared(task, config)
    bound,app,family=jac.bind_case(config['case_id'])
    m=config['prepared']
    return Prepared(m['case'],Path(m['source_dir']),m['environment'],m['fixture_metadata'],m['operations'],bound.setup,bound.verify,
        lambda client,op,envelope,context:bound.compare(client,op,envelope))


def run(task,stage):
    task=Path(task).resolve();config=json.loads((task/'prepared.json').read_text())
    arms=config['arms']
    stage_dir=task/stage;assert not stage_dir.exists();stage_dir.mkdir()
    sources=list(HERE.glob('*.py'))+list((HERE/'js').glob('*.js'))
    sources+=list(Path(config['prepared']['source_dir']).glob('*.jac'))+list(Path(config['prepared']['source_dir']).glob('*.py'))+list(Path(config['prepared']['source_dir']).joinpath('dataset').glob('*.json'))
    source_binding=[jac.ref(p) for p in sorted(set(sources)) if p.is_file()]
    write(stage_dir/'sources.json',source_binding)
    control=Controller(task);index=dict(stage=stage,started=stamp(),rows=[],passed=False)
    try:
        control.start()
        sys.path.insert(0,str(jac.EXEC))
        prepared=load_prepared(task,config);version=json.loads((task/'version.json').read_text())
        auth=json.loads((task/'private/auth.json').read_text());context=json.loads((task/'private/context.json').read_text())
        counts=config['pilot_counts'] if stage=='pilot' else config['main_counts']
        repeats=config['pilot_repeats'] if stage=='pilot' else config['repeats']
        deadline=600 if stage=='pilot' else json.loads((task/'pilot/index.json').read_text())['recommended_cell_timeout_seconds']
        for rep in range(repeats):
            order=arms[rep%len(arms):]+arms[:rep%len(arms)]
            for arm in order:
                cell=dict(case_id=config['case_id'],repeat=rep,arm=arm)
                name=f'formal-cell-{stage}-r{rep}-{arm}';sample=stage_dir/name
                control.active=name;control.sample=sample;control.deadline=time.monotonic()+deadline;start=time.monotonic()
                common=dict(route=control.route,children=control.children,version_plan_ref=config['version'],
                            configs=config['configs'],auth=auth['auth'],context=context,admin=control.admin,
                            counts=counts,cell=cell,check=control.check)
                mode={'jac-off':'off','jac-base-wait':'base','jac-adaptive-wait':'adaptive'}[arm]
                common['configs']=dict(config['configs'],base=config['configs']['base-wait'],adaptive=config['configs']['adaptive-wait'])
                summary=jac.run_one_cell(control.remote,version,prepared,sample,config['database'],mode=mode,catalog_ref=config['catalog'],**common)
                elapsed=time.monotonic()-start
                summary_ref=jac.ref(sample/'summary.json')
                # All app children and task PG have stopped; archive outside HTTP and pilot timing.
                control.deadline=None
                with control.sample_lock:control.sample=None
                from archive_cell import preserve_cell
                receipt=preserve_cell(sample,control.remote,task/'archives'/stage/name,check=control.check)
                index['rows'].append(dict(cell=cell,summary=summary_ref,archive_receipt=receipt,passed=summary['passed'],elapsed_seconds=elapsed))
                control.sample=None
                write(stage_dir/'index.json',index)
                print(json.dumps(dict(completed=len(index['rows']),total=repeats*len(arms),cell=name,passed=summary['passed'])),flush=True)
                control.deadline=None
        index['passed']=all(r['passed'] for r in index['rows'])
        # Startup/admin/verify included: timeout derived from slowest actual pilot cell,
        # with extra allowance for longer main evaluation count, not chosen by performance.
        if stage=='pilot':index['recommended_cell_timeout_seconds']=max(120,round(max(r['elapsed_seconds'] for r in index['rows'])*4))
    except BaseException as error:
        index['failure']=dict(type=type(error).__name__,message=str(error),traceback=traceback.format_exc(),active=control.active)
        raise
    finally:
        control.close();index['finished']=stamp()
        index['sources']=jac.ref(stage_dir/'sources.json')
        index['source_after_passed']=all(jac.ref(r['path'])==r for r in source_binding)
        if not index['source_after_passed']:index['passed']=False
        write(stage_dir/'index.json',index)
        if not index['passed'] and sys.exc_info()[0] is None:
            raise RuntimeError('Final stage validation failed; index preserved')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','pilot','main']);p.add_argument('--task',required=True);p.add_argument('--case');p.add_argument('--runtime-plan');p.add_argument('--study-plan',required=True)
    a=p.parse_args()
    plan=json.loads(Path(a.study_plan).read_text())
    assert plan['study']==HERE.name and plan['native_ready'] and plan['resources'], 'Source-only plan; capacity policy pending'
    assert jac.ref(plan['source_manifest']['path'])==plan['source_manifest']
    for row in json.loads(Path(plan['source_manifest']['path']).read_text())['files']:
        assert jac.ref(row['path'])==row,row['path']
    assert Path(a.task).resolve().parent==Path(plan['output']).resolve()
    assert Path(a.task).name in {case['app'] for case in plan['cases']}
    jac.set_case_registry(plan['cases'])
    if a.action=='prepare':
        assert jac.ref(a.runtime_plan)==plan['runtime_plan']
        assert jac.CASE_REGISTRY[a.case]['app']==Path(a.task).name
        prepare(a.task,a.case,a.runtime_plan,plan)
    else:run(a.task,a.action)
