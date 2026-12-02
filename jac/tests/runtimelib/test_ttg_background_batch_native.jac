"""Real snapshot workers: two batches, private backends and native cache reuse."""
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
import from jaclang.data.store { PgStore, TxnIsolation }
import from jaclang.data.pgwire { PgWireConnection, PgWireError }
import from jaclang.data.pgpool { drain_all }
import jaclang.data.pgwire as wire;
import jaclang.data.query_planner as planner;
import jaclang.runtime.ttg_access_plan as background;
import from .fixtures.ttg_background_walkers {
    BackgroundItem,
    BackgroundNext,
    BackgroundRead,
    BackgroundTraverse,
    BackgroundTypeRead
}
import from .fixtures.ttg_region_walkers { OutputTree, OutputFolder, OutputContains }


def batching_context(project: str, user: str = '') -> any {
    ctx = ExecutionContext(
        base_path_dir=project, full_target_path=str(Path(project, 'batching.jac'))
    );
    JacRuntime.exec_ctx = ctx;
    if user {
        ctx.set_user_root(user);
    }
    return ctx;
}


def batching_fixture(
    tree: bool = False, duplicate: bool = False
) -> tuple[str, UUID, str] {
    project = mkdtemp(prefix='ttg-batching-fixture-');
    ctx = batching_context(project);
    try {
        actor: any = Root().__jac__;
        actor.persistent = True;
        setattr(actor, 'root', actor.id);
        ctx.mem.put(actor);
        ctx.mem.commit();
        user = str(actor.id);
        ctx.set_user_root(user);
        if tree {
            nodes = [OutputFolder(name=str(i), trashed=i == 3) for i in range(8)];
            root ++> nodes[0];
            for (a, b) in [(0, 1), (0, 2), (0, 3), (1, 4), (1, 5), (2, 6), (3, 7)] {
                nodes[a] +>:OutputContains:+> nodes[b];
            }
            if duplicate {
                nodes[0] +>:OutputContains:+> nodes[1];
            }
            uid = nodes[0].__jac__.id;
        } else {
            first = root ++> BackgroundItem(value=1);
            second = first +>:BackgroundNext:+> BackgroundItem(value=2);
            second +>:BackgroundNext:+> BackgroundItem(value=3);
            uid = first.__jac__.id;
        }
        ctx.mem.commit();
        return (project, uid, user);
    } finally {
        ctx.close();
    }
}


