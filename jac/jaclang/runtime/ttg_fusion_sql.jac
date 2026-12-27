import from jaclang.access_policy { OWNER_ONLY }
import jaclang.sql as q;
import from uuid { UUID }
import from jaclang.runtime.ttg_sql {
    _BuildColumns,
    _select,
    _all,
    _either,
    _cmp,
    _match,
    _union
}


def _native_anchors -> any {
    return q.table(
        'anchors',
        [
            q.field('id', q.uuid_type()),
            q.field('kind', q.text_type()),
            q.field('arch_type', q.text_type()),
            q.field('arch_module', q.nullable(q.text_type())),
            q.field('root_id', q.nullable(q.uuid_type())),
            q.field('src', q.nullable(q.uuid_type())),
            q.field('dst', q.nullable(q.uuid_type())),
            q.field('undirected', q.bool_type()),
            q.field('seq', q.nullable(q.int64_type())),
            q.field('props', q.json_type())
        ]
    );
}


def _visibility(cols: _BuildColumns, node_source: any, actor: any) -> any {
    if actor is None {
        return q.boolean(True);
    }
    actor_uuid = actor['uuid']
        if type(actor) is dict
        else q.param(q.uuid_type(), UUID(actor));
    if OWNER_ONLY {
        return _cmp(cols.col(node_source, 'root_id'), actor_uuid);
    }
    actor_text = actor['text'] if type(actor) is dict else q.text(actor);
    props = cols.col(node_source, 'props');
    access = q.json_get(props, q.text('access'));
    roots = q.json_get(q.json_get(access, q.text('roots')), q.text('anchors'));
    groups = q.json_get(q.json_get(access, q.text('groups')), q.text('anchors'));
    group_edge = _native_anchors();
    member = _select(
        group_edge,
        [('one', q.int64(1))],
        predicate=_all(
            [
                _cmp(cols.col(group_edge, 'kind'), q.text('EdgeAnchor')),
                _cmp(cols.col(group_edge, 'src'), actor_uuid),
                q.json_has_key(
                    groups,
                    q.cast(cols.col(group_edge, 'dst'), q.nullable(q.text_type()))
                )
            ]
        )
    );
    return _either(
        [
            _cmp(cols.col(node_source, 'root_id'), actor_uuid),
            _cmp(
                q.cast(q.json_text(access, q.text('all')), q.nullable(q.int64_type())),
                q.int64(-1),
                '>'
            ),
            q.json_has_key(roots, actor_text),
            q.exists(member)
        ]
    );
}


def _fusion_match(
    cols: _BuildColumns, arch_type: any, expected: any, template: bool
) -> any {
    # Hop types are compilation inputs, not nullable runtime bind slots.
    # A wildcard requires no type test or ancestry lookup.
    if expected is None {
        return q.boolean(True);
    }
    expected_expr = q.param(q.text_type(), expected);
    if not template {
        return _match(cols, arch_type, expected_expr);
    }
    ancestry = q.table(
        'graph_types',
        [q.field('type_name', q.text_type()), q.field('ancestor', q.text_type())]
    );
    inherited = _select(
        ancestry,
        [('type_name', cols.col(ancestry, 'type_name'))],
        predicate=_cmp(cols.col(ancestry, 'ancestor'), expected_expr)
    );
    return _either(
        [
            _cmp(arch_type, expected_expr),
            q.in_query(arch_type, inherited, q.field('type_name', q.text_type()))
        ]
    );
}


def _native_path(
    cols: _BuildColumns, origin: any, hops: tuple, actor: any, template: bool = False
) -> any {
    joins: list = [];
    predicates: list = [];
    order: list = [];
    first: any = None;
    last_node: any = None;
    last_edge: any = None;
    for hop in hops {
        edge_source = _native_anchors();
        node_source = _native_anchors();
        forward = _cmp(cols.col(edge_source, 'src'), origin);
        backward = _cmp(cols.col(edge_source, 'dst'), origin);
        direction = int(hop[2]);
        if direction not in (1, 2, 3) {
            raise ValueError('Unsupported native hop direction');
        }
        direction_test = _either([forward, backward])
            if direction == 3
            else _either(
                [
                    backward if direction == 1 else forward,
                    _all(
                        [
                            cols.col(edge_source, 'undirected'),
                            forward if direction == 1 else backward
                        ]
                    )
                ]
            );
        edge_test = _all(
            [
                _cmp(cols.col(edge_source, 'kind'), q.text('EdgeAnchor')),
                direction_test,
                _fusion_match(
                    cols, cols.col(edge_source, 'arch_type'), hop[0], template
                )
            ]
        );
        if first is None {
            first = edge_source;
            predicates.append(edge_test);
        } else {
            joins.append(q.inner_join(edge_source, edge_test));
        }
        other = q.case_nullable(
            [(forward, cols.col(edge_source, 'dst'))], cols.col(edge_source, 'src')
        );
        joins.append(
            q.inner_join(
                node_source,
                _all(
                    [
                        _cmp(cols.col(node_source, 'id'), other),
                        _cmp(cols.col(node_source, 'kind'), q.text('NodeAnchor')),
                        _fusion_match(
                            cols, cols.col(node_source, 'arch_type'), hop[1], template
                        ),
                        _visibility(cols, node_source, actor)
                    ]
                )
            )
        );
        order.extend(
            [q.asc(cols.col(edge_source, 'seq')), q.asc(cols.col(edge_source, 'id'))]
        );
        origin = cols.col(node_source, 'id');
        last_node = node_source;
        last_edge = edge_source;
    }
    if first is None {
        raise ValueError('A fused path must contain at least one hop');
    }
    return _select(
        first,
        [
            ('target_id', cols.col(last_node, 'id')),
            ('edge_id', cols.col(last_edge, 'id')),
            ('arch_type', cols.col(last_node, 'arch_type')),
            ('arch_module', cols.col(last_node, 'arch_module')),
            ('ord', q.row_number(order_by=order)),
            ('arity', q.over(q.count()))
        ],
        joins=joins,
        predicate=_all(predicates)
    ).as_source(
        lateral=True
    );
}


