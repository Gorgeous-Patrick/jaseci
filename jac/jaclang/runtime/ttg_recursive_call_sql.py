"""Bounded ID-only SQL for certified recursive helper read dependencies.

The SQL worklist deduplicates *fetch origins*. It never computes the native
visited set, output order, recursive return value, or business short circuit.
An omitted origin has no cached path. Native calls and effects remain intact.
"""
import json
from uuid import UUID


def compile_call_templates(certificate):
    from jaclang.runtime.graph_query import GraphQuery, QHop, QPred
    from jaclang.data.sqlcompile import compile_query

    cert = dict(certificate, templates={}, entry_templates={}, native_rules={})
    rules = cert['rules']
    if len(rules) != 2 or [r['rule_id'] for r in rules] != [0, 1]:
        raise ValueError('Recursive SQL prototype requires two ordered read rules')
    for gated in (False, True):
        mode = 'gated' if gated else 'open'
        params = {}
        slots = [['origin', 'uuid', False], ['row_limit', 'bigint', False]]
        for name in cert['self_inputs']:
            slots.append(['input_' + name, 'text', False])
        if gated:
            slots += [['actor_uuid', 'uuid', False], ['actor_text', 'text', False]]
        recursive_slots = slots + [
            ['max_depth', 'bigint', False], ['transition_mean', 'double precision', False],
            ['min_expected_visits', 'double precision', False], ['adaptive', 'boolean', False]]

        def param(value):
            key = 'p' + str(len(params))
            params[key] = value
            return ':' + key

        def value(v):
            if v[0] == 'input':
                return 'CAST(:input_' + v[1] + ' AS jsonb)'
            if v[0] == 'constant':
                return 'CAST(' + param(json.dumps(v[1])) + ' AS jsonb)'
            raise ValueError('Unsupported recursive query value')

        def path(origin, rule):
            edge, node, direction = rule['hops'][0]
            forward, backward = f'e.src = {origin}', f'e.dst = {origin}'
            if direction not in (1, 2, 3):
                raise ValueError('Invalid recursive path direction')
            direction_sql = f'({forward} OR {backward})' if direction == 3 else (
                f'({backward if direction == 1 else forward} OR '
                f'(e.undirected AND {forward if direction == 1 else backward}))')
            terms = ["e.kind = 'EdgeAnchor'", direction_sql, "n.kind = 'NodeAnchor'"]
            for alias, name in (('e', edge), ('n', node)):
                if name:
                    p = param(name)
                    terms.append(f'({alias}.arch_type = {p} OR {alias}.arch_type IN '
                                 f'(SELECT type_name FROM graph_types WHERE ancestor = {p}))')
            if gated:
                terms.append("(n.root_id = CAST(:actor_uuid AS uuid) OR "
                    "(n.props->'access'->>'all')::int > -1 OR "
                    "(n.props->'access'->'roots'->'anchors') ? CAST(:actor_text AS text) OR "
                    "EXISTS (SELECT 1 FROM anchors ge WHERE ge.kind = 'EdgeAnchor' "
                    "AND ge.src = CAST(:actor_uuid AS uuid) AND "
                    "(n.props->'access'->'groups'->'anchors') ? CAST(ge.dst AS text)))")
            for field, op, val, typ in rule['predicates']:
                if op != '==' or typ not in ('str', 'bool', 'int'):
                    raise ValueError('Unsupported recursive query predicate')
                terms.append(f"n.props->'archetype'->{param(field)} = {value(val)}")
            return ("SELECT n.id AS target_id, e.id AS edge_id, n.arch_type, n.arch_module, "
                    "row_number() OVER (ORDER BY e.seq,e.id) AS ord, count(*) OVER () AS arity, "
                    "n.props AS target_props FROM anchors e JOIN anchors n ON "
                    f"n.id = CASE WHEN {forward} THEN e.dst ELSE e.src END WHERE " + ' AND '.join(terms))

        def read_cte(rule):
            rid = rule['rule_id']
            return (f'q{rid} AS (SELECT c.origin_id,m.target_id,m.edge_id,m.arch_type,m.arch_module,'
                    f'm.ord,m.arity,s.props AS source_props,m.target_props,'
                    f's.arch_type AS source_type,s.arch_module AS source_module,{rid}::bigint AS rule_id '
                    f'FROM o{rid} c JOIN anchors s ON s.id=c.origin_id '
                    f'LEFT JOIN LATERAL ({path("c.origin_id", rule)}) m ON TRUE)')

        result_sql = (' SELECT * FROM (SELECT * FROM q0 UNION ALL SELECT * FROM q1)'
                      ' paths ORDER BY origin_id,rule_id,ord LIMIT :row_limit')
        # A Base call cannot follow the recursive transition. Reuse the actual
        # first-hop rows for the second origin set, not a second scan. Keep
        # every edge in q0; only the set of lookup origins is deduplicated.
        if (rules[0]['origin_rule'] is None and rules[1]['origin_rule'] == 0
                and not any(r.get('conditional_transition') for r in rules)):
            entry = ['o0 AS (SELECT CAST(:origin AS uuid) AS origin_id)', read_cte(rules[0]),
                     'o1 AS (SELECT DISTINCT target_id AS origin_id FROM q0 WHERE target_id IS NOT NULL)',
                     read_cte(rules[1])]
            cert['entry_templates'][mode] = dict(sql='WITH ' + ', '.join(entry) + result_sql,
                                                 params=params, slots=slots, nonnegative_slots=['row_limit'])
            params = {}

        successor = rules[cert['successor_rule']]
        if successor['origin_rule'] is None:
            candidate = 'SELECT m.target_id FROM LATERAL (' + path('f.origin_id', successor) + ') m'
        else:
            parent = rules[successor['origin_rule']]
            candidate = ('SELECT m.target_id FROM LATERAL (' + path('f.origin_id', parent) + ') p '
                         'CROSS JOIN LATERAL (' + path('p.target_id', successor) + ') m')
        field = cert.get('successor_bool_field')
        candidate += ' WHERE NOT (m.target_id = ANY(w.fetched))'
        if field:
            candidate += f" AND m.target_props->'archetype'->{param(field)} = 'true'::jsonb"

        # A fetch origin occurs in only one frontier. This bounded dedup is an
        # execution detail, not an assertion about native visited membership.
        # The frontier cap drops an entire future expansion, never truncates a
        # path that is published as complete. Its accesses remain native misses.
        ctes = ["walk(frontier,fetched,depth,expected) AS ("
                "SELECT ARRAY[CAST(:origin AS uuid)], ARRAY[CAST(:origin AS uuid)], "
                "0::bigint, 1.0::double precision UNION ALL "
                "SELECT next.ids, w.fetched || next.ids, w.depth+1, "
                "w.expected * CAST(:transition_mean AS double precision) FROM walk w "
                "CROSS JOIN LATERAL (SELECT ARRAY(SELECT DISTINCT candidate.target_id "
                "FROM unnest(w.frontier) f(origin_id) CROSS JOIN LATERAL (" + candidate +
                ") candidate LIMIT 16385) AS ids) next WHERE CAST(:adaptive AS boolean) "
                "AND w.depth < :max_depth AND "
                "w.expected * CAST(:transition_mean AS double precision) >= :min_expected_visits "
                "AND cardinality(next.ids)>0 AND cardinality(w.fetched)+cardinality(next.ids)<=16384)",
                "reached AS (SELECT f.origin_id,w.expected,w.depth FROM walk w "
                "CROSS JOIN LATERAL unnest(w.frontier) f(origin_id))"]
        for rule in rules:
            rid = rule['rule_id']
            if rule['origin_rule'] is None:
                origins = 'SELECT origin_id,expected FROM reached'
                if rule.get('conditional_transition'):
                    origins += (' WHERE CAST(:adaptive AS boolean) AND '
                                'expected * CAST(:transition_mean AS double precision) >= :min_expected_visits')
            else:
                parent = rules[rule['origin_rule']]
                origins = ('SELECT DISTINCT m.target_id AS origin_id, c.expected '
                           'FROM reached c CROSS JOIN LATERAL (' + path('c.origin_id', parent) + ') m')
                if rule.get('conditional_transition'):
                    origins += (' WHERE CAST(:adaptive AS boolean) AND '
                                'c.expected * CAST(:transition_mean AS double precision) >= :min_expected_visits')
            ctes.append(f'o{rid} AS ({origins})')
            ctes.append(read_cte(rule))
        sql = 'WITH RECURSIVE ' + ', '.join(ctes) + result_sql
        cert['templates'][mode] = dict(sql=sql, params=params, slots=recursive_slots,
                                      nonnegative_slots=['row_limit', 'max_depth'])
        native = cert['native_rules'][mode] = {}
        for rule in rules:
            et, nt, direction = rule['hops'][0]
            query = GraphQuery([], hops=[QHop(dir=direction,
                edge=type(et, (object,), {}) if et else None, nd=type(nt, (object,), {}),
                preds=[QPred(field=f, op=op, value={'str': '', 'bool': False, 'int': 0}[typ])
                       for f, op, val, typ in rule['predicates']])])
            compiled = compile_query(query, 1, acl_root=str(UUID(int=1)) if gated else None)
            if compiled.residual:
                raise ValueError('Recursive native path has residual predicates')
            native_params = dict(compiled.params)
            native_params.pop('origin')
            native_slots = [['origin', 'text[]', False]]
            for j, (_, _, _, typ) in enumerate(rule['predicates']):
                name = f'h1np{j}v'
                native_params.pop(name)
                native_slots.append([name, {'str': 'text', 'bool': 'boolean', 'int': 'bigint'}[typ], False])
            for name in list(native_params):
                if name.endswith('amu') or name.endswith('amt'):
                    native_params.pop(name)
                    native_slots.append([name, 'text', False])
            native[str(rule['rule_id'])] = dict(sql=compiled.sql, params=native_params,
                                              slots=native_slots, nonnegative_slots=[])
    return cert
