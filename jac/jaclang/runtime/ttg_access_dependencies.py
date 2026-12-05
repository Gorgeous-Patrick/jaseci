"""Closed acyclic Access dataflow, including constant-index visit selection.

This is a separate certificate from the recursive effect graph. Each handler
executes at most once. Native statements are never moved or removed: only their
read dependencies are translated. Unsupported control/effects decline wholesale.
"""
import ast
import copy
import json
from uuid import UUID


def compile_dependency_certificate(arch, diagnostics=None):
    from jaclang.compiler.frontend import unitree as u
    from jaclang.runtime.ttg_output_tree import _text

    def body(a):
        return a.body.body if isinstance(a.body, u.ImplDef) else a.body

    def fields(a):
        return {v.name.value: _text(v.type_tag).strip().lstrip(':').strip()
                for v in a.get_has_vars()}

    try:
        module = arch
        while module.parent is not None:
            module = module.parent
        declarations = {a.name.value: a for a in module.get_all_sub_nodes(u.Archetype)}
        declared = {name: fields(a) for name, a in declarations.items()}
        declared.setdefault('Root', {})
        self_types = fields(arch)
        self_values = {name: ['input', name] for name in self_types}
        inputs, required, writes = {}, {}, set()
        methods = list(arch.get_methods())
        entries, exits = {}, []
        for a in methods:
            if not isinstance(a.signature, u.EventSignature):
                continue
            names = a.event_trigger_type_names() or []
            if not names and isinstance(a.signature.arch_tag_info, u.Name):
                names = [a.signature.arch_tag_info.value]
            if len(names) != 1:
                raise ValueError('Ambiguous dependency dispatch')
            if a.signature.event.value == 'entry':
                if names[0] in entries:
                    raise ValueError('Multiple dependency handlers')
                entries[names[0]] = a
            else:
                exits.append((names[0], a))
        if 'Root' not in entries:
            return None
        stages, rules, visited = [], [], set()

        def field(stage, name):
            kind = stages[stage]['source_type']
            typ = declared.get(kind, {}).get(name)
            if typ not in ('int', 'str', 'bool'):
                raise ValueError('Nonprimitive dependency field')
            required.setdefault(kind, {})[name] = typ
            return ['field', stage, name]

        def scalar_type(value):
            if value[0] == 'constant':
                return type(value[1]).__name__
            if value[0] == 'input':
                typ = self_types[value[1]]
                if typ not in ('int', 'str', 'bool'):
                    raise ValueError('Nonprimitive dependency input')
                inputs[value[1]] = typ
                return typ
            if value[0] == 'field':
                return required[stages[value[1]]['source_type']][value[2]]
            if value[0] in ('dict', 'list', 'none'):
                return value[0] if value[0] != 'none' else 'None'
            raise ValueError('Not a scalar dependency')

        def expression(n, env, stage):
            if isinstance(n, ast.Constant) and type(n.value) in (int, str, bool):
                return ['constant', n.value]
            if isinstance(n, ast.Constant) and n.value is None:
                return ['none']
            if isinstance(n, ast.Name) and n.id in env:
                return copy.deepcopy(env[n.id])
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
                if n.value.id == 'self':
                    value = copy.deepcopy(self_values[n.attr]); scalar_type(value)
                    return value
                if n.value.id == 'here':
                    return field(stage, n.attr)
                owner = env.get(n.value.id)
                if owner and owner[0] == 'loop_node':
                    typ = declared.get(owner[1], {}).get(n.attr)
                    if typ not in ('int', 'str', 'bool'):
                        raise ValueError('Unproved side-read field')
                    required.setdefault(owner[1], {})[n.attr] = typ
                    return ['constant', {'int': 0, 'str': '', 'bool': False}[typ]]
            if isinstance(n, ast.Dict):
                if any(not isinstance(k, ast.Constant) or type(k.value) is not str for k in n.keys):
                    raise ValueError('Nonliteral output keys')
                for v in n.values:
                    scalar_type(expression(v, env, stage))
                return ['dict']
            raise ValueError('Unproved Access dependency expression')

        def condition(n, env, stage):
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
                n = n.operand
            scalar_type(expression(n, env, stage))

        def expr(node, env, stage):
            return expression(ast.parse(_text(node), mode='eval').body, env, stage)

        def local_name(name):
            if name in ('self', 'here', 'root', 'ValueError'):
                raise ValueError('Reserved dependency binding is shadowed')
            return name

        def query(node, env, stage, guards):
            if node.edges_only or node.is_async:
                raise ValueError('Unsupported dependency query')
            chain = node.chain
            explicit = bool(chain and not isinstance(chain[0], (u.EdgeOpRef, u.FilterCompr)))
            origin = _text(chain[0]).strip() if explicit else 'here'
            if origin not in ('here', 'root'):
                raise ValueError('Unsupported dependency origin')
            hop, preds = None, []
            for item in chain[1:] if explicit else chain:
                if isinstance(item, u.EdgeOpRef):
                    if hop is not None:
                        raise ValueError('Dependency query must be one hop')
                    fc = item.filter_cond
                    if fc is not None and (fc.compares or fc.f_type is not None and not isinstance(fc.f_type, u.Name)):
                        raise ValueError('Unproved edge predicate/type')
                    hop = [fc.f_type.value if fc is not None and fc.f_type is not None else None, None, int(item.edge_dir.value)]
                elif isinstance(item, u.FilterCompr) and hop is not None:
                    if not isinstance(item.f_type, u.Name):
                        raise ValueError('Explicit dependency target type required')
                    hop[1] = item.f_type.value
                    for pred in item.compares:
                        if not isinstance(pred, u.CompareExpr) or not isinstance(pred.left, u.Name) or len(pred.rights) != 1 or pred.ops[0].value != '==':
                            raise ValueError('Only typed equality dependency predicates')
                        value = expr(pred.rights[0], env, stage)
                        typ = scalar_type(value)
                        target_type = declared.get(hop[1], {}).get(pred.left.value)
                        if target_type != typ or typ not in ('int', 'str', 'bool'):
                            raise ValueError('Dependency predicate type mismatch')
                        required.setdefault(hop[1], {})[pred.left.value] = typ
                        preds.append([pred.left.value, '==', value, typ])
                else:
                    raise ValueError('Unsupported dependency path')
            if hop is None or not hop[1] or hop[2] not in (1, 2, 3):
                raise ValueError('Missing dependency hop')
            rid = len(rules)
            rules.append(dict(rule_id=rid, ability=stages[stage]['ability'], source_type=stages[stage]['source_type'],
                stage=stage, origin_stage=0 if origin == 'root' else stage, hops=[hop], predicates=preds,
                guards=list(guards), line=node.loc.first_line, column=node.loc.col_start))
            required.setdefault(hop[1], {})
            return ['query', rid]

        def output(items, env, stage):
            # Terminal native computation only. No writes to a node/container,
            # calls, traversal, or bindings that can escape into future reads.
            for s in items:
                if isinstance(s, u.Assignment) and len(s.target) == 1 and s.aug_op is None:
                    value = expr(s.value, env, stage)
                    left = ast.parse(_text(s.target[0]), mode='eval').body
                    if isinstance(left, ast.Name):
                        env[local_name(left.id)] = value
                    elif isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name) and left.value.id == 'self':
                        if self_types.get(left.attr) != scalar_type(value):
                            raise ValueError('Output assignment type mismatch')
                        writes.add(left.attr)
                    else:
                        raise ValueError('Nonprivate output write')
                elif isinstance(s, u.IfStmt):
                    condition(ast.parse(_text(s.condition), mode='eval').body, env, stage)
                    output(s.body, dict(env), stage)
                    if s.else_body is not None:
                        output([s.else_body] if isinstance(s.else_body, u.IfStmt) else s.else_body.body, dict(env), stage)
                elif isinstance(s, u.ReportStmt):
                    # Reports can include the freshly allocated output dict.
                    expression_report = _text(s.expr)
                    n = ast.parse(expression_report, mode='eval').body
                    def report_expr(x):
                        if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == 'self' and self_types.get(x.attr) == 'dict':
                            return
                        if isinstance(x, ast.IfExp):
                            condition(x.test, env, stage); report_expr(x.body); report_expr(x.orelse)
                        else:
                            expression(x, env, stage)
                    report_expr(n)
                else:
                    raise ValueError('Unproved terminal output')

        kind, parent = 'Root', None
        while kind is not None:
            if kind in visited or kind not in entries or len(stages) >= 32:
                raise ValueError('Dependency chain is not acyclic single-dispatch')
            visited.add(kind)
            a = entries[kind]; stage = len(stages)
            stages.append(dict(source_type=kind, ability=a.py_resolve_name(), parent=parent))
            required.setdefault(kind, {})
            env, guards, next_kind = {}, [], None
            items = body(a)
            has_visit = any(isinstance(s, u.VisitStmt) for s in items)
            if not has_visit:
                output(items, env, stage)
                kind = None
                continue
            for pos, s in enumerate(items):
                if isinstance(s, u.Assignment) and len(s.target) == 1 and s.aug_op is None:
                    left = ast.parse(_text(s.target[0]), mode='eval').body
                    value = query(s.value, env, stage, guards) if isinstance(s.value, u.EdgeRefTrailer) else expr(s.value, env, stage)
                    if isinstance(left, ast.Name):
                        env[local_name(left.id)] = value
                    elif isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name) and left.value.id == 'self':
                        if self_types.get(left.attr) != scalar_type(value):
                            raise ValueError('Dependency write type mismatch')
                        writes.add(left.attr); self_values[left.attr] = value
                    else:
                        raise ValueError('Graph/aliased write')
                elif isinstance(s, u.IfStmt):
                    n = ast.parse(_text(s.condition), mode='eval').body
                    if not (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) and isinstance(n.operand, ast.Name)
                            and env.get(n.operand.id, [None])[0] == 'query' and s.else_body is None and len(s.body) == 1):
                        raise ValueError('Only empty-result abort guard admitted')
                    # Exception is still raised by the native walker, never here.
                    statement = _text(s.body[0]).strip().rstrip(';')
                    p = ast.parse(statement).body
                    if not (len(p) == 1 and isinstance(p[0], ast.Raise) and p[0].cause is None
                            and isinstance(p[0].exc, ast.Call) and isinstance(p[0].exc.func, ast.Name)
                            and p[0].exc.func.id == 'ValueError' and len(p[0].exc.args) == 1 and not p[0].exc.keywords
                            and isinstance(p[0].exc.args[0], ast.Constant) and type(p[0].exc.args[0].value) is str):
                        raise ValueError('Unproved abort')
                    guards.append(env[n.operand.id][1])
                elif isinstance(s, u.InForStmt):
                    collection = env.get(_text(s.collection).strip())
                    if not collection or collection[0] != 'query' or not isinstance(s.target, u.Name) or s.else_body is not None:
                        raise ValueError('Unproved side-read loop')
                    local = dict(env); local[local_name(s.target.value)] = ['loop_node', rules[collection[1]]['hops'][0][1]]
                    # Local field reads only. No state escaping the loop.
                    for statement in s.body:
                        if not isinstance(statement, u.Assignment) or len(statement.target) != 1 or not isinstance(statement.target[0], u.Name) or statement.aug_op is not None:
                            raise ValueError('Side loop has effects')
                        scalar_type(expr(statement.value, local, stage))
                        local_name(statement.target[0].value)
                        env.pop(statement.target[0].value, None)
                    env.pop(s.target.value, None)
                elif isinstance(s, u.VisitStmt) and pos == len(items) - 1 and s.else_body is None and s.insert_loc is None:
                    n = ast.parse(_text(s.target), mode='eval').body
                    if not (isinstance(n, ast.List) and len(n.elts) == 1 and isinstance(n.elts[0], ast.Subscript)):
                        raise ValueError('Visit requires a constant-index query result')
                    item = n.elts[0]
                    if not (isinstance(item.value, ast.Name) and isinstance(item.slice, ast.Constant)
                            and type(item.slice.value) is int and 0 <= item.slice.value <= 2047):
                        raise ValueError('Unsupported visit index')
                    value = env.get(item.value.id)
                    if not value or value[0] != 'query':
                        raise ValueError('Visit result is not a query')
                    parent = dict(rule=value[1], index=item.slice.value, guards=list(guards))
                    next_kind = rules[value[1]]['hops'][0][1]
                else:
                    raise ValueError('Unproved dependency statement')
            if next_kind is None:
                raise ValueError('Missing indexed visit')
            kind = next_kind
        if visited != set(entries) or not rules:
            raise ValueError('Incomplete dependency dispatch closure')
        for exit_kind, a in exits:
            if exit_kind not in visited:
                raise ValueError('Unproved exit dispatch')
            output(body(a), {}, next(i for i, s in enumerate(stages) if s['source_type'] == exit_kind))
        if any(self_types[n] not in ('int', 'str', 'bool', 'dict') for n in inputs.keys() | writes):
            raise ValueError('Unproved walker field type')
        return dict(version=1, kind='output_tree', traversal='access_dependencies', source_type='Root',
            ability=stages[0]['ability'], handlers=stages, rules=rules, inputs=inputs,
            fields=required, self_types={n:self_types[n] for n in inputs.keys() | writes},
            exit_abilities=sorted(a.py_resolve_name() for _, a in exits),
            dependency_proof='Acyclic indexed query-result dataflow; exact primitive fields, complete ordered paths and native abort/output semantics')
    except (ValueError, SyntaxError, AttributeError, TypeError, KeyError, IndexError) as exc:
        if diagnostics is not None:
            diagnostics.append(type(exc).__name__ + ': ' + str(exc))
        return None


