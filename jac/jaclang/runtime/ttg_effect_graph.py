"""One ID statement for a certified, effect-independent ability graph.

Only graph reads run here. Output statements remain in the native walker. The
recursive UNION deduplicates fetch origins, never native visits or reports.
Unknown dispatch, incomplete branches and cycles decline the whole publication.
"""
import json
from uuid import UUID


def bind_graph(cert, graph, wlk, mem, scope, roots):
    """Owner-only effect, dispatch, ACL and type proof; no application calls."""
    from jaclang.runtime.ttg_continuation import continuation_type
    from jaclang.runtime.ttg_dependencies import _trace_entry_handlers, _trace_node_effects, TraceEffects
    from jaclang.runtime.ttg_output_tree import validate_graph_effects
    from jaclang.runtime.ttg_access_plan import _background_safe_node_type
    from jaclang.runtime.ttg_frontier import template_type_matches
    from jaclang.data.ttg_acl import standard_node_access
    types = {}
    for handler in cert['handlers']:
        name = handler['source_type']
        typ = continuation_type(wlk, name)
        if typ is None or not _background_safe_node_type(typ) or not standard_node_access(typ):
            raise ValueError('Effect graph custom node access/storage')
        effects = TraceEffects()
        entries = _trace_entry_handlers(graph, typ, effects)
        _trace_node_effects(graph, typ, effects)
        # Node exits can write query-dependent state too.
        if effects.unknown or entries != [handler['ability']] or getattr(typ, '_jac_exit_funcs_', ()):
            raise ValueError('Effect graph dispatch differs')
        types[name] = typ
    # Access-only targets are payload objects, not traversal activations.
    # Validate storage/ACL without requiring (or invoking) an entry ability.
    for name in cert.get('access_types', {}):
        if name in types:
            continue
        typ = continuation_type(wlk, name)
        if typ is None or not _background_safe_node_type(typ) or not standard_node_access(typ):
            raise ValueError('Leaf access custom node access/storage')
        types[name] = typ
    if sorted(cb.name for cb in type(wlk)._jac_exit_funcs_) != sorted(cert['exit_abilities']):
        raise ValueError('Effect graph exit dispatch differs')
    fields = validate_graph_effects(cert, wlk, types, mem, scope, roots)
    shapes = {}
    for rule in cert['rules']:
        et, nt, direction = rule['hops'][0]
        if any(fields[nt].get(f) != 'bool' or op != '==' or type(v) is not bool
               for f, op, v in rule['predicates']):
            raise ValueError('Effect graph predicate storage differs')
        edge = continuation_type(wlk, et) if et else None
        if et and not template_type_matches(edge, et):
            raise ValueError('Effect graph edge binding differs')
        shapes[rule['rule_id']] = ((edge, types[nt], direction, tuple(tuple(p) for p in rule['predicates'])),)
    bindings = {name:dict(module=typ.__module__, fields=fields[name]) for name,typ in types.items()}
    return bindings, shapes, types


