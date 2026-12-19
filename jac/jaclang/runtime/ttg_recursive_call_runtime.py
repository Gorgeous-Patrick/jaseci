"""Owner-thread binding and native hooks for speculative recursive calls."""
import inspect
import json
from types import FunctionType
from uuid import UUID


def prediction_key(cert, inputs):
    """Separate declared primitive call contexts without using node identity."""
    from hashlib import sha256
    values = {name: inputs[name] for name in cert['self_inputs']}
    types = {'str': str, 'bool': bool, 'int': int}
    if any(type(values[name]) is not types[typ] for name, typ in cert['self_inputs'].items()):
        raise ValueError('Recursive model context is not primitive')
    encoded = json.dumps(values, sort_keys=True, separators=(',', ':'))
    return cert['transition_key'] + ':' + sha256(encoded.encode()).hexdigest()


def compile_call_catalog(plan, arch):
    from jaclang.compiler.frontend import unitree as u
    from jaclang.runtime.ttg_recursive_calls import compile_recursive_call_certificate
    from jaclang.runtime.ttg_recursive_call_sql import compile_call_templates
    calls = {}
    if arch is None:
        return calls
    for method in arch.get_methods():
        if isinstance(method.signature, u.EventSignature):
            continue
        cert = compile_recursive_call_certificate(arch, method)
        if cert is None:
            continue
        try:
            cert = compile_call_templates(cert)
        except (ValueError, TypeError, KeyError):
            continue  # Unsupported certificates never break native compilation.
        identity = cert['source_digest']
        block_id, region_id = 'call-block:' + identity[:24], 'call-region:' + identity[:24]
        cert.update(kind='output_tree', traversal='recursive_calls', sql_block_id=block_id,
                    ability=cert['helper_name'], max_depth=64, min_expected_visits=0.2,
                    transition_key='native-call:' + cert['forecast_target'] + ':' + identity,
                    region_id=region_id)
        blocks = []
        for conditional in (False, True):
            rules = [r for r in cert['rules'] if bool(r.get('conditional_transition')) == conditional]
            if not rules:
                continue
            bid = block_id + (':continuation' if conditional else '')
            blocks.append(bid)
            plan['sql_blocks'][bid] = dict(block_id=bid, source_key=identity, kind='finite',
                members=[dict(member_id=str(r['rule_id']), native_shape_key=identity+':'+str(r['rule_id']),
                              required=True) for r in rules],
                member_ids=[str(r['rule_id']) for r in rules], program_keys=[],
                certificate_key=identity, ability=cert['helper_name'], conditional_entry=True)
        plan['sql_regions'][region_id] = dict(region_id=region_id, kind='recursive_calls',
            block_ids=blocks, entry_block=block_id, transition_key=cert['transition_key'],
            forecast_target=cert['forecast_target'], helper=cert['helper_name'],
            max_depth=cert['max_depth'], min_expected_visits=cert['min_expected_visits'],
            semantics='Native helper control is authoritative; complete fetched paths only; pruned origins unknown')
        calls[cert['helper_name']] = cert
    return calls