def compile_dependency_templates(certificate):
    """Emit static CTEs from the closed certificate; runtime only binds values.

Identifiers below are compiler-generated, never application text. All names,
JSON property keys and values are parameters. Each complete native (filtered)
path has independent cardinality/order; selected unique nodes only drive the
next context CTE. Nonmatching candidates never cross the worker connection.
"""
    from jaclang.runtime.graph_query import GraphQuery, QHop, QPred
    from jaclang.data.sqlcompile import compile_query
    cert = dict(certificate, templates={}, native_rules={}, path_filtering='sql')
    for gated in (False, True):
        mode = 'gated' if gated else 'open'
        params, slots, ctes = {}, [['origin', 'uuid', False], ['row_limit', 'bigint', False]], []

        def param(value):
            name = 'p' + str(len(params)); params[name] = value
            return ':' + name

        for name in cert['inputs']:
            slots.append(['input_' + name, 'text', False])
        if gated:
            slots.extend([['actor_uuid', 'uuid', False], ['actor_text', 'text', False]])

        def node_object(alias):
            return f"jsonb_build_object('id', {alias}.id::text, 'type', {alias}.arch_type, 'module', {alias}.arch_module, 'props', {alias}.props)"

        def field(value, context='ctx'):
            if value[0] == 'constant':
                return 'CAST(' + param(json.dumps(value[1])) + ' AS jsonb)'
            if value[0] == 'input':
                return 'CAST(:input_' + value[1] + ' AS jsonb)'
            return f"{context}->{param(str(value[1]))}->'props'->'archetype'->{param(value[2])}"

        def predicates(rule, context='ctx', props='target_props'):
            return ' AND '.join(f"{props}->'archetype'->{param(f)} = {field(v, context)}" for f, op, v, typ in rule['predicates']) or 'TRUE'

        def guard(rids):
            return ' AND '.join(f'EXISTS (SELECT 1 FROM f{r})' for r in rids) or 'TRUE'

        ctes.append("s0 AS (SELECT s.id AS node_id, jsonb_build_object('0', " + node_object('s') + ") AS ctx FROM anchors s WHERE s.id = CAST(:origin AS uuid) AND s.kind = 'NodeAnchor')")
        for stage, handler in enumerate(cert['handlers']):
            if stage:
                parent = handler['parent']; rid, index = parent['rule'], parent['index']
                # Native resolve_query de-duplicates node IDs in first-seen edge
                # order BEFORE list indexing. Keep complete native pairs in qN.
                # LIMIT applies only to the next handler's selected origin,
                # never to a cached query result. Its <=1 bound is explicit.
                ctes.append(f"s{stage} AS (SELECT target_id AS node_id, ctx || jsonb_build_object('{stage}', jsonb_build_object('id', target_id::text, 'type', arch_type, 'module', arch_module, 'props', target_props)) AS ctx FROM (SELECT DISTINCT ON (target_id) * FROM f{rid} ORDER BY target_id, ord) unique_nodes WHERE {guard(parent['guards'])} ORDER BY ord LIMIT 1 OFFSET {index})")
            for rule in (r for r in cert['rules'] if r['stage'] == stage):
                rid = rule['rule_id']; et, nt, direction = rule['hops'][0]
                # Keep join keys as UUIDs. Reconstructing them from context
                # JSON hides the constant root and selected-node cardinality
                # from PostgreSQL and repeats JSON work on every candidate.
                origin = 'CAST(:origin AS uuid)' if rule['origin_stage'] == 0 else 'c.node_id'
                forward, backward = f'e.src = {origin}', f'e.dst = {origin}'
                direction_sql = f'({forward} OR {backward})' if direction == 3 else f"({backward if direction == 1 else forward} OR (e.undirected AND {forward if direction == 1 else backward}))"
                terms = ["e.kind = 'EdgeAnchor'", direction_sql]
                if et:
                    p = param(et); terms.append(f'(e.arch_type = {p} OR e.arch_type IN (SELECT type_name FROM graph_types WHERE ancestor = {p}))')
                p = param(nt)
                terms.extend(["n.kind = 'NodeAnchor'", f'(n.arch_type = {p} OR n.arch_type IN (SELECT type_name FROM graph_types WHERE ancestor = {p}))'])
                if gated:
                    terms.append("(n.root_id = CAST(:actor_uuid AS uuid) OR (n.props->'access'->>'all')::int > -1 OR (n.props->'access'->'roots'->'anchors') ? CAST(:actor_text AS text) OR EXISTS (SELECT 1 FROM anchors ge WHERE ge.kind = 'EdgeAnchor' AND ge.src = CAST(:actor_uuid AS uuid) AND (n.props->'access'->'groups'->'anchors') ? CAST(ge.dst AS text)))")
                # Match native JSONB equality before ordering/counting. Keep it
                # INSIDE the lateral join so a reached empty query still emits
                # its NULL marker; filtering outside would erase that proof.
                terms.append(predicates(rule, context='c.ctx', props='n.props'))
                ctes.append(f"q{rid} AS (SELECT {rid}::bigint AS rule_id, {origin} AS origin_id, m.*, c.ctx FROM s{stage} c LEFT JOIN LATERAL (SELECT n.id AS target_id, e.id AS edge_id, n.arch_type, n.arch_module, row_number() OVER (ORDER BY e.seq, e.id) AS ord, count(*) OVER () AS arity, n.props AS target_props FROM anchors e JOIN anchors n ON n.id = CASE WHEN {forward} THEN e.dst ELSE e.src END WHERE {' AND '.join(terms)}) m ON TRUE WHERE {guard(rule['guards'])})")
                ctes.append(f'f{rid} AS (SELECT * FROM q{rid} WHERE target_id IS NOT NULL)')
        columns = 'rule_id, origin_id, target_id, edge_id, arch_type, arch_module, ord, arity, ctx, target_props'
        sql = 'WITH ' + ', '.join(ctes) + ' SELECT * FROM (' + ' UNION ALL '.join(f'SELECT {columns} FROM q{r["rule_id"]}' for r in cert['rules']) + ') paths ORDER BY rule_id, ord LIMIT :row_limit'
        cert['templates'][mode] = dict(sql=sql, params=params, slots=slots, nonnegative_slots=['row_limit'])
        native = cert['native_rules'][mode] = {}
        for rule in cert['rules']:
            et, nt, direction = rule['hops'][0]
            query = GraphQuery([], hops=[QHop(dir=direction, edge=type(et, (object,), {}) if et else None,
                nd=type(nt, (object,), {}), preds=[QPred(field=f, op=op, value={'int': 0, 'str': '', 'bool': False}[typ]) for f, op, value, typ in rule['predicates']])]).visit()
            descriptors = native[str(rule['rule_id'])] = {}
            for typed in (False, True):
                compiled = compile_query(query, 1, acl_root=str(UUID(int=1)) if gated else None, include_type=typed)
                if compiled.residual:
                    raise ValueError('Dependency native residual predicates')
                native_params = dict(compiled.params); native_params.pop('origin')
                native_slots = [['origin', 'text[]', False]]
                for j, (_, _, _, typ) in enumerate(rule['predicates']):
                    key = f'h1np{j}v'; native_params.pop(key)
                    native_slots.append([key, {'int': 'bigint', 'str': 'text', 'bool': 'boolean'}[typ], False])
                for name in list(native_params):
                    if name.endswith('amu') or name.endswith('amt'):
                        native_params.pop(name); native_slots.append([name, 'text', False])
                descriptors['typed' if typed else 'pairs'] = dict(sql=compiled.sql, params=native_params, slots=native_slots, nonnegative_slots=[])
    return cert


