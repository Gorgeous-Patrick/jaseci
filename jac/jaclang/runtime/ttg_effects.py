"""Closed read/write summaries for native output operations.

These summaries license moving graph *reads*, never moving or removing native
effects. Syntax is a necessary condition: exact primitive storage, builtin
bindings, constructor purity and ownership must still be checked at runtime.
Unknown calls and graph/aliased writes have no optimistic default summary.
"""
import ast
import re


PURE_BUILTINS = frozenset(('jid', 'len', 'max', 'min'))


def expression_summary(source):
    """Return syntactic reads/calls, rejecting executable expression features."""
    tree = ast.parse(source, mode='eval').body
    allowed = (ast.Expression, ast.Constant, ast.Name, ast.Attribute, ast.Load,
               ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.UnaryOp, ast.Not,
               ast.UAdd, ast.USub, ast.Compare, ast.Eq, ast.NotEq, ast.Lt,
               ast.LtE, ast.Gt, ast.GtE, ast.BoolOp, ast.And, ast.Or,
               ast.Call, ast.keyword, ast.Dict, ast.List, ast.Tuple)
    reads, calls = set(), set()
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            raise ValueError('Expression has unproved effects: ' + type(node).__name__)
        if isinstance(node, ast.Attribute):
            if (not isinstance(node.value, ast.Name)
                    and not (node.attr == 'get' and isinstance(node.value, ast.Attribute)
                             and isinstance(node.value.value, ast.Name) and node.value.value.id == 'self')):
                raise ValueError('Nested/aliased attribute access')
            if isinstance(node.value, ast.Name): reads.add(node.value.id + '.' + node.attr)
        if isinstance(node, ast.Dict) and any(key is None for key in node.keys):
            raise ValueError('Mapping unpacking can execute unknown code')
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                calls.add(node.func.id)
                # Unknown bare names are only potential record constructors;
                # their exact initializer is checked without executing it.
                if node.func.id not in PURE_BUILTINS and (node.args or not node.keywords):
                    raise ValueError('Call has no closed effect summary')
            elif not (isinstance(node.func, ast.Attribute) and node.func.attr == 'get'):
                raise ValueError('Method has no closed effect summary')
    return dict(expression=ast.unparse(tree), reads=sorted(reads), calls=sorted(calls))


