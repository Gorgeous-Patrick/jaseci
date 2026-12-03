"""Actual finite-block SQL checks in the coordinator's existing loopback PG.

TEMP tables and ROLLBACK only; no cluster startup or permanent graph changes.
The socket proxy observes actual frontend frames and ReadyForQuery receipts,
not guessed RTTs or TCP packet counts. No runtime worker/cache proof is claimed.
"""
import argparse
import json
import os
import struct
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

import jaclang
import jaclang.sql as q
from jaclang.data.pgwire import PgWireConnection
from jaclang.runtime.ttg_fusion_sql import compile_finite_block, compile_finite_pair
from tests.runtimelib.fixtures.ttg_finite_block_contracts import finite_block_contract


class WireReceipt:
    def __init__(self, sock):
        self.sock = sock
        self.sendall_count = 0
        self.frontend = []
        self.backend = []
        self.pending = bytearray()

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def sendall(self, data, *args, **kwargs):
        self.sendall_count += 1
        offset = 0
        while offset < len(data):
            size = struct.unpack('!I', data[offset + 1:offset + 5])[0]
            assert size >= 4 and offset + size + 1 <= len(data)
            self.frontend.append(chr(data[offset]))
            offset += size + 1
        assert offset == len(data)
        return self.sock.sendall(data, *args, **kwargs)

    def recv(self, *args, **kwargs):
        data = self.sock.recv(*args, **kwargs)
        self.pending.extend(data)
        while len(self.pending) >= 5:
            size = struct.unpack('!I', self.pending[1:5])[0]
            assert size >= 4
            if len(self.pending) < size + 1:
                break
            self.backend.append(chr(self.pending[0]))
            del self.pending[:size + 1]
        return data

    def receipt(self):
        return dict(sendall=self.sendall_count, parse=self.frontend.count('P'),
                    bind=self.frontend.count('B'), execute=self.frontend.count('E'),
                    sync=self.frontend.count('S'), ready=self.backend.count('Z'))