def batching_execute(
    project: str,
    uid: UUID,
    user: str,
    wlk: any,
    enabled: bool = True,
    control: str = ''
) -> dict {
    ctx = batching_context(project, user);
    owner = threading.get_ident();
    events: list = [];
    batches: list = [];
    results: list = [];
    consumer: dict = {'active': False};
    native_calls: list = [];
    gate = threading.Event();
    at_send = threading.Event();
    old_run: any = PgStore._run;
    old_batch: any = PgWireConnection.run_batch;
    old_work: any = background._background_work;
    old_compile: any = planner.compile_query;
    def work(job: dict) -> dict {
        if control == 'concurrent' {
            assert gate.`wait(timeout=15);
        }
        return old_work(job);
    }
    def batch(conn: any, statements: list) -> any {
        if control == 'cancel_import'
            and threading.get_ident() != owner
            and statements[0][0].startswith('BEGIN') {
            at_send.set();
            assert gate.`wait(timeout=15);
        }
        return old_batch(conn, statements);
    }
    def observe_batch(event: dict) -> None {
        assert not sys._is_gil_enabled();
        batches.append(dict(event));
    }
    def observe_native(event: dict) {
        events.append(dict(event));
    }
    def driver(store: any, sql: str, params: dict) -> any {
        if threading.get_ident() == owner and consumer['active'] {
            native_calls.append(sql);
        }
        return old_run(store, sql, params);
    }
    def compile_query(*args: any, **kwargs: any) -> any {
        assert not consumer['active'] , 'Native rebuilt completed emitted cache path';
        return old_compile(*args, **kwargs);
    }
    def forbidden(*args: any, **kwargs: any) -> any {
        raise AssertionError('Old continuation or foreground Access resolver reached');
    }
    def complete(future: any, event: dict) -> None {
        if control == 'concurrent' {
            writer = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=False);
            try {
                writer.begin(TxnIsolation.SERIALIZABLE);
                writer.rows(
                    "UPDATE anchors SET props=jsonb_set(props,'{archetype,value}','99'::jsonb) WHERE id=CAST(:id AS uuid)",
                    {'id': str(changed_id)}
                );
                writer.commit();
            } finally {
                writer.close();
                gate.set();
            }
        }
        if control == 'cancel_import' {
            assert at_send.`wait(timeout=15);
            ctx.mem.commit();
            gate.set();
        }
        result = future.result(timeout=15);
        results.append(result);
        assert 'error' not in result and 'declined' not in result , str(result);
        consumer['active'] = not result.get('cancelled', False);
    }
    try {
        origin = ctx.mem.get(uid).archetype;
        ctx.mem.read_barrier();
        owner_backend = int(ctx.mem.store.rows('SELECT pg_backend_pid()', {})[0][0]);
        changed_id: any = None;
        if control == 'concurrent' {
            changed_id = ctx.mem.store.rows(
                "SELECT dst FROM anchors WHERE src=CAST(:id AS uuid) AND arch_type='BackgroundNext' ORDER BY seq,id LIMIT 1",
                {'id': str(uid)}
            )[0][0];
        }
        if control == 'dirty' {
            origin.value = 77;
        }
        if enabled {
            with patch.object(background, 'background_job_submitted', complete), patch.object(
                background, 'background_job_event', observe_native
            ), patch.object(background, '_background_work', work), patch.object(
                background, 'prefetch_accesses', forbidden
            ), patch('jaclang.runtime.ttg_continuation.plan_continuation', forbidden), patch(
                'jaclang.data.query_planner.resolve_ttg_path', forbidden
            ), patch.object(planner, 'compile_query', compile_query), patch.object(
                PgWireConnection, 'run_batch', batch
            ), patch.object(wire, 'pgwire_batch_event', observe_batch), patch.object(
                PgStore, '_run', driver
            ) {
                with dependency_prefetch(
                    ctx,
                    max_length=64,
                    mode='thread',
                    workers=1,
                    fused_sql=True,
                    background_sql=True
                ) as run {
                    origin spawn wlk;
                }
            }
            summary = run.summary();
            assert summary['errors'] == [] , str(summary);
        } else {
            origin spawn wlk;
            summary = {};
        }
        if enabled and control not in ('dirty', 'cancel_import') {
            ready = [
                e
                for e in batches
                if e['phase'] == 'ready'
            ];
            assert len(ready) == 2 , str(batches);
            assert all(
                e['sendall_count'] == 1
                    and e['sync_count'] == 1
                    and e['ready_count'] == 1 for e in ready
            );
            first = ready[0]['statements'];
            second = ready[1]['statements'];
            assert first[0]['sql'].startswith('BEGIN');
            assert any(s['sql'].startswith('SET TRANSACTION SNAPSHOT') for s in first);
            assert first[-2]['sql'] == 'SELECT pg_backend_pid()';
            assert second[-2]['sql'] == 'ROLLBACK';
            assert second[-1]['sql'] == 'DISCARD ALL';
            assert ready[0]['transaction_status'] == 'T'
                and ready[1]['transaction_status'] == 'I';
            assert all(
                s['status'] == 'completed' and s['elapsed_ns'] is None for e in ready
                for s in e['statements']
            );
            assert all(sql.strip().upper() == 'COMMIT' for sql in native_calls) , str(
                native_calls
            );
            imported = [
                e
                for e in events
                if e['phase'] == 'imported'
            ];
            assert len(imported) == 1 and imported[0]['backend_pid'] != owner_backend;
            assert imported[0]['worker_thread'] != owner
                and imported[0]['actor'] == user;
        }
        if control == 'dirty' {
            assert results == [];
            assert batches == [];
        }
        if control == 'cancel_import' {
            assert len(results) == 1 and results[0].get('cancelled', False);
            assert summary['fusion']['background_sql']['published_paths'] == 0;
            ready = [
                e
                for e in batches
                if e['phase'] == 'ready'
            ];
            assert len(ready) == 2 and ready[0]['transaction_status'] == 'E';
            assert ready[1]['transaction_status'] == 'I';
            assert [s['sql'] for s in ready[1]['statements']] == ['ROLLBACK', 'DISCARD ALL'];
            assert any(s['status'] == 'skipped' for s in ready[0]['statements']);
        }
        record = {
            'walker': type(wlk).__name__,
            'control': control,
            'summary': summary,
            'seen': getattr(wlk, 'seen', []),
            'visited': getattr(wlk, 'visited', 0),
            'entries': [
                (x.id, x.name, x.depth, x.path) for x in getattr(wlk, 'entries', [])
            ],
            'batches': batches,
            'events': events,
            'results': [
                {
                    'path_count': r.get('path_count', 0),
                    'put_count': len(r.get('puts', [])),
                    'payload_ids': [str(i) for i in r.get('loaded', {})],
                    'coverage': [str(i) for i in r.get('coverage', [])],
                    'cancelled': r.get('cancelled', False),
                    'reason': r.get('reason', '')
                } for r in results
            ],
            'native_after_completion': native_calls,
            'owner_backend': owner_backend,
            'owner_thread': owner,
            'gil_enabled': sys._is_gil_enabled()
        };
        path = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if path {
            with open(path, 'a') as output {
                output.write(json.dumps(record, `default=str) + '\n');
            }
        }
        return record;
    } except Exception as error {
        path = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if path {
            with open(path, 'a') as output {
                output.write(
                    json.dumps(
                        {
                            'failed': True,
                            'walker': type(wlk).__name__,
                            'control': control,
                            'error': str(error),
                            'batches': batches,
                            'events': events,
                            'native_after_completion': native_calls
                        },
                        `default=str
                    )
                        + '\n'
                );
            }
        }
        raise;
    } finally {
        gate.set();
        ctx.close();
    }
}


test "Single finite path uses setup and payload batches with native zero requery" {
    (project, uid, user) = batching_fixture();
    off = batching_execute(project, uid, user, BackgroundRead(), enabled=False);
    got = batching_execute(project, uid, user, BackgroundRead());
    assert got['seen'] == off['seen'] == [2];
}


test "Linear recurrence retains order and terminal empty path" {
    (project, uid, user) = batching_fixture();
    got = batching_execute(project, uid, user, BackgroundTraverse());
    assert got['visited'] == 3;
    assert got['summary']['fusion']['background_sql']['published_paths'] == 3;
}


test "Branched output tree and duplicate edges preserve native outputs" {
    for duplicate in (False, True) {
        (project, uid, user) = batching_fixture(tree=True, duplicate=duplicate);
        off = batching_execute(project, uid, user, OutputTree(), enabled=False);
        got = batching_execute(project, uid, user, OutputTree());
        assert got['entries'] == off['entries'];
        assert got['summary']['fusion']['background_sql']['tree_cache_paths'] == 6;
        assert got['summary']['fusion']['background_sql']['tree_publications'] == 1;
    }
}


test "Private batch imports original snapshot despite committed concurrent change" {
    (project, uid, user) = batching_fixture();
    got = batching_execute(project, uid, user, BackgroundRead(), control='concurrent');
    assert got['seen'] == [2];
}


test "Dirty owner remains native and cancelled import skips path without publication" {
    (project, uid, user) = batching_fixture();
    dirty = batching_execute(project, uid, user, BackgroundRead(), control='dirty');
    assert dirty['seen'] == [2];
    cancelled = batching_execute(
        project, uid, user, BackgroundRead(), control='cancel_import'
    );
    assert cancelled['seen'] == [2];
}


test "Failed middle statement drains server and separate rollback restores connection" {
    (project, uid, user) = batching_fixture();
    ctx = batching_context(project, user);
    reader = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=False);
    failure: dict = {};
    try {
        try {
            reader.rows_batch(
                [
                    ('BEGIN ISOLATION LEVEL SERIALIZABLE', {}),
                    ('SELECT 1 / 0', {}),
                    ('ROLLBACK', {})
                ],
                isolation=TxnIsolation.SERIALIZABLE
            );
            assert False;
        } except PgWireError as error {
            assert error.args[0]['C'] == '22012';
            assert error.args[1]['statement_index'] == 1;
            assert error.args[1]['statements'][2]['status'] == 'skipped';
            failure = {'fields': error.args[0], 'batch': error.args[1]};
        }
        assert reader.in_txn();
        reader.rollback();
        assert not reader.in_txn();
        assert reader.rows('SELECT 7', {}) == [(7, )];
        assert not sys._is_gil_enabled();
        path = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if path {
            with open(path, 'a') as output {
                output.write(
                    json.dumps(
                        {
                            'control': 'middle_error_and_reuse',
                            'failure': failure,
                            'in_txn_after_rollback': reader.in_txn(),
                            'reuse_rows': [(7, )],
                            'gil_enabled': sys._is_gil_enabled()
                        },
                        `default=str
                    )
                        + '\n'
                );
            }
        }
    } finally {
        reader.close();
        ctx.close();
    }
}


