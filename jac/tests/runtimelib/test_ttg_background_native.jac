"""Snapshot-synchronized SQL workers; test-only waits make cache checks deterministic."""
import json;
import os;
import sys;
import threading;
import from pathlib { Path }
import from tempfile { mkdtemp }
import from unittest.mock { patch }
import from uuid { UUID }
import from jaclang.runtime.context { ExecutionContext }
import from jaclang.runtime.runtime { JacRuntime }
import from jaclang.runtime.archetype { Root }
import from jaclang.runtime.ttg_dependency_prefetch { dependency_prefetch }
import jaclang.runtime.ttg_access_plan as background;
import jaclang.data.query_planner as planner;
import from jaclang.data.store { PgStore, TxnIsolation }
import from .fixtures.ttg_background_walkers {
    BackgroundItem, BackgroundNext, BackgroundRead,
    BackgroundTraverse, BackgroundFind, BackgroundSum
}

def background_context(project: str, user: str = '') -> any {
    ctx = ExecutionContext(base_path_dir=project, full_target_path=str(Path(project, 'background.jac')));
    JacRuntime.exec_ctx = ctx;
    if user {
        ctx.set_user_root(user);
    }
    return ctx;
}

def background_fixture -> tuple[str, UUID, str] {
    project = mkdtemp(prefix='ttg-background-fixture-');
    ctx = background_context(project);
    try {
        actor: any = Root().__jac__;
        actor.persistent = True;
        setattr(actor, 'root', actor.id);
        ctx.mem.put(actor);
        user = str(actor.id);
        ctx.mem.commit();
        ctx.set_user_root(user);
        first = root ++> BackgroundItem(value=1);
        second = first +>:BackgroundNext:+> BackgroundItem(value=2);
        second +>:BackgroundNext:+> BackgroundItem(value=3);
        ctx.mem.commit();
        return (project, first.__jac__.id, user);
    } finally {
        ctx.close();
    }
}

