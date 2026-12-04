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
                                *, exiting=False):
    """Compile a closed native-output grammar and auditable effect sets."""
    from jaclang.compiler.frontend import unitree as u
    self_fields, node_fields, calls, reads, writes = set(), set(), set(), set(), set()
    node_variables = {'here'}

    def expression(node):
        result = expression_summary(text(node).strip().rstrip(';'))
        reads.update(result['reads']); calls.update(result['calls'])
        for read in result['reads']:
            owner, field = read.split('.', 1)
            if owner == 'self': self_fields.add(field)
            elif owner in node_variables: node_fields.add(field)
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

    def statements(body, inside_loop=False):
        result = []
        for stmt in body:
            if isinstance(stmt, u.Assignment) and len(stmt.target) == 1 and stmt.value is not None:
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
                            body=statements(stmt.body, inside_loop))
                if stmt.else_body is not None:
                    other = stmt.else_body
                    item['else_body'] = statements([other] if isinstance(other, u.IfStmt) else other.body, inside_loop)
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
                    reads.update(arg['reads']); calls.update(arg['calls'])
                    for read in arg['reads']:
                        owner, member = read.split('.', 1)
                        if owner == 'self': self_fields.add(member)
                        elif owner in node_variables: node_fields.add(member)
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
    return dict(effects=effects, self_fields=sorted(self_fields), node_fields=sorted(node_fields),
                calls=sorted(calls), reads=sorted(reads), writes=sorted(writes),
                graph_writes=False, queue_effects=False, unknown_effects=False,
                proof='Native output only; exact types, ownership and call bindings require runtime validation')
