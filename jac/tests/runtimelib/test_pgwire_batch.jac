"""Bounded extended-protocol batch tests; fake socket, no PostgreSQL startup."""
import struct;
import sys;
import from unittest.mock { MagicMock, patch }
import from jaclang.data.pgwire { PgWireConnection, PgWireError }
import jaclang.data.pgwire as wire_module;
import from jaclang.data.store { PgStore, ConnInfo, TxnIsolation }


test "batch protocol checks run in the GIL-off wrapper" {
    assert not sys._is_gil_enabled();
}


def batch_conn -> any {
    with patch.object(PgWireConnection, '_connect_socket'), patch.object(
        PgWireConnection, '_startup'
    ) {
        conn = PgWireConnection(user='batch-test');
    }
    conn._sock = MagicMock();
    return conn;
}


def batch_description(oid: int) -> bytes {
    return struct.pack('!H', 1)
        + b'value\x00'
        + struct.pack('!IhIhih', 0, 0, oid, -1, -1, 0);
}


def batch_data(value: (bytes | None)) -> bytes {
    return struct.pack('!Hi', 1, -1 if value is None else len(value)) + (value or b'');
}


test "batch sends adjacent per-statement extended frames and one final Sync" {
    conn = batch_conn();
    messages = [
        ('T', batch_description(23)),
        ('D', batch_data(b'7')),
        ('C', b'SELECT 1\x00'),
        ('T', batch_description(25)),
        ('C', b'SELECT 0\x00'),
        ('I', b''),
        ('Z', b'I')
    ];
    with patch.object(PgWireConnection, '_read_message', side_effect=messages) {
        assert conn.run_batch(
            [('SELECT :n', {'n': 7}), ('SELECT value WHERE false', {}), ('', {})]
        )
            == [[(7, )], [], []];
    }
    assert conn._sock.sendall.call_count == 1;
    wire = conn._sock.sendall.call_args.args[0];
    tags: list[str] = [];
    pos = 0;
    while pos < len(wire) {
        tags.append(chr(wire[pos]));
        size = struct.unpack('!i', wire[pos + 1:pos + 5])[0];
        pos += 1 + size;
    }
    assert tags == ['P', 'B', 'D', 'E', 'P', 'B', 'D', 'E', 'P', 'B', 'D', 'E', 'S'];
    assert conn._batch_status == 'I';
}


test "batch binds parameter bytes instead of concatenating values" {
    conn = batch_conn();
    value = "x'; SELECT dangerous; --";
    with patch.object(
        PgWireConnection,
        '_read_message',
        side_effect=[('C', b'SELECT 0\x00'), ('Z', b'I')]
    ) {
        assert conn.run_batch([('SELECT :v::text', {'v': value})]) == [[]];
    }
    wire = conn._sock.sendall.call_args.args[0];
    size = struct.unpack('!i', wire[1:5])[0];
    assert b'$1' in wire[5:1 + size];
    assert value.encode() not in wire[5:1 + size];
    assert value.encode() in wire[1 + size:];
}


test "batch resets row descriptions and accepts null and asynchronous messages" {
    conn = batch_conn();
    notify = struct.pack('!i', 123) + b'channel\x00body\x00';
    messages = [
        ('S', b'application_name\x00batch\x00'),
        ('N', b'Mnotice\x00\x00'),
        ('T', batch_description(23)),
        ('D', batch_data(b'5')),
        ('C', b'SELECT 1\x00'),
        ('A', notify),
        ('T', batch_description(25)),
        ('D', batch_data(b'text')),
        ('D', batch_data(None)),
        ('C', b'SELECT 2\x00'),
        ('Z', b'T')
    ];
    with patch.object(PgWireConnection, '_read_message', side_effect=messages) {
        assert conn.run_batch([('SELECT 5', {}), ('SELECT text', {})])
            == [[(5, )], [('text', ), (None, )]];
    }
    assert conn.parameters['application_name'] == 'batch';
    assert list(conn.notifications) == [(123, 'channel', 'body')];
    assert conn._batch_status == 'T';
}


test "middle statement error drains Ready and marks later rollback skipped" {
    conn = batch_conn();
    messages = [
        ('C', b'BEGIN\x00'),
        ('E', b'C22012\x00Mdivision by zero\x00\x00'),
        ('Z', b'E'),
        ('C', b'ROLLBACK\x00'),
        ('Z', b'I'),
        ('T', batch_description(23)),
        ('D', batch_data(b'9')),
        ('C', b'SELECT 1\x00'),
        ('Z', b'I')
    ];
    with patch.object(PgWireConnection, '_read_message', side_effect=messages) {
        try {
            conn.run_batch([('BEGIN', {}), ('SELECT 1 / 0', {}), ('ROLLBACK', {})]);
            assert False;
        } except PgWireError as error {
            assert error.args[0]['C'] == '22012';
            meta = error.args[1];
            assert meta['statement_index'] == 1;
            assert meta['completed_results'] == [[]];
            assert [s['status'] for s in meta['statements']]
                == ['completed', 'error', 'skipped'];
            assert meta['transaction_status'] == 'E';
        }
        assert conn._batch_status == 'E';
        assert not conn._closed;
        assert conn.run('ROLLBACK') == [];
        assert conn.run('SELECT 9') == [(9, )];
    }
    assert conn._sock.sendall.call_count == 3;
}