def run(output):
    output = Path(output).resolve()
    assert not output.exists(), 'New evidence path required'
    output.parent.mkdir(parents=True, exist_ok=True)
    url = os.environ['JAC_DB_URL']
    parsed = urlsplit(url)
    assert parsed.scheme in ('postgres', 'postgresql')
    assert parsed.hostname in ('127.0.0.1', 'localhost'), 'Owned loopback PG only'
    assert sys._is_gil_enabled() is False
    password = unquote(parsed.password or '')
    connection = None
    checks = []
    result = dict(passed=False, scope='Actual compiler SQL semantics and wire frames only',
                  permanent_mutations=False, new_cluster_started=False, checks=checks)
    A, B, C, D = (UUID(int=i) for i in range(1, 5))

    def execute(compiled, values):
        bound = compiled.bind(values)
        assert bound.sql == compiled.sql
        original = connection._sock
        wire = WireReceipt(original)
        connection._sock = wire
        try:
            raw = connection.run(bound.sql, **bound.params)
        finally:
            connection._sock = original
        receipt = wire.receipt()
        assert receipt == dict(sendall=1, parse=1, bind=1, execute=1, sync=1, ready=1), receipt
        assert not wire.pending
        rows = []
        for row in raw:
            assert len(row) == 8
            rows.append(tuple(UUID(str(v)) if i in (1, 2, 3) and v is not None else v
                              for i, v in enumerate(row)))
        return rows, receipt

    def record(name, rows=None, wire=None, **extra):
        checks.append(dict(name=name, passed=True, rows=rows, wire=wire, **extra))

    try:
        connection = PgWireConnection(
            user=unquote(parsed.username or ''), password=password or None,
            host=parsed.hostname, port=parsed.port or 5432,
            database=unquote(parsed.path.lstrip('/')), timeout=30,
            application_name='ttg-finite-block-semantic-check')
        connection.run('BEGIN')
        connection.run('''CREATE TEMP TABLE anchors (
            id uuid PRIMARY KEY, kind text NOT NULL, arch_type text NOT NULL,
            arch_module text, root_id uuid, src uuid, dst uuid,
            undirected boolean NOT NULL DEFAULT false, seq bigint,
            props jsonb NOT NULL DEFAULT '{}'::jsonb) ON COMMIT DROP''')
        connection.run('CREATE TEMP TABLE graph_types (type_name text, ancestor text) ON COMMIT DROP')
        for uid, kind in ((A, 'BlockItem'), (B, 'BlockItem'),
                          (C, 'BlockItem'), (D, 'BlockOther')):
            connection.run('''INSERT INTO anchors(id,kind,arch_type,arch_module)
                VALUES(:id,'NodeAnchor',:type,'tests.block_fixture')''', id=uid, type=kind)
        for number, src, dst, kind, seq in (
                (101, A, B, 'BlockLeft', 2), (102, A, B, 'BlockLeft', 1),
                (103, A, C, 'BlockLeft', 3), (104, D, A, 'BlockRight', 4),
                (105, A, C, 'BlockThird', 5)):
            connection.run('''INSERT INTO anchors(id,kind,arch_type,src,dst,seq)
                VALUES(:id,'EdgeAnchor',:type,:src,:dst,:seq)''',
                           id=UUID(int=number), type=kind, src=src, dst=dst, seq=seq)

        contract = finite_block_contract()
        compiled = compile_finite_block(contract, None)
        binds = {f'block_origin_{i}': A for i in range(3)}
        rows, wire = execute(compiled, binds)
        assert [row[0] for row in rows] == [0, 0, 0, 1, 2]
        assert [row[2] for row in rows] == [B, B, C, D, C]
        assert [row[3] for row in rows[:3]] == [UUID(int=i) for i in (102, 101, 103)]
        assert [row[6] for row in rows] == [1, 2, 3, 1, 1]
        assert [row[7] for row in rows] == [3, 3, 3, 1, 1]
        record('three_accesses_one_physical_ID_query_duplicate_order_arity', rows, wire,
               selected_demands=3, SQL_statements_sent=1)

        empty_binds = dict(binds, block_origin_1=UUID(int=90), block_origin_2=UUID(int=91))
        empty, wire = execute(compiled, empty_binds)
        assert empty[:3] == rows[:3] and len(empty) == 5
        for slot, uid in ((1, UUID(int=90)), (2, UUID(int=91))):
            marker = empty[slot + 2]
            assert marker[:2] == (slot, uid) and all(v is None for v in marker[2:])
        record('two_selected_empty_branches_retain_exact_origin_markers', empty, wire)

        all_empty, wire = execute(compiled, {f'block_origin_{i}': UUID(int=90 + i)
                                             for i in range(3)})
        assert len(all_empty) == 3
        assert [r[0] for r in all_empty] == [0, 1, 2]
        assert all(all(v is None for v in r[2:]) for r in all_empty)
        record('all_selected_empty_demands_still_have_three_markers', all_empty, wire)

        limited, wire = execute(compile_finite_block(contract, None, max_rows=1), binds)
        assert [row[0] for row in limited] == [0, 0, 1, 2]
        assert [row[7] for row in limited] == [3, 3, 1, 1]
        assert limited[-2:] == rows[-2:]
        record('overflow_branch_incomplete_whole_block_not_publishable_other_rows_preserved',
               limited, wire, overflow_slots=[0], complete_block=False)

        pair_contract = finite_block_contract(2)
        pair = compile_finite_pair(pair_contract, None)
        pair_rows, wire = execute(pair, dict(pair_origin_0=A, pair_origin_1=A))
        assert pair_rows == rows[:4]
        record('pair_API_slots_and_native_rows_unchanged', pair_rows, wire)

        unsupported = finite_block_contract()
        unsupported['rules'][2]['guards'] = ['unsupported']
        assert compile_finite_block(unsupported, None) is None
        record('unsupported_third_demand_declines_whole_block_before_execution')
        declined = False
        try:
            compiled.bind(dict(block_origin_0=A, block_origin_1=A))
        except q.SqlError:
            declined = True
        assert declined
        record('missing_third_origin_cannot_be_misread_as_empty', binder_declined=True)
        result.update(passed=True, checks_count=len(checks))
    except BaseException as error:
        message = str(error).replace(url, '<private connection omitted>')
        if password:
            message = message.replace(password, '<redacted>')
        result['error'] = type(error).__name__ + ': ' + message
    finally:
        if connection is not None:
            try:
                connection.run('ROLLBACK')
                result['rolled_back'] = True
            finally:
                connection.close()
        output.write_text(json.dumps(result, indent=2, default=str) + '\n')
    print(json.dumps(dict(passed=result['passed'], output=str(output),
                         checks=len(checks), rolled_back=result.get('rolled_back', False))), flush=True)
    if not result['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args().output)