def _path_output(
    cols: _BuildColumns,
    source: any,
    origin: any,
    depth: any,
    hops: tuple,
    slot: int,
    actor: any,
    template: bool = False
) -> any {
    matches = q.optional_source(_native_path(cols, origin, hops, actor, template));
    return _select(
        source,
        [('slot', q.int64(slot)), ('depth', depth), ('origin_id', origin)]
            + cols.pick(
                matches,
                ['target_id', 'edge_id', 'arch_type', 'arch_module', 'ord', 'arity']
            ),
        joins=[q.left_join(matches, q.boolean(True))]
    );
}


def compile_fused_region(
    contract: dict,
    origins: list,
    actor: any,
    max_rows: int,
    template: bool = False,
    probability_cutoff: bool = False
) -> any {
    # Opt-in compiler artifact only. The owner binds finite [0,1] cumulative
    # NECESSITY P(native demand at depth) from one coherent history. These are
    # not joint timely-service scores: an early miss must not block a useful
    # deeper target. Joint service informs block admission upstream instead.
    # The original artifact has neither extra slots nor a changed SQL shape.
    if probability_cutoff and (
        contract.get('kind') != 'linear'
        or len(contract.get('rules', [])) != 1
        or contract['rules'][0].get('origin') != 'here'
        or len(contract['rules'][0].get('hops', ())) != 1
    ) {
        raise ValueError('Probability cutoff requires one certified linear here-hop');
    }
    origins = [
        value if isinstance(value, UUID) else UUID(str(value)) for value in origins
    ];
    cols = _BuildColumns();
    rules = contract['rules'];
    if not rules or max_rows < 1 {
        raise ValueError('Empty fused region or nonpositive row budget');
    }
    if contract['kind'] == 'linear' {
        rule = rules[0];
        walk = q.cte_ref(
            [q.field('origin_id', q.uuid_type()), q.field('depth', q.int64_type())]
        );
        anchor = _select(
            None,
            [
                (
                    'origin_id',
                    q.slot('origin', q.uuid_type())
                        if template
                        else q.param(q.uuid_type(), origins[0])
                ),
                ('depth', q.int64(0))
            ]
        );
        matches = _native_path(
            cols, cols.col(walk, 'origin_id'), rule['hops'], actor, template
        );
        step_joins: list = [q.cross_join(matches)];
        step_predicates: list = [];
        if probability_cutoff {
            # Slot entry 1 controls B as an ORIGIN in A->B->C: it never
            # suppresses the complete A->B result or fabricates B->C=[].
            survival = q.optional_source(
                q.unnest(
                    q.slot('profile_survival', q.array_type(q.float64_type())),
                    q.field('survival', q.float64_type()),
                    q.field('profile_depth', q.int64_type())
                )
            );
            step_joins.append(
                q.left_join(
                    survival,
                    _cmp(
                        cols.col(survival, 'profile_depth'),
                        q.add(cols.col(walk, 'depth'), q.int64(1))
                    )
                )
            );
            # Missing scores are explicitly budgeted exploration upstream;
            # this neutral fallback is not a learned certainty or empty proof.
            step_predicates.append(
                _cmp(
                    q.coalesce(
                        cols.col(survival, 'survival'),
                        q.param(q.float64_type(), 1.0)
                    ),
                    q.slot('profile_min_survival', q.float64_type()),
                    '>='
                )
            );
        }
        step = _select(
            walk,
            [
                ('origin_id', cols.col(matches, 'target_id')),
                ('depth', q.add(cols.col(walk, 'depth'), q.int64(1)))
            ],
            joins=step_joins,
            predicate=_all(
                [
                    _cmp(cols.col(matches, 'arity'), q.int64(1)),
                    _cmp(
                        cols.col(matches, 'arch_type'),
                        q.slot('source_type', q.text_type())
                            if template
                            else q.text(contract['source_type'])
                    ),
                    _cmp(
                        cols.col(matches, 'arch_module'),
                        q.slot('source_module', q.text_type())
                            if template
                            else q.text(contract['source_module'])
                    ),
                    _cmp(
                        cols.col(walk, 'depth'),
                        q.slot('max_depth', q.int64_type())
                            if template
                            else q.int64(contract['max_origins'] - 1),
                        '<'
                    )
                ] + step_predicates
            )
        );
        q.define_cte(walk, q.union_all(anchor, step), recursive=True);
        body = _path_output(
            cols,
            walk,
            cols.col(walk, 'origin_id'),
            cols.col(walk, 'depth'),
            rule['hops'],
            0,
            actor,
            template
        );
    } else {
        bodies: list = [];
        for (index, rule) in enumerate(rules) {
            seed = q.unnest(
                q.slot('origins_' + str(index), q.array_type(q.uuid_type())),
                q.field('origin_id', q.uuid_type()),
                q.field('origin_order', q.int64_type())
            )
                if template
                else q.values(
                    [q.field('origin_id', q.uuid_type())],
                    [[q.param(q.uuid_type(), origins[index])]]
                ).as_source();
            bodies.append(
                _path_output(
                    cols,
                    seed,
                    cols.col(seed, 'origin_id'),
                    q.sub(cols.col(seed, 'origin_order'), q.int64(1))
                        if template
                        else q.int64(0),
                    rule['hops'],
                    index,
                    actor,
                    template
                )
            );
        }
        body = _union(bodies);
    }
    ordered = q.ordered(
        body,
        [
            q.asc(q.output(q.field('slot', q.int64_type()))),
            q.asc(q.output(q.field('depth', q.int64_type()))),
            q.asc(q.output(q.field('ord', q.nullable(q.int64_type()))))
        ],
        limit=q.slot('row_limit', q.int64_type()) if template else max_rows + 1
    );
    return q.compile_sql(ordered);
}