def compile_graph_sql(cert, gated):
    import jaclang.sql as q
    from jaclang.runtime.ttg_sql import _BuildColumns, _select, _all, _either, _cmp
    from jaclang.runtime.ttg_fusion_sql import _native_anchors, _fusion_match, _visibility
    cols = _BuildColumns()
    actor = dict(uuid=q.slot('actor_uuid', q.uuid_type()), text=q.slot('actor_text', q.text_type())) if gated else None
    handlers = {h['source_type']: i for i, h in enumerate(cert['handlers'])}

    def union(parts):
        result = parts[0]
        for part in parts[1:]:
            result = q.union_all(result, part)
        return result

    def dispatch(source, name):
        return _all([_cmp(cols.col(source, 'arch_type'), q.text(name)),
                     _cmp(cols.col(source, 'arch_module'), q.slot('module_' + str(handlers[name]), q.text_type()))])

    def path(origin, rule, filtered):
        edge, node = _native_anchors(), _native_anchors()
        et, nt, direction = rule['hops'][0]
        forward = _cmp(cols.col(edge, 'src'), origin)
        backward = _cmp(cols.col(edge, 'dst'), origin)
        direction_test = _either([forward, backward]) if direction == 3 else _either([
            backward if direction == 1 else forward,
            _all([cols.col(edge, 'undirected'), forward if direction == 1 else backward])])
        edge_test = _all([_cmp(cols.col(edge, 'kind'), q.text('EdgeAnchor')), direction_test,
                          _fusion_match(cols, cols.col(edge, 'arch_type'), et, True)])
        endpoint = q.case_nullable([(forward, cols.col(edge, 'dst'))], cols.col(edge, 'src'))
        terms = [_cmp(cols.col(node, 'id'), endpoint),
                 _cmp(cols.col(node, 'kind'), q.text('NodeAnchor')),
                 _fusion_match(cols, cols.col(node, 'arch_type'), nt, True), _visibility(cols, node, actor)]
        if filtered:
            terms.append(dispatch(node, nt))
            props = q.json_get(cols.col(node, 'props'), q.text('archetype'))
            for field, op, value in rule['predicates']:
                terms.extend([_cmp(q.json_kind(q.json_get(props, q.text(field))), q.text('boolean')),
                              _cmp(q.json_text(props, q.text(field)), q.text('true' if value else 'false'))])
        order = [q.asc(cols.col(edge, 'seq')), q.asc(cols.col(edge, 'id'))]
        return _select(edge, [('target_id', cols.col(node, 'id')), ('edge_id', cols.col(edge, 'id')),
                             ('arch_type', cols.col(node, 'arch_type')), ('arch_module', cols.col(node, 'arch_module')),
                             ('ord', q.row_number(order_by=order)), ('arity', q.over(q.count())),
                             ('target_props', cols.col(node, 'props'))],
                       joins=[q.inner_join(node, _all(terms))], predicate=edge_test)

    walk = q.cte_ref([q.field('origin_id', q.uuid_type())])
    seed = _select(None, [('origin_id', q.slot('origin', q.uuid_type()))])
    source = _native_anchors()
    steps = []
    for rule in cert['rules']:
        if rule.get('traversal') is False:
            continue
        matches = path(cols.col(walk, 'origin_id'), rule, True).as_source(lateral=True)
        steps.append(_select(matches, [('target_id', cols.col(matches, 'target_id'))],
                             predicate=dispatch(source, rule['source_type'])))
    candidates = union(steps).as_source(lateral=True)
    step = _select(walk, [('origin_id', cols.col(candidates, 'target_id'))], joins=[
        q.inner_join(source, _cmp(cols.col(source, 'id'), cols.col(walk, 'origin_id'))),
        q.inner_join(candidates, q.boolean(True))])
    q.define_cte(walk, q.union(seed, step), recursive=True)

    source = _native_anchors()
    branches = []
    for rule in cert['rules']:
        matches = q.optional_source(path(cols.col(walk, 'origin_id'), rule, False).as_source(lateral=True))
        one = _select(None, [('rule_id', q.int64(rule['rule_id']))]).as_source()
        branches.append(_select(one, [('rule_id', cols.col(one, 'rule_id'))] + cols.pick(matches,
            ['target_id', 'edge_id', 'arch_type', 'arch_module', 'ord', 'arity', 'target_props']),
            joins=[q.left_join(matches, q.boolean(True))], predicate=dispatch(source, rule['source_type'])))
    # Terminal handlers must also carry a source/property proof. A terminal
    # marker is NOT a native empty-query result and is never cached as one.
    for handler in cert['handlers']:
        if any(r['source_type'] == handler['source_type'] for r in cert['rules']):
            continue
        branches.append(_select(None, [('rule_id', q.int64(-1)),
            ('target_id', q.null(q.uuid_type())), ('edge_id', q.null(q.uuid_type())),
            ('arch_type', q.null(q.text_type())), ('arch_module', q.null(q.text_type())),
            ('ord', q.null(q.int64_type())), ('arity', q.null(q.int64_type())),
            ('target_props', q.null(q.json_type()))], predicate=dispatch(source, handler['source_type'])))
    paths = union(branches).as_source(lateral=True)
    body = _select(walk, [('origin_id', cols.col(walk, 'origin_id'))] + cols.pick(paths,
        ['target_id', 'edge_id', 'arch_type', 'arch_module', 'ord', 'arity']) +
        [('source_props', cols.col(source, 'props')), ('target_props', cols.col(paths, 'target_props')),
         ('source_type', cols.col(source, 'arch_type')), ('source_module', cols.col(source, 'arch_module')),
         ('rule_id', cols.col(paths, 'rule_id'))], joins=[
             q.inner_join(source, _cmp(cols.col(source, 'id'), cols.col(walk, 'origin_id'))),
             q.inner_join(paths, q.boolean(True))])
    return q.compile_sql(q.ordered(body, [q.asc(q.output(q.field('origin_id', q.uuid_type()))),
        q.asc(q.output(q.field('rule_id', q.int64_type()))),
        q.asc(q.output(q.field('ord', q.nullable(q.int64_type()))))], limit=q.slot('row_limit', q.int64_type())))


