"""Closed scalar guards for visit regions; no application expressions execute in SQL.

Only exact int/string/bool comparisons and Boolean composition are translated.
Opaque private control stays native. NOT EXISTS is licensed separately by a
compiler-proved early-exit loop over one complete query result.
"""
import ast
import json


def parse_guard(expr, node_name, node_type, field_type, own, inputs):
    def operand(n):
        if isinstance(n, ast.Constant) and type(n.value) in (str, int, bool):
            return ['constant', n.value], type(n.value).__name__
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            if n.value.id == node_name:
                typ=field_type(node_type,n.attr)
                if typ in ('str','int','bool'):return ['node',n.attr],typ
            if n.value.id == 'self' and own.get(n.attr) in ('str','int','bool'):
                inputs[n.attr]=own[n.attr]
                return ['input',n.attr],own[n.attr]
        raise ValueError('Not a closed scalar guard')
    def compile(n):
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,ast.Not):return ['not',compile(n.operand)]
        if isinstance(n,ast.BoolOp):return ['and' if isinstance(n.op,ast.And) else 'or',[compile(v) for v in n.values]]
        if isinstance(n,ast.Compare):
            values=[operand(v) for v in [n.left]+n.comparators];parts=[]
            ops={ast.Eq:'==',ast.NotEq:'!=',ast.Lt:'<',ast.LtE:'<=',ast.Gt:'>',ast.GtE:'>='}
            for (left,lt),op,(right,rt) in zip(values,n.ops,values[1:]):
                token=ops.get(type(op))
                if token is None or lt!=rt or (token not in ('==','!=') and lt!='int'):raise ValueError('Unsafe guard comparison')
                parts.append(['compare',token,left,right])
            return parts[0] if len(parts)==1 else ['and',parts]
        raise ValueError('Opaque guard')
    try:return compile(expr)
    except ValueError:return None


def guard_sql(guard, props, origin, parameter, path):
    def value(v):
        if v[0]=='node':return props+"->'archetype'->"+parameter(v[1])
        if v[0]=='input':return 'CAST(:input_'+v[1]+' AS jsonb)'
        if v[0]=='constant':return 'CAST('+parameter(json.dumps(v[1]))+' AS jsonb)'
        raise ValueError('Unknown guard value')
    kind=guard[0]
    if kind=='compare':return '('+value(guard[2])+{'==':'=','!=':'<>','<':'<','<=':'<=','>':'>','>=':'>='}[guard[1]]+value(guard[3])+')'
    if kind=='not':return '(NOT '+guard_sql(guard[1],props,origin,parameter,path)+')'
    if kind in ('and','or'):return '('+(' AND ' if kind=='and' else ' OR ').join(guard_sql(v,props,origin,parameter,path) for v in guard[1])+')'
    if kind=='not_exists':
        return '(NOT EXISTS (SELECT 1 FROM ('+path(origin,guard[1])+') guard_match WHERE '+guard_sql(guard[2],'guard_match.target_props',origin,parameter,path)+'))'
    raise ValueError('Unknown closed guard')


def guard_value(guard, props, origin, inputs, groups, identities):
    def value(v):return props[v[1]] if v[0]=='node' else inputs[v[1]] if v[0]=='input' else v[1]
    kind=guard[0]
    if kind=='compare':
        a,b=value(guard[2]),value(guard[3]);op=guard[1]
        return {'==':lambda:a==b,'!=':lambda:a!=b,'<':lambda:a<b,'<=':lambda:a<=b,'>':lambda:a>b,'>=':lambda:a>=b}[op]()
    if kind=='not':return not guard_value(guard[1],props,origin,inputs,groups,identities)
    if kind in ('and','or'):
        vals=[guard_value(v,props,origin,inputs,groups,identities) for v in guard[1]]
        return all(vals) if kind=='and' else any(vals)
    if kind=='not_exists':
        key=(origin,guard[1])
        if key not in groups:raise ValueError('Guard lacks its complete prerequisite query')
        return not any(guard_value(guard[2],identities[target][2],origin,inputs,groups,identities)
                       for target,*_ in groups[key])
    raise ValueError('Unknown closed guard')
