"""One actual ID statement, dynamic dependencies, selection and native-key parity.

Coordinator supplies its owned loopback DB. TEMP tables/ROLLBACK only; no server
startup or business writes. Results are correctness and protocol evidence only.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit, unquote
from uuid import UUID

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.data.pgwire import PgWireConnection
from jaclang.runtime.ttg_access_dependencies import (
    compile_dependency_certificate, compile_dependency_templates,
    validate_dependency_rows, dependency_value)
from jaclang.runtime.ttg_templates import bind_template
from tests.runtimelib.fixtures.ttg_finite_block_native_check import WireReceipt


def run(output):
    output = Path(output); assert not output.exists()
    output.parent.mkdir(parents=True, exist_ok=True)
    assert sys._is_gil_enabled() is False
    program = JacProgram(); module = program.compile(str(Path(__file__).with_name('app.jac')), no_cgen=True)
    assert not program.errors_had
    arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == 'ReadDocument')
    cert = compile_dependency_certificate(arch); assert len(cert['rules']) == 5
    bindings = {name: dict(module='test.dependencies', fields=fields) for name, fields in cert['fields'].items()}
    inputs = dict(key=7, title="Title '; SELECT x", address='192.0.2.1', select_only=False)
    url = urlsplit(os.environ['JAC_DB_URL']); assert url.hostname in ('localhost', '127.0.0.1')
    connection = PgWireConnection(user=unquote(url.username or ''), password=unquote(url.password or '') or None,
        host=url.hostname, port=url.port or 5432, database=unquote(url.path.lstrip('/')), timeout=30,
        application_name='access-dependency-semantic-check')
    result = dict(passed=False, checks=[], permanent_mutations=False)
    def node(i, kind, props):
        connection.run("INSERT INTO anchors(id,kind,arch_type,arch_module,root_id,props) VALUES(:id,'NodeAnchor',:type,'test.dependencies',:root,CAST(:props AS jsonb))",
            id=UUID(int=i), type=kind, root=UUID(int=1), props=json.dumps(dict(archetype=props)))
    def edge(i, a, b, kind, seq):
        connection.run("INSERT INTO anchors(id,kind,arch_type,src,dst,seq) VALUES(:id,'EdgeAnchor',:type,:src,:dst,:seq)",
            id=UUID(int=i), type=kind, src=UUID(int=a), dst=UUID(int=b), seq=seq)
    def check(name, certificate=cert, args=None, mode='gated', expected=(0,1,2,3,4), chosen=2):
        args = args or inputs
        compiled = compile_dependency_templates(certificate)
        vals = dict(origin=UUID(int=1), row_limit=2049)
        vals.update({'input_' + key: json.dumps(args[key]) for key in certificate['inputs']})
        if mode == 'gated': vals.update(actor_uuid=UUID(int=1), actor_text=str(UUID(int=1)))
        bound = bind_template(compiled['templates'][mode], vals)
        sock = connection._sock; wire = WireReceipt(sock); connection._sock = wire
        try:
            rows = connection.run(bound.sql, **bound.params)
        finally:
            connection._sock = sock
        receipt = wire.receipt()
        assert receipt == dict(sendall=1, parse=1, bind=1, execute=1, sync=1, ready=1), receipt
        groups, contexts, _ = validate_dependency_rows(compiled, rows, bindings, UUID(int=1), args, 2048)
        assert set(groups) == set(expected), groups
        assert compiled['path_filtering'] == 'sql'
        assert len(rows) == sum(max(1, len(pairs)) for pairs in groups.values()), 'Nonmatching candidates returned'
        if 1 in contexts: assert contexts[1]['1']['id'] == str(UUID(int=chosen))
        # Verify each complete cached list against the ACTUAL native SQL, using
        # the same generated native descriptors with independently bound values.
        for rid, pairs in groups.items():
            rule = compiled['rules'][rid]; context = contexts[rule['stage']]
            desc = compiled['native_rules'][mode][str(rid)]['pairs']
            binds = dict(origin=(context[str(rule['origin_stage'])]['id'],))
            binds.update({f'h1np{j}v': dependency_value(v,context,args) for j,(_,_,v,_) in enumerate(rule['predicates'])})
            for key, dtype, nullable in desc['slots']:
                if key not in binds: binds[key] = str(UUID(int=1))
            native = bind_template(desc, binds)
            actual = connection.run(native.sql, **native.params)
            assert [(UUID(str(a)), UUID(str(b))) for a,b in actual] == [(p[0],p[1]) for p in pairs], (rid, actual, pairs)
        result['checks'].append(dict(name=name, passed=True, ID_wire=receipt, complete_rules=sorted(groups), raw_rows=len(rows)))
        return groups
    try:
        connection.run('BEGIN')
        connection.run("CREATE TEMP TABLE anchors (id uuid PRIMARY KEY,kind text NOT NULL,arch_type text NOT NULL,arch_module text,root_id uuid,src uuid,dst uuid,undirected boolean NOT NULL DEFAULT false,seq bigint,props jsonb NOT NULL DEFAULT '{}'::jsonb) ON COMMIT DROP")
        connection.run('CREATE TEMP TABLE graph_types(type_name text,ancestor text) ON COMMIT DROP')
        node(1,'Root',{})
        for i,latest in ((2,101),(3,102)):
            node(i,'Document',dict(key=7,title=inputs['title'],latest=latest))
        node(4,'Document',dict(key=8,title='Other',latest=999))
        for i,key,body in ((10,101,201),(11,102,202),(12,100,200)):
            node(i,'Version',dict(key=key,document=7,body_key=body))
        for i,key in ((20,201),(21,202),(22,200)):
            node(i,'Body',dict(key=key,contents=f'Body {key}'))
        node(30,'Restriction',dict(document=7,label='edit')); node(31,'Restriction',dict(document=8,label='other'))
        node(40,'Block',dict(address=inputs['address'],expiry='forever')); node(41,'Block',dict(address='other',expiry='none'))
        for values in ((101,1,2,'Edge',1),(102,1,2,'Edge',3),(103,1,3,'Edge',4),(104,1,4,'Edge',2),
                (110,1,30,'Edge',10),(111,1,31,'Edge',11),(120,1,40,'Edge',12),(121,1,41,'Edge',13),
                (130,2,12,'HasVersion',19),(131,2,10,'HasVersion',20),(132,3,11,'HasVersion',21),
                (140,10,22,'HasBody',29),(141,10,20,'HasBody',30),(142,11,21,'HasBody',31)):
            edge(*values)
        groups = check('typed_dependencies_and_history_decoys')
        assert groups[3][0][0] == UUID(int=10) and groups[4][0][0] == UUID(int=20)
        check('same_results_open_ACL_mode', mode='open')
        # Native equality is JSONB equality, never coercion of a string to int.
        # This nonmatching node need not pass the selected-node storage proof.
        connection.run("UPDATE anchors SET props=CAST(:props AS jsonb) WHERE id=:id",
            props=json.dumps(dict(archetype=dict(key='7',title=inputs['title'],latest=999))), id=UUID(int=4))
        check('string_integer_collision_is_not_a_match')
        second = copy.deepcopy(cert); second['handlers'][1]['parent']['index'] = 1
        groups = check('constant_index_after_duplicate_node_dedup', second, chosen=3)
        assert groups[3][0][0] == UUID(int=11) and groups[4][0][0] == UUID(int=21)
        check('missing_page_has_no_descendant_empty_proofs', args=dict(inputs,key=999), expected=(0,))
        connection.run("UPDATE anchors SET props=jsonb_set(props,'{archetype,latest}','999') WHERE id=:id", id=UUID(int=2))
        groups = check('missing_version_retains_native_abort_boundary', expected=(0,1,2,3))
        assert groups[3] == []
        connection.run("UPDATE anchors SET props=jsonb_set(props,'{archetype,latest}','101') WHERE id=:id", id=UUID(int=2))
        connection.run('DELETE FROM anchors WHERE id=:id', id=UUID(int=141))
        groups = check('missing_body_is_complete_empty_query')
        assert groups[4] == []
        result['passed'] = True
    finally:
        try:
            connection.run('ROLLBACK')
        finally:
            connection.close()
            output.write_text(json.dumps(result, indent=2) + '\n')
    assert result['passed']


if __name__ == '__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--output',required=True)
    run(parser.parse_args().output)
