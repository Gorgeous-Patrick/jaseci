"""Existing filtered output-tree certificate in the private SQL worker."""
import json;
import os;
import sys;
import threading;
import from pathlib { Path }
import from tempfile { mkdtemp }
import from uuid { UUID }
import from contextlib { nullcontext }
import from unittest.mock { patch }
import from typing { cast }
import from jaclang.runtime.context { ExecutionContext }
import from jaclang.runtime.runtime { JacRuntime }
import from jaclang.runtime.archetype { Root }
import from jaclang.data.store { PgStore }
import from jaclang.runtime.ttg_dependency_prefetch { dependency_prefetch }
import jaclang.runtime.ttg_access_plan as background;
import jaclang.data.query_planner as planner;
import jaclang.runtime.ttg_output_tree as tree;
import from .fixtures.ttg_region_walkers { OutputTree, OutputFolder, OutputContains }

def tree_context(project: str, user: str = '') -> any {
    ctx = ExecutionContext(base_path_dir=project, full_target_path=str(Path(project,'tree.jac')));
    JacRuntime.exec_ctx = ctx;
    if user { ctx.set_user_root(user); }
    return ctx;
}

def tree_fixture(duplicate: bool = False) -> tuple[str, UUID, str] {
    project = mkdtemp(prefix='ttg-background-tree-');
    ctx = tree_context(project);
    try {
        actor: any = Root().__jac__;
        actor.persistent = True;
        setattr(actor,'root',actor.id);
        ctx.mem.put(actor);
        ctx.mem.commit();
        user = str(actor.id);
        ctx.set_user_root(user);
        nodes = [OutputFolder(name=str(i),trashed=i==3) for i in range(8)];
        root ++> nodes[0];
        for (a,b) in [(0,1),(0,2),(0,3),(1,4),(1,5),(2,6),(3,7)] {
            nodes[a] +>:OutputContains:+> nodes[b];
        }
        if duplicate { nodes[0] +>:OutputContains:+> nodes[1]; }
        return (project,nodes[0].__jac__.id,user);
    } finally { ctx.close(); }
}

def tree_run(project: str, uid: UUID, user: str, mode: str) -> dict {
    ctx = tree_context(project,user);
    wlk = OutputTree();
    owner = threading.get_ident();
    active: dict = {'value':False};
    calls: list = [];
    events: list = [];
    results: list = [];
    original_run: any = PgStore._run;
    def driver(store: any, sql: str, params: dict) -> any {
        calls.append({'thread':threading.get_ident(),'SQL':sql,'params':dict(params),
                      'consumer':active['value']});
        return original_run(store,sql,params);
    }
    def complete(future: any, event: dict) {
        result = future.result(timeout=15);
        assert 'error' not in result and 'declined' not in result , str(result);
        results.append(result);
        active['value'] = True;
    }
    def observe(event: dict) { events.append(dict(event)); }
    def forbidden(*args: any, **kwargs: any) -> any {
        raise AssertionError('Old resolver/interpreter or native SQL rebuild reached');
    }
    try {
        origin = cast(OutputFolder,ctx.mem.get(uid).archetype);
        owner_backend = int(ctx.mem.store.rows('SELECT pg_backend_pid()',{})[0][0]);
        if mode == 'background' {
            with patch.object(background,'background_job_submitted',complete),
                 patch.object(background,'background_job_event',observe),
                 patch.object(PgStore,'_run',driver),
                 patch.object(background,'prefetch_accesses',forbidden),
                 patch('jaclang.runtime.ttg_continuation.plan_continuation',forbidden),
                 patch('jaclang.data.query_planner.resolve_ttg_path',forbidden),
                 patch.object(tree,'resolve_output_tree',forbidden),
                 patch.object(planner,'compile_query',forbidden),
                 patch.object(tree,'compile_tree_sql',forbidden),
                 patch.object(tree,'compile_tree_templates',forbidden) {
                with dependency_prefetch(ctx,max_length=64,mode='thread',workers=1,
                                         fused_sql=True,background_sql=True) as run {
                    origin spawn wlk;
                }
            }
            summary = run.summary();
            assert summary['errors'] == [] , str(summary);
            counts = summary['fusion']['background_sql'];
            assert counts['tree_proofs'] == 1;
            assert counts['tree_publications'] == 1;
            assert counts['tree_cache_paths'] == 6;
            assert counts['enqueued'] == 1;
            assert counts['published_paths'] == 6;
            assert len(results) == 1;
            assert len(results[0]['coverage']) == 6;
            native_data = [c for c in calls if c['thread']==owner and c['consumer'] and 'anchors' in c['SQL'].lower()];
            assert native_data == [] , str(native_data);
            recursive = [c for c in calls if c['thread']!=owner and c['SQL'].startswith('WITH RECURSIVE')];
            assert len(recursive) == 1 , str(calls);
            imported = [e for e in events if e['phase']=='imported'];
            assert len(imported) == 1;
            assert imported[0]['backend_pid'] != owner_backend;
            assert imported[0]['actor'] == user;
            assert imported[0]['worker_thread'] != owner;
            assert not sys._is_gil_enabled();
        } elif mode == 'conservative' {
            with dependency_prefetch(ctx,max_length=64,mode='thread',workers=1,fused_sql=True) as run {
                origin spawn wlk;
            }
            summary = run.summary();
            assert summary['fusion']['region_queries'] == 1;
        } else {
            origin spawn wlk;
            summary = {};
        }
        result = {'mode':mode,'rows':[(e.id,e.name,e.depth,e.path) for e in wlk.entries],
                  'summary':summary,'events':events,'SQL':calls};
        evidence = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if evidence {
            with open(evidence,'a') as output { output.write(json.dumps(result,`default=str)+'\n'); }
        }
        return result;
    } finally { ctx.close(); }
}

test "Branched filtered output tree uses one background recursive query and native cache" {
    (project,uid,user) = tree_fixture();
    off = tree_run(project,uid,user,'off');
    old = tree_run(project,uid,user,'conservative');
    restored = tree_run(project,uid,user,'background');
    assert restored['rows'] == old['rows'] == off['rows'];
    assert [r[3] for r in restored['rows']] == ['0','0/1','0/1/4','0/1/5','0/2','0/2/6'];
}

test "Duplicate graph edges retain native multiplicity while fetch origins stay unique" {
    (project,uid,user) = tree_fixture(duplicate=True);
    off = tree_run(project,uid,user,'off');
    restored = tree_run(project,uid,user,'background');
    assert restored['rows'] == off['rows'];
    # Full pair cardinality/order, including the repeated target, is separately
    # checked by the shared pure row proof; native visit policy is unchanged.
}