def _compile_finite_block(
    contract: dict, actor: any, max_rows: int,
    minimum_rules: int, maximum_rules: int, origin_prefix: str
) -> any {
    # The compiler supplies structured certified paths, never compiled SQL
    # strings. Compiling all ASTs together allocates disjoint parameter names.
    if type(contract) is not dict
        or contract.get('kind') != 'batch'
        or type(max_rows) is not int
        or max_rows < 1
        or max_rows > 2048 {
        return None;
    }
    rules = contract.get('rules');
    if not isinstance(rules, (list, tuple))
        or len(rules) < minimum_rules or len(rules) > maximum_rules {
        return None;
    }
    for rule in rules {
        if type(rule) is not dict
            or any(
                key not in ('event', 'origin', 'hops', 'ability', 'line', 'column')
                for key in rule
            ) {
            return None;
        }
        hops = rule.get('hops');
        if not isinstance(hops, (list, tuple)) or not hops {
            return None;
        }
        for hop in hops {
            if not isinstance(hop, (list, tuple))
                or len(hop) != 3
                or (hop[0] is not None and type(hop[0]) is not str)
                or (hop[1] is not None and type(hop[1]) is not str)
                or type(hop[2]) is not int
                or hop[2] not in (1, 2, 3) {
                return None;
            }
        }
    }
    cols = _BuildColumns();
    bodies: list = [];
    for (slot, rule) in enumerate(rules) {
        seed = _select(
            None,
            [('origin_id', q.slot(origin_prefix + str(slot), q.uuid_type()))]
        ).as_source();
        matches = q.optional_source(
            _native_path(
                cols, cols.col(seed, 'origin_id'), rule['hops'], actor, True
            )
        );
        branch = _select(
            seed,
            [('slot', q.int64(slot)), ('origin_id', cols.col(seed, 'origin_id'))]
                + cols.pick(
                    matches,
                    ['target_id', 'edge_id', 'arch_type', 'arch_module', 'ord', 'arity']
                ),
            joins=[q.left_join(matches, q.boolean(True))]
        );
        # Each slot retains its OWN overflow sentinel; no global limit can
        # truncate the other slot or turn an unqueried origin into empty proof.
        bodies.append(
            q.ordered(
                branch,
                [q.asc(q.output(q.field('ord', q.nullable(q.int64_type()))))],
                limit=max_rows + 1
            )
        );
    }
    return q.compile_sql(
        q.ordered(
            _union(bodies),
            [
                q.asc(q.output(q.field('slot', q.int64_type()))),
                q.asc(q.output(q.field('ord', q.nullable(q.int64_type()))))
            ]
        )
    );
}


def compile_finite_block(
    contract: dict, actor: any, max_rows: int = 2048
) -> any {
    # One finite, compiler-certified block may span several native activations.
    # Slots label ordered demands, not activations or SQL transport batches.
    # Bound AST size independently from the unchanged per-demand row cap.
    return _compile_finite_block(contract, actor, max_rows, 1, 32, 'block_origin_');
}


def compile_finite_pair(
    contract: dict, actor: any, max_rows: int = 2048
) -> any {
    # Preserve the two-demand API, slot names, and generated SQL for callers.
    return _compile_finite_block(contract, actor, max_rows, 2, 2, 'pair_origin_');
}
