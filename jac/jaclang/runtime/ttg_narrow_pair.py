"""Narrow wire layout for certified owner-only, two-hop entry reads."""
from jaclang.access_policy import OWNER_ONLY
from jaclang.runtime.ttg_call_hops import emitters
from jaclang.runtime.ttg_flat_pair import compile_pair, reconstruct as restore_flat


def compile_narrow(rules, gated, descriptor):
    """Retain the flat plan's joins and order. Invalid rows must never disappear."""
    if not OWNER_ONLY or not gated or not compile_pair(rules, gated, descriptor):
        return None
    params = {}
    _, path, _, _ = emitters(True, params)
    first = path('s.id', rules[0], payload=True, first_visit=True)
    second = path('a.target_id', rules[1], payload=True)
    if params != descriptor['params']:
        return None

    def valid(alias):
        exact = (f'{alias}.arch_type = :vw_{alias}_type AND '
                 f'{alias}.arch_module = :vw_{alias}_module')
        if alias == 's':
            return exact
        # kind and owner are constrained by the shared hop predicates.
        return (f'({alias}.target_id IS NULL OR ({exact} AND '
                f'{alias}.src IS NULL AND {alias}.dst IS NULL AND '
                f'{alias}.undirected IS FALSE))')

    safe = ' AND '.join(valid(alias) for alias in 'sab')
    # The source anchor is identical across the statement. Preserve its
    # actual properties once, including when either left join is empty.
    return (
        'WITH vw_paths AS MATERIALIZED ('
        'SELECT CASE WHEN coalesce(a.ord,1)=1 AND coalesce(b.ord,1)=1 THEN s.props END,'
        'a.target_id,a.edge_id,'
        f'CASE WHEN {safe} THEN a.ord ELSE -1 END AS ao,'
        'a.arity,a.target_props,a.fingerprint,a.version,a.first_visit,'
        'b.target_id,b.edge_id,b.ord AS bo,b.arity,b.target_props,b.fingerprint,b.version '
        'FROM anchors s '
        f'LEFT JOIN LATERAL ({first}) a ON TRUE '
        f'LEFT JOIN LATERAL ({second} AND a.first_visit) b ON TRUE '
        'WHERE s.id=CAST(:origin AS uuid) '
        'ORDER BY a.ord,b.ord LIMIT :row_limit) '
        'SELECT * FROM vw_paths ORDER BY ao,bo'
    )


def bind(rules, bindings, bound):
    """Use exactly the actor and origin that will be sent to PostgreSQL."""
    types = (rules[0]['source_type'], rules[0]['hops'][0][1], rules[1]['hops'][0][1])
    layout = tuple((t, bindings[t]['module']) for t in types)
    values = bound.copy()
    for alias, (name, module) in zip('sab', layout):
        if not name or not module:
            raise ValueError('Incomplete narrow layout')
        values[f'vw_{alias}_type'] = name
        values[f'vw_{alias}_module'] = module
    return values, (str(bound['origin']), str(bound['actor_uuid']), *layout)


def reconstruct(rows, limit, context):
    """Expand only checked metadata, keeping the original duplicate/limit checks."""
    if type(limit) is not int or limit < 1 or not rows or len(rows) > limit:
        raise ValueError('Missing or oversized narrow result')
    origin, owner, root, middle, leaf = context

    def expand(fields, spec):
        target, edge, ordinal, arity, props, fp, version = fields
        if target is None:
            if any(v is not None for v in fields):
                raise ValueError('Partial null hop')
            return (None,) * 14
        return (target, edge, *spec, ordinal, arity, props, 'NodeAnchor', fp,
                owner, None, None, False, version)

    expanded = []
    for row in rows:
        if len(row) != 16 or row[3] == -1 or row[3] == '-1':
            raise ValueError('Unproven narrow pair metadata')
        if not expanded:
            if row[0] is None:
                raise ValueError('Missing source properties')
            source = (origin, *root, row[0])
        elif row[0] is not None:
            raise ValueError('Duplicate source properties')
        expanded.append((*source, *expand(row[1:8], middle), row[8],
                         *expand(row[9:], leaf)))
    return restore_flat(expanded, limit)
