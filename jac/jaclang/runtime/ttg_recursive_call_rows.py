"""Pure validation of complete graph rows for certified recursive helpers.

This module does not compile SQL, execute helpers, decide native guards, or
publish cache entries. A caller supplies the already-bound helper certificate,
12-column result rows, exact runtime node bindings, and the branch inputs.
Recursive origins may be shared or cyclic: fetch origins are deduplicated by
UUID, while ordered rule-edge occurrences remain in the returned groups.
"""
from __future__ import annotations

import json
from operator import eq, ge, gt, le, lt, ne
from uuid import UUID


_SCALARS = {'str': str, 'int': int, 'bool': bool}
_OPS = {'==': eq, 'eq': eq, '!=': ne, 'ne': ne,
        '<': lt, 'lt': lt, '<=': le, 'le': le,
        '>': gt, 'gt': gt, '>=': ge, 'ge': ge,
        'is': lambda a, b: a is b,
        'is_not': lambda a, b: a is not b,
        'is not': lambda a, b: a is not b}


def _props(raw, binding):
    value = json.loads(raw) if type(raw) is str else raw
    if type(value) is not dict or type(value.get('archetype')) is not dict:
        raise ValueError('Recursive-call row properties malformed')
    props = value['archetype']
    fields = binding.get('fields', {})
    if type(fields) is not dict:
        raise ValueError('Recursive-call binding fields malformed')
    for name, kind in fields.items():
        if type(name) is not str or type(kind) is not str:
            raise ValueError('Recursive-call binding field declaration malformed')
        normalized_kind = kind.replace(' ', '')
        nullable = kind.endswith('?') or normalized_kind.endswith('|None')
        if nullable and normalized_kind.endswith('|None'):
            base_kind = normalized_kind[:-5]
        else:
            base_kind = kind[:-1] if nullable else kind
        typ = _SCALARS.get(base_kind)
        if (typ is None or name not in props
                or (props[name] is None and not nullable)
                or (props[name] is not None and type(props[name]) is not typ)):
            raise ValueError('Recursive-call property type mismatch: ' + str(name))
    return props


def _operand(spec, inputs, primitive):
    if type(spec) not in (list, tuple) or len(spec) != 2:
        raise ValueError('Recursive-call predicate operand malformed')
    source, value = spec
    if source == 'input':
        if type(value) is not str or value not in inputs:
            raise ValueError('Recursive-call predicate input missing')
        result = inputs[value]
    elif source == 'constant':
        result = value
    else:
        raise ValueError('Unknown recursive-call predicate operand')
    typ = _SCALARS.get(primitive) if type(primitive) is str else None
    if typ is None:
        raise ValueError('Unsupported recursive-call predicate type')
    # `None` is admitted only for explicit null identity predicates.
    if result is not None and type(result) is not typ:
        raise ValueError('Recursive-call predicate value type mismatch')
    return result


def _predicates_hold(props, predicates, inputs):
    for term in predicates:
        if type(term) not in (list, tuple) or len(term) != 4:
            raise ValueError('Recursive-call predicate shape')
        field, op, spec, primitive = term
        if type(field) is not str or field not in props or op not in _OPS:
            raise ValueError('Recursive-call predicate field/operator')
        actual = props[field]
        expected = _operand(spec, inputs, primitive)
        typ = _SCALARS.get(primitive)
        if actual is not None and (typ is None or type(actual) is not typ):
            raise ValueError('Recursive-call predicate field type mismatch')
        if actual is None and op not in ('is', 'is_not', 'is not'):
            raise ValueError('Null predicate requires identity comparison')
        try:
            if not _OPS[op](actual, expected):
                return False
        except (TypeError, ValueError) as exc:
            raise ValueError('Invalid recursive-call predicate comparison') from exc
    return True