def compile_graph_templates(certificate):
    from jaclang.runtime.ttg_templates import sql_descriptor
    from jaclang.runtime.graph_query import GraphQuery, QHop, QPred
    from jaclang.data.sqlcompile import compile_query
    cert = dict(certificate, templates={}, native_rules={})
    for gated in (False, True):
        mode = 'gated' if gated else 'open'
        cert['templates'][mode] = sql_descriptor(compile_graph_sql(cert, gated))
        native = cert['native_rules'][mode] = {}
        for rule in cert['rules']:
            et, nt, direction = rule['hops'][0]
            query = GraphQuery([], hops=[QHop(dir=direction, edge=type(et, (object,), {}) if et else None,
                nd=type(nt, (object,), {}), preds=[QPred(field=f, op=o, value=v) for f, o, v in rule['predicates']])])
            if rule.get('traversal') is not False:
                query = query.visit()
            descriptors = native[str(rule['rule_id'])] = {}
            for typed in (False, True):
                compiled = compile_query(query, 1, acl_root=str(UUID(int=1)) if gated else None, include_type=typed)
                params = dict(compiled.params); params.pop('origin')
                slots = [['origin', 'text[]', False]]
                for name in list(params):
                    if name.endswith('amu') or name.endswith('amt'):
                        params.pop(name); slots.append([name, 'text', False])
                descriptors['typed' if typed else 'pairs'] = dict(sql=compiled.sql, params=params,
                    slots=slots, nonnegative_slots=[])
    return cert


def validate_graph_rows(cert, rows, bindings, origin, max_rows):
    """Return complete (origin, rule) native paths and exact source types."""
    if not rows or len(rows) > max_rows:
        raise ValueError('Effect graph row budget/origin missing')
    rules = {r['rule_id']: r for r in cert['rules']}
    expected_rules = {h['source_type']: {r['rule_id'] for r in cert['rules'] if r['source_type'] == h['source_type']} or {-1}
                      for h in cert['handlers']}
    scalar = {'int': int, 'str': str, 'bool': bool}

    def properties(raw, name, module):
        if name not in bindings or module != bindings[name]['module']:
            raise ValueError('Effect graph dispatch mismatch')
        data = json.loads(raw) if type(raw) is str else raw
        props = data['archetype']
        if type(props) is not dict or any(type(props.get(f)) is not scalar[t] for f, t in bindings[name]['fields'].items()):
            raise ValueError('Effect graph ordinary field mismatch')
        return props

    groups, counts, seen, types, identities = {}, {}, {}, {}, {}

    def identity(uid, name, module, props):
        current = (name, module, props)
        if uid in identities and identities[uid] != current:
            raise ValueError('Conflicting effect graph identity/properties')
        identities[uid] = current
    for row in rows:
        if len(row) != 12 or type(row[11]) is not int:
            raise ValueError('Effect graph row shape')
        uid, rid, name = UUID(str(row[0])), row[11], row[9]
        source_props = properties(row[7], name, row[10])
        identity(uid, name, row[10], source_props)
        if uid == origin and name != cert['source_type']:
            raise ValueError('Effect graph entry dispatch mismatch')
        if uid in types and types[uid] != name:
            raise ValueError('Conflicting source type')
        types[uid] = name
        if rid not in expected_rules[name]:
            raise ValueError('Foreign effect graph branch')
        key = (uid, rid); group = groups.setdefault(key, [])
        if row[1] is None:
            if key in counts or any(v is not None for v in row[2:7]) or row[8] is not None:
                raise ValueError('Invalid empty effect branch')
            counts[key] = seen[key] = 0
            continue
        if rid == -1:
            raise ValueError('Terminal handler has path rows')
        rule = rules[rid]
        if row[3] != rule['hops'][0][1]:
            raise ValueError('Effect graph target dispatch differs')
        props = properties(row[8], row[3], row[4])
        n = seen.get(key, 0) + 1
        if type(row[5]) is not int or type(row[6]) is not int or row[5] != n or row[6] <= 0 or counts.get(key, row[6]) != row[6]:
            raise ValueError('Effect graph order/cardinality')
        counts[key], seen[key] = row[6], n
        # UUID validation applies to rejected candidates too.
        target, edge = UUID(str(row[1])), UUID(str(row[2]))
        identity(target, row[3], row[4], props)
        if all(type(props.get(f)) is bool and props[f] is v for f, o, v in rule['predicates']):
            group.append((target, edge, row[3], row[4]))
    if any(counts[k] != seen[k] for k in groups):
        raise ValueError('Truncated effect graph branch')
    for uid, name in types.items():
        if {rid for u, rid in groups if u == uid} != expected_rules[name]:
            raise ValueError('Missing effect graph branch')
    edges = {uid: [] for uid in types}
    for (uid, rid), pairs in groups.items():
        if rid >= 0 and rules[rid].get('traversal') is not False:
            edges[uid].extend(p[0] for p in pairs)
    if set(types) != {origin} | {v for vs in edges.values() for v in vs}:
        raise ValueError('Missing or foreign effect graph origin')
    grey, black, stack = set(), set(), [(origin, False)]
    while stack:
        uid, leaving = stack.pop()
        if leaving:
            grey.remove(uid); black.add(uid); continue
        if uid in grey:
            raise ValueError('Effect graph cycle')
        if uid in black:
            continue
        grey.add(uid); stack.append((uid, True))
        stack.extend((target, False) for target in reversed(edges[uid]))
    if black != set(types):
        raise ValueError('Disconnected effect graph')
    return groups, types
