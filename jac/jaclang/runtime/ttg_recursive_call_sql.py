"""Bounded ID-only SQL for certified recursive helper read dependencies.

The SQL worklist deduplicates *fetch origins*. It never computes the native
visited set, output order, recursive return value, or business short circuit.
An omitted origin has no cached path. Native calls and effects remain intact.
"""
from uuid import UUID

from jaclang.access_policy import actor_slots
from jaclang.runtime.ttg_call_hops import emitters, entry_sql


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
            slots += actor_slots()
        recursive_slots = slots + [
            ['max_depth', 'bigint', False], ['transition_mean', 'double precision', False],
            ['min_expected_visits', 'double precision', False], ['adaptive', 'boolean', False]]

        param, path, read_cte, result_sql = emitters(gated, params)
        # A Base call cannot follow the recursive transition. Reuse the actual
        # first-hop rows for the second origin set, not a second scan. Keep
        # every edge in q0; only the set of lookup origins is deduplicated.
        if (rules[0]['origin_rule'] is None and rules[1]['origin_rule'] == 0
                and not any(r.get('conditional_transition') for r in rules)):
            cert['entry_templates'][mode] = dict(sql=entry_sql(rules, read_cte, result_sql),
                                                 params=params, slots=slots, nonnegative_slots=['row_limit'])
            params = {}
            param, path, read_cte, result_sql = emitters(gated, params)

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
