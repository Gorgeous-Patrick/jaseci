"""Query-result provenance across native visits, independently of queue order.

A closed read-only grammar licenses fetching paths, never executing handlers.
Only current-origin queries with immutable scalar parameters are translated.
Private bookkeeping remains native. Query aliases and scalar-key sorting retain
membership; no application name, field name, or fixture is special-cased.
"""
import ast
import hashlib
import json
import re


def _probe_depth_hint(body, rule, own, written, text, py, u):
    """Recognize a private per-node depth counter and matching lookahead guard.

    This is only a bound on speculation. Revisited nodes can have a different
    native depth. No omitted origin or probe is evidence of an empty result.
    """
    first = body[0]
    if not (isinstance(first, u.Assignment) and isinstance(first.target[0], u.Name)
            and not isinstance(first.value, u.EdgeRefTrailer)):
        return
    counter = first.target[0].value
    read = re.fullmatch(r'self\.(\w+)\.pop\(here\.(\w+)\)', ast.unparse(py(first.value)))
    if not read or own.get(read[1]) != 'dict[str,int]':
        return
    mapping, key = read.groups()
    primary = next((i for i, stmt in enumerate(body)
                    if isinstance(stmt, u.Assignment) and isinstance(stmt.value, u.EdgeRefTrailer)
                    and stmt.value.loc.first_line == rule['line']), None)
    if primary is None or not isinstance(body[primary].target[0], u.Name):
        return
    pages = body[primary].target[0].value
    limit = None
    for stmt in body[1:primary]:
        if not isinstance(stmt, u.IfStmt) or ast.unparse(py(stmt.condition)) != f'{counter} > 0':
            continue
        for guard in stmt.body:
            if (isinstance(guard, u.IfStmt) and guard.else_body is None
                    and len(guard.body) == 1 and text(guard.body[0]) == 'return'):
                match = re.fullmatch(r'self\.(\w+) and ' + re.escape(counter)
                                     + r' >= self\.\1', ast.unparse(py(guard.condition)))
                if match:
                    limit = match[1]
    if not limit or limit in written or own.get(limit) != 'int':
        return
    guarded = propagated = False
    for stmt in body[primary+1:]:
        if (isinstance(stmt, u.IfStmt) and stmt.else_body is None and stmt.body
                and isinstance(stmt.body[0], u.Assignment)
                and isinstance(stmt.body[0].value, u.EdgeRefTrailer)
                and stmt.body[0].value.loc.first_line == rule['edge_probe']['line']):
            guarded = ast.unparse(py(stmt.condition)) == f'not self.{limit} or {counter} + 1 < self.{limit}'
        if (isinstance(stmt, u.InForStmt) and text(stmt.collection) == pages
                and isinstance(stmt.target, u.Name)):
            for put in stmt.body:
                if (isinstance(put, u.Assignment)
                        and ast.unparse(py(put.target[0])) == f'self.{mapping}[{stmt.target.value}.{key}]'
                        and ast.unparse(py(put.value)) == f'{counter} + 1'):
                    propagated = True
    if guarded and propagated and isinstance(body[-1], u.VisitStmt) and text(body[-1].target) == pages:
        return dict(limit=limit, mapping=mapping, key=key)


