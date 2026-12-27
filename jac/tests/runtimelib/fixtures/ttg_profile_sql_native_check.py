"""Real PostgreSQL semantics inside the coordinator's ONE owned local cluster.

Run with the current-source free-threaded wrapper and JAC_DB_URL. This script
creates TEMP tables inside one rolled-back transaction; it never starts PG or
changes permanent graph state. No HTTP/performance conclusions are produced.
"""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

import jaclang
import jaclang.sql as q
from jaclang.data.pgwire import PgWireConnection
from jaclang.runtime.ttg_fusion_sql import compile_fused_region, compile_finite_pair
from tests.runtimelib.fixtures.ttg_profile_fusion_contracts import (
    profile_linear_contract, profile_pair_contract,
)


def run(output):
    output = Path(output).resolve()
    assert not output.exists(), 'New semantic-check evidence path required'
    output.parent.mkdir(parents=True, exist_ok=True)
    url = os.environ['JAC_DB_URL']
    parsed = urlsplit(url)
    assert parsed.scheme in ('postgresql', 'postgres')
    assert parsed.hostname in ('127.0.0.1', 'localhost'), 'Only owned loopback PG'
    assert sys._is_gil_enabled() is False
    password = unquote(parsed.password or '')
    connection = None
    checks = []
    result = dict(passed=False, scope='Actual compiled SQL semantics, NOT benchmark',
                  local_PG=True, new_cluster_started=False, permanent_mutations=False,
                  checks=checks)
    A, B, C, D, actor, other = (UUID(int=n) for n in (1, 2, 3, 4, 900, 901))

    def record(name, rows=None, **extra):
        checks.append(dict(name=name, passed=True,
                           rows=rows, **extra))

    def normalize(rows):
        # PgWire text protocol returns UUID columns as strings; normalize only
        # the known UUID columns, exactly as the native path decoder does.
        result = []
        for row in rows:
            assert len(row) in (8, 9)
            uuid_columns = (2, 3, 4) if len(row) == 9 else (1, 2, 3)
            result.append(tuple(UUID(str(value)) if i in uuid_columns and value is not None
                                else value for i, value in enumerate(row)))
        return result

    def execute(compiled, values):
        bound = compiled.bind(values)
        assert bound.sql == compiled.sql
        return normalize(connection.run(bound.sql, **bound.params))

    values = dict(origin=A, source_type='ProfileItem',
                  source_module='tests.profile_fixture', max_depth=5, row_limit=2049)
    try:
        connection = PgWireConnection(
            user=unquote(parsed.username or ''), password=password or None,
            host=parsed.hostname, port=parsed.port or 5432,
            database=unquote(parsed.path.lstrip('/')), timeout=30,
            application_name='ttg-profile-SQL-semantic-check',
        )
        connection.run('BEGIN')
        connection.run('''CREATE TEMP TABLE anchors (
            id uuid PRIMARY KEY, kind text NOT NULL, arch_type text NOT NULL,
            arch_module text, root_id uuid, src uuid, dst uuid,
            undirected boolean NOT NULL DEFAULT false, seq bigint,
            props jsonb NOT NULL DEFAULT '{}'::jsonb) ON COMMIT DROP''')
        connection.run('''CREATE TEMP TABLE graph_types (
            type_name text, ancestor text) ON COMMIT DROP''')
        for uid, kind, owner in ((A, 'ProfileItem', actor), (B, 'ProfileItem', actor),
                                 (C, 'ProfileItem', actor), (D, 'ProfileOther', other)):
            connection.run('''INSERT INTO anchors(id,kind,arch_type,arch_module,root_id)
                VALUES(:id,'NodeAnchor',:type,'tests.profile_fixture',:owner)''',
                           id=uid, type=kind, owner=owner)
        edges = [(101, A, B, 'ProfileNext', 1, False),
                 (102, B, C, 'ProfileNext', 2, False),
                 (111, A, B, 'ProfileLeft', 10, False),
                 (112, A, B, 'ProfileLeft', 9, False),
                 (113, A, C, 'ProfileLeft', 11, False),
                 (114, D, A, 'ProfileRight', 12, True)]
        for number, src, dst, kind, seq, undirected in edges:
            connection.run('''INSERT INTO anchors
                (id,kind,arch_type,root_id,src,dst,seq,undirected)
                VALUES(:id,'EdgeAnchor',:type,:owner,:src,:dst,:seq,:undirected)''',
                           id=UUID(int=number), type=kind, owner=actor,
                           src=src, dst=dst, seq=seq, undirected=undirected)

        baseline = compile_fused_region(profile_linear_contract(), [], None, 2048,
                                        template=True)
        profiled = compile_fused_region(profile_linear_contract(), [], None, 2048,
                                        template=True, probability_cutoff=True)
        original = execute(baseline, values)
        assert len(original) == 3 and all(len(row) == 9 for row in original)
        assert [row[2] for row in original] == [A, B, C]
        assert original[-1][3] is None
        record('baseline_complete_chain_and_terminal_empty', original)
        for label, scores in [('empty', ()), ('ones', (1.0, 1.0, 1.0)),
                              ('threshold_boundary', (0.5, 0.5))]:
            rows = execute(profiled, dict(values, profile_survival=scores,
                                          profile_min_survival=0.5))
            assert rows == original
            record(label + '_same_native_rows', rows)

        # The public nonnullable slot correctly declines None. Separately prove
        # the actual PostgreSQL NULL-array fallback behavior without weakening
        # that binder or claiming NULL is a production model decision.
        declined = False
        try:
            profiled.bind(dict(values, profile_survival=None,
                               profile_min_survival=0.5))
        except q.SqlError:
            declined = True
        assert declined
        neutral = profiled.bind(dict(values, profile_survival=(),
                                     profile_min_survival=0.5))
        sql_null = dict(neutral.params, profile_survival=None)
        rows = normalize(connection.run(neutral.sql, **sql_null))
        assert rows == original
        record('typed_None_declines_but_PG_NULL_UNNEST_is_neutral', rows,
               typed_binder_declined=True, low_level_SQL_only=True)

        rows = execute(profiled, dict(values, profile_survival=(0.9, 0.49, 0.1),
                                      profile_min_survival=0.5))
        assert rows == original[:2] and rows[-1][2] == B and rows[-1][3] == C
        assert not any(row[2] == C for row in rows)
        record('pruned_C_origin_has_NO_empty_proof_B_to_C_still_complete', rows)
        rows = execute(profiled, dict(values, profile_survival=(0.0,),
                                      profile_min_survival=0.5))
        assert rows == original[:1]
        record('depth0_always_retained_next_origin_zero_score', rows)

        connection.run('''INSERT INTO anchors(id,kind,arch_type,root_id,src,dst,seq)
            VALUES(:id,'EdgeAnchor','ProfileNext',:owner,:src,:dst,4)''',
                       id=UUID(int=103), owner=actor, src=A, dst=B)
        rows = execute(profiled, dict(values, profile_survival=(1.0, 1.0),
                                      profile_min_survival=0.5))
        assert len(rows) == 2 and all(row[2] == A and row[8] == 2 for row in rows)
        record('duplicate_fanout_retained_but_not_recursively_expanded', rows)
        connection.run('DELETE FROM anchors WHERE id=:id', id=UUID(int=103))

        connection.run("UPDATE anchors SET arch_module='other.module' WHERE id=:id", id=B)
        rows = execute(profiled, dict(values, profile_survival=(1.0, 1.0),
                                      profile_min_survival=0.5))
        assert len(rows) == 1 and rows[0][2] == A and rows[0][3] == B
        record('exact_homogeneous_module_guard_retained', rows)
        connection.run("UPDATE anchors SET arch_module='tests.profile_fixture' WHERE id=:id", id=B)

        pair = compile_finite_pair(profile_pair_contract(), None)
        binds = dict(pair_origin_0=A, pair_origin_1=A)
        rows = execute(pair, binds)
        assert all(len(row) == 8 for row in rows)
        assert [row[0] for row in rows] == [0, 0, 0, 1]
        assert [row[3] for row in rows[:3]] == [UUID(int=112), UUID(int=111), UUID(int=113)]
        assert [row[2] for row in rows[:3]] == [B, B, C]
        assert [row[6] for row in rows[:3]] == [1, 2, 3]
        assert all(row[7] == 3 for row in rows[:3]) and rows[3][2] == D
        record('one_fused_UNION_pair_eight_columns_order_duplicates', rows)

        empty = execute(pair, dict(pair_origin_0=A, pair_origin_1=UUID(int=99)))
        assert len(empty) == 4 and empty[-1][0] == 1 and empty[-1][1] == UUID(int=99)
        assert all(value is None for value in empty[-1][2:])
        record('selected_empty_pair_slot_keeps_exact_origin_marker', empty)

        bounded = compile_finite_pair(profile_pair_contract(), None, max_rows=1)
        limited = execute(bounded, binds)
        assert [row[0] for row in limited] == [0, 0, 1]
        assert all(row[7] == 3 for row in limited[:2]) and limited[-1][2] == D
        record('slot0_overflow_sentinel_does_not_truncate_complete_slot1', limited)

        actor_slots = dict(uuid=q.slot('actor_uuid', q.uuid_type()),
                           text=q.slot('actor_text', q.text_type()))
        gated = compile_finite_pair(profile_pair_contract(), actor_slots)
        actor_values = dict(binds, actor_uuid=actor)
        if jaclang.ACCESS_POLICY == 'full':
            actor_values['actor_text'] = str(actor)
        visible = execute(gated, actor_values)
        assert visible[:3] == rows[:3] and len(visible) == 4
        assert visible[-1][0] == 1 and all(v is None for v in visible[-1][2:])
        record('ACL_hides_foreign_target_without_erasing_empty_slot', visible)
        forward = profile_pair_contract()
        forward['rules'][1]['hops'] = (('ProfileRight', 'ProfileOther', 2),)
        undirected = execute(compile_finite_pair(forward, None), binds)
        assert undirected == rows
        record('undirected_reverse_endpoint_semantics_retained', undirected)
        result.update(passed=True,checks_count=len(checks))
    except BaseException as error:
        message = str(error).replace(url, '<private connection omitted>')
        if password:message = message.replace(password, '<redacted>')
        result['error'] = type(error).__name__ + ': ' + message
    finally:
        if connection is not None:
            try:
                connection.run('ROLLBACK')
                result['rolled_back'] = True
            finally:
                connection.close()
        output.write_text(json.dumps(result, indent=2, default=str) + '\n')
    print(json.dumps(dict(passed=result['passed'],output=str(output),
                         checks=len(checks),rolled_back=result.get('rolled_back',False))),flush=True)
    if not result['passed']:raise SystemExit(1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args().output)
