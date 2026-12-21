"""A typed multi-block read worklist in ONE ID statement, then ONE payload batch.

The worklist deduplicates fetch origins, not native activations. It preserves
complete native query branches and edge order. Pruned origins have no rows and
therefore no cache entries. All business control and sorting stay native.
"""
import json
from uuid import UUID


def compile_visit_templates(certificate):
    from jaclang.runtime.graph_query import GraphQuery, QHop, QPred
    from jaclang.data.sqlcompile import compile_query
    from jaclang.runtime.ttg_visit_guards import guard_sql
    cert = dict(certificate, templates={}, native_rules={}, origin_markers=True)
    probe = cert['rules'][0].get('edge_probe')
    edge_proof = bool(cert.get('edge_handlers') or probe)
    for gated in (False, True):
        mode = 'gated' if gated else 'open'
        params = {}
        slots = [['origin','uuid',False],['row_limit','bigint',False],['max_depth','bigint',False],
                 ['min_expected_visits','double precision',False]]
        slots += [['input_'+k,'text',False] for k in cert['self_inputs']]
        slots += [['module_'+str(i),'text',False] for i,_ in enumerate(cert['primitive_fields'])]
        slots += [['mean_'+str(v['rule_id']),'double precision',False] for v in cert['visits']]
        if cert.get('depth_profile'):
            slots.append(['depth_means','text',False])
        if gated:slots += [['actor_uuid','uuid',False],['actor_text','text',False]]
        types = {name:i for i,name in enumerate(cert['primitive_fields'])}
        def param(v):
            key='p'+str(len(params));params[key]=v;return ':'+key
        def value(v):
            return 'CAST(:input_'+v[1]+' AS jsonb)' if v[0]=='input' else 'CAST('+param(json.dumps(v[1]))+' AS jsonb)'
        def dispatch(alias,typ):
            return f'{alias}.arch_type={param(typ)} AND {alias}.arch_module=:module_{types[typ]}'
        def path(origin,rule):
            et,nt,direction=rule['hops'][0]
            forward,backward=f'e.src={origin}',f'e.dst={origin}'
            direction_sql=f'({forward} OR {backward})' if direction==3 else f'({backward if direction==1 else forward} OR (e.undirected AND {forward if direction==1 else backward}))'
            terms=["e.kind='EdgeAnchor'",direction_sql,"n.kind='NodeAnchor'"]
            for alias,name in [('e',et),('n',nt)]:
                if name is None:continue
                p=param(name);terms.append(f'({alias}.arch_type={p} OR {alias}.arch_type IN (SELECT type_name FROM graph_types WHERE ancestor={p}))')
            if gated:
                terms.append("(n.root_id=CAST(:actor_uuid AS uuid) OR (n.props->'access'->>'all')::int > -1 OR "
                    "(n.props->'access'->'roots'->'anchors') ? CAST(:actor_text AS text) OR "
                    "EXISTS (SELECT 1 FROM anchors ge WHERE ge.kind='EdgeAnchor' AND ge.src=CAST(:actor_uuid AS uuid) "
                    "AND (n.props->'access'->'groups'->'anchors') ? CAST(ge.dst AS text)))")
            for field,op,val,typ in rule['predicates']:
                terms.append(f"n.props->'archetype'->{param(field)} = {value(val)}")
            return ("SELECT n.id AS target_id,e.id AS edge_id,n.arch_type,n.arch_module,"
                "row_number() OVER (ORDER BY e.seq,e.id) AS ord,count(*) OVER () AS arity,n.props AS target_props "
                + (",e.arch_type AS edge_type,e.arch_module AS edge_module,e.props AS edge_props " if edge_proof else '')
                +
                f"FROM anchors e JOIN anchors n ON n.id=CASE WHEN {forward} THEN e.dst ELSE e.src END WHERE "+' AND '.join(terms))
        branches=[]
        def guards(rule,props,origin):
            return ' AND '.join(guard_sql(g,props,origin,param,
                lambda source,rid:path(source,cert['rules'][rid])) for g in rule.get('source_guards',())) or 'TRUE'
        for visit in cert['visits']:
            rule=cert['rules'][visit['rule_id']];rid=rule['rule_id']
            # Expected native executions of this visit site per activation.
            # Each candidate gets that multiplicity; SQL's candidate rows
            # account for fanout. Empty leaves must not dilute the estimate
            # by dividing a global insertion mean by a local arity.
            mean=f'CAST(:mean_{rid} AS double precision)'
            if cert.get('depth_profile'):
                mean=f'COALESCE(CAST(CAST(:depth_means AS jsonb) ->> CAST(w.depth AS integer) AS double precision),{mean})'
            coefficient=f'CASE WHEN {mean}<0 THEN 1.0 ELSE {mean} END'
            expectation=f'LEAST(1e12,f.expected * ({coefficient}))'
            target_types = [rule['hops'][0][1]] if rule['hops'][0][1] else [h['source_type'] for h in cert['handlers']]
            target_dispatch = '('+' OR '.join('('+dispatch('m',t)+')' for t in target_types)+')'
            branches.append(f'SELECT m.target_id,{expectation} AS expected FROM LATERAL ({path("f.origin_id",rule)}) m '
                f'WHERE {dispatch("s",rule["source_type"])} AND {target_dispatch} '
                f'AND {guards(rule,"s.props","f.origin_id")} '
                f'AND NOT (m.target_id=ANY(w.fetched))')
        candidate=' UNION ALL '.join(branches)
        bounded = bool(probe and cert.get('probe_depth_hint'))
        depth_column = ',w.depth' if bounded else ''
        ctes=["walk(frontier,weights,fetched,depth) AS (SELECT ARRAY[CAST(:origin AS uuid)],ARRAY[1.0::double precision],"
            "ARRAY[CAST(:origin AS uuid)],0::bigint UNION ALL SELECT nxt.ids,nxt.weights,w.fetched||nxt.ids,w.depth+1 "
            "FROM walk w CROSS JOIN LATERAL (SELECT array_agg(c.target_id ORDER BY c.target_id) AS ids,"
            "array_agg(c.expected ORDER BY c.target_id) AS weights FROM (SELECT x.target_id,LEAST(1e12,sum(x.expected)) AS expected "
            "FROM unnest(w.frontier,w.weights) f(origin_id,expected) JOIN anchors s ON s.id=f.origin_id "
            f"CROSS JOIN LATERAL ({candidate}) x GROUP BY x.target_id HAVING sum(x.expected)>=:min_expected_visits LIMIT 2049) c) nxt "
            "WHERE w.depth<:max_depth AND cardinality(nxt.ids)>0 AND cardinality(w.fetched)+cardinality(nxt.ids)<=2048)",
            f"reached AS (SELECT f.origin_id{depth_column} FROM walk w CROSS JOIN LATERAL unnest(w.frontier) f(origin_id))"]
        output=['SELECT c.origin_id,NULL::uuid AS target_id,NULL::uuid AS edge_id,'
            'NULL::text AS arch_type,NULL::text AS arch_module,NULL::bigint AS ord,NULL::bigint AS arity,'
            's.props AS source_props,NULL::jsonb AS target_props,s.arch_type AS source_type,'
            's.arch_module AS source_module,-1::bigint AS rule_id '
            + (',NULL::text AS edge_type,NULL::text AS edge_module,NULL::jsonb AS edge_props ' if edge_proof else '')
            + 'FROM reached c JOIN anchors s ON s.id=c.origin_id']
        for rule in cert['rules']:
            rid=rule['rule_id']
            output.append('SELECT c.origin_id,m.target_id,m.edge_id,m.arch_type,m.arch_module,m.ord,m.arity,'
                f's.props AS source_props,m.target_props,s.arch_type AS source_type,s.arch_module AS source_module,{rid}::bigint AS rule_id '
                + (' ,m.edge_type,m.edge_module,m.edge_props ' if edge_proof else '')
                +
                'FROM reached c JOIN anchors s ON s.id=c.origin_id '
                f'LEFT JOIN LATERAL ({path("c.origin_id",rule)}) m ON TRUE WHERE {dispatch("s",rule["source_type"])} '
                f'AND {guards(rule,"s.props","c.origin_id")}')
        if probe:
            # Probe even at the region boundary. A fetched child's outgoing
            # edges are needed by its parent, independently of visit expansion.
            ctes.append("primary_paths AS (" + " UNION ALL ".join(output) + ")")
            probe_filter = ''
            if bounded:
                slots.append(['probe_stop','bigint',False])
                probe_filter = ' AND origin_id IN (SELECT origin_id FROM reached WHERE depth < :probe_stop)'
            output = [
                "SELECT * FROM primary_paths",
                "SELECT c.origin_id,m.target_id,m.edge_id,m.arch_type,m.arch_module,m.ord,m.arity,"
                "s.props,m.target_props,s.arch_type,s.arch_module,1::bigint,m.edge_type,m.edge_module,m.edge_props "
                f"FROM (SELECT DISTINCT target_id AS origin_id FROM primary_paths WHERE target_id IS NOT NULL{probe_filter}) c "
                "JOIN anchors s ON s.id=c.origin_id "
                f'LEFT JOIN LATERAL ({path("c.origin_id",probe)}) m ON TRUE'
            ]
        sql='WITH RECURSIVE '+', '.join(ctes)+' SELECT * FROM ('+' UNION ALL '.join(output)+') paths ORDER BY origin_id,rule_id,ord LIMIT :row_limit'
        cert['templates'][mode]=dict(sql=sql,params=params,slots=slots,nonnegative_slots=['row_limit','max_depth'])
        native=cert['native_rules'][mode]={}
        for rule in cert['rules'] + ([probe] if probe else []):
            et,nt,direction=rule['hops'][0]
            query=GraphQuery([],edges_only=rule is probe,hops=[QHop(dir=direction,edge=type(et,(object,),{}),nd=type(nt,(object,),{}) if nt else None,
                preds=[QPred(field=f,op=o,value={'str':'','int':0,'bool':False,'float':0.0}[t]) for f,o,v,t in rule['predicates']])])
            compiled=compile_query(query,1,acl_root=str(UUID(int=1)) if gated else None)
            if compiled.residual:raise ValueError('Visit query has residual native predicates')
            ps=dict(compiled.params);ps.pop('origin');ss=[['origin','text[]',False]]
            for j,(_,_,_,t) in enumerate(rule['predicates']):
                name=f'h1np{j}v';ps.pop(name);ss.append([name,{'str':'text','int':'bigint','bool':'boolean','float':'double precision'}[t],False])
            for name in list(ps):
                if name.endswith(('amu','amt')):ps.pop(name);ss.append([name,'text',False])
            native[str(rule['rule_id'])]=dict(sql=compiled.sql,params=ps,slots=ss,nonnegative_slots=[])
    return cert