def _parse_rules(cert, bindings):
    raw_rules = cert.get('rules')
    if type(raw_rules) is not list or not raw_rules:
        raise ValueError('Recursive-call certificate has no rules')
    rules = {}
    by_source = {}
    for rule in raw_rules:
        if type(rule) is not dict:
            raise ValueError('Malformed recursive-call rule')
        rid = rule.get('rule_id')
        source_type = rule.get('source_type')
        hops = rule.get('hops')
        if type(rid) is not int or rid < 0 or rid in rules:
            raise ValueError('Duplicate/invalid recursive-call rule ID')
        if type(source_type) is not str or source_type not in bindings:
            raise ValueError('Recursive-call source type is unbound')
        if type(hops) is not list or len(hops) != 1 or type(hops[0]) not in (list, tuple) or len(hops[0]) != 3:
            raise ValueError('Recursive-call rule requires one typed hop')
        edge_type, target_type, direction = hops[0]
        if (type(edge_type) is not str or not edge_type or type(target_type) is not str
                or target_type not in bindings or type(direction) is not int or direction not in (1, 2, 3)):
            raise ValueError('Recursive-call hop binding invalid')
        origin_rule = rule.get('origin_rule')
        if origin_rule is not None and (type(origin_rule) is not int or origin_rule < 0):
            raise ValueError('Recursive-call origin rule invalid')
        conditional = rule.get('conditional_transition', False)
        if type(conditional) is not bool:
            raise ValueError('Recursive-call conditional flag invalid')
        predicates = rule.get('predicates', [])
        transition_predicates = rule.get('transition_predicates', [])
        if type(predicates) is not list or type(transition_predicates) is not list:
            raise ValueError('Recursive-call predicates must be lists')
        for term in predicates + transition_predicates:
            if type(term) not in (list, tuple) or len(term) != 4:
                raise ValueError('Recursive-call predicate must be [field,op,value,type]')
            if (type(term[2]) not in (list, tuple) or len(term[2]) != 2
                    or term[2][0] not in ('input', 'constant')):
                raise ValueError('Recursive-call predicate value spec')
            if type(term[0]) is not str or type(term[1]) is not str or term[1] not in _OPS:
                raise ValueError('Recursive-call predicate field/operator')
            if type(term[3]) is not str or term[3] not in _SCALARS:
                raise ValueError('Recursive-call predicate primitive type')
        source_binding = bindings[source_type]
        target_binding = bindings[target_type]
        if rule.get('source_module', source_binding.get('module')) != source_binding.get('module'):
            raise ValueError('Recursive-call source module differs from binding')
        if rule.get('target_module', target_binding.get('module')) != target_binding.get('module'):
            raise ValueError('Recursive-call target module differs from binding')
        if 'min_arity' in rule and (type(rule['min_arity']) is not int or rule['min_arity'] < 0):
            raise ValueError('Recursive-call minimum arity invalid')
        if 'max_arity' in rule and (type(rule['max_arity']) is not int or rule['max_arity'] < 0):
            raise ValueError('Recursive-call maximum arity invalid')
        rules[rid] = rule
        by_source.setdefault(source_type, []).append(rid)
    for rule in rules.values():
        parent = rule.get('origin_rule')
        if parent is not None and parent not in rules:
            raise ValueError('Recursive-call rule references unknown origin_rule')
    successor = cert.get('successor_rule')
    if successor is not None and (type(successor) is not int or successor not in rules):
        raise ValueError('Unknown recursive-call successor_rule')
    successor_field = cert.get('successor_bool_field')
    if successor_field is not None and (type(successor_field) is not str or not successor_field):
        raise ValueError('Invalid recursive-call successor boolean field')
    return rules, by_source


def _row_uuid(value, label):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('Invalid recursive-call ' + label + ' UUID') from exc


