"""Actual JDrive subtree, Session mutation, worker and foreground Access."""
import json;
import os;
import threading;
import from pathlib { Path }
import from unittest.mock { patch }
import from jaclang.runtime.context { ExecutionContext }
import from jaclang.runtime.runtime { JacRuntime }
import from jaclang.runtime.archetype { Root }
import from jaclang.runtime.ttg_dependency_prefetch { dependency_prefetch }
import jaclang.runtime.ttg_access_plan as background;
import from .server { Folder, Contains, VisibleFolderTree }

def context() -> any {
    base = os.environ['CHECK_PROJECT'];
    ctx = ExecutionContext(base_path_dir=base, full_target_path=str(Path(base,'check.jac')));
    JacRuntime.exec_ctx = ctx;
    return ctx;
}

def execute(mode: str) -> dict {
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
        a +>:Contains:+> b;
        a +>:Contains:+> c;
        ctx.mem.commit();
        # All three live objects are tracked by the real native Session.
        a = ctx.mem.get(a.__jac__.id).archetype;
        b = ctx.mem.get(b.__jac__.id).archetype;
        c = ctx.mem.get(c.__jac__.id).archetype;
        ctx.mem.read_barrier();
        facts: dict = {};
        holder: dict = {};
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
            assert str(b.__jac__.id) in pre_ids , 'Old prefetch must actually include B';
            facts['old_prefetch_contains_B'] = True;
            run = holder['run'].background_run;
            old_epoch = ctx.mem._query_cache;
            if mode == 'published' {
                run.drain();
                assert run.counts['published_paths'] > 0;
                assert len(ctx.mem._query_cache) > 0;
            }
            facts['cache_size_before_write'] = len(ctx.mem._query_cache);
            b.trashed = True;
            facts['epoch_replaced'] = ctx.mem._query_cache is not old_epoch;
            facts['cache_size_after_write'] = len(ctx.mem._query_cache);
            facts['dirty_B'] = b.__jac__.id in ctx.mem._dirty;
            assert facts['epoch_replaced'] and facts['dirty_B'];
            assert facts['cache_size_after_write'] == 0;
        }
        wlk = VisibleFolderTree();
        if mode == 'off' {
            b.trashed = True;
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
        facts['paths'] = [row.path for row in wlk.entries];
        facts['names'] = [row.name for row in wlk.entries];
        assert facts['paths'] == ['A','A/C'] , str(facts);
        # A second actual Access in the same Session must also exclude B.
        facts['access_after'] = [item.name for item in [a ->:Contains:->[?:Folder,trashed==False]]];
        assert facts['access_after'] == ['C'];
        facts['database_B_trashed'] = ctx.mem.store.rows(
            "SELECT props->'archetype'->>'trashed' FROM anchors WHERE id=CAST(:id AS uuid)",
            {'id':str(b.__jac__.id)})[0][0];
        assert facts['database_B_trashed'] == 'true';
        return facts;
    } finally { ctx.close(); }
}

with entry {
    outcomes = [execute(mode) for mode in ['off','pending','published']];
    Path(os.environ['CHECK_RESULT']).write_text(json.dumps({'passed':True,'cases':outcomes},indent=2));
    print(json.dumps({'passed':True,'cases':len(outcomes),'paths':outcomes[0]['paths']}));
}