test "batch socket failure closes unknown stream without reusing it" {
    conn = batch_conn();
    with patch.object(
        PgWireConnection, '_read_message', side_effect=EOFError('socket ended')
    ) {
        try {
            conn.run_batch([('SELECT 1', {})]);
            assert False;
        } except EOFError { }
    }
    assert conn._closed;
    assert conn._batch_status == '';
    assert conn._sock.close.call_count == 1;
}


test "empty and oversized batches do not send frames" {
    conn = batch_conn();
    assert conn.run_batch([]) == [];
    try {
        conn.run_batch([('SELECT 1', {}) for _ in range(65)]);
        assert False;
    } except ValueError { }
    assert conn._sock.sendall.call_count == 0;
}


test "actual batch observation has one interval and nullable statement latencies" {
    conn = batch_conn();
    events: list = [];
    with patch.object(wire_module, 'pgwire_batch_event', side_effect=events.append), patch.object(
        PgWireConnection,
        '_read_message',
        side_effect=[('C', b'SET\x00'), ('C', b'SELECT 0\x00'), ('Z', b'T')]
    ) {
        assert conn.run_batch(
            [('SET LOCAL statement_timeout=0', {}), ('SELECT 1 WHERE false', {})]
        )
            == [[], []];
    }
    assert [e['phase'] for e in events]
        == ['send', 'statement_complete', 'statement_complete', 'ready'];
    assert events[0]['send_ns'] is None;
    ready = events[-1];
    assert ready['ready_ns'] >= ready['send_ns'];
    assert ready['elapsed_ns'] == ready['ready_ns'] - ready['send_ns'];
    assert all(s['elapsed_ns'] is None for s in ready['statements']);
    assert ready['sendall_count'] == ready['sync_count'] == ready['ready_count'] == 1;
}


test "binding error before send preserves previous transaction status" {
    conn = batch_conn();
    conn._batch_status = 'T';
    with patch.object(
        wire_module, '_encode_param', side_effect=ValueError('bad binding')
    ) {
        try {
            conn.run_batch([('SELECT :value', {'value': 1})]);
            assert False;
        } except ValueError { }
    }
    assert conn._sock.sendall.call_count == 0;
    assert conn._batch_status == 'T';
    assert not conn._closed;
}


test "Store does not resurrect stale batch E after legacy rollback and bind failure" {
    conn = batch_conn();
    store = PgStore(conninfo=ConnInfo(), use_pool=False);
    messages = [
        ('C', b'BEGIN\x00'),
        ('E', b'C22012\x00Mdivision by zero\x00\x00'),
        ('Z', b'E'),
        ('C', b'ROLLBACK\x00'),
        ('Z', b'I')
    ];
    with patch.object(PgStore, '_ensure_ready'), patch.object(
        PgStore, '_main', return_value=conn
    ), patch.object(PgWireConnection, '_read_message', side_effect=messages) {
        try {
            store.rows_batch(
                [('BEGIN', {}), ('SELECT 1/0', {})], isolation=TxnIsolation.SERIALIZABLE
            );
            assert False;
        } except PgWireError { }
        assert store.in_txn();
        store.rollback();
        assert not store.in_txn();
        assert conn._batch_status == 'E';
        with patch.object(
            wire_module, '_encode_param', side_effect=ValueError('bad binding')
        ) {
            try {
                store.rows_batch([('SELECT :value', {'value': 1})]);
                assert False;
            } except ValueError { }
        }
        assert not store.in_txn();
        assert store.txn_isolation() is None;
    }
}


test "Store active transaction survives a current pre-send binding failure" {
    conn = batch_conn();
    store = PgStore(conninfo=ConnInfo(), use_pool=False);
    store._in_txn = True;
    store._isolation = TxnIsolation.SERIALIZABLE;
    conn._batch_sequence = 4;
    conn._batch_ready_sequence = 4;
    conn._batch_status = 'I';
    with patch.object(PgStore, '_ensure_ready'), patch.object(
        PgStore, '_main', return_value=conn
    ), patch.object(
        wire_module, '_encode_param', side_effect=ValueError('bad binding')
    ) {
        try {
            store.rows_batch([('SELECT :value', {'value': 1})]);
            assert False;
        } except ValueError { }
    }
    assert store.in_txn();
    assert store.txn_isolation() is TxnIsolation.SERIALIZABLE;
    assert conn._sock.sendall.call_count == 0;
}