def compile_visit_certificate(arch, diagnostics=None, graph=None):
    from jaclang.compiler.frontend import unitree as u
    from jaclang.runtime.ttg_output_tree import _text
    from jaclang.runtime.ttg_access_plan import AccessCompiler
    from jaclang.runtime.ttg_visit_guards import parse_guard
    from jaclang.runtime.ttg_visit_subset import filtered_loop, prove_predicate
    def fail(message):
        raise ValueError(message)
    def text(node):
        source = _text(node).strip().rstrip(';').strip()
        return re.sub(r'lambda\s*\(\s*(\w+)\s*:\s*\w+\s*\)\s*\{\s*\1\s*\.\s*(\w+)\s*;?\s*\}',
                      r'lambda \1: \1.\2', source)
    def py(node):
        try: return ast.parse(text(node), mode='eval').body
        except SyntaxError as exc: raise ValueError('Unparsed expression: '+repr(text(node))) from exc
    def fields(a):
        return {v.name.value: _text(v.type_tag).strip().lstrip(':').replace(' ', '')
                for v in a.get_has_vars()}
    try:
        module = arch.find_parent_of_type(u.Module)
        nodes = {a.name.value: fields(a) for a in module.get_all_sub_nodes(u.Archetype)
                 if a.arch_type.value == 'node'}
        edge_types = {a.name.value: fields(a) for a in module.get_all_sub_nodes(u.Archetype)
                      if a.arch_type.value == 'edge'}
        own = fields(arch)
        methods = list(arch.get_methods())
        handlers, edge_handlers, node_methods, edge_methods = [], [], [], []
        helpers, predicates, appends = {}, {}, set()
        for a in methods:
            if isinstance(a.signature, u.FuncSignature):
                name = a.py_resolve_name()
                if name in helpers or name in own:
                    fail('Ambiguous predicate binding')
                helpers[name] = a
                continue
            if not isinstance(a.signature, u.EventSignature) or a.signature.event.value != 'entry':
                fail('Visit dependency grammar requires entry handlers only')
            names = a.event_trigger_type_names() or []
            if not names and isinstance(a.signature.arch_tag_info, u.Name):
                names = [a.signature.arch_tag_info.value]
            if len(names) != 1 or names[0] not in (nodes | edge_types):
                fail('Ambiguous visit dependency dispatch')
            h = dict(ability=a.py_resolve_name(), source_type=names[0])
            if names[0] in nodes:
                handlers.append(h); node_methods.append(a)
            else:
                edge_handlers.append(h); edge_methods.append(a)
        if len({h['source_type'] for h in edge_handlers}) != len(edge_handlers):
            fail('Ambiguous edge output dispatch')
        if not handlers or len({h['source_type'] for h in handlers}) != len(handlers):
            return None
        rules, visits, caches, required, inputs, written, builtins, dedups = [], [], {}, {}, {}, set(), set(), []
        mutations = []
        borrowed_lists = set()
        indirect_mutations = []
        conditional = False
        def field(kind, name):
            typ = (nodes | edge_types).get(kind, {}).get(name)
            if typ not in ('str', 'int', 'bool', 'float'):
                fail('Nonprimitive node field in visit dependency: ' + name)
            required.setdefault(kind, {})[name] = typ
            return typ
        def safe(n, env, source):
            # Expressions execute ONLY natively. Reject unknown calls and
            # descriptors; runtime validates exact builtin storage recursively.
            if isinstance(n, ast.Constant) and type(n.value) in (str,int,float,bool,type(None)):
                return 'scalar'
            if isinstance(n, ast.Name):
                if n.id not in env: fail('Unbound visit local: ' + n.id)
                return env[n.id]
            if isinstance(n, ast.Attribute):
                if isinstance(n.value, ast.Name) and n.value.id == 'self':
                    if n.attr not in own: fail('Undeclared walker field')
                    return ('private', n.attr)
                base = safe(n.value, env, source)
                if isinstance(base, tuple) and base[0] == 'node':
                    field(base[1], n.attr); return 'scalar'
                fail('Unproved attribute receiver')
            if isinstance(n, ast.Subscript):
                base = safe(n.value, env, source); safe(n.slice, env, source)
                if isinstance(base, tuple) and base[0] == 'query':
                    return ('node', rules[base[1]]['hops'][0][1])
                if isinstance(base, tuple) and base[0] == 'private' and base[1] in caches:
                    # Exact here.key cache read only. This is a narrow query
                    # memo proof, not general dictionary alias analysis.
                    cache = caches[base[1]]
                    if ast.dump(n.slice) != cache['key'] or cache['source_type'] != source:
                        fail('Query cache origin differs')
                    return ('query', cache['rule'])
                return 'safe'
            if isinstance(n, (ast.List, ast.Tuple, ast.Set)):
                for e in n.elts:
                    value = safe(e, env, source)
                    if isinstance(value, tuple) and value[0] in ('node', 'query'): fail('Node escapes into private output')
                return 'safe'
            if isinstance(n, ast.Dict):
                for k,v in zip(n.keys,n.values):
                    if k is None: fail('Mapping unpack is unproved')
                    safe(k, env, source)
                    value = safe(v, env, source)
                    if isinstance(value, tuple) and value[0] in ('node', 'query'): fail('Node escapes into private mapping')
                return 'safe'
            if isinstance(n, ast.IfExp):
                # Native selection between a checked string field and inherited
                # private state. Never use this selection as an SQL condition.
                safe(n.test,env,source)
                base=n.body
                if isinstance(base,ast.Attribute) and isinstance(base.value,ast.Name):
                    node=env.get(base.value.id)
                    if (isinstance(node,tuple) and node[0]=='node'
                            and nodes[node[1]].get(base.attr)=='list[str]'
                            and safe(n.orelse,env,source)=='optional_strings'):
                        borrowed_lists.add((node[1],base.attr))
                        required.setdefault(node[1],{})[base.attr]='list[str]'
                        return 'optional_strings'
                fail('Unproved conditional selection')
            if isinstance(n, ast.BinOp) and isinstance(n.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
                for operand in (n.left,n.right):
                    value=safe(operand,env,source)
                    if isinstance(value,tuple) and value[0] in ('node','query'):fail('Node operator or query membership mutation')
                return 'safe'
            if isinstance(n, ast.UnaryOp) and isinstance(n.op,(ast.Not,ast.USub,ast.UAdd)):
                safe(n.operand,env,source);return 'scalar'
            if isinstance(n, ast.BoolOp):
                for v in n.values:safe(v,env,source)
                return 'scalar'
            if isinstance(n, ast.Compare) and all(isinstance(o,(ast.Eq,ast.NotEq,ast.Lt,ast.LtE,ast.Gt,ast.GtE,ast.In,ast.NotIn,ast.Is,ast.IsNot)) for o in n.ops):
                for v in [n.left]+n.comparators:
                    value=safe(v,env,source)
                    if isinstance(value,tuple) and value[0] in ('node','query'):fail('Node/query comparison callback unproved')
                return 'scalar'
            if isinstance(n, ast.Call):
                if isinstance(n.func, ast.Name) and n.func.id in ('len','set','list','dict','ValueError') and not n.keywords:
                    builtins.add(n.func.id)
                    for arg in n.args:
                        value = safe(arg,env,source)
                        if n.func.id != 'len' and isinstance(value,tuple) and value[0] in ('node','query'):fail('Query copy loses provenance')
                    return 'safe'
                if isinstance(n.func, ast.Attribute):
                    base = safe(n.func.value,env,source)
                    if isinstance(base,tuple) and base[0] == 'node':fail('Node method is unproved')
                    if n.func.attr not in ('append','add','pop','get','sort'):fail('Unknown container method')
                    if isinstance(base,tuple) and base[0] == 'query' and n.func.attr != 'sort':
                        fail('Query membership mutation')
                    if isinstance(base,tuple) and base[0] == 'private':
                        written.add(base[1]); mutations.append((base[1], ast.unparse(n)))
                    if (n.func.attr in ('append','add','pop')
                            and not (isinstance(n.func.value, ast.Attribute)
                                     and isinstance(n.func.value.value, ast.Name)
                                     and n.func.value.value.id == 'self')):
                        indirect_mutations.append(n)
                    if n.func.attr == 'sort':
                        if not (isinstance(base,tuple) and base[0]=='query' and not n.args
                                and len(n.keywords)==1 and n.keywords[0].arg=='key'):
                            fail('Sort requires a proven query list and one scalar field key')
                        key=n.keywords[0].value
                        if not (isinstance(key,ast.Lambda) and len(key.args.args)==1 and not key.args.defaults
                                and isinstance(key.body,ast.Attribute) and isinstance(key.body.value,ast.Name)
                                and key.body.value.id==key.args.args[0].arg):fail('Unproved sort callback')
                        field(rules[base[1]]['hops'][0][1],key.body.attr)
                        rules[base[1]]['native_sort']=key.body.attr
                    else:
                        if n.keywords:fail('Unknown container keywords')
                        for arg in n.args:
                            value=safe(arg,env,source)
                            if isinstance(value,tuple) and value[0] in ('node','query'):fail('Node escapes through private mutation')
                    if (n.func.attr=='pop' and isinstance(base,tuple) and base[0]=='private'
                            and own[base[1]]=='dict[str,list[str]|None]' and len(n.args)==1):
                        return 'optional_strings'
                    return 'safe'
            fail('Unproved visit expression: '+type(n).__name__)
        native_batches = []
        front_insertions = set()
        def query(node, source, ability, guarded, guards=(), batch=None):
            chain=node.chain
            if node.is_async:fail('Nonstandard graph query')
            if chain and not isinstance(chain[0],(u.EdgeOpRef,u.FilterCompr)):
                if batch is None and _text(chain[0]).strip()!='here':fail('Query origin is not current activation')
                chain=chain[1:]
            hop=None;preds=[]
            for x in chain:
                if isinstance(x,u.EdgeOpRef):
                    fc=x.filter_cond
                    if hop is not None or fc is None or not isinstance(fc.f_type,u.Name) or fc.compares:
                        fail('Requires one explicitly typed edge')
                    hop=[fc.f_type.value,None,int(x.edge_dir.value)]
                elif isinstance(x,u.FilterCompr) and hop is not None and isinstance(x.f_type,u.Name):
                    hop[1]=x.f_type.value
                    if hop[1] not in nodes:fail('Unknown query target type')
                    for p in x.compares:
                        n=py(p)
                        if not (isinstance(n,ast.Compare) and isinstance(n.left,ast.Name) and len(n.ops)==1
                                and isinstance(n.ops[0],ast.Eq)):fail('Only exact equality query filters')
                        v=n.comparators[0];typ=field(hop[1],n.left.id)
                        if isinstance(v,ast.Constant) and type(v.value).__name__==typ:val=['constant',v.value]
                        elif isinstance(v,ast.Attribute) and isinstance(v.value,ast.Name) and v.value.id=='self' and own.get(v.attr)==typ:
                            inputs[v.attr]=typ;val=['input',v.attr]
                        else:fail('Query filter is not an immutable scalar')
                        preds.append([n.left.id,'==',val,typ])
                else:fail('Unsupported visit query chain')
            if not hop or hop[2] not in (1,2,3):fail('Incomplete typed path')
            if batch is not None and node.edges_only:
                parent = rules[batch]
                # The probe is a distinct, unfiltered query on the *whole*
                # preceding frontier. No assumption about whether it executes.
                if (batch != 0 or len(rules) != 1 or edge_handlers or hop[1] or preds
                        or parent['ability'] != ability or parent['source_type'] != source
                        or parent['hops'] != [[hop[0],source,hop[2]]] or 'edge_probe' in parent):
                    fail('Unproved edge probe frontier')
                parent['edge_probe'] = dict(rule_id=1,source_type=source,ability=ability,
                    hops=[hop],predicates=[],line=node.loc.first_line,column=node.loc.col_start,
                    traversal=False,conditional=True)
                return hop[0]
            if node.edges_only:
                if hop[0] not in {h['source_type'] for h in edge_handlers}:
                    fail('Edge visit lacks a passive edge handler proof')
            elif not hop[1]:fail('Incomplete typed path')
            if batch is not None:
                # The native batch runs once, in place. It is NOT a query on
                # here and must never publish a single-origin key or feed visit.
                parent=rules[batch]
                if (node.edges_only or hop[1]!=source or parent['source_type']!=source
                        or parent['ability']!=ability or parent['hops']!=[hop]
                        or parent['predicates']!=preds):
                    fail('Unproved batch read over a visit frontier')
                native_batches.append(dict(ability=ability,line=node.loc.first_line,
                    column=node.loc.col_start,origin_rule=batch))
                return
            rid=len(rules)
            rules.append(dict(rule_id=rid,source_type=source,ability=ability,hops=[hop],predicates=preds,
                line=node.loc.first_line,column=node.loc.col_start,conditional=guarded,traversal=False,
                source_guards=list(guards)))
            if node.edges_only:rules[-1]['edge_visit']=True
            required.setdefault(source,{})
            if hop[1]:required.setdefault(hop[1],{})
            return ('query',rid)
        def assign(left,value,env,source):
            if isinstance(left,ast.Name):
                if left.id in ('self','here','root','len','set','list','dict','ValueError'):fail('Reserved binding shadowed')
                env[left.id]=value;return
            if isinstance(left,ast.Attribute) and isinstance(left.value,ast.Name) and left.value.id=='self' and left.attr in own:
                if isinstance(value,tuple) and value[0] in ('node','query'):fail('Node escapes through walker assignment')
                indirect_mutations.append(left)
                written.add(left.attr);mutations.append((left.attr,'assignment'));return
            if isinstance(left,ast.Subscript) and isinstance(left.value,ast.Attribute) and isinstance(left.value.value,ast.Name) and left.value.value.id=='self':
                name=left.value.attr
                if name not in own or not own[name].startswith('dict['):fail('Nonprivate mapping write')
                safe(left.slice,env,source);written.add(name);mutations.append((name,'subscript'))
                if isinstance(value,tuple) and value[0]=='node':fail('Node escapes into private map')
                if isinstance(value,tuple) and value[0]=='query':
                    if not (isinstance(left.slice,ast.Attribute) and isinstance(left.slice.value,ast.Name) and left.slice.value.id=='here'):
                        fail('Query memo needs an exact current-origin scalar key')
                    if field(source,left.slice.attr)!='str':fail('Query memo key must be string')
                    old=caches.get(name);new=dict(rule=value[1],key=ast.dump(left.slice),source_type=source,key_field=left.slice.attr)
                    if old is not None and old!=new:fail('Multiple incompatible memo definitions')
                    caches[name]=new
                return
            fail('Graph or unproved alias write')
        def statements(items,env,source,ability,guarded=False,guards=()):
            nonlocal conditional
            skip_consumer=False
            for pos,s in enumerate(items):
                if id(s) in appends:
                    continue
                if skip_consumer:
                    skip_consumer=False
                    continue
                # The batch still executes in the application. Only a direct
                # projection into a private primitive set can be a terminal.
                call = s.expr if isinstance(s, u.ExprStmt) else None
                if (isinstance(call, u.FuncCall) and call.params and len(call.params) == 1
                        and isinstance(call.params[0], u.FuncCall)
                        and isinstance(call.params[0].target, u.Name)
                        and call.params[0].target.value in ('field_set', 'project_field')):
                    inner = call.params[0]
                    name = inner.target.value
                    dest = py(call.target)
                    if (call.genai_call or inner.genai_call or name in env
                            or not isinstance(dest, ast.Attribute) or dest.attr != 'update'
                            or not isinstance(dest.value, ast.Attribute)
                            or not isinstance(dest.value.value, ast.Name) or dest.value.value.id != 'self'
                            or own.get(dest.value.attr) != 'set[str]'
                            or not inner.params or len(inner.params) != 2
                            or not isinstance(inner.params[0], u.EdgeRefTrailer)):
                        fail('Unproved private field projection')
                    read, arg = inner.params
                    if read.edges_only or not read.chain or not isinstance(read.chain[0], u.Name):
                        fail('Projection requires a typed node batch')
                    alias = env.get(read.chain[0].value)
                    attr = py(arg)
                    if (not isinstance(alias, tuple) or alias[0] not in ('query', 'subset')
                            or not isinstance(attr, ast.Constant) or type(attr.value) is not str
                            or field(source, attr.value) != 'str'):
                        fail('Unproved batch source or field')
                    query(read, source, ability, guarded, guards, batch=alias[1])
                    native_batches[-1].update(terminal=name, sink=dest.value.attr)
                    written.add(dest.value.attr)
                    mutations.append((dest.value.attr, 'update'))
                    continue
                if isinstance(s,u.Assignment):
                    if len(s.target)!=1 or s.aug_op is not None or s.value is None:fail('Unsupported assignment')
                    read = s.value
                    relaxed = (isinstance(read, u.FuncCall) and isinstance(read.target, u.Name)
                               and read.target.value == 'unordered' and not read.genai_call
                               and read.params and len(read.params) == 1
                               and isinstance(read.params[0], u.EdgeRefTrailer))
                    if relaxed:
                        read = read.params[0]
                        if read.edges_only or 'unordered' in env:
                            fail('Unproved unordered projection')
                    if isinstance(read,u.EdgeRefTrailer) and read.chain and isinstance(read.chain[0],u.Name):
                        alias=env.get(read.chain[0].value)
                        if isinstance(alias,tuple) and alias[0] in ('query','subset'):
                            # Accept just a scalar projection into a private set.
                            # Check the whole consumer, then keep both locals
                            # out of the environment (no graph object escape).
                            loop=items[pos+1] if pos+1<len(items) else None
                            if not (isinstance(s.target[0],u.Name) and isinstance(loop,u.InForStmt)
                                    and isinstance(loop.collection,u.Name) and isinstance(loop.target,u.Name)
                                    and loop.collection.value==s.target[0].value
                                    and loop.else_body is None and len(loop.body)==1):
                                fail('Unproved batch consumer')
                            names={loop.target.value,loop.collection.value}
                            if len(names)!=2 or names.intersection(set(env)|{'self','here','root','len','set','list','dict','ValueError'}):
                                fail('Batch local shadows existing binding')
                            kind=source
                            body=loop.body[0]
                            if read.edges_only:
                                if alias[0]!='query' or not isinstance(body,u.IfStmt) or body.else_body is not None or len(body.body)!=1:
                                    fail('Unproved edge projection')
                                kind=query(read,source,ability,guarded,guards,batch=alias[1])
                                def scalar_check(expr):
                                    if isinstance(expr,ast.BoolOp):
                                        return all(scalar_check(x) for x in expr.values)
                                    if isinstance(expr,ast.UnaryOp) and isinstance(expr.op,ast.Not):
                                        return scalar_check(expr.operand)
                                    return (isinstance(expr,ast.Attribute) and isinstance(expr.value,ast.Name)
                                            and expr.value.id==loop.target.value and field(kind,expr.attr)=='bool')
                                if not scalar_check(py(body.condition)):
                                    fail('Unproved edge guard')
                                body=body.body[0]
                            call=py(body)
                            if not (isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute)
                                    and call.func.attr=='add' and not call.keywords and len(call.args)==1
                                    and isinstance(call.func.value,ast.Attribute)
                                    and isinstance(call.func.value.value,ast.Name) and call.func.value.value.id=='self'
                                    and own.get(call.func.value.attr)=='set[str]'
                                    and isinstance(call.args[0],ast.Attribute) and isinstance(call.args[0].value,ast.Name)
                                    and call.args[0].value.id==loop.target.value and field(kind,call.args[0].attr)=='str'):
                                fail('Unproved batch projection')
                            if not read.edges_only:
                                query(read,source,ability,guarded,guards,batch=alias[1])
                            if relaxed:
                                native_batches[-1].update(terminal='unordered', sink=call.func.value.attr)
                            safe(call,{**env,loop.target.value:('node',kind)},source)
                            skip_consumer=True
                            continue
                    local=py(s.target[0])
                    rhs=None if isinstance(s.value,u.EdgeRefTrailer) else py(s.value)
                    if (isinstance(local,ast.Name) and env.get(local.id)=='optional_strings'
                            and isinstance(rhs,ast.Attribute) and isinstance(rhs.value,ast.Name)
                            and rhs.value.id=='here' and nodes[source].get(rhs.attr)=='list[str]'):
                        attr=rhs.attr
                        borrowed_lists.add((source,attr))
                        required.setdefault(source,{})[attr]='list[str]'
                        value='optional_strings'
                    else:
                        value=query(s.value,source,ability,guarded,guards) if rhs is None else safe(rhs,env,source)
                    assign(local,value,env,source)
                elif isinstance(s,u.IfStmt):
                    condition=py(s.condition)
                    test=condition.operand if isinstance(condition,ast.UnaryOp) and isinstance(condition.op,ast.Not) else condition
                    if (isinstance(test,ast.Call) and isinstance(test.func,ast.Attribute)
                            and isinstance(test.func.value,ast.Name) and test.func.value.id=='self'
                            and test.func.attr in helpers):
                        name=test.func.attr
                        predicates[name]=prove_predicate(helpers[name],test,env,py,text,u,field,own,builtins)
                    else:
                        safe(condition,env,source)
                    # A seen-set return is a fetch-dedup certificate, provided
                    # the key is unique in validated rows and entry state empty.
                    is_seen=(isinstance(condition,ast.Compare) and len(condition.ops)==1 and isinstance(condition.ops[0],ast.In)
                        and isinstance(condition.left,ast.Attribute) and isinstance(condition.left.value,ast.Name) and condition.left.value.id=='here'
                        and isinstance(condition.comparators[0],ast.Attribute) and isinstance(condition.comparators[0].value,ast.Name)
                        and condition.comparators[0].value.id=='self' and own.get(condition.comparators[0].attr)=='set[str]'
                        and len(s.body)==1 and text(s.body[0])=='return' and s.else_body is None)
                    if is_seen:
                        field(source,condition.left.attr)
                        container=condition.comparators[0].attr
                        expected='self.'+container+'.add(here.'+condition.left.attr+')'
                        if pos != 0 or len(items)<2 or ast.unparse(py(items[1])) != expected:fail('Dedup marker must immediately follow the entry check')
                        dedups.append(dict(source_type=source,field=condition.left.attr,container=container,mutation=expected));continue
                    # A checked singleton query remains deterministic only after
                    # the row validator proves this cardinality. Native errors
                    # are never raised by speculative evaluation.
                    if (isinstance(condition,ast.Compare) and len(condition.ops)==1 and isinstance(condition.ops[0],ast.NotEq)
                        and isinstance(condition.left,ast.Call) and isinstance(condition.left.func,ast.Name) and condition.left.func.id=='len'
                        and len(condition.left.args)==1 and isinstance(condition.left.args[0],ast.Name)
                        and isinstance(condition.comparators[0],ast.Constant) and condition.comparators[0].value==1
                        and len(s.body)==1 and text(s.body[0]).startswith('raise ') and s.else_body is None):
                        value=env.get(condition.left.args[0].id)
                        if isinstance(value,tuple) and value[0]=='query':
                            raised=ast.parse(text(s.body[0])).body[0]
                            safe(raised.exc,env,source)
                            rules[value[1]]['exact_arity']=1
                            continue
                    scalar_guard=parse_guard(condition,'here',source,field,own,inputs)
                    leftenv=dict(env);statements(s.body,leftenv,source,ability,True,
                        (*guards,scalar_guard) if scalar_guard is not None else guards)
                    rightenv=dict(env)
                    if s.else_body is not None:
                        other=s.else_body
                        statements([other] if isinstance(other,u.IfStmt) else other.body,rightenv,source,ability,True,
                            (*guards,['not',scalar_guard]) if scalar_guard is not None else guards)
                    for name in set(env)|set(leftenv)|set(rightenv):
                        if name in leftenv and name in rightenv and leftenv[name]==rightenv[name]:
                            env[name]=leftenv[name]
                        else:env.pop(name,None)
                elif isinstance(s,u.InForStmt):
                    if not isinstance(s.target,u.Name) or s.else_body is not None:fail('Unproved loop binding')
                    collection=py(s.collection)
                    if (isinstance(collection,ast.Attribute) and isinstance(collection.value,ast.Name)
                            and collection.value.id=='here' and nodes[source].get(collection.attr)=='list[str]'):
                        # Only native iteration of an exact built-in list of strings.
                        # No list value can flow into a predicate or escape to the walker.
                        required.setdefault(source,{})[collection.attr]='list[str]'
                        value='safe'
                    else:
                        value=safe(collection,env,source)
                    filtered = None
                    if not guarded and isinstance(value,tuple) and value[0]=='query':
                        filtered=filtered_loop(items,pos,env,py,text,u)
                        if filtered:
                            dest,append=filtered
                            if any(isinstance(x,u.Assignment) and any(text(t)==s.target.value for t in x.target)
                                   for x in s.get_all_sub_nodes(u.Assignment)) or s.get_all_sub_nodes(u.InForStmt):
                                fail('Filtered frontier iterator may be rebound')
                            appends.add(id(append))
                    inner=dict(env)
                    inner[s.target.value]=('node',rules[value[1]]['hops'][0][1]) if isinstance(value,tuple) and value[0]=='query' else 'safe'
                    statements(s.body,inner,source,ability,True,guards)
                    # Zero or multiple loop iterations cannot preserve an
                    # outer query alias overwritten by the loop body.
                    for name in list(env):
                        if inner.get(name)!=env[name]:env.pop(name,None)
                    if filtered:
                        if dest not in env or inner.get(s.target.value)!=('node',rules[value[1]]['hops'][0][1]):
                            fail('Filtered frontier lost its provenance')
                        env[dest]=('subset',value[1])
                    # An exact scalar early-exit scan licenses NOT EXISTS for
                    # subsequent reads. It does not translate arbitrary loops
                    # or execute private output updates in the database.
                    if isinstance(value,tuple) and value[0]=='query' and len(s.body)==1 and isinstance(s.body[0],u.IfStmt):
                        branch=s.body[0];body=list(branch.body)
                        terminal=bool(body) and text(body[-1]) in ('return','disengage')
                        prefix=[x for x in body if text(x) not in ('return','disengage')]
                        private_outputs=all(isinstance(x,u.Assignment) and len(x.target)==1
                            and isinstance(py(x.target[0]),ast.Attribute)
                            and isinstance(py(x.target[0]).value,ast.Name) and py(x.target[0]).value.id=='self'
                            and isinstance(py(x.value),ast.Constant) for x in prefix)
                        if terminal and private_outputs and branch.else_body is None:
                            condition=parse_guard(py(branch.condition),s.target.value,
                                rules[value[1]]['hops'][0][1],field,own,inputs)
                            if condition is not None:guards=(*guards,['not_exists',value[1],condition])
                elif isinstance(s,u.VisitStmt):
                    if s.else_body is not None:fail('Visit else is unproved')
                    if s.insert_loc is not None and text(s.insert_loc) not in ('0','-1'):fail('Dynamic visit insertion')
                    value=query(s.target,source,ability,guarded,guards) if isinstance(s.target,u.EdgeRefTrailer) else safe(py(s.target),env,source)
                    if not isinstance(value,tuple) or value[0] not in ('query','subset'):fail('Visit has no unique query provenance')
                    rid=value[1];target=rules[rid]['hops'][0][1]
                    if target is not None and target not in {h['source_type'] for h in handlers}:fail('Visit leaves dispatch closure')
                    if rules[rid]['traversal']:fail('Repeated visit of the same query needs separate transition proof')
                    rules[rid]['traversal']=True
                    if s.insert_loc is not None and text(s.insert_loc)=='0':
                        front_insertions.add(rid)
                    visits.append(dict(rule_id=rid,source=source,target=target,ability=ability,
                        line=s.loc.first_line,column=s.loc.col_start,conditional=guarded))
                    if value[0]=='subset':
                        visits[-1].update(conditional=True,filtered_subset=True)
                        conditional=True
                    conditional |= guarded
                else:
                    source_text=text(s)
                    if source_text in ('return','disengage'):
                        conditional=True;continue
                    if source_text.startswith('raise '):
                        raised=ast.parse(source_text).body[0]
                        if not isinstance(raised,ast.Raise) or raised.cause is not None:fail('Unproved raise')
                        safe(raised.exc,env,source);conditional=True;continue
                    if source_text=='':continue
                    safe(py(s),env,source)
        # Edge handlers may only append scalar projections to private output
        # lists. They never supply a query parameter or control later reads.
        edge_outputs=set()
        for h,a in zip(edge_handlers,edge_methods):
            required.setdefault(h['source_type'],{})
            for statement in AccessCompiler.body(a):
                n=py(statement)
                if not (isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                        and n.func.attr=='append' and isinstance(n.func.value,ast.Attribute)
                        and isinstance(n.func.value.value,ast.Name) and n.func.value.value.id=='self'
                        and own.get(n.func.value.attr,'').startswith('list[')
                        and len(n.args)==1 and not n.keywords):
                    fail('Edge handler must be a passive output append')
                # Disallow dependence on mutable walker state even inside the
                # projected value. Only literals and plain edge fields qualify.
                for expr in ast.walk(n.args[0]):
                    if isinstance(expr,ast.Name) and expr.id!='here':
                        fail('Edge output depends on non-edge state')
                    if isinstance(expr,(ast.Call,ast.Subscript,ast.BinOp)):
                        fail('Unproved edge output projection')
                safe(n,{'here':('node',h['source_type'])},h['source_type'])
                edge_outputs.add(n.func.value.attr)
        for h,a in zip(handlers,node_methods):
            if any(re.search(r'\bself\s*\.\s*'+re.escape(name)+r'\b',_text(a)) for name in edge_outputs):
                fail('Edge output is observed by a node handler')
            statements(AccessCompiler.body(a),{'here':('node',h['source_type'])},h['source_type'],h['ability'])
        # A group inherited from a node can remain referenced by the native
        # walker. Reject writes through aliases, including after a map lookup.
        probes=[r for r in rules if 'edge_probe' in r]
        if probes and (len(rules)!=1 or len(handlers)!=1 or not probes[0]['traversal']
                       or native_batches or caches or not conditional):
            fail('Edge probe requires a single conditional traversal')
        if borrowed_lists and (indirect_mutations or not (appends or probes) or not predicates):
            fail('Unproved ownership of borrowed node list')
        if set(helpers)!=set(predicates):fail('Unproved walker helper')
        if not visits or not rules or len(rules)>32:return None
        if any(not rules[b['origin_rule']]['traversal'] for b in native_batches):
            fail('Batch origin is not a visit frontier')
        if graph is not None:
            for visit in visits:
                matches=[e for e in graph.events if e.ability==visit['ability']
                    and e.line==visit['line'] and e.column==visit['column']
                    and e.kind in ('visit','barrier')]
                if len(matches)!=1:fail('Visit lacks a unique native checkpoint')
        if set(inputs)&written:fail('Read parameter is mutated by the walker')
        for name in caches:
            if [m for n,m in mutations if n==name] != ['subscript']:fail('Query memo has other operations or definitions')
        for d in dedups:
            if [m for name,m in mutations if name==d['container']] != [d['mutation']]:fail('Dedup set has other writes')
        for rule in rules:
            if rule.get('edge_visit') and not rule['traversal']:
                fail('Edge result is not used directly for visit')
            # Query memo population is conditional, but its path shape is not.
            if rule['conditional'] and not any(c['rule']==rule['rule_id'] for c in caches.values()):
                conditional=True
        first=handlers[0]
        if edge_handlers and conditional:
            fail('Conditional edge visit feedback requires a separate proof')
        identity=hashlib.sha256(_text(arch).encode()).hexdigest()
        result = dict(version=1,kind='output_tree',traversal='visit_dependencies',source_digest=identity,
            ability=first['ability'],source_type=first['source_type'],handlers=handlers,rules=rules,visits=visits,
            model_inputs={k:v for k,v in own.items() if v in ('str','int','bool','float') and k not in written},
            self_inputs=inputs,private_fields={k:v for k,v in own.items() if k not in inputs},
            primitive_fields=required,builtins=sorted(builtins),memo_fields=caches,dedup_fields=dedups,
            conditional=conditional,max_depth=64,min_expected_visits=0.2,exit_abilities=[],
            dependency_proof='Read-only current-origin paths; query-list aliases and scalar-key sorting preserve membership; native control/queue/cache/effects remain authoritative')
        if predicates:
            result['native_predicates']=predicates
        if edge_handlers:
            result['edge_handlers']=edge_handlers
        if native_batches:
            result['native_batches']=native_batches
        if probes:
            result['probe_edge_type']=probes[0]['edge_probe']['hops'][0][0]
            hint = _probe_depth_hint(AccessCompiler.body(node_methods[0]), probes[0],
                                     own, written, text, py, u)
            if hint:
                result['probe_depth_hint'] = hint
        if native_batches or probes:
            # A single homogeneous front-inserting site yields native preorder.
            if conditional and len(rules)==len(handlers)==1 and front_insertions=={0}:
                result['depth_profile']=True
        return result
    except (ValueError,SyntaxError,AttributeError,TypeError,KeyError,IndexError) as exc:
        if diagnostics is not None:diagnostics.append(str(exc))
        return None