def bind_dependencies(cert, graph, wlk, mem, scope, root):
    import builtins
    import sys
    from jaclang.runtime.ttg_continuation import continuation_type, _plain_scalar_field
    from jaclang.runtime.ttg_dependencies import _trace_entry_handlers, _trace_node_effects, TraceEffects, _trace_safe_storage
    from jaclang.runtime.ttg_access_plan import _background_safe_node_type
    from jaclang.runtime.ttg_frontier import template_type_matches
    from jaclang.runtime.archetype import Archetype, NodeArchetype, Root
    from jaclang.data.ttg_acl import standard_node_access
    # This certificate starts at the user's root. A walker spawned on another
    # Root is not an excuse to substitute here for the explicit `root` origin.
    if root is None or scope.path[-1].id != root.id:
        raise ValueError('Dependency entry differs from user root')
    if not _trace_safe_storage(type(wlk)) or type(wlk).__getattribute__ is not object.__getattribute__ or type(wlk).__setattr__ is not Archetype.__setattr__:
        raise ValueError('Dependency walker custom storage')
    namespace = vars(sys.modules[type(wlk).__module__])
    module_builtins = namespace.get('__builtins__', builtins)
    exception = module_builtins.get('ValueError') if type(module_builtins) is dict else getattr(module_builtins, 'ValueError', None)
    if namespace.get('ValueError', exception) is not ValueError:
        raise ValueError('Dependency abort builtin is shadowed')
    for name, typ in cert['self_types'].items():
        if any(name in vars(base) and any('__get__' in vars(t) or '__set__' in vars(t) for t in type(vars(base)[name]).__mro__) for base in type(wlk).__mro__):
            raise ValueError('Dependency walker descriptor')
        if type(vars(wlk).get(name)) is not {'int': int, 'str': str, 'bool': bool, 'dict': dict}[typ]:
            raise ValueError('Dependency walker value type mismatch')
    types, bindings = {}, {}
    for name, fields in cert['fields'].items():
        typ = continuation_type(wlk, name)
        if typ is None or not _background_safe_node_type(typ) or not standard_node_access(typ) or typ.__setattr__ is not Archetype.__setattr__ or getattr(typ, '_jac_exit_funcs_', ()):
            raise ValueError('Dependency custom node effects/storage')
        identity_owner = Root if typ is Root else NodeArchetype
        if next((vars(base)['__jac__'] for base in typ.__mro__ if '__jac__' in vars(base)), None) is not vars(identity_owner)['__jac__']:
            raise ValueError('Dependency custom node identity')
        for field, value_type in fields.items():
            primitive = {'int': int, 'str': str, 'bool': bool}[value_type]
            if not _plain_scalar_field(typ, field, (primitive, value_type)):
                raise ValueError('Dependency field storage differs')
        effects = TraceEffects(); entries = _trace_entry_handlers(graph, typ, effects); _trace_node_effects(graph, typ, effects)
        expected = [h['ability'] for h in cert['handlers'] if h['source_type'] == name]
        if effects.unknown or entries != expected:
            raise ValueError('Dependency dispatch differs')
        types[name] = typ; bindings[name] = dict(module=typ.__module__, fields=fields)
    for rule in cert['rules']:
        et = rule['hops'][0][0]
        if et and not template_type_matches(continuation_type(wlk, et), et):
            raise ValueError('Dependency edge type differs')
    if sorted(cb.name for cb in type(wlk)._jac_exit_funcs_) != cert['exit_abilities']:
        raise ValueError('Dependency exit dispatch differs')
    # Native keys below use ordinary JSON storage, not promoted columns.
    if getattr(mem.store, 'promotions', None):
        raise ValueError('Dependency promoted storage not certified')
    return bindings, {}, types