def background_execute(project: str, uid: UUID, user: str, wlk: any, enabled: bool, control: str = '') -> dict {
    ctx = background_context(project, user);
    futures: list = [];
    events: list = [];
    owner_thread = threading.get_ident();
    native_sql: list = [];
    consumer: dict = {'active': False};
    original_run: any = PgStore._run;
    original_compile = planner.compile_query;
    original_work: any = background._background_work;
    gate = threading.Event();
    import_ready = threading.Event();
    closed: dict = {'value': False};
    def controlled_work(job: dict) -> dict {
        if control in ('concurrent_change', 'late_close') {
            assert gate.`wait(timeout=15) , 'Test worker gate timed out';
        }
        return original_work(job);
    }
    def driver_probe(store: any, sql: str, params: dict) -> any {
        if control == 'cancelled_import' and threading.get_ident() != owner_thread and sql.startswith('SET TRANSACTION SNAPSHOT') {
            import_ready.set();
            assert gate.`wait(timeout=15);
        }
        if threading.get_ident() == owner_thread and consumer['active'] {
            native_sql.append(sql);
        }
        return original_run(store, sql, params);
    }
    def compile_probe(*args: any, **kwargs: any) -> any {
        assert not consumer['active'] , 'Completed emitted path was rebuilt at native consumption';
        return original_compile(*args, **kwargs);
    }
    def complete(future: any, event: dict) -> None {
        # Only tests wait. The production executor has no foreground Future wait.
        futures.append(future);
        if control == 'late_close' {
            return;
        }
        if control == 'cancelled_import' {
            assert import_ready.`wait(timeout=15);
            ctx.mem.commit();
        }
        if control == 'concurrent_change' {
            writer = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=False);
            try {
                writer.begin(TxnIsolation.SERIALIZABLE);
                writer.rows("UPDATE anchors SET props=jsonb_set(props, '{archetype,value}', '99'::jsonb) WHERE id=CAST(:id AS uuid)", {'id': str(changed_id)});
                writer.commit();
            } finally {
                writer.close();
            }
        }
        gate.set();
        result = future.result(timeout=15);
        assert 'error' not in result , str(result);
        consumer['active'] = not result.get('cancelled', False);
    }
    def observe(event: dict) -> None {
        events.append(dict(event));
    }
    def forbidden(*args: any, **kwargs: any) -> any {
        raise AssertionError('Old continuation or foreground Access executor reached');
    }
    try {
        origin = ctx.mem.get(uid).archetype;
        ctx.mem.read_barrier();
        owner_backend = int(ctx.mem.store.rows('SELECT pg_backend_pid()', {})[0][0]);
        changed_id: any = None;
        if control == 'concurrent_change' {
            changed_id = ctx.mem.store.rows("SELECT dst FROM anchors WHERE src=CAST(:id AS uuid) AND arch_type='BackgroundNext' ORDER BY seq, id LIMIT 1", {'id':str(uid)})[0][0];
        }
        if control == 'dirty_before' {
            origin.value = 77;
        }
        with patch.object(background, 'background_job_submitted', complete),
             patch.object(background, 'background_job_event', observe),
             patch.object(background, '_background_work', controlled_work),
             patch.object(background, 'prefetch_accesses', forbidden),
             patch.object(PgStore, '_run', driver_probe),
             patch.object(planner, 'compile_query', compile_probe),
             patch('jaclang.runtime.ttg_continuation.plan_continuation', forbidden),
             patch('jaclang.data.query_planner.resolve_ttg_path', forbidden) {
            with dependency_prefetch(ctx, max_length=64, mode='thread', workers=1,
                                     fused_sql=True, background_sql=enabled) as run {
                origin spawn wlk;
            }
            if control == 'late_close' {
                ctx.close();
                closed['value'] = True;
                gate.set();
                for future in futures {
                    if not future.cancelled() {
                        late_result = future.result(timeout=15);
                        assert late_result.get('cancelled', False);
                    }
                }
            }
        }
        assert not run.errors , str(run.errors);
        result = {
            'walker': type(wlk).__name__, 'summary': run.summary(), 'events': events,
            'owner_thread': owner_thread, 'owner_backend': owner_backend,
            'gil_enabled': sys._is_gil_enabled(), 'seen': getattr(wlk, 'seen', []),
            'visited': getattr(wlk, 'visited', 0), 'total': getattr(wlk, 'total', 0),
            'found': getattr(wlk, 'found', False), 'jobs': len(futures),
            'native_consumer_sql': native_sql, 'control': control,
            'origin_value': origin.value,
            'export_isolation': run.background_run.isolation
        };
        if enabled {
            assert not sys._is_gil_enabled();
            imported = [e for e in events if e['phase'] == 'imported'];
            assert bool(imported) == (control not in ('late_close', 'dirty_before', 'cancelled_import'));
            assert all(e['worker_thread'] != owner_thread and e['backend_pid'] != owner_backend for e in imported);
            assert all(e['actor'] == user for e in imported);
            if control not in ('late_close', 'dirty_before', 'cancelled_import') {
                assert not any('anchors' in sql.lower() for sql in native_sql) , str(native_sql);
            }
        }
        evidence = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if evidence {
            with open(evidence, 'a') as output {
                output.write(json.dumps(result) + '\n');
            }
        }
        return result;
    } finally {
        gate.set();
        if not closed['value'] {
            ctx.close();
        }
    }
}

test "Private imported snapshot publishes a complete authenticated Access path" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundRead(), True);
    assert result['seen'] == [2];
    counters = result['summary']['fusion']['background_sql'];
    assert counters['snapshot_exports'] == 1;
    assert counters['published_paths'] == 1;
    assert counters['published_payloads'] == 1;
}

test "Original counter recurrence retains native queue and complete empty terminal path" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundTraverse(), True);
    assert result['visited'] == 3;
    counters = result['summary']['fusion']['background_sql'];
    assert counters['enqueued'] == 1;
    assert counters['published_paths'] == 3;
    assert counters['published_payloads'] == 2;
    assert counters['duplicate_skips'] >= 2;
}

test "Original reduction and early disengage remain native with disclosed overfetch" {
    (project, uid, user) = background_fixture();
    sum_result = background_execute(project, uid, user, BackgroundSum(), True);
    find_result = background_execute(project, uid, user, BackgroundFind(target=1), True);
    assert sum_result['total'] == 6;
    assert find_result['found'];
    # Disengage has no subsequent demand. Native unit commit invalidates the
    # completed mailbox before close drains it: speculative reads are discarded.
    completed = [e for e in find_result['events'] if e['phase'] == 'completed'];
    assert completed[0]['payloads'] == 2;
    assert find_result['summary']['fusion']['background_sql']['published_payloads'] == 0;
    assert find_result['summary']['fusion']['background_sql']['stale'] == 1;
    assert len(find_result['summary']['promoted_ids']) == 0;
}

test "Worker and native share exported snapshot despite a committed concurrent change" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundRead(), True, control='concurrent_change');
    assert result['seen'] == [2];
    # The private writer committed 99 before the worker imported the earlier
    # snapshot. Both worker and native still read the original value 2.
    fresh = background_context(project, user);
    try {
        next_id = fresh.mem.store.rows("SELECT dst FROM anchors WHERE src=CAST(:id AS uuid) AND arch_type='BackgroundNext' ORDER BY seq, id LIMIT 1", {'id':str(uid)})[0][0];
        row = fresh.mem.store.rows("SELECT props->'archetype'->>'value' FROM anchors WHERE id=CAST(:id AS uuid)", {'id':str(next_id)})[0][0];
        assert row == '99';
    } finally {
        fresh.close();
    }
}

test "Pending native writes decline export and preserve read your own write" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundRead(), True, control='dirty_before');
    assert result['seen'] == [2];
    assert result['origin_value'] == 77;
    counters = result['summary']['fusion']['background_sql'];
    assert counters['enqueued'] == 0;
    assert counters['snapshot_exports'] == 0;
    assert counters['native_declines'] >= 1;
}

test "Native close cancels late job without exporter or Session reuse" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundRead(), True, control='late_close');
    assert result['seen'] == [2];
    assert result['jobs'] == 1;
    assert result['summary']['fusion']['background_sql']['published_paths'] == 0;
    assert not any(e['phase'] == 'imported' for e in result['events']);
}

test "Cancelled exporter expires after worker BEGIN but before actual snapshot import" {
    (project, uid, user) = background_fixture();
    result = background_execute(project, uid, user, BackgroundRead(), True, control='cancelled_import');
    assert result['seen'] == [2];
    assert result['summary']['errors'] == [];
    assert result['summary']['fusion']['background_sql']['published_paths'] == 0;
    cancelled = [e for e in result['events'] if e['phase'] == 'cancelled'];
    assert len(cancelled) == 1;
    assert cancelled[0]['reason'] == 'expired_snapshot';
}

test "Readonly repeatable read snapshot imports into matching readonly worker" {
    (project, uid, user) = background_fixture();
    ctx = background_context(project, user);
    try {
        ctx.mem.commit();
        ctx.mem.read_scope_enter();
        with dependency_prefetch(ctx, max_length=64, mode='thread', workers=1,
                                 fused_sql=True, background_sql=True) as run {
            assert run.background_run._snapshot();
            assert run.background_run.isolation == 'repeatable_read';
            reader = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=False);
            try {
                reader.begin(TxnIsolation.SNAPSHOT_READ_ONLY);
                token = run.background_run.snapshot;
                reader.rows("SET TRANSACTION SNAPSHOT '" + token + "'", {});
                assert int(reader.rows('SELECT count(*) FROM anchors', {})[0][0]) > 0;
            } finally {
                reader.rollback();
                reader.close();
            }
        }
    } finally {
        ctx.close();
    }
}