def summarize_output_statements(items, text, path_spec, recurrence_path,
                                *, exiting=False, leaf_access=None):
    """Compile a closed native-output grammar and auditable effect sets."""
    from jaclang.compiler.frontend import unitree as u
    self_fields, node_fields, calls, reads, writes = set(), set(), set(), set(), set()
    node_variables = {'here'}
    query_variables, leaf_variables, leaf_fields = {}, {}, {}

    def record_reads(values):
        reads.update(values)
        for read in values:
            owner, field = read.split('.', 1)
            if owner == 'self': self_fields.add(field)
            elif owner in node_variables: node_fields.add(field)
            elif owner in leaf_variables:
                leaf_fields.setdefault(leaf_variables[owner], set()).add(field)

    def expression(node):
        result = expression_summary(text(node).strip().rstrip(';'))
        record_reads(result['reads']); calls.update(result['calls'])
        return result['expression']

    def target(node):
        source = text(node).strip()
        value = ast.parse(source, mode='eval').body
        if isinstance(value, ast.Name):
            return ast.unparse(value)
        if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == 'self':
            self_fields.add(value.attr); writes.add('self.' + value.attr)
            return ast.unparse(value)
        if (isinstance(value, ast.Subscript) and isinstance(value.value, ast.Attribute)
                and isinstance(value.value.value, ast.Name) and value.value.value.id == 'self'):
            self_fields.add(value.value.attr); writes.add('self.' + value.value.attr)
            expression_summary(ast.unparse(value.slice))
            return ast.unparse(value)
        raise ValueError('Graph or aliased write')

    def statements(body, inside_loop=False, nested=False):
        result = []
        read_prefix = leaf_access is not None and not inside_loop and not exiting and not nested
        for stmt in body:
            if (isinstance(stmt, u.Assignment) and len(stmt.target) == 1
                    and isinstance(stmt.value, u.EdgeRefTrailer) and leaf_access is not None):
                if not read_prefix or not isinstance(stmt.target[0], u.Name) or stmt.aug_op is not None:
                    raise ValueError('Leaf reads must be unconditional local prefix assignments')
                name = text(stmt.target[0]).strip()
                rule = leaf_access(stmt.value)
                query_variables[name] = rule['hops'][0][1]
                leaf_fields.setdefault(query_variables[name], set())
                result.append(dict(kind='read', target=name, node_type=query_variables[name], rule_id=rule['rule_id']))
                continue
            read_prefix = False
            if isinstance(stmt, u.Assignment) and len(stmt.target) == 1 and stmt.value is not None:
                # Selecting an already read object does not dispatch a visit.
                # Preserve native indexing/exception behavior; this is a type
                # proof only, never an evaluation of the business expression.
                value = ast.parse(text(stmt.value).strip().rstrip(';'), mode='eval').body
                if leaf_access is not None and isinstance(value, ast.Subscript):
                    if (not isinstance(stmt.target[0], u.Name) or stmt.aug_op is not None
                            or not isinstance(value.value, ast.Name) or value.value.id not in query_variables
                            or not isinstance(value.slice, ast.Constant) or type(value.slice.value) is not int
                            or not 0 <= value.slice.value <= 2047):
                        raise ValueError('Unproved leaf result selection')
                    name = text(stmt.target[0]).strip()
                    leaf_variables[name] = query_variables[value.value.id]
                    result.append(dict(kind='select_read', target=name, query=value.value.id, index=value.slice.value))
                    continue
                left, right = target(stmt.target[0]), expression(stmt.value)
                if stmt.aug_op is not None:
                    op = stmt.aug_op.value
                    if op not in ('+=', '-=', '*=') or not re.fullmatch(r'self\.\w+', left):
                        raise ValueError('Unproved augmented write')
                    reads.add(left)
                    right = '(' + left + ') ' + op[:-1] + ' (' + right + ')'
                result.append(dict(kind='assign', left=left, right=right))
            elif isinstance(stmt, u.IfStmt):
                # A branch may choose output computations, but no branch here
                # can contain a Visit, cancellation or unsummarized effect.
                item = dict(kind='if', condition=expression(stmt.condition),
                            body=statements(stmt.body, inside_loop, True))
                if stmt.else_body is not None:
                    other = stmt.else_body
                    item['else_body'] = statements([other] if isinstance(other, u.IfStmt) else other.body, inside_loop, True)
                result.append(item)
            elif isinstance(stmt, u.InForStmt) and not inside_loop and not exiting:
                if (not isinstance(stmt.target, u.Name) or stmt.else_body is not None
                        or path_spec(stmt.collection) != recurrence_path):
                    raise ValueError('Output loop differs from deterministic visit')
                name = text(stmt.target).strip(); node_variables.add(name)
                result.append(dict(kind='for', target=name, body=statements(stmt.body, True)))
            elif isinstance(stmt, u.ReportStmt) and exiting:
                result.append(dict(kind='report', value=expression(stmt.expr)))
            else:
                source = text(stmt).strip().rstrip(';')
                if leaf_access is not None and source.startswith('raise '):
                    raised = ast.parse(source).body
                    if (len(raised) != 1 or not isinstance(raised[0], ast.Raise) or raised[0].cause is not None
                            or not isinstance(raised[0].exc, ast.Call) or not isinstance(raised[0].exc.func, ast.Name)
                            or raised[0].exc.func.id != 'ValueError' or raised[0].exc.keywords
                            or len(raised[0].exc.args) != 1 or not isinstance(raised[0].exc.args[0], ast.Constant)
                            or type(raised[0].exc.args[0].value) is not str):
                        raise ValueError('Unproved leaf abort')
                    calls.add('ValueError'); result.append(dict(kind='abort'))
                    continue
                if exiting:
                    source = re.sub(r'lambda\s*\(\s*(\w+)\s*:\s*\w+\s*\)\s*\{\s*\1\s*\.\s*(\w+)\s*;?\s*\}', r'lambda \1: \1.\2', source)
                value = ast.parse(source, mode='eval').body
                if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                        and isinstance(value.func.value, ast.Attribute)
                        and isinstance(value.func.value.value, ast.Name)
                        and value.func.value.value.id == 'self'):
                    raise ValueError('Statement has no closed effect summary')
                field = value.func.value.attr
                self_fields.add(field); writes.add('self.' + field)
                if value.func.attr == 'append' and len(value.args) == 1 and not value.keywords:
                    arg = expression_summary(ast.unparse(value.args[0]))
                    record_reads(arg['reads']); calls.update(arg['calls'])
                    result.append(dict(kind='append', field=field, value=ast.unparse(value)))
                elif (exiting and value.func.attr == 'sort' and not value.args and len(value.keywords) == 1
                      and value.keywords[0].arg == 'key' and isinstance(value.keywords[0].value, ast.Lambda)):
                    key = value.keywords[0].value
                    if not (len(key.args.args) == 1 and isinstance(key.body, ast.Attribute)
                            and isinstance(key.body.value, ast.Name) and key.body.value.id == key.args.args[0].arg):
                        raise ValueError('Unproved output sort key')
                    result.append(dict(kind='sort', field=field, key=key.body.attr))
                else:
                    raise ValueError('Method has no closed effect summary')
        return result

    effects = statements(items)
    result = dict(effects=effects, self_fields=sorted(self_fields), node_fields=sorted(node_fields),
                calls=sorted(calls), reads=sorted(reads), writes=sorted(writes),
                graph_writes=False, queue_effects=False, unknown_effects=False,
                proof='Native output only; exact types, ownership and call bindings require runtime validation')
    if leaf_fields:
        result['leaf_fields'] = {name: sorted(fields) for name, fields in leaf_fields.items()}
    return result