def bind_call(cert, graph, wlk, mem, scope):
    """Validate ordinary storage/ACL/primitive bindings without running a helper."""
    import builtins
    import sys
    from jaclang.runtime.archetype import Archetype
    from jaclang.runtime.ttg_access_plan import _background_safe_node_type
    from jaclang.runtime.ttg_continuation import continuation_type, _plain_scalar_field
    from jaclang.runtime.ttg_dependencies import _trace_safe_storage
    from jaclang.runtime.ttg_frontier import template_type_matches
    from jaclang.data.ttg_acl import standard_node_access
    if (not _trace_safe_storage(type(wlk)) or type(wlk).__getattribute__ is not object.__getattribute__
            or type(wlk).__setattr__ is not Archetype.__setattr__):
        raise ValueError('Recursive helper custom walker storage')
    namespace = vars(sys.modules[type(wlk).__module__])
    for name in ('len', 'set', 'sorted', 'ValueError'):
        inherited = namespace.get('__builtins__', builtins)
        actual = inherited.get(name) if type(inherited) is dict else getattr(inherited, name, None)
        if namespace.get(name, actual) is not getattr(builtins, name):
            raise ValueError('Recursive helper builtin binding differs')
    primitive = {'str': str, 'bool': bool, 'int': int, 'str | None': (str, type(None))}
    for name, typ in cert['self_inputs'].items():
        if not _plain_scalar_field(type(wlk), name, (primitive[typ], typ)):
            raise ValueError('Recursive helper input descriptor')
        if type(vars(wlk).get(name)) is not primitive[typ]:
            raise ValueError('Recursive helper input value type')
    for name, typ in cert['private_fields'].items():
        for base in type(wlk).__mro__:
            member = vars(base).get(name)
            if member is not None and (hasattr(type(member), '__get__') or hasattr(type(member), '__set__')):
                raise ValueError('Recursive private state descriptor')
        actual = vars(wlk).get(name)
        expected = {'list[str]': list, 'set[str]': set}[typ]
        if type(actual) is not expected or any(type(v) is not str for v in actual):
            raise ValueError('Recursive private state must contain exact primitives')
    types, bindings = {}, {}
    for name, fields in cert['primitive_fields'].items():
        typ = continuation_type(wlk, name)
        if (typ is None or not _background_safe_node_type(typ) or not standard_node_access(typ)
                or typ.__setattr__ is not Archetype.__setattr__ or getattr(typ, '_jac_exit_funcs_', ())):
            raise ValueError('Recursive custom node effects or storage')
        for field, kind in fields.items():
            accepted = primitive[kind]
            accepted = (str | None, 'str | None', 'str|None') if kind == 'str | None' else (accepted, kind)
            if not _plain_scalar_field(typ, field, accepted):
                raise ValueError('Recursive field storage differs')
        types[name] = typ
        bindings[name] = dict(module=typ.__module__, fields=fields)
    for rule in cert['rules']:
        edge, node, _ = rule['hops'][0]
        if not template_type_matches(continuation_type(wlk, edge), edge):
            raise ValueError('Recursive edge binding differs')
    if getattr(mem.store, 'promotions', None):
        raise ValueError('Recursive promoted field storage not certified')
    return bindings, {}, types


def validate_cached_call_sources(mem, source, fields, identities):
    from jaclang.runtime.archetype import NodeAnchor
    expected = {'str': (str,), 'int': (int,), 'bool': (bool,), 'str | None': (str, type(None))}
    for uid in identities:
        cached = mem.__mem__.get(uid)
        if cached is None or not cached.is_populated():
            continue
        if (type(cached) is not NodeAnchor or type(cached.archetype) is not source
                or vars(cached.archetype).get('__jac__') is not cached):
            raise ValueError('Recursive cached source identity differs')
        if any(type(vars(cached.archetype).get(name)) not in expected[typ] for name, typ in fields.items()):
            raise ValueError('Recursive cached field storage differs')


