"""DB-free optional survival slots and real finite-pair SQL-plan regressions."""
import from jaclang.access_policy { OWNER_ONLY }
import copy;
import jaclang.sql as q;
import from uuid { UUID }
import from jaclang.runtime.ttg_fusion_sql {
    compile_fused_region,
    compile_finite_pair
}
import from .fixtures.ttg_profile_fusion_contracts {
    profile_linear_contract,
    profile_pair_contract
}


def profile_linear_values(scores: tuple, threshold: float) -> dict {
    return {
        'origin': UUID(int=1),
        'source_type': 'ProfileItem',
        'source_module': 'tests.profile_fixture',
        'max_depth': 5,
        'row_limit': 2049,
        'profile_survival': scores,
        'profile_min_survival': threshold
    };
}


test "Disabled probability artifact keeps existing SQL parameters and slots exact" {
    contract = profile_linear_contract();
    for template in [False, True] {
        original = compile_fused_region(contract, [UUID(int=1)], None, 2048, template);
        disabled = compile_fused_region(
            contract, [UUID(int=1)], None, 2048, template, probability_cutoff=False
        );
        assert original.sql == disabled.sql;
        assert original.params == disabled.params;
        assert [
            (name, getattr(dtype, 'name'), getattr(dtype, 'nullable'))
            for (name, dtype) in original.slots
        ] == [
            (name, getattr(dtype, 'name'), getattr(dtype, 'nullable'))
            for (name, dtype) in disabled.slots
        ];
        assert original.nonnegative_slots == disabled.nonnegative_slots;
        assert 'profile_survival' not in original.sql;
    }
}


test "Probability artifact binds immutable necessity-depth data without rebuilding SQL" {
    compiled = compile_fused_region(
        profile_linear_contract(), [], None, 2048,
        template=True, probability_cutoff=True
    );
    slots = {name: getattr(dtype, 'name') for (name, dtype) in compiled.slots};
    assert slots['profile_survival'] == 'double precision[]';
    assert slots['profile_min_survival'] == 'double precision';
    assert 'WITH RECURSIVE' in compiled.sql;
    assert 'WITH ORDINALITY' in compiled.sql;
    assert 'COALESCE' in compiled.sql;
    assert '>=' in compiled.sql;
    assert 'COUNT(*) OVER' in compiled.sql;
    assert 'arch_module' in compiled.sql;
    for scores in [(), (1.0, 1.0, 1.0), (0.9, 0.5, 0.2), (0.0,)] {
        bound = compiled.bind(profile_linear_values(scores, 0.5));
        assert bound.sql == compiled.sql;
        assert bound.params['profile_survival'] == scores;
        assert bound.params['profile_min_survival'] == 0.5;
        assert not bound.slots;
    }
    neutral = compiled.bind(profile_linear_values((1.0, 1.0), 0.0));
    assert neutral.params['profile_min_survival'] == 0.0;
}


test "Probability mode rejects a non-linear or multi-rule certificate" {
    for contract in [profile_pair_contract(), {'kind': 'linear', 'rules': []}] {
        caught = False;
        try {
            compile_fused_region(
                contract, [], None, 2048, template=True, probability_cutoff=True
            );
        } except ValueError {
            caught = True;
        }
        assert caught;
    }
}


test "Finite pair is one tagged UNION plan with independent per-demand sentinels" {
    compiled = compile_finite_pair(profile_pair_contract(), None);
    assert compiled is not None;
    assert compiled.sql.count('UNION ALL') == 1;
    assert compiled.sql.count('LIMIT 2049') == 2;
    assert 'WITH RECURSIVE' not in compiled.sql;
    assert compiled.sql.count('LEFT JOIN LATERAL') == 2;
    assert 'graph_types' in compiled.sql;
    assert 'ROW_NUMBER() OVER' in compiled.sql;
    assert 'COUNT(*) OVER' in compiled.sql;
    assert {name for (name, dtype) in compiled.slots} == {
        'pair_origin_0', 'pair_origin_1'
    };
    assert 'ProfileLeft' in compiled.params.values();
    assert 'ProfileRight' in compiled.params.values();
    assert 'ProfileItem' in compiled.params.values();
    assert 'ProfileOther' in compiled.params.values();
    bound = compiled.bind({'pair_origin_0': UUID(int=1), 'pair_origin_1': UUID(int=2)});
    assert bound.sql == compiled.sql;
    assert bound.params['pair_origin_0'] == UUID(int=1);
    assert bound.params['pair_origin_1'] == UUID(int=2);
}


test "Finite pair retains shared ACL slots directions and small independent row caps" {
    actor = {
        'uuid': q.slot('actor_uuid', q.uuid_type()),
        'text': q.slot('actor_text', q.text_type())
    };
    compiled = compile_finite_pair(profile_pair_contract(), actor, max_rows=2);
    assert compiled is not None;
    assert compiled.sql.count('LIMIT 3') == 2;
    assert 'undirected' in compiled.sql;
    assert ('->>' in compiled.sql) == (not OWNER_ONLY);
    assert (' ? ' in compiled.sql) == (not OWNER_ONLY);
    expected = {'pair_origin_0', 'pair_origin_1', 'actor_uuid'};
    if not OWNER_ONLY {
        expected.add('actor_text');
    }
    assert {name for (name, dtype) in compiled.slots} == expected;
}


test "Finite pair declines unsupported semantics instead of fusing descriptor strings" {
    unsupported = [
        {'kind': 'linear', 'rules': profile_pair_contract()['rules']},
        {'kind': 'batch', 'rules': []},
        {'kind': 'batch', 'rules': [{'sql': 'SELECT :p', 'params': {'p': 1}}, {}]}
    ];
    for key in ['predicates', 'singletons', 'guards'] {
        contract = copy.deepcopy(profile_pair_contract());
        contract['rules'][0][key] = ['unsupported'];
        unsupported.append(contract);
    }
    contract = copy.deepcopy(profile_pair_contract());
    contract['rules'][0]['hops'] = (('ProfileLeft', 'ProfileItem', 2, ('value', '>', 1)), );
    unsupported.append(contract);
    for contract in unsupported {
        assert compile_finite_pair(contract, None) is None;
    }
    for limit in [0, -1, 2049] {
        assert compile_finite_pair(profile_pair_contract(), None, limit) is None;
    }
}
