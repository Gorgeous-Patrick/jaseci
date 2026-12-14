"""Actual JDrive subtree, Session mutation, worker and foreground Access; insert/delete edges."""
import json;
import os;
import threading;
import from pathlib { Path }
import from unittest.mock { patch }
import from jaclang { JacRuntimeInterface as Jac }
import from jaclang.runtime.context { ExecutionContext }
import from jaclang.runtime.runtime { JacRuntime }
import from jaclang.runtime.archetype { Root }
import from jaclang.runtime.ttg_dependency_prefetch { dependency_prefetch }
import jaclang.runtime.ttg_access_plan as background;
import from server { Folder, Contains, VisibleFolderTree }

def context() -> any {
    base = os.environ['CHECK_PROJECT'];
    ctx = ExecutionContext(base_path_dir=base, full_target_path=str(Path(base,'check.jac')));
    JacRuntime.exec_ctx = ctx;
    return ctx;
}

def execute(mode: str, operation: str) -> dict {
    ctx = context();
    try {
        actor: any = Root().__jac__;
        actor.persistent = True;
        setattr(actor,'root',actor.id);
        ctx.mem.put(actor);
        ctx.mem.commit();
        ctx.set_user_root(str(actor.id));
        a = Folder(name='A'); b = Folder(name='B'); c = Folder(name='C');
        root ++> a;
        root ++> b;
        root ++> c;
        if operation in ['delete','delete_last'] { a +>:Contains:+> b; }
        if operation in ['add','delete'] { a +>:Contains:+> c; }
        ctx.mem.commit();
        # All three live objects are tracked by the real native Session.
        a = ctx.mem.get(a.__jac__.id).archetype;
        b = ctx.mem.get(b.__jac__.id).archetype;
        c = ctx.mem.get(c.__jac__.id).archetype;
        ctx.mem.read_barrier();
        facts: dict = {};
        holder: dict = {};
        def mutate() -> None {
            if operation in ['add','add_from_empty'] {
                a +>:Contains:+> b;
            } else {
                assert Jac.disconnect(a,b) , 'Actual edge must be disconnected';
            }
        }
        def completed(future: any, event: dict) -> None {
            assert not facts , 'Only one pre-write worker expected';
            outcome = future.result(timeout=20);
            assert 'error' not in outcome , str(outcome);
            pre_ids: list[str] = [];
            for (key,value) in outcome['puts'] {
                if key[0]=='ttg_compiled_pairs_v1' {
                    for pair in value[0] { pre_ids.append(str(pair[0])); }
                }
            }
            before_has_B = str(b.__jac__.id) in pre_ids;
            assert before_has_B == (operation in ['delete','delete_last']);
            facts['old_prefetch_contains_B'] = before_has_B;
            run = holder['run'].background_run;
            old_epoch = ctx.mem._query_cache;
            if mode == 'published' {
                run.drain();
                assert run.counts['published_paths'] > 0;
                assert len(ctx.mem._query_cache) > 0;
            }
            facts['cache_size_before_write'] = len(ctx.mem._query_cache);
            mutate();
            facts['epoch_replaced'] = ctx.mem._query_cache is not old_epoch;
            facts['cache_size_after_write'] = len(ctx.mem._query_cache);
            facts['dirty_count'] = len(ctx.mem._dirty);
            facts['deleted_count'] = len(ctx.mem._deleted);
            assert facts['epoch_replaced'];
            assert facts['dirty_count'] > 0 or facts['deleted_count'] > 0;
            assert facts['cache_size_after_write'] == 0;
        }
        wlk = VisibleFolderTree();
        if mode == 'off' {
            mutate();
            a spawn wlk;
            facts['counts'] = {};
        } else {
            with patch.object(background,'background_job_submitted',completed) {
                with dependency_prefetch(ctx,max_length=64,mode='thread',workers=1,
                        fused_sql=True,background_sql=True,block_wait=True) as state {
                    holder['run'] = state;
                    a spawn wlk;
                }
            }
            assert state.errors == [] , str(state.errors);
            facts['counts'] = state.summary()['fusion']['background_sql'];
            assert facts['counts']['enqueued'] == 1;
            if mode == 'pending' {
                assert facts['counts']['stale'] >= 1;
                assert facts['counts']['published_paths'] == 0;
            }
        }
        facts['mode'] = mode;
        facts['operation'] = operation;
        facts['paths'] = [row.path for row in wlk.entries];
        facts['names'] = [row.name for row in wlk.entries];
        expected_paths = {'add':['A','A/B','A/C'],'delete':['A','A/C'],
            'add_from_empty':['A','A/B'],'delete_last':['A']}[operation];
        assert facts['paths'] == expected_paths , str(facts);
        # Independent repeated filtered Access must observe the new topology and order.
        facts['access_after'] = [item.name for item in [a ->:Contains:->[?:Folder,trashed==False]]];
        expected_children = {'add':['C','B'],'delete':['C'],
            'add_from_empty':['B'],'delete_last':[]}[operation];
        assert facts['access_after'] == expected_children , str(facts);
        facts['database_AB_edges'] = int(ctx.mem.store.rows(
            "SELECT count(*) FROM anchors WHERE src=CAST(:a AS uuid) AND dst=CAST(:b AS uuid) AND arch_type='Contains'",
            {'a':str(a.__jac__.id),'b':str(b.__jac__.id)})[0][0]);
        assert facts['database_AB_edges'] == (1 if operation in ['add','add_from_empty'] else 0);
        facts['B_node_still_exists'] = int(ctx.mem.store.rows(
            "SELECT count(*) FROM anchors WHERE id=CAST(:id AS uuid)",{'id':str(b.__jac__.id)})[0][0]) == 1;
        assert facts['B_node_still_exists'];
        return facts;
    } finally { ctx.close(); }
}

with entry {
    outcomes: list[dict] = [];
    for operation in ['add','delete','add_from_empty','delete_last'] {
        for mode in ['off','pending','published'] { outcomes.append(execute(mode,operation)); }
    }
    Path(os.environ['CHECK_RESULT']).write_text(json.dumps({'passed':True,'cases':outcomes},indent=2));
    print(json.dumps({'passed':True,'cases':len(outcomes),'paths':outcomes[0]['paths']}));
}