def dependency_value(value, context, inputs):
    if value[0] == 'constant':
        return value[1]
    if value[0] == 'input':
        return inputs[value[1]]
    return context[str(value[1])]['props']['archetype'][value[2]]


def validate_dependency_rows(cert, rows, bindings, origin, inputs, max_rows):
    """Replay complete native paths; retain legacy raw-path artifact support."""
    if not rows or len(rows) > max_rows:
        raise ValueError('Dependency rows missing/overflow')
    rules = {r['rule_id']: r for r in cert['rules']}
    scalar = {'int': int, 'str': str, 'bool': bool}
    groups, contexts, identities, counts = {}, {}, {}, {}

    def identity(obj, expected):
        uid = UUID(str(obj['id']))
        if obj['type'] != expected or obj['module'] != bindings[expected]['module']:
            raise ValueError('Dependency type/module mismatch')
        props = obj['props']['archetype']
        if type(props) is not dict or any(type(props.get(f)) is not scalar[t] for f, t in bindings[expected]['fields'].items()):
            raise ValueError('Dependency primitive fields mismatch')
        if uid in identities and identities[uid] != obj:
            raise ValueError('Conflicting dependency identity')
        identities[uid] = obj
        return uid

    for row in rows:
        if len(row) != 10 or type(row[0]) is not int or row[0] not in rules:
            raise ValueError('Dependency row shape/rule')
        rid = row[0]; rule = rules[rid]; stage = rule['stage']
        context = json.loads(row[8]) if type(row[8]) is str else row[8]
        if type(context) is not dict or set(context) != {str(i) for i in range(stage + 1)}:
            raise ValueError('Dependency context shape')
        for i in range(stage + 1):
            identity(context[str(i)], cert['handlers'][i]['source_type'])
        if UUID(context['0']['id']) != origin or UUID(str(row[1])) != UUID(context[str(rule['origin_stage'])]['id']):
            raise ValueError('Dependency origin mismatch')
        if stage in contexts and contexts[stage] != context:
            raise ValueError('Conflicting dependency context')
        contexts[stage] = context
        group = groups.setdefault(rid, [])
        if row[2] is None:
            if rid in counts or any(v is not None for v in row[3:8]) or row[9] is not None:
                raise ValueError('Malformed dependency empty marker')
            counts[rid] = 0
            continue
        if counts.get(rid) == 0:
            raise ValueError('Mixed empty/nonempty dependency rows')
        if type(row[6]) is not int or type(row[7]) is not int or row[6] != len(group) + 1 or row[7] < 1 or counts.get(rid, row[7]) != row[7]:
            raise ValueError('Dependency order/arity')
        props = json.loads(row[9]) if type(row[9]) is str else row[9]
        identity(dict(id=str(row[2]), type=row[4], module=row[5], props=props), rule['hops'][0][1])
        edge = UUID(str(row[3])); counts[rid] = row[7]
        group.append((UUID(str(row[2])), edge, row[4], row[5]))
    if any(counts[rid] != len(group) for rid, group in groups.items()):
        raise ValueError('Truncated dependency result')
    filtered, expected_groups, current = {}, set(), None
    for stage, handler in enumerate(cert['handlers']):
        if stage == 0:
            current = contexts.get(0)
            if current is None:
                raise ValueError('Missing entry context')
        else:
            parent = handler['parent']; pairs = filtered.get(parent['rule'], [])
            unique = list(dict.fromkeys(p[0] for p in pairs))
            if any(not filtered.get(g) for g in parent['guards']) or len(unique) <= parent['index']:
                break
            current = dict(current, **{str(stage): identities[unique[parent['index']]]})
            if stage in contexts and contexts[stage] != current:
                raise ValueError('Indexed dependency selection mismatch')
        for rule in (r for r in cert['rules'] if r['stage'] == stage):
            rid = rule['rule_id']
            if any(not filtered.get(g) for g in rule['guards']):
                continue
            expected_groups.add(rid)
            if rid not in groups or contexts.get(stage) != current:
                raise ValueError('Missing complete dependency branch')
            values = [(f, dependency_value(v, current, inputs), typ) for f, _, v, typ in rule['predicates']]
            if any(type(v) is not scalar[typ] for f, v, typ in values):
                raise ValueError('Dependency RHS type mismatch')
            filtered[rid] = [p for p in groups[rid] if all(identities[p[0]]['props']['archetype'][f] == v for f, v, _ in values)]
            if cert.get('path_filtering') == 'sql' and len(filtered[rid]) != len(groups[rid]):
                raise ValueError('Nonmatching row in filtered dependency result')
    if set(groups) != expected_groups:
        raise ValueError('Foreign/unreachable dependency branches')
    source_types = {UUID(obj['id']): obj['type'] for obj in current.values()} if current else {}
    return filtered, contexts, source_types