def recursive_checkpoint(wlk, origin, serialized, helper, phase, owner):
    """Observe only reached source sites; failures disable speculation/learning."""
    import sys
    from threading import get_ident
    from jaclang.runtime.ttg_dependency_prefetch import _active
    state = _active.get()
    if (state is None or not state.background_sql or type(wlk) is not owner
            or state.owner_thread != get_ident() or state.background_run is None):
        return
    from jaclang.runtime.osp_kernel import _current_scope
    from jaclang.runtime.ttg_checkpoints import _capture, cached_checkpoint_plan
    from jaclang.runtime.ttg_call_prediction import NativeCallTrace
    scope, capture = _current_scope(), _capture.get()
    if scope is None or capture is None or scope.wlk is not wlk or scope.disengaged or not scope.path:
        return
    run, trace = state.background_run, None
    try:
        graph, _ = cached_checkpoint_plan(capture, wlk, serialized)
        cert = graph.access_plan['background_sql']['recursive_calls'][helper]
        frame = sys._getframe(1)
        method = inspect.getattr_static(owner, helper)
        if (type(method) is not FunctionType or method.__code__ is not frame.f_code
                or helper in vars(wlk) or frame.f_locals.get(cert['origin_arg']) is not origin):
            raise ValueError('Recursive helper binding differs')
        from jaclang.runtime.ttg_access_plan import _background_loaded_node
        from jaclang.runtime.ttg_continuation import continuation_type
        if type(origin) is not continuation_type(wlk, cert['source_type']):
            raise ValueError('Recursive helper argument type differs')
        anchor = object.__getattribute__(origin, '__dict__').get('__jac__')
        loaded = _background_loaded_node(anchor)
        if loaded is None or loaded[1] is not origin:
            raise ValueError('Recursive helper origin is not owner-loaded')
        if run.region_prediction:
            model_key = prediction_key(cert, vars(wlk))
            key = (id(scope), model_key)
            trace = run.call_traces.get(key)
            if trace is None:
                trace = NativeCallTrace(model_key, cert['forecast_target'])
                run.call_traces[key] = trace
            if phase == 'entry':
                parent = frame.f_back
                parent_token = id(parent) if (parent is not None and parent.f_code is frame.f_code
                                              and parent.f_locals.get('self') is wlk) else None
                trace.enter(id(frame), parent_token)
            elif phase == 'read':
                trace.reached_read(id(frame))
            else:
                raise ValueError('Unknown recursive native phase')
        if phase == 'read':
            # Past the native guard. The resolver may join the first lookup
            # when block waiting is enabled; the helper still controls recursion.
            run.enqueue(graph, scope, next(iter(graph.entries.values())),
                        recursive=cert, origin_anchor=anchor)
    except Exception as exc:
        for recorded in run.call_traces.values():
            recorded.invalidate()
        run.counts['recursive_declines'] = run.counts.get('recursive_declines', 0) + 1
        run.counts['recursive_last_decline'] = type(exc).__name__ + ': ' + str(exc)


def call_query_key(job, source, rid):
    """Bind the same native SQL identity for demand joining and publication."""
    from jaclang.runtime.ttg_templates import bind_template
    from jaclang.data.query_planner import _query_cache_key
    cert = job['tree']
    mode = 'gated' if job['actor'] else 'open'
    descriptor = cert['native_rules'][mode][str(rid)]
    binds = dict(origin=(str(source),))
    for j, (_, _, value, _) in enumerate(cert['rules'][rid]['predicates']):
        binds[f'h1np{j}v'] = job['walker'][value[1]] if value[0] == 'input' else value[1]
    for name, _, _ in descriptor['slots']:
        if name not in binds:
            binds[name] = job['actor']
    native = bind_template(descriptor, binds)
    return _query_cache_key('pairs', native.sql, native.params, 1)


def call_paths(job, rows):
    from jaclang.runtime.ttg_recursive_call_rows import validate_recursive_rows
    cert = job['tree']
    inputs = {k: job['walker'][k] for k in cert['self_inputs']}
    groups, source_types = validate_recursive_rows(cert, rows, job['graph_bindings'],
        UUID(job['origin']), inputs, job['limit'], job['call_adaptive'])
    puts, ids, seen = [], [], set(job['excluded'])
    for (source, rid), typed_pairs in groups.items():
        pairs = tuple((p[0], p[1]) for p in typed_pairs)
        key = call_query_key(job, source, rid)
        puts.append((key, (pairs, ())))
        for uid, _ in pairs:
            if uid not in seen:
                ids.append(uid); seen.add(uid)
    if len(ids) > job['limit']:
        raise ValueError('Recursive payload budget exceeded')
    return dict(puts=puts, ids=ids, coverage=list(source_types), source_types=source_types,
                path_count=len(groups), profile_paths=[])
