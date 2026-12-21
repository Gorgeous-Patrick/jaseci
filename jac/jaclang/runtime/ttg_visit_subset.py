"""Read-only native predicates and order-preserving subsets of a query.

These proofs license speculation only. Neither the predicate nor membership
in the resulting list is evaluated by the database.
"""
import ast


def filtered_loop(items, pos, env, py, text, u):
    """Recognize fresh list + one loop + optional empty exit / batch + visit.

    Reject every other reference to the list, including aliases, reads before
    construction, extra mutations, rebinding and reuse after visit.
    """
    loop = items[pos]
    if pos == 0 or not isinstance(loop.collection, u.Name):
        return None
    init = items[pos - 1]
    if not (isinstance(init, u.Assignment) and len(init.target) == 1
            and isinstance(init.target[0], u.Name) and text(init.value).replace(' ', '') == '[]'):
        return None
    dest = init.target[0].value
    if dest in (loop.target.value, loop.collection.value) or env.get(dest) != 'safe':
        return None
    body = list(loop.body)
    while body and isinstance(body[-1], u.IfStmt) and body[-1].else_body is None:
        body = list(body[-1].body)
    if not body or not isinstance(body[-1], u.ExprStmt):
        return None
    call = py(body[-1])
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name) and call.func.value.id == dest
            and call.func.attr == 'append' and not call.keywords and len(call.args) == 1
            and isinstance(call.args[0], ast.Name) and call.args[0].id == loop.target.value):
        return None
    # Count syntactic uses, not strings in comments or literals. Each allowed
    # statement has precisely one, at a position checked here or by the caller.
    def occurrences(stmt):
        return sum(n.value == dest for n in stmt.get_all_sub_nodes(u.Name))
    if sum(occurrences(s) for s in items[:pos + 1]) != 2:
        raise ValueError('Filtered frontier aliased or mutated')
    visited = False
    for stmt in items[pos + 1:]:
        count = occurrences(stmt)
        if not count:
            continue
        if visited or count != 1:
            raise ValueError('Ambiguous filtered frontier use')
        if isinstance(stmt, u.VisitStmt) and isinstance(stmt.target, u.Name) and stmt.target.value == dest:
            visited = True
            continue
        if isinstance(stmt, u.IfStmt) and stmt.else_body is None:
            cond = py(stmt.condition)
            if (isinstance(cond, ast.UnaryOp) and isinstance(cond.op, ast.Not)
                    and isinstance(cond.operand, ast.Name) and cond.operand.id == dest
                    and len(stmt.body) == 1 and text(stmt.body[0]) == 'return'):
                continue
            candidates = list(stmt.body)
        else:
            candidates = [stmt]
        if any(isinstance(s, u.Assignment) and isinstance(s.value, u.EdgeRefTrailer)
               and s.value.chain and isinstance(s.value.chain[0], u.Name)
               and s.value.chain[0].value == dest for s in candidates):
            continue  # full batch and consumer proof in compile_visit_certificate
        raise ValueError('Filtered frontier escapes')
    if not visited:
        raise ValueError('Filtered frontier lacks a visit')
    return dest, body[-1]


def prove_predicate(method, call, env, py, text, u, field, own, builtins):
    """Closed Boolean guards and early returns. No helper dispatch in SQL."""
    sig = method.signature
    params = list(sig.params)
    if (call.keywords or len(call.args) != len(params) or not params
            or sig.varargs or sig.kwargs or sig.kwonlyargs or sig.posonly_params
            or text(sig.return_type) != 'bool' or getattr(method, 'decorators', None)
            or getattr(method, 'is_async', False) or getattr(method, 'is_static', False)):
        raise ValueError('Unproved visit predicate signature')
    local = {}
    for param, arg in zip(params, call.args):
        name = param.name.value
        if (name in ('self', 'here', 'any') or not isinstance(arg, ast.Name)
                or arg.id not in env):
            raise ValueError('Unproved visit predicate argument')
        kind = env[arg.id]
        annotation = text(param).replace(' ', '')
        if isinstance(kind, tuple) and kind[0] == 'node':
            declared = kind[1]
        elif kind == 'optional_strings':
            declared = 'list[str]|None'
        elif kind == 'strings':
            declared = 'list[str]'
        else:
            raise ValueError('Visit predicate requires a node or checked strings')
        if annotation != name + ':' + declared:
            raise ValueError('Visit predicate type mismatch')
        local[name] = kind

    def boolean(n):
        if isinstance(n, ast.Constant) and type(n.value) is bool:
            return
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            k = local.get(n.value.id)
            if n.value.id == 'self' and own.get(n.attr) == 'bool':
                return
            if isinstance(k, tuple) and k[0] == 'node' and field(k[1], n.attr) == 'bool':
                return
        if isinstance(n, ast.BoolOp):
            for sub in n.values:
                boolean(sub)
            return
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return boolean(n.operand)
        if (isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Is, ast.IsNot))
                and isinstance(n.left, ast.Name) and local.get(n.left.id) == 'optional_strings'
                and isinstance(n.comparators[0], ast.Constant) and n.comparators[0].value is None):
            return
        if (isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.In, ast.NotIn))
                and isinstance(n.left, ast.Constant) and type(n.left.value) is str
                and isinstance(n.comparators[0], ast.Name)
                and local.get(n.comparators[0].id) in ('strings', 'optional_strings')):
            return
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'any'
                and len(n.args) == 1 and not n.keywords and isinstance(n.args[0], ast.GeneratorExp)
                and len(n.args[0].generators) == 1):
            gen = n.args[0].generators[0]
            test = n.args[0].elt
            if (not gen.is_async and not gen.ifs and isinstance(gen.target, ast.Name)
                    and gen.target.id != 'self' and isinstance(gen.iter, ast.Name)
                    and local.get(gen.iter.id) in ('strings', 'optional_strings')
                    and isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.In)
                    and isinstance(test.left, ast.Name) and test.left.id == gen.target.id
                    and isinstance(test.comparators[0], ast.Attribute)
                    and isinstance(test.comparators[0].value, ast.Name)
                    and test.comparators[0].value.id == 'self'
                    and own.get(test.comparators[0].attr) == 'list[str]'):
                builtins.add('any')
                return
        raise ValueError('Unproved native predicate expression')

    body = list(method.body)
    if not body or not isinstance(body[-1], u.ReturnStmt):
        raise ValueError('Predicate must end in a return')
    for stmt in body[:-1]:
        if not (isinstance(stmt, u.IfStmt) and stmt.else_body is None and len(stmt.body) == 1
                and isinstance(stmt.body[0], u.ReturnStmt)):
            raise ValueError('Effectful native predicate')
        boolean(py(stmt.condition))
        boolean(py(stmt.body[0].expr))
    boolean(py(body[-1].expr))
    return dict(line=method.loc.first_line, args=['self', *local])
