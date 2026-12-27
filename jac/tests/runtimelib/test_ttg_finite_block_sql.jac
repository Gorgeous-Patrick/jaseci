"""Finite SQLBlock compilation: one tagged plan with independent branch proofs."""
import from jaclang.access_policy { OWNER_ONLY }
import copy;
import jaclang.sql as q;
import from uuid { UUID }
import from jaclang.runtime.ttg_fusion_sql {
    compile_finite_block,
    compile_finite_pair
}
import from .fixtures.ttg_finite_block_contracts { finite_block_contract }


test "Three accesses compile one plan with every selected origin and branch proof" {
    compiled = compile_finite_block(finite_block_contract(), None);
    assert compiled is not None;
    assert compiled.sql.count('UNION ALL') == 2;
    assert compiled.sql.count('LIMIT 2049') == 3;
    assert compiled.sql.count('LEFT JOIN LATERAL') == 3;
    assert compiled.sql.count('ROW_NUMBER() OVER') == 3;
    assert compiled.sql.count('COUNT(*) OVER') == 3;
    assert 'WITH RECURSIVE' not in compiled.sql;
    assert {name for (name, dtype) in compiled.slots} == {
        'block_origin_0', 'block_origin_1', 'block_origin_2'
    };
    values = {'block_origin_' + str(i): UUID(int=i + 1) for i in range(3)};
    bound = compiled.bind(values);
    assert bound.sql == compiled.sql;
    for (name, uid) in values.items() {
        assert bound.params[name] == uid;
    }
    for name in ['slot', 'origin_id', 'target_id', 'edge_id', 'arch_type',
                 'arch_module', 'ord', 'arity'] {
        assert name in compiled.sql;
    }
}


test "One and thirty-two demands keep independent caps and sequential slots" {
    for count in [1, 4, 32] {
        compiled = compile_finite_block(finite_block_contract(count), None, max_rows=2);
        assert compiled is not None;
        assert compiled.sql.count('UNION ALL') == count - 1;
        assert compiled.sql.count('LIMIT 3') == count;
        assert compiled.sql.count('LEFT JOIN LATERAL') == count;
        assert {name for (name, dtype) in compiled.slots} == {
            'block_origin_' + str(i) for i in range(count)
        };
    }
}


test "Pair compatibility uses identical AST output except explicit block slot names" {
    contract = finite_block_contract(2);
    pair = compile_finite_pair(contract, None);
    block = compile_finite_block(contract, None);
    assert pair is not None and block is not None;
    assert pair.sql.replace('pair_origin_', 'block_origin_') == block.sql;
    assert pair.params == block.params;
    assert pair.nonnegative_slots == block.nonnegative_slots;
    assert {name for (name, dtype) in pair.slots} == {'pair_origin_0', 'pair_origin_1'};
    assert compile_finite_pair(finite_block_contract(1), None) is None;
    assert compile_finite_pair(finite_block_contract(3), None) is None;
}


test "All block branches share ACL values but never merge origin slots" {
    actor = {'uuid': q.slot('actor_uuid', q.uuid_type()),
             'text': q.slot('actor_text', q.text_type())};
    compiled = compile_finite_block(finite_block_contract(), actor);
    assert compiled is not None;
    expected = {'actor_uuid', 'block_origin_0', 'block_origin_1', 'block_origin_2'};
    if not OWNER_ONLY {
        expected.add('actor_text');
    }
    assert {name for (name, dtype) in compiled.slots} == expected;
    assert 'undirected' in compiled.sql;
    assert 'graph_types' in compiled.sql;
    assert ('->>' in compiled.sql) == (not OWNER_ONLY);
}


test "Unsupported branch declines the whole block without silently omitting a demand" {
    for count in [0, 33] {
        assert compile_finite_block(finite_block_contract(count), None) is None;
    }
    for limit in [0, -1, 2049, True] {
        assert compile_finite_block(finite_block_contract(), None, limit) is None;
    }
    for field in ['predicates', 'singletons', 'guards', 'sql'] {
        contract = finite_block_contract();
        contract['rules'][2][field] = ['unsupported'];
        assert compile_finite_block(contract, None) is None;
    }
    for hops in [(), (('BlockThird', 'BlockItem', True), ),
                 (('BlockThird', 'BlockItem', 0), ),
                 (('BlockThird', 'BlockItem', 2, 'predicate'), )] {
        contract = copy.deepcopy(finite_block_contract());
        contract['rules'][2]['hops'] = hops;
        assert compile_finite_block(contract, None) is None;
    }
}
