"""Shared typed hop emitter for recursive regions and two-hop entry plans."""
import json

from jaclang.access_policy import target_visibility


def emitters(gated, params):
    """Allocate the same named bindings for both physical layouts."""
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

    def path(origin, rule, *, payload=False, first_visit=False):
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
            terms.append(target_visibility())
        for field, op, val, typ in rule['predicates']:
            if op != '==' or typ not in ('str', 'bool', 'int'):
                raise ValueError('Unsupported recursive query predicate')
            terms.append(f"n.props->'archetype'->{param(field)} = {value(val)}")
        projection = ", n.kind,n.fingerprint,n.root_id,n.src,n.dst,n.undirected,n.version" if payload else ""
        if first_visit:
            projection += ", (row_number() OVER (PARTITION BY n.id ORDER BY e.seq,e.id)=1) AS first_visit"
        return ("SELECT n.id AS target_id, e.id AS edge_id, n.arch_type, n.arch_module, "
                "row_number() OVER (ORDER BY e.seq,e.id) AS ord, count(*) OVER () AS arity, "
                f"n.props AS target_props{projection} FROM anchors e JOIN anchors n ON "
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
    return param, path, read_cte, result_sql


def entry_sql(rules, read_cte, result_sql):
    entry = ['o0 AS (SELECT CAST(:origin AS uuid) AS origin_id)', read_cte(rules[0]),
             'o1 AS (SELECT DISTINCT target_id AS origin_id FROM q0 WHERE target_id IS NOT NULL)',
             read_cte(rules[1])]
    return 'WITH ' + ', '.join(entry) + result_sql