def dependency_paths(job, rows):
    from jaclang.runtime.ttg_templates import bind_template
    from jaclang.data.query_planner import _query_cache_key
    cert = job['tree']; mode = 'gated' if job['actor'] else 'open'
    try:
        groups, contexts, source_types = validate_dependency_rows(cert, rows, job['graph_bindings'], UUID(job['origin']), job['walker'], job['limit'])
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        return dict(declined='Access dependency proof: ' + str(exc))
    puts, ids, seen = [], [], set(job['excluded'])
    for rid, pairs in groups.items():
        rule = cert['rules'][rid]; context = contexts[rule['stage']]
        source = context[str(rule['origin_stage'])]['id']
        for name, descriptor in cert['native_rules'][mode][str(rid)].items():
            values = {'origin': (source,)}
            values.update({f'h1np{j}v': dependency_value(v, context, job['walker']) for j, (_, _, v, _) in enumerate(rule['predicates'])})
            for slot, dtype, nullable in descriptor['slots']:
                if slot not in values:
                    values[slot] = job['actor']
            native = bind_template(descriptor, values)
            key = _query_cache_key('ttg_path' if name == 'typed' else 'pairs', native.sql, native.params, 1)
            puts.append((key, tuple(pairs) if name == 'typed' else (tuple((p[0], p[1]) for p in pairs), ())))
        for target, *_ in pairs:
            if target not in seen:
                ids.append(target); seen.add(target)
    if len(ids) > job['limit']:
        return dict(declined='Dependency payload budget')
    return dict(puts=puts, ids=ids, coverage=list(source_types), source_types=source_types,
                path_count=len(groups), profile_paths=[])