def validate_recursive_rows(cert, rows, bindings, origin, inputs, max_rows, adaptive):
    """Validate a complete recursive-helper row set without publishing it.

    Rows use the effect-graph 12-column layout::

        origin, target, edge, target_type, target_module, ord, arity,
        source_props, target_props, source_type, source_module, rule_id

    ``origin_rule`` scopes non-entry rules to an emitted predecessor rule.
    Nonconditional rules are complete for each emitted source origin; a
    conditional-transition rule is optional only in Adaptive and is never
    interpreted as empty when absent. Explicit empty markers are accepted only
    for required rules. A target becomes an origin only through an emitted,
    valid transition. Boolean successor guards are checked from recorded target
    properties; true successors may still be pruned, false successors may not
    appear as origins. Cycles and repeated edge occurrences are retained.
    """
    if type(cert) is not dict or type(bindings) is not dict or type(inputs) is not dict:
        raise ValueError('Recursive-call decoder inputs malformed')
    if type(adaptive) is not bool or type(max_rows) is not int or max_rows < 1:
        raise ValueError('Recursive-call row bound/mode invalid')
    if type(rows) not in (list, tuple) or not rows or len(rows) > max_rows:
        raise ValueError('Recursive-call row budget/origin missing')
    origin = _row_uuid(origin, 'root')
    rules, by_source = _parse_rules(cert, bindings)

    groups = {}
    group_counts, group_arities, group_empty = {}, {}, set()
    node_identity = {}
    source_types = {}
    # Keep all semantic candidate pairs until branch completeness/reachability
    # has been established. Returned groups apply the certified query filters.
    candidate_edges = []

    def record_identity(table, uid, name, module, props, label):
        identity = (name, module, props)
        previous = table.get(uid)
        if previous is not None and previous != identity:
            raise ValueError('Conflicting recursive-call ' + label + ' identity')
        table[uid] = identity

    for row in rows:
        if type(row) not in (list, tuple) or len(row) != 12 or type(row[11]) is not int:
            raise ValueError('Recursive-call row shape')
        uid, rid, source_type, source_module = _row_uuid(row[0], 'origin'), row[11], row[9], row[10]
        if rid not in rules:
            raise ValueError('Foreign recursive-call rule ID')
        rule = rules[rid]
        if source_type != rule['source_type'] or source_type not in bindings:
            raise ValueError('Recursive-call source dispatch mismatch')
        binding = bindings[source_type]
        if type(source_module) is not str or source_module != binding.get('module'):
            raise ValueError('Recursive-call source module mismatch')
        source_props = _props(row[7], binding)
        record_identity(node_identity, uid, source_type, source_module, source_props, 'node')
        source_types[uid] = source_type
        group_key = (uid, rid)
        groups.setdefault(group_key, [])
        if row[1] is None:
            if group_key in group_counts or group_key in group_empty:
                raise ValueError('Duplicate/mixed recursive-call empty marker')
            if any(value is not None for value in row[2:7]) or row[8] is not None:
                raise ValueError('Malformed recursive-call empty marker')
            if rule.get('conditional_transition', False) and not adaptive:
                raise ValueError('Conditional recursive transition cannot be an empty result')
            if not _predicates_hold(source_props, rule.get('transition_predicates', []), inputs):
                raise ValueError('Empty transition row fails certified predicate')
            group_empty.add(group_key)
            group_counts[group_key] = 0
            group_arities[group_key] = 0
            continue
        if group_key in group_empty:
            raise ValueError('Rows follow recursive-call empty marker')
        target = _row_uuid(row[1], 'target')
        edge = _row_uuid(row[2], 'edge')
        edge_type, target_type, _ = rule['hops'][0]
        del edge_type  # Edge type is certificate-bound; row carries its UUID only.
        if row[3] != target_type or type(row[4]) is not str:
            raise ValueError('Recursive-call target dispatch mismatch')
        target_binding = bindings[target_type]
        if row[4] != target_binding.get('module'):
            raise ValueError('Recursive-call target module mismatch')
        target_props = _props(row[8], target_binding)
        record_identity(node_identity, target, row[3], row[4], target_props, 'node')
        ordinal, arity = row[5], row[6]
        if type(ordinal) is not int or type(arity) is not int or arity < 1:
            raise ValueError('Recursive-call ordinal/cardinality type')
        count = group_counts.get(group_key, 0) + 1
        if ordinal != count or group_arities.get(group_key, arity) != arity:
            raise ValueError('Recursive-call row order/cardinality')
        if 'min_arity' in rule and arity < rule['min_arity']:
            raise ValueError('Recursive-call branch below certified minimum arity')
        if 'max_arity' in rule and arity > rule['max_arity']:
            raise ValueError('Recursive-call branch exceeds certified maximum arity')
        group_counts[group_key] = count
        group_arities[group_key] = arity
        if not _predicates_hold(target_props, rule.get('predicates', []), inputs):
            raise ValueError('Emitted recursive-call target fails certified query predicate')
        if not _predicates_hold(source_props, rule.get('transition_predicates', []), inputs):
            raise ValueError('Emitted recursive-call row fails transition predicate')
        candidate_edges.append((uid, rid, target, edge, target_type, row[4], target_props))
        groups[group_key].append((target, edge, target_type, row[4]))

    if any(group_counts[key] != group_arities[key] for key in group_counts if key not in group_empty):
        raise ValueError('Truncated recursive-call rule result')
    if origin not in source_types:
        raise ValueError('Recursive-call entry origin missing')
    if cert.get('source_type') is not None and source_types[origin] != cert['source_type']:
        raise ValueError('Recursive-call entry type mismatch')

    # Each non-entry origin must be justified by a complete emitted rule path.
    eligible_incoming = {uid: set() for uid in source_types}
    required_origins = set()
    successor_rule = cert.get('successor_rule')
    successor_field = cert.get('successor_bool_field')
    for source, rid, target, edge, target_type, target_module, props in candidate_edges:
        # A target with mandatory rules scoped to this exact parent rule must
        # have its own complete source rows even when no such origin appeared.
        candidate_rules = [rules[next_id] for next_id in by_source.get(target_type, ())
                           if rules[next_id].get('origin_rule') == rid]
        is_successor = rid == successor_rule
        # Base never follows the certificate's optional successor relation,
        # even when the node also exposes a boolean successor field.
        if is_successor and not adaptive:
            continue
        if is_successor and successor_field is not None:
            value = props.get(successor_field)
            if type(value) is not bool:
                raise ValueError('Recursive-call successor guard is not boolean')
            if not value:
                continue
        eligible_incoming.setdefault(target, set()).add(rid)
        if any(not r.get('conditional_transition', False) for r in candidate_rules):
            required_origins.add(target)

    for uid, source_type in source_types.items():
        if uid != origin and not eligible_incoming.get(uid):
            raise ValueError('Foreign, unreachable, or pruned recursive-call origin')
        actual_rules = {rid for (source, rid) in groups if source == uid}
        incoming_rules = eligible_incoming.get(uid, set())
        applicable = {rid for rid in by_source.get(source_type, ())
                      if rules[rid].get('origin_rule') is None
                      or rules[rid].get('origin_rule') in incoming_rules}
        required = {rid for rid in applicable
                    if not rules[rid].get('conditional_transition', False)}
        optional = {rid for rid in applicable
                    if rules[rid].get('conditional_transition', False) and adaptive}
        if not required:
            raise ValueError('Present recursive-call origin has no required rule proof')
        if not required <= actual_rules:
            raise ValueError('Missing complete recursive-call rule branch')
        if not actual_rules <= required | optional:
            raise ValueError('Unexpected or disabled recursive-call rule branch')
        for rid in actual_rules & optional:
            key = (uid, rid)
            rule = rules[rid]
            if not _predicates_hold(node_identity[uid][2],
                                    rule.get('transition_predicates', []), inputs):
                raise ValueError('Conditional recursive transition guard is false')

    if not required_origins <= set(source_types):
        raise ValueError('Missing required recursive-call origin dependency')
    # Incoming edges alone are insufficient: a disconnected cycle can make
    # every origin appear locally justified. Require root reachability.
    adjacency = {}
    for source, rid, target, _edge, _target_type, _module, props in candidate_edges:
        if target not in source_types:
            continue
        if rid == successor_rule and not adaptive:
            continue
        if rid == successor_rule and successor_field is not None:
            successor_value = props.get(successor_field)
            if type(successor_value) is not bool:
                raise ValueError('Recursive-call successor guard is not boolean')
            if not successor_value:
                continue
        adjacency.setdefault(source, set()).add(target)
    reached, pending = {origin}, [origin]
    while pending:
        source = pending.pop()
        for target in adjacency.get(source, ()):
            if target not in reached:
                reached.add(target)
                pending.append(target)
    if reached != set(source_types):
        raise ValueError('Disconnected recursive-call origin cycle')
    # Stable deterministic dict order follows query row encounter; tuples
    # preserve each rule's SQL ordinality and duplicate target occurrences.
    return {key: tuple(value) for key, value in groups.items()}, source_types