test "Pooled background jobs reuse a backend with fresh snapshots and reset state" {
    (project, uid, user) = batching_fixture();
    ctx = batching_context(project, user);
    writer = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=False);
    borrowed: any = None;
    try {
        ctx.mem.read_barrier();
        owner_backend = int(ctx.mem.store.rows('SELECT pg_backend_pid()', {})[0][0]);
        drain_all();
        info = ctx.mem.store.conninfo;
        connection = {
            'host': info.host, 'port': info.port, 'user': info.user,
            'password': info.password, 'database': info.database,
            'unix_socket_dir': info.unix_socket_dir
        };
        pooled: any = background._background_pool(1);
        pool: any = pooled[0];
        def run_job(snapshot: str, cancelled: bool = False) -> dict {
            cancel = threading.Event();
            job = {
                'job_id': 'pooled:' + snapshot, 'request_id': 'pool-test',
                'region': ('read',), 'actor': user, 'snapshot': snapshot,
                'isolation': 'serializable', 'cancel': cancel,
                'connection': connection, 'origin': str(uid), 'root': user,
                'excluded': (), 'walker': {}, 'node': {}, 'locals': {},
                'local_origins': {}, 'limit': 64, 'shapes': {},
                'program': {'demands': [{
                    'guards': [], 'path': {'origin': 'here', 'hops': []},
                    'access_kind': 'lookup_by_id'
                }]}
            };
            if cancelled {
                # Cancel after the worker's initial check, at the import send.
                original: any = PgWireConnection.run_batch;
                def revoke(conn: any, statements: list) -> any {
                    cancel.set();
                    return original(conn, statements);
                }
                with patch.object(PgWireConnection, 'run_batch', revoke) {
                    future: any = background._background_submit(pool, job);
                    return future.result(timeout=15);
                }
            }
            future: any = background._background_submit(pool, job);
            return future.result(timeout=15);
        }
        snapshot1 = str(ctx.mem.store.rows('SELECT pg_export_snapshot()', {})[0][0]);
        first = run_job(snapshot1);
        assert 'error' not in first, str(first);
        backend = first['backend_pid'];
        assert backend != owner_backend;
        assert first['loaded'][uid].props['archetype']['value'] == 1;
        writer.rows(
            "UPDATE anchors SET props=jsonb_set(props,'{archetype,value}','99'::jsonb) WHERE id=CAST(:id AS uuid)",
            {'id': str(uid)}
        );
        same_snapshot = run_job(snapshot1);
        assert same_snapshot['backend_pid'] == backend;
        assert same_snapshot['thread'] == first['thread'];
        assert same_snapshot['loaded'][uid].props['archetype']['value'] == 1;
        ctx.mem.commit();
        ctx.mem.read_barrier();
        snapshot2 = str(ctx.mem.store.rows('SELECT pg_export_snapshot()', {})[0][0]);
        fresh = run_job(snapshot2);
        assert fresh['backend_pid'] == backend;
        assert fresh['loaded'][uid].props['archetype']['value'] == 99;
        # An expired cancelled import must roll back its failed transaction
        # before returning this same backend to the pool.
        cancelled = run_job(snapshot1, cancelled=True);
        assert cancelled.get('cancelled', False), str(cancelled);
        after_cancel = run_job(snapshot2);
        assert after_cancel['backend_pid'] == backend;
        assert after_cancel['loaded'][uid].props['archetype']['value'] == 99;
        borrowed = PgStore(conninfo=info);
        reset = borrowed.rows(
            "SELECT pg_backend_pid(), current_setting('lock_timeout'), current_setting('transaction_read_only')", {}
        );
        assert int(reset[0][0]) == backend;
        assert str(reset[0][1]) == '0' and str(reset[0][2]) == 'off';
        assert not borrowed.in_txn();
        # A connection currently borrowed elsewhere cannot be shared by a job.
        concurrent = run_job(snapshot2);
        assert concurrent['backend_pid'] not in (backend, owner_backend);
        path = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if path {
            with open(path, 'a') as output {
                output.write(json.dumps({
                    'control': 'pooled_jobs_fresh_snapshots', 'owner_backend': owner_backend,
                    'worker_backends': [r['backend_pid'] for r in (first, same_snapshot, fresh, after_cancel)],
                    'other_borrower_backend': concurrent['backend_pid'],
                    'snapshot_values': [1, 1, 99, 99], 'cancelled': cancelled,
                    'reset': reset, 'gil_enabled': sys._is_gil_enabled()
                }, `default=str) + '\n');
            }
        }
    } finally {
        if borrowed is not None { borrowed.close(); }
        writer.close();
        ctx.close();
        drain_all();
    }
}

test "Read batch reset releases only acknowledged clean connections including empty results" {
    (project, uid, user) = batching_fixture();
    ctx = batching_context(project, user);
    reader = PgStore(conninfo=ctx.mem.store.conninfo, use_pool=True);
    drain_all();
    try {
        pid = reader.rows('SELECT pg_backend_pid()', {})[0][0];
        reader.rows_batch([('BEGIN', {}), ("SET LOCAL lock_timeout = '10s'", {})]);
        events: list = [];
        with patch.object(wire, 'pgwire_batch_event', events.append) {
            assert reader.load_full([], _batch_end=True) == {};
            reader._finish_read_batch([]);
            reader.close();
        }
        ready = [e for e in events if e['phase'] == 'ready'];
        assert len(ready) == 1;
        assert [s['sql'] for s in ready[0]['statements']] == ['ROLLBACK', 'DISCARD ALL'];
        assert reader._conn is None;
        assert reader.rows('SELECT pg_backend_pid()', {}) == [(pid,)];
        assert reader.rows("SELECT current_setting('lock_timeout')", {}) == [('0',)];
        reader.rows_batch([('BEGIN', {})]);
        try {
            reader._finish_read_batch([('SELECT 1 / 0', {})]);
            assert False;
        } except PgWireError as error {
            assert error.args[0]['C'] == '22012';
            assert [s['status'] for s in error.args[1]['statements']] == ['error', 'skipped', 'skipped'];
        }
        assert reader._conn is not None and reader.in_txn();
        reader._finish_read_batch([]);
        assert reader._conn is None and not reader.in_txn();
        assert reader.rows('SELECT pg_backend_pid()', {}) == [(pid,)];
        old_batch: any = PgWireConnection.run_batch;
        def fail_reset(conn: any, statements: list) -> list {
            return old_batch(conn, [(('SELECT 1 / 0' if sql == 'DISCARD ALL' else sql), params)
                                    for (sql, params) in statements]);
        }
        with patch.object(PgWireConnection, 'run_batch', fail_reset) {
            try {
                reader._finish_read_batch([]);
                assert False;
            } except PgWireError as error {
                assert error.args[0]['C'] == '22012';
            }
        }
        assert reader._conn is not None;
        reader._finish_read_batch([]);
        assert reader._conn is None;
        assert reader.rows('SELECT pg_backend_pid()', {}) == [(pid,)];
        assert reader.rows('SELECT 7', {}) == [(7,)];
    } finally {
        reader.close();
        ctx.close();
        drain_all();
    }
}

def typefact_execute(project: str, target: str, user: str, enabled: bool, stale: bool = False) -> dict {
    ctx = batching_context(project, user);
    owner = threading.get_ident();
    events: list = [];
    captures: list = [];
    native: list = [];
    results: list = [];
    consumer: dict = {'active': False};
    gate = threading.Event();
    started = threading.Event();
    old_work: any = background._background_work;
    old_submit: any = background._background_submit;
    old_run: any = PgStore._run;
    old_compile: any = planner.compile_query;
    def forbidden(*args: any, **kwargs: any) -> any {
        raise AssertionError('Old planner/foreground resolver reached');
    }
    def work(job: dict) -> dict {
        copied = job.get('type_facts', ());
        if stale and any(f[2] for f in copied) {
            started.set();
            assert gate.`wait(timeout=15);
        }
        return old_work(job);
    }
    def submit(pool: any, job: dict) -> any {
        captures.append({'job_id': job['job_id'], 'facts': job.get('type_facts', ())});
        return old_submit(pool, job);
    }
    def completed(future: any, event: dict) -> None {
        copied = captures[-1]['facts'] if captures else ();
        if stale and any(f[2] for f in copied) {
            # Exercise running-job invalidation, not the separate queued-Future
            # cancellation path. Pool scheduling must not decide the test case.
            assert started.`wait(timeout=15);
            ctx.mem.commit();
            gate.set();
        }
        result = future.result(timeout=15);
        results.append(result);
        assert 'error' not in result, str(result);
        consumer['active'] = not stale and any(f[2] for f in copied) and not result.get('cancelled', False);
    }
    def driver(store: any, sql: str, params: dict) -> any {
        if consumer['active'] and threading.get_ident() == owner {
            native.append(sql);
        }
        return old_run(store, sql, params);
    }
    def compile_query(*args: any, **kwargs: any) -> any {
        assert not consumer['active'], 'Native rebuilt completed ownership path';
        return old_compile(*args, **kwargs);
    }
    try {
        origin: Root = ctx.user_root.archetype;
        ctx.mem.read_barrier();
        owner_backend = int(ctx.mem.store.rows('SELECT pg_backend_pid()', {})[0][0]);
        wlk = BackgroundTypeRead(target_id=target);
        summary: dict = {};
        if enabled {
            with patch.object(background, '_background_work', work), patch.object(background, '_background_submit', submit), patch.object(
                background, 'background_job_submitted', completed
            ), patch.object(background, 'background_job_event', events.append), patch.object(
                background, 'prefetch_accesses', forbidden
            ), patch('jaclang.runtime.ttg_continuation.plan_continuation', forbidden), patch(
                'jaclang.data.query_planner.resolve_ttg_path', forbidden
            ), patch.object(planner, 'compile_query', compile_query), patch.object(PgStore, '_run', driver) {
                with dependency_prefetch(ctx, max_length=64, mode='thread', workers=1, fused_sql=True, background_sql=True) as run {
                    origin spawn wlk;
                }
            }
            summary = run.summary();
            assert summary['errors'] == [], str(summary);
            assert all(sql.strip().upper() == 'COMMIT' for sql in native), str(native);
            assert all(e['worker_thread'] != owner and e['backend_pid'] != owner_backend and e['actor'] == user
                       for e in events if e['phase'] == 'imported');
        } else {
            origin spawn wlk;
        }
        assert not sys._is_gil_enabled();
        record = {'kind': 'type_fact_ownership', 'enabled': enabled, 'stale': stale,
                  'target': target, 'found': wlk.found, 'captures': captures,
                  'summary': summary, 'events': events, 'native_after_completed_type_job': native,
                  'cancelled_results': sum(bool(r.get('cancelled')) for r in results)};
        path = os.environ.get('TTG_BACKGROUND_EVIDENCE');
        if path {
            with open(path, 'a') as output {
                output.write(json.dumps(record, `default=str) + '\n');
            }
        }
        return record;
    } finally {
        gate.set();
        ctx.close();
    }
}

test "Recipe ownership type facts true false missing and stale remain native correct" {
    (project, uid, user) = batching_fixture();
    for target in [str(uid), user, str(UUID(int=987654321))] {
        off = typefact_execute(project, target, user, False);
        got = typefact_execute(project, target, user, True);
        assert got['found'] == off['found'];
        facts = [f for c in got['captures'] for f in c['facts']];
        if target == str(uid) {
            assert got['found'];
            assert any(f[2] is True for f in facts), str(got);
            assert got['summary']['fusion']['background_sql']['published_paths'] > 0, str(got);
        } elif target == user {
            assert any(f[2] is False for f in facts), str(got);
        } else {
            assert facts == [], str(got);
        }
    }
    stale = typefact_execute(project, str(uid), user, True, True);
    assert stale['found'];
    assert stale['cancelled_results'] > 0, str(stale);
    assert stale['summary']['fusion']['background_sql']['published_paths'] == 0, str(stale);
}
