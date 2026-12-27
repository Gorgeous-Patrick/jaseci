"""Optional physical plan for a certified, unconditional two-hop node read.

The nested-loop consumer still sees both ordered relationship results. No
application predicates, table views, data cardinalities or result keys are
assumed. Requires the combined, lazy node payload path.
"""
from itertools import groupby

from jaclang.runtime.ttg_call_hops import emitters, entry_sql


def compile_pair(rules, gated, descriptor):
    """Return a flat SQL alternative only for the exact current entry descriptor."""
    if (len(rules) != 2 or [r['rule_id'] for r in rules] != [0, 1]
            or [r['origin_rule'] for r in rules] != [None, 0]
            or any(len(r['hops']) != 1 or r.get('conditional_transition')
                   or r.get('edge_visit') or 'edge_probe' in r for r in rules)
            or rules[0]['hops'][0][1] != rules[1]['source_type']):
        return None
    params = {}
    _, _, read_cte, tail = emitters(gated, params)
    if (entry_sql(rules, read_cte, tail) != descriptor['sql']
            or params != descriptor['params']):
        return None
    flat_params = {}
    _, path, _, _ = emitters(gated, flat_params)
    first = path('s.id', rules[0], payload=True, first_visit=True)
    second = path('a.target_id', rules[1], payload=True)
    if flat_params != params:
        return None
    # The second relationship is fetched once per distinct target even if
    # parallel first-hop edges reach it. Both empty cases have an outer row.
    # Each physical row represents at least one logical row, so the original
    # limit+1 is a safe wire cap. Reconstruction checks the logical cap too.
    return (
        'WITH vw_paths AS MATERIALIZED ('
        'SELECT s.id,s.arch_type,s.arch_module,s.props,a.*,b.* '
        'FROM anchors s '
        f'LEFT JOIN LATERAL ({first}) a ON TRUE '
        f'LEFT JOIN LATERAL ({second} AND a.first_visit) b ON TRUE '
        'WHERE s.id=CAST(:origin AS uuid) '
        'ORDER BY a.ord,b.ord LIMIT :row_limit) '
        'SELECT * FROM vw_paths ORDER BY 9,24'
    )


def _proof(source, hop, rule_id):
    """An inline payload row for the existing object decoder and path validator."""
    uid, name, module, props = source
    return (uid, *hop[:6], props, hop[6], name, module, rule_id, *hop[7:])


def reconstruct(rows, limit):
    """Restore original origin/rule/ordinal order before normal validation.

    Source and target are read from the same anchor in the same statement.
    Only the JOIN copies of a first edge are collapsed. All ordinals and
    arities below are PostgreSQL values, including nulls for empty results.
    """
    if type(limit) is not int or limit < 1 or not rows or len(rows) > limit:
        raise ValueError('Missing or oversized flat pair result')
    if any(len(row) != 33 for row in rows):
        raise ValueError('Flat pair width mismatch')
    source = tuple(rows[0][:4])
    output = []
    expanded = set()
    for _, copies in groupby(rows, key=lambda row: row[8]):
        row = next(copies)
        first, leader = tuple(row[4:18]), row[18]
        if tuple(row[:4]) != source:
            raise ValueError('Inconsistent pair source')
        output.append(_proof(source, first, 0))
        if first[0] is None:
            if (len(rows) != 1 or any(v is not None for v in row[4:])):
                raise ValueError('Malformed empty first hop')
        elif leader is True and first[0] not in expanded:
            expanded.add(first[0])
            child_source = (first[0], first[2], first[3], first[6])
            output.append(_proof(child_source, row[19:], 1))
            for extra in copies:
                if tuple(extra[:19]) != tuple(row[:19]):
                    raise ValueError('Inconsistent repeated first edge')
                output.append(_proof(child_source, extra[19:], 1))
        elif (leader is not False or first[0] not in expanded
              or any(v is not None for v in row[19:]) or next(copies, None) is not None):
            raise ValueError('Invalid repeated first-hop target')
        if len(output) > limit:
            raise ValueError('Flat pair exceeds logical path budget')
    output.sort(key=lambda r: (str(r[0]), r[11], r[5] or 0))
    return output
