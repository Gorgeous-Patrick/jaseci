"""Closed structural certificates for two recursive read-helper grammars.

Names are inferred from the AST, never matched against application names.
This prototype accepts a visited DFS membership helper or an attribute-set
parent helper. Every statement is checked; arbitrary conditions and effects
have no optimistic fallback. Native statements are not rewritten.
"""
import ast
import hashlib
import json
import re


def compile_recursive_call_certificate(arch, helper):
    from jaclang.compiler.frontend import unitree as u
    from jaclang.runtime.ttg_access_graph import text
    from jaclang.runtime.ttg_access_plan import AccessCompiler
    try:
        def fail():
            raise ValueError('Outside closed recursive helper grammar')

        def require(condition):
            if not condition:
                fail()

        def py(node):
            return ast.parse(text(node).strip().rstrip(';'), mode='eval').body

        def same(node, source):
            require(ast.dump(py(node), include_attributes=False) ==
                    ast.dump(ast.parse(source, mode='eval').body, include_attributes=False))

        def location(node):
            return dict(file=node.loc.mod_path, line=node.loc.first_line, column=node.loc.col_start)

        def annotation(node):
            value = text(node).strip().lstrip(':').strip().replace(' ', '')
            return 'str | None' if value in ('str|None', 'None|str') else value

        def fields(node):
            return {v.name.value: annotation(v.type_tag) for v in node.get_has_vars()}

        def stmts(body):
            return [s for s in body if not isinstance(s, u.Semi)]

        require(arch.arch_type.value == 'walker' and helper in arch.get_methods())
        require(isinstance(helper.signature, u.FuncSignature) and not helper.decorators)
        name = helper.py_resolve_name()
        require(sum(a.py_resolve_name() == name for a in arch.get_methods()) == 1)
        params = helper.signature.get_parameters()
        require(len(params) == 1 and annotation(params[0].type_tag).isidentifier())
        require(params[0].unpack is None and params[0].value is None)
        origin, source_type = params[0].name.value, annotation(params[0].type_tag)
        module = arch.find_parent_of_type(u.Module)
        declarations = {}
        for item in module.get_all_sub_nodes(u.Archetype):
            if item.arch_type.value == 'node':
                require(item.name.value not in declarations)
                declarations[item.name.value] = fields(item)
        require(source_type in declarations)
        self_fields, private, inputs, needed = fields(arch), {}, {}, {}
        body = stmts(AccessCompiler.body(helper))
        require(len(body) == 6)
        locals_ = set()

        def local(value):
            require(isinstance(value, u.Name))
            name_ = value.value
            require(name_ not in locals_ and name_ not in ('self', 'here', 'root', '__class__', 'len', 'set', 'ValueError'))
            locals_.add(name_)
            return name_

        locals_.add(origin)
        require(origin not in ('self', 'here', 'root', '__class__', 'len', 'set', 'ValueError'))

        def node_field(typ, field, kind):
            require(declarations.get(typ, {}).get(field) == kind)
            needed.setdefault(typ, {})[field] = kind

        def self_field(field, kind, mutable=False):
            require(self_fields.get(field) == kind)
            (private if mutable else inputs)[field] = kind

        def append(statement, variable, typ):
            call = py(statement)
            require(isinstance(call, ast.Call) and not call.keywords and len(call.args) == 1)
            receiver = call.func
            require(isinstance(receiver, ast.Attribute) and receiver.attr == 'append')
            require(isinstance(receiver.value, ast.Attribute) and isinstance(receiver.value.value, ast.Name)
                    and receiver.value.value.id == 'self')
            value = call.args[0]
            require(isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == variable)
            self_field(receiver.value.attr, 'list[str]', True)
            node_field(typ, value.attr, 'str')
            return value.attr

        rules = []

        def query(statement, variable, typ, parent=None):
            require(isinstance(statement, u.Assignment) and len(statement.target) == 1 and statement.aug_op is None)
            target = local(statement.target[0])
            q = statement.value
            require(isinstance(q, u.EdgeRefTrailer) and not q.edges_only and not q.is_async)
            require(len(q.chain) == 3 and text(q.chain[0]).strip() == variable)
            edge, node = q.chain[1:]
            require(isinstance(edge, u.EdgeOpRef) and isinstance(node, u.FilterCompr))
            require(edge.filter_cond is not None and isinstance(edge.filter_cond.f_type, u.Name)
                    and not edge.filter_cond.compares and isinstance(node.f_type, u.Name))
            target_type = node.f_type.value
            require(target_type in declarations)
            predicates = []
            for pred in node.compares:
                require(isinstance(pred, u.CompareExpr) and isinstance(pred.left, u.Name)
                        and len(pred.rights) == len(pred.ops) == 1 and pred.ops[0].value == '==')
                val = py(pred.rights[0])
                if isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id == 'self':
                    kind = self_fields.get(val.attr)
                    require(kind in ('str', 'bool', 'int'))
                    self_field(val.attr, kind)
                    spec = ['input', val.attr]
                else:
                    require(isinstance(val, ast.Constant) and type(val.value) in (str, bool, int))
                    kind, spec = type(val.value).__name__, ['constant', val.value]
                node_field(target_type, pred.left.value, kind)
                predicates.append([pred.left.value, '==', spec, kind])
            rid = len(rules)
            rules.append(dict(rule_id=rid, source_type=typ,
                              hops=[[edge.filter_cond.f_type.value, target_type, int(edge.edge_dir.value)]],
                              predicates=predicates, origin_rule=parent, conditional_transition=False))
            needed.setdefault(typ, {}); needed.setdefault(target_type, {})
            return target, target_type, rid

        def guard(statement, condition):
            require(isinstance(statement, u.IfStmt) and statement.else_body is None)
            same(statement.condition, condition)
            children = stmts(statement.body)
            require(len(children) == 1)
            raised = ast.parse(text(children[0]).strip().rstrip(';')).body
            require(len(raised) == 1 and isinstance(raised[0], ast.Raise) and raised[0].cause is None)
            exc = raised[0].exc
            require(isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) and exc.func.id == 'ValueError'
                    and not exc.keywords and len(exc.args) == 1 and isinstance(exc.args[0], ast.Constant)
                    and type(exc.args[0].value) is str)

        if isinstance(body[0], u.IfStmt):
            first = body[0]
            require(first.else_body is None and len(stmts(first.body)) == 1)
            require(text(stmts(first.body)[0]).strip().rstrip(';').strip() == 'return')
            cond = py(first.condition)
            require(isinstance(cond, ast.Compare) and len(cond.ops) == 1 and isinstance(cond.ops[0], ast.In))
            key, seen = cond.left, cond.comparators[0]
            require(isinstance(key, ast.Attribute) and isinstance(key.value, ast.Name) and key.value.id == origin)
            require(isinstance(seen, ast.Attribute) and isinstance(seen.value, ast.Name) and seen.value.id == 'self')
            node_field(source_type, key.attr, 'str'); self_field(seen.attr, 'set[str]', True)
            same(body[1], f'self.{seen.attr}.add({origin}.{key.attr})')
            append(body[2], origin, source_type)
            members, member_type, rid = query(body[3], origin, source_type)
            require(not rules[0]['predicates'])
            sort_text = re.sub(r'\s+', '', text(body[4]).strip().rstrip(';'))
            match = re.fullmatch(re.escape(members) + r'\.sort\(key=lambda\((\w+):' + re.escape(member_type) + r'\)\{\1\.(\w+);\}\)', sort_text)
            require(match is not None)
            node_field(member_type, match.group(2), 'int')
            loop = body[5]
            require(isinstance(loop, u.InForStmt) and loop.else_body is None)
            same(loop.collection, members)
            member = local(loop.target)
            inner = stmts(loop.body)
            require(len(inner) == 6)
            children, child_type, rid = query(inner[0], member, member_type, 0)
            require(child_type == source_type and not rules[1]['predicates'])
            guard(inner[1], f'len({children}) != 1')
            selected = inner[2]
            require(isinstance(selected, u.Assignment) and len(selected.target) == 1 and selected.aug_op is None)
            child = local(selected.target[0]); same(selected.value, f'{children}[0]')
            append(inner[3], member, member_type); append(inner[4], child, source_type)
            branch = inner[5]
            require(isinstance(branch, u.IfStmt) and branch.else_body is None and len(stmts(branch.body)) == 1)
            test = py(branch.condition)
            require(isinstance(test, ast.Attribute) and isinstance(test.value, ast.Name) and test.value.id == child)
            node_field(source_type, test.attr, 'bool')
            same(stmts(branch.body)[0], f'self.{name}({child})')
            target, first_read, successor_bool = 'activation', body[3], test.attr
            require(annotation(helper.signature.return_type) == 'None')
        else:
            append(body[0], origin, source_type)
            attrs, attr_type, _ = query(body[1], origin, source_type)
            assignment = body[2]
            require(isinstance(assignment, u.Assignment) and len(assignment.target) == 1 and assignment.aug_op is None)
            values = local(assignment.target[0]); same(assignment.value, 'set()')
            loop = body[3]
            require(isinstance(loop, u.InForStmt) and loop.else_body is None and len(stmts(loop.body)) == 1)
            same(loop.collection, attrs); attribute = local(loop.target)
            add = py(stmts(loop.body)[0])
            require(isinstance(add, ast.Call) and not add.keywords and len(add.args) == 1)
            require(isinstance(add.func, ast.Attribute) and isinstance(add.func.value, ast.Name)
                    and add.func.value.id == values and add.func.attr == 'add')
            val = add.args[0]
            require(isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id == attribute)
            node_field(attr_type, val.attr, 'str')
            branch = body[4]
            require(isinstance(branch, u.IfStmt) and branch.else_body is None)
            cond = py(branch.condition)
            require(isinstance(cond, ast.BoolOp) and isinstance(cond.op, ast.And) and len(cond.values) == 2)
            left, right = cond.values
            require(isinstance(left, ast.BoolOp) and isinstance(left.op, ast.Or) and len(left.values) == 2)
            aggregate = left.values[1]
            require(isinstance(aggregate, ast.Attribute) and isinstance(aggregate.value, ast.Name) and aggregate.value.id == 'self')
            require(isinstance(right, ast.Compare) and isinstance(right.left, ast.Attribute)
                    and isinstance(right.left.value, ast.Name) and right.left.value.id == origin)
            parent_field = right.left.attr
            same(branch.condition, f'(not {values} or self.{aggregate.attr}) and {origin}.{parent_field} is not None')
            self_field(aggregate.attr, 'bool'); node_field(source_type, parent_field, 'str | None')
            inner = stmts(branch.body); require(len(inner) == 4)
            append(inner[0], origin, source_type)
            parents, parent_type, _ = query(inner[1], origin, source_type)
            require(parent_type == source_type and not rules[1]['predicates'])
            check = py(inner[2].condition)
            require(isinstance(check, ast.BoolOp) and isinstance(check.op, ast.Or) and len(check.values) == 2)
            comparison = check.values[1]
            require(isinstance(comparison, ast.Compare) and isinstance(comparison.left, ast.Attribute))
            key = comparison.left.attr
            node_field(source_type, key, 'str')
            guard(inner[2], f'len({parents}) != 1 or {parents}[0].{key} != {origin}.{parent_field}')
            same(inner[3], f'{values}.update(self.{name}({parents}[0]))')
            require(text(body[5]).strip().rstrip(';').strip() == 'return ' + values)
            require(annotation(helper.signature.return_type) == 'set[str]')
            rules[1]['conditional_transition'] = True
            target, first_read, successor_bool = 'continuation', body[1], None
        require(not (set(private) & set(inputs)))
        semantic = dict(owner=arch.name.value, helper=name, body=text(helper), rules=rules,
                        self_inputs=inputs, private_fields=private, primitive_fields=needed)
        digest = hashlib.sha256(json.dumps(semantic, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return dict(version=1, helper_name=name, origin_arg=origin, source_type=source_type,
                    source_digest=digest, forecast_target=target, entry_location=location(body[0]),
                    first_read_location=location(first_read), rules=rules, successor_rule=1,
                    successor_bool_field=successor_bool, self_inputs=inputs, private_fields=private,
                    primitive_fields=needed, native_body_preserved=True,
                    proof='Closed whole-body read-helper grammar; runtime method, storage, primitive, ACL and path proofs required')
    except (ValueError, SyntaxError, AttributeError, TypeError, KeyError, IndexError):
        return None
