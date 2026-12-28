def _effective_bound(q: GraphQuery) -> (tuple[(int | None), int] | None) {
    if q.limit is not None {
        return (q.limit, q.offset);
    }
    slc = q.slc;
    if slc is None {
        return None;
    }
    (start, stop, step) = (slc.start, slc.stop, slc.step);
    if step is not None and step != 1 {
        return None;
    }
    if start is not None and (not isinstance(start, int) or start < 0) {
        return None;
    }
    if stop is not None and (not isinstance(stop, int) or stop < 0) {
        return None;
    }
    off = start or 0;
    return (None if stop is None else max(0, stop - off), off);
}


def _acl_pushdown_root(q: GraphQuery, upto: int, mem: any = None) -> (str | None) {
    if not access_gated() {
        return None;
    }
    import from jaclang.runtime.runtime { JacRuntimeInterface }
    import from jaclang.data.ttg_acl { standard_node_access }
    for hop in q.hops[:upto] {
        nd = hop.nd;
        if nd is not None {
            types = nd if isinstance(nd, tuple) else (nd, );
            if not all(standard_node_access(nt) for nt in types) {
                return None;
            }
        }
    }
    jctx = JacRuntimeInterface.get_context();
    ur = jctx?.user_root;
    return str(ur.id) if ur is not None else None;
}


def _bound_pushable -> bool {
    return not access_gated();
}


def _freeze_cache_value(value: any) -> any {
    if isinstance(value, UUID) {
        return str(value);
    }
    if isinstance(value, (list, tuple)) {
        return tuple([_freeze_cache_value(v) for v in value]);
    }
    if isinstance(value, set) {
        return tuple(sorted([_freeze_cache_value(v) for v in value], key=str));
    }
    if isinstance(value, dict) {
        out: list = [];
        for k in sorted(value.keys(), key=str) {
            out.append((str(k), _freeze_cache_value(value[k])));
        }
        return tuple(out);
    }
    return value;
}


def _query_cache_key(kind: str, sql: str, params: dict, upto: int) -> tuple {
    return (kind, upto, sql, _freeze_cache_value(params));
}


def _uniq_uuid_list(ids: list[UUID]) -> list[UUID] {
    out: list[UUID] = [];
    seen: set[UUID] = set();
    for uid in ids {
        if uid in seen {
            continue;
        }
        seen.add(uid);
        out.append(uid);
    }
    return out;
}


def _type_name(tp: any) -> (str | None) {
    if tp is None {
        return None;
    }
    name = str(getattr(tp, "__name__", ""));
    if name == "" {
        return None;
    }
    return name;
}


def _single_node_type_name(hop: any) -> (tuple | None) {
    nd = hop.nd;
    if nd is None {
        return (True, None);
    }
    types = list(nd) if isinstance(nd, tuple) else [nd];
    if len(types) != 1 {
        return None;
    }
    name = _type_name(types[0]);
    return (True, name) if name is not None else None;
}


def _topology_chain(
    q: GraphQuery, upto: int
) -> (list[tuple[str | None, str | None, int]] | None) {
    if q.edges_only or q.order {
        return None;
    }
    chain: list[tuple[str | None, str | None, int]] = [];
    for hop in q.hops[:upto] {
        if hop.epreds or hop.only is not None {
            return None;
        }
        direction = int(hop.dir or 2);
        if direction not in (1, 2, 3) {
            return None;
        }
        edge_name = _type_name(hop.`edge);
        if hop.`edge is not None and edge_name is None {
            return None;
        }
        node_type = _single_node_type_name(hop);
        if node_type is None {
            return None;
        }
        chain.append((edge_name, node_type[1], direction));
    }
    return chain;
}


def _existing_topology_index(mem: Session) -> any {
    idx = mem?._topology_index;
    if idx is None {
        return None;
    }
    for attr in (
        "resolve_chain",
        "node_type",
        "owner_root_for",
        "has_root",
        "has_hop"
    ) {
        if not hasattr(idx, attr) {
            return None;
        }
    }
    return idx;
}


def _topology_hop_complete_for(
    idx: any, ids: list[UUID], hop: tuple[str | None, str | None, int]
) -> bool {
    for uid in ids {
        if idx.node_type(uid) is None {
            return False;
        }
        owner = idx.owner_root_for(uid);
        if owner is not None and idx.has_root(owner) {
            continue;
        }
        if not idx.has_hop(uid, hop[0], hop[1], int(hop[2] or 2)) {
            return False;
        }
    }
    return True;
}


def _topology_filter_pred_ids(
    mem: Session, ids: list[UUID], preds: list[QPred]
) -> (list[UUID] | None) {
    if not preds or not ids {
        return ids;
    }
    fetched = mem.batch_get(ids);
    out: list[UUID] = [];
    for uid in ids {
        anchor = fetched.get(uid);
        if anchor is None or not anchor.is_populated() or anchor.archetype is None {
            return None;
        }
        ok = True;
        for pred in preds {
            if not pred.matches(pred_subject(anchor.archetype, pred)) {
                ok = False;
                break;
            }
        }
        if ok {
            out.append(uid);
        }
    }
    return out;
}


def _topology_node_ids(
    mem: Session, origin_ids: list[UUID], q: GraphQuery, upto: int
) -> (list[UUID] | None) {
    if mem.store is None or not origin_ids {
        return [] if not origin_ids else None;
    }
    idx = _existing_topology_index(mem);
    if idx is None {
        return None;
    }
    chain = _topology_chain(q, upto);
    if chain is None {
        return None;
    }
    current = _uniq_uuid_list(origin_ids);
    if not chain {
        return current;
    }
    hops = list(q.hops[:upto]);
    for (i, hop) in enumerate(chain) {
        if not _topology_hop_complete_for(idx, current, hop) {
            return None;
        }
        current = idx.resolve_chain(current, [hop], 0);
        if not current {
            return [];
        }
        filtered = _topology_filter_pred_ids(mem, current, hops[i].preds);
        if filtered is None {
            return None;
        }
        current = filtered;
    }
    return current;
}


impl _sql_pairs(
    mem: Session, origin_ids: list[UUID], q: GraphQuery, upto: int, probability: any = None
) -> tuple[list[tuple[(UUID | None), (UUID | None)]], list[QPred]] {
    store = mem.store;
    if store is None or not origin_ids {
        return ([], []);
    }
    mem.read_barrier();
    acl_root = _acl_pushdown_root(q, upto, mem);
    import from jaclang.runtime.ttg_templates { cache_key as emitted_cache_key }
    emitted_key = emitted_cache_key(q, origin_ids, acl_root);
    observation: any = None;
    if probability is not None and emitted_key is not None and upto == len(q.hops) {
        observation = probability[0].access(emitted_key);
        if observation is not None {
            probability[2].append(observation);
        }
    }
    background = getattr(mem, '_ttg_background_sql', None);
    exact = upto == len(q.hops) and (not access_gated() or acl_root is not None);
    join = exact and background is not None and bool(getattr(background, 'block_wait', False));
    # With an empty cache we can still join by shape before compiling SQL.
    # Otherwise first check BOTH identities, including native batch aliases.
    early_join = join and emitted_key is not None and not mem._query_cache;
    if early_join {
        background.wait_for_query(emitted_key);
    }
    if exact and emitted_key is not None {
        emitted = mem.query_cache_get(emitted_key);
        if emitted is not None {
            if observation is not None {
                probability[0].hit(observation, emitted_key);
            }
            return (list(emitted[0]), list(emitted[1]));
        }
    }
    bound = _effective_bound(q);
    push = bound is not None and (acl_root is not None or _bound_pushable());
    eff = q;
    if bound is not None {
        eff = GraphQuery(
            q.origin,
            hops=q.hops,
            edges_only=q.edges_only,
            slc=None,
            order=q.order,
            limit=bound[0] if push else None,
            offset=bound[1] if push else 0,
            level=q.level
        );
        eff.from_visit = q.from_visit;
    }
    # Only unbounded native single-hop node queries factor by origin.
    # The same SQL, predicates, actor and transaction must apply to each part.
    epoch = None;
    if not q.unordered_result and 1 < len(origin_ids) <= 1024 and upto == 1 and len(q.hops) == 1
        and not q.edges_only and not q.order and q.slc is None
        and q.limit is None and not q.offset {
        import os;
        import from jaclang.data.store { TxnIsolation }
        import from jaclang.server.session { _query_cache_enabled }
        if os.environ.get('JAC_QUERY_CACHE_BY_ORIGIN') == '1' and _query_cache_enabled()
            and (not access_gated() or acl_root is not None)
            and len(set(origin_ids)) == len(origin_ids)
            and store.txn_isolation() in (TxnIsolation.SERIALIZABLE, TxnIsolation.SNAPSHOT_READ_ONLY) {
            epoch = mem._query_cache;
        }
    }
    cq = compile_query(eff, upto, promotions=store?.promotions, acl_root=acl_root,
        partition_origins=epoch is not None);
    tail: list[QPred] = [];
    if cq.residual {
        last = upto - 1;
        early = sorted(
            [
                h
                for h in cq.residual.keys()
                if h != last
            ]
        );
        if early {
            logger.error(
                f"graph query has non-pushable predicates at intermediate hops "
                f"{early}; results downstream of them are not filtered by those "
                f"predicates"
            );
        }
        tail = list(cq.residual.get(last) or []);
    }
    cq.params['origin'] = [str(i) for i in origin_ids];
    cache_key: (tuple | None) = None;
    if not cq.residual {
        cache_key = _query_cache_key("pairs", cq.sql, cq.params, upto);
        cached = mem.query_cache_get(cache_key);
        if join and not early_join and emitted_key is not None {
            import from jaclang.runtime.ttg_access_plan { payloads_resident }
            if cached is None or not payloads_resident(mem, [p[0] for p in cached[0]]) {
                background.wait_for_query(emitted_key);
                emitted = mem.query_cache_get(emitted_key);
                if emitted is not None {
                    if observation is not None {
                        probability[0].hit(observation, emitted_key);
                    }
                    return (list(emitted[0]), list(emitted[1]));
                }
            }
        }
        if join and cached is None {
            background.wait_for_query(cache_key);
            cached = mem.query_cache_get(cache_key);
        }
        if cached is not None {
            if observation is not None {
                probability[0].hit(observation, cache_key);
            }
            return (list(cached[0]), list(cached[1]));
        }
    }
    out: list[tuple[(UUID | None), (UUID | None)]] = [];
    split = epoch is not None and cache_key is not None and bool(cq.partition_sql);
    buckets: list = [[] for _ in origin_ids] if split else [];
    for r in store.rows(cq.partition_sql if split else cq.sql, cq.params) {
        nid = UUID(str(r[0])) if r[0] is not None else None;
        eid = UUID(str(r[1])) if r[1] is not None else None;
        out.append((nid, eid));
        if split {
            # Preserve edge order and multiplicity before native node dedup.
            pos = int(r[2]);
            if pos < 1 or pos > len(origin_ids) {
                raise ValueError('Invalid origin ordinal');
            }
            buckets[pos - 1].append(out[-1]);
        }
    }
    if split {
        aliases: dict = {};
        params = dict(cq.params);
        for (i, uid) in enumerate(origin_ids) {
            params['origin'] = [str(uid)];
            key = _query_cache_key("pairs", cq.sql, params, upto);
            aliases[key] = (tuple(buckets[i]), ());
        }
        mem.query_cache_put_batch(epoch, cache_key, (tuple(out), ()), aliases);
    } elif cache_key is not None {
        mem.query_cache_put(cache_key, (tuple(out), tuple(tail)));
    }
    return (out, tail);
}


def _tail_ok(anchor: Anchor, tail: list[QPred]) -> bool {
    arch = anchor.archetype;
    if arch is None {
        return False;
    }
    for p in tail {
        if not p.matches(pred_subject(arch, p)) {
            return False;
        }
    }
    return True;
}


def _resolve_pairs(
    mem: Session, q: GraphQuery, upto: int, probability: any = None
) -> tuple[list[tuple[any, any]], dict[any, Anchor], list[QPred], bool] {
    origins = origin_anchors(q);
    local: dict[any, Anchor] = {};
    sql_ids: list[UUID] = [];
    mem_origins: list[Anchor] = [];
    used_topology = False;
    for oanch in origins {
        if mem.store is not None and oanch.persistent {
            sql_ids.append(oanch.ensure_id());
        } else {
            mem_origins.append(oanch);
        }
        local[anchor_key(oanch)] = oanch;
    }
    topo_ids = _topology_node_ids(mem, sql_ids, q, upto);
    if topo_ids is not None {
        # A topology hit can still need payloads from the submitted block.
        background = getattr(mem, '_ttg_background_sql', None);
        if background is not None and bool(getattr(background, 'block_wait', False))
            and upto == len(q.hops) {
            import from jaclang.runtime.ttg_templates { cache_key as emitted_cache_key }
            actor = _acl_pushdown_root(q, upto, mem);
            import from jaclang.runtime.ttg_access_plan { payloads_resident }
            if (not access_gated() or actor is not None) and not payloads_resident(mem, topo_ids) {
                background.wait_for_query(emitted_cache_key(q, sql_ids, actor));
            }
        }
        pairs = [(i, None) for i in topo_ids];
        tail: list[QPred] = [];
        used_topology = bool(sql_ids);
    } else {
        (pairs, tail) = _sql_pairs(mem, sql_ids, q, upto, probability);
    }
    if upto == 0 {
        pairs = [(i, None) for i in sql_ids];
    }
    for (a, e) in walk(mem_origins, q, upto, access_gated()) {
        akey = anchor_key(a);
        local[akey] = a;
        ekey: any = None;
        if e is not None {
            ekey = anchor_key(e);
            local[ekey] = e;
        }
        pairs.append((akey, ekey));
    }
    if probability is not None and upto == len(q.hops) and not tail
        and not mem_origins and len(sql_ids) == 1 {
        import from jaclang.runtime.ttg_templates { cache_key as emitted_cache_key }
        probability[0].resolved(emitted_cache_key(q, sql_ids, _acl_pushdown_root(q, upto, mem)), pairs);
    } elif probability is not None {
        probability[0].incomplete_resolution();
    }
    return (pairs, local, tail, used_topology);
}


def _materialize_ids(
    mem: Session, ids: list, local: dict[any, Anchor]
) -> list[Anchor] {
    missing = [
        i
        for i in ids
        if i not in local
    ];
    fetched = mem.batch_get(missing) if missing else {};
    out: list[Anchor] = [];
    for i in ids {
        a = local.get(i) or fetched.get(i);
        if a is not None and a.is_populated() and a.archetype is not None {
            out.append(a);
        }
    }
    return out;
}


def _unique_nodes(pairs: list[tuple[any, any]]) -> list {
    seen: set = set();
    out: list = [];
    for (nid, _) in pairs {
        if nid is not None and nid not in seen {
            seen.add(nid);
            out.append(nid);
        }
    }
    return out;
}


def _probability_scope(mem: any) -> any {
    background = getattr(mem, '_ttg_background_sql', None);
    profile = getattr(background, 'probability', None);
    return profile.begin_resolution() if profile is not None else None;
}


def _probability_incomplete(mem: any) -> None {
    background = getattr(mem, '_ttg_background_sql', None);
    profile = getattr(background, 'probability', None);
    if profile is not None {
        profile.incomplete_resolution();
    }
}


impl resolve_query_prefix(mem: Session, q: GraphQuery, upto: int) -> list[UUID] {
    _probability_incomplete(mem);
    (pairs, _local, _tail, _used_topology) = _resolve_pairs(mem, q, upto);
    return [
        k
        for k in _unique_nodes(pairs)
        if isinstance(k, UUID)
    ];
}


impl resolve_query(mem: Session, q: GraphQuery) -> list[Anchor] {
    if not q.origin {
        return [];
    }
    origins = origin_anchors(q);
    gated = access_gated();

    if not needs_store(mem, origins) {
        _probability_incomplete(mem);
        return walk_nodes(origins, q, gated);
    }
    probability = _probability_scope(mem);
    (pairs, local, tail, used_topology) = _resolve_pairs(mem, q, len(q.hops), probability);
    ids = _unique_nodes(pairs);
    out = _materialize_ids(mem, ids, local);
    if tail {
        out = [
            a
            for a in out
            if _tail_ok(a, tail)
        ];
    }
    if gated and (used_topology or not _acl_fully_pushed(mem, q)) {
        out = [
            a
            for a in out
            if acl_read_ok(a)
        ];
    }
    bound = _effective_bound(q);
    if bound is not None {
        if not (_pushed_bound(mem, q) or _acl_fully_pushed(mem, q)) {
            stop = None if bound[0] is None else bound[1] + bound[0];
            out = out[bound[1]:stop];
        }
    } elif q.slc is not None {
        out = out[q.slc];
    }
    if probability is not None {
        probability[0].finish_resolution(probability);
    }
    return out;
}


def _acl_fully_pushed(mem: Session, q: GraphQuery) -> bool {
    if mem.store is None or _acl_pushdown_root(q, len(q.hops), mem) is None {
        return False;
    }
    origins = origin_anchors(q);
    if not origins {
        return False;
    }
    for oanch in origins {
        if not oanch.persistent {
            return False;
        }
    }
    return True;
}


def _pushed_bound(mem: Session, q: GraphQuery) -> bool {
    if mem.store is None or not _bound_pushable() {
        return False;
    }
    for oanch in origin_anchors(q) {
        if not oanch.persistent {
            return False;
        }
    }
    return bool(origin_anchors(q));
}


impl resolve_query_edges(mem: Session, q: GraphQuery) -> list[Anchor] {
    if not q.origin or not q.hops {
        return [];
    }
    origins = origin_anchors(q);
    gated = access_gated();
    if not needs_store(mem, origins) {
        _probability_incomplete(mem);
        return walk_edges(origins, q, gated);
    }
    probability = _probability_scope(mem);
    (pairs, local, tail, _used_topology) = _resolve_pairs(mem, q, len(q.hops), probability);
    edge_ids: list = [];
    node_of: dict = {};
    seen: set = set();
    for (nid, eid) in pairs {
        if eid is None or eid in seen {
            continue;
        }
        seen.add(eid);
        edge_ids.append(eid);
        if nid is not None {
            node_of[eid] = nid;
        }
    }
    edges = _materialize_ids(mem, edge_ids, local);
    if access_gated() {
        kept: list[Anchor] = [];
        for ea in edges {
            if not acl_read_ok(ea) {
                continue;
            }
            nid = node_of.get(anchor_key(ea));
            if nid is not None {
                ends = _materialize_ids(mem, [nid], local);
                if not ends or not acl_read_ok(ends[0]) {
                    continue;
                }
            }
            kept.append(ea);
        }
        edges = kept;
    }
    if not q.from_visit {
        out_e: list[Anchor] = list(edges);
        if q.slc is not None {
            out_e = out_e[q.slc];
        }
        if probability is not None {
            probability[0].finish_resolution(probability);
        }
        return out_e;
    }
    out: list[Anchor] = [];
    seen_nodes: set = set();
    for ea in edges {
        out.append(ea);
        nid = node_of.get(anchor_key(ea));
        if nid is None or nid in seen_nodes {
            continue;
        }
        nodes = _materialize_ids(mem, [nid], local);
        if nodes {
            seen_nodes.add(nid);
            out.append(nodes[0]);
        }
    }
    if q.slc is not None {
        out = out[q.slc];
    }
    if probability is not None {
        probability[0].finish_resolution(probability);
    }
    return out;
}


impl resolve_query_count(mem: Session, q: GraphQuery) -> int {
    store = mem.store;
    origins = origin_anchors(q);
    if store is None
        or not needs_store(mem, origins)
        or access_gated()
        or q.from_visit {
        return len(_resolve_for(mem, q));
    }
    ids: list[UUID] = [];
    for oanch in origins {
        if not oanch.persistent {
            return len(_resolve_for(mem, q));
        }
        ids.append(oanch.ensure_id());
    }
    topo_ids = _topology_node_ids(mem, ids, q, len(q.hops));
    if topo_ids is not None {
        return len(topo_ids);
    }
    mem.read_barrier();
    cq = compile_query(q, len(q.hops), promotions=store?.promotions, count_only=True);
    if cq.residual {
        return len(_resolve_for(mem, q));
    }
    cq.params['origin'] = [str(i) for i in ids];
    cache_key = _query_cache_key("count", cq.sql, cq.params, len(q.hops));
    cached = mem.query_cache_get(cache_key);
    if cached is not None {
        return int(cached);
    }
    rows = store.rows(cq.sql, cq.params);
    count = int(rows[0][0]) if rows else 0;
    mem.query_cache_put(cache_key, count);
    return count;
}


def _resolve_for(mem: Session, q: GraphQuery) -> list[Anchor] {
    return resolve_query_edges(mem, q) if q.edges_only else resolve_query(mem, q);
}


impl resolve_query_exists(mem: Session, q: GraphQuery) -> bool {
    probe = GraphQuery(
        q.origin,
        hops=q.hops,
        edges_only=q.edges_only,
        slc=None,
        order=q.order,
        limit=1,
        level=q.level
    );
    probe.from_visit = q.from_visit;
    return bool(_resolve_for(mem, probe));
}


impl LazyRefs.init(self: LazyRefs, resolve: any, query: GraphQuery) -> None {
    super.init();
    self._resolve = resolve;
    self._query = query;
    self._done = False;
}


impl LazyRefs._realize(self: LazyRefs) -> None {
    if self._done {
        return;
    }
    self._done = True;
    list.extend(self, self._resolve(self._query));
}


impl LazyRefs._bounded(self: LazyRefs, limit: (int | None), offset: int) -> list {
    q = self._query;
    bounded = GraphQuery(
        q.origin,
        hops=q.hops,
        edges_only=q.edges_only,
        slc=None,
        order=q.order,
        limit=limit,
        offset=offset,
        level=q.level
    );
    bounded.from_visit = q.from_visit;
    return self._resolve(bounded);
}


impl LazyRefs.__len__(self: LazyRefs) -> int {
    if self._done {
        return list.__len__(self);
    }
    return self._count();
}


impl LazyRefs._count(self: LazyRefs) -> int {
    try {
        return resolve_query_count(self._mem(), self._query);
    } except Exception {
        self._realize();
        return list.__len__(self);
    }
}


impl LazyRefs._mem(self: LazyRefs) -> any {
    import from jaclang.runtime.runtime { JacRuntimeInterface }
    return JacRuntimeInterface.get_context().mem;
}


impl LazyRefs.__bool__(self: LazyRefs) -> bool {
    if self._done {
        return list.__len__(self) > 0;
    }
    try {
        return bool(self._bounded(1, 0));
    } except Exception {
        self._realize();
        return list.__len__(self) > 0;
    }
}


impl LazyRefs.__iter__(self: LazyRefs) -> any {
    self._realize();
    return list.__iter__(self);
}


impl LazyRefs.__getitem__(self: LazyRefs, key: any) -> any {
    if self._done {
        return list.__getitem__(self, key);
    }
    if isinstance(key, int) and key >= 0 {
        got = self._bounded(1, key);
        if not got {
            raise IndexError('list index out of range');
        }
        return got[0];
    }
    if isinstance(key, slice) {
        (start, stop, step) = (key.start, key.stop, key.step);
        if (step is None or step == 1)
            and (start is None or (isinstance(start, int) and start >= 0))
            and (stop is None or (isinstance(stop, int) and stop >= 0)) {
            off = start or 0;
            lim = None if stop is None else max(0, stop - off);
            return self._bounded(lim, off);
        }
    }
    self._realize();
    return list.__getitem__(self, key);
}


impl LazyRefs.__repr__(self: LazyRefs) -> str {
    self._realize();
    return list.__repr__(self);
}


impl LazyRefs.__eq__(self: LazyRefs, other: any) -> bool {
    self._realize();
    return list.__eq__(self, other);
}


impl LazyRefs.__contains__(self: LazyRefs, item: any) -> bool {
    self._realize();
    return list.__contains__(self, item);
}


impl LazyRefs.__reversed__(self: LazyRefs) -> any {
    self._realize();
    return list.__reversed__(self);
}


impl LazyRefs.__add__(self: LazyRefs, other: any) -> any {
    self._realize();
    return list.__add__(self, other);
}


impl LazyRefs.__setitem__(self: LazyRefs, key: any, value: any) -> None {
    self._realize();
    list.__setitem__(self, key, value);
}


impl LazyRefs.__delitem__(self: LazyRefs, key: any) -> None {
    self._realize();
    list.__delitem__(self, key);
}


impl LazyRefs.append(self: LazyRefs, item: any) -> None {
    self._realize();
    list.append(self, item);
}


impl LazyRefs.extend(self: LazyRefs, items: any) -> None {
    self._realize();
    list.extend(self, items);
}


impl LazyRefs.insert(self: LazyRefs, i: int, item: any) -> None {
    self._realize();
    list.insert(self, i, item);
}


impl LazyRefs.remove(self: LazyRefs, item: any) -> None {
    self._realize();
    list.remove(self, item);
}


impl LazyRefs.pop(self: LazyRefs, i: int = -1) -> any {
    self._realize();
    return list.pop(self, i);
}


impl LazyRefs.clear(self: LazyRefs) -> None {
    self._done = True;
    list.clear(self);
}


impl LazyRefs.sort(self: LazyRefs, **kw: any) -> None {
    self._realize();
    list.sort(self, **kw);
}


impl LazyRefs.reverse(self: LazyRefs) -> None {
    self._realize();
    list.reverse(self);
}


impl LazyRefs.index(self: LazyRefs, item: any, *a: any) -> int {
    self._realize();
    return list.index(self, item, *a);
}


impl LazyRefs.count(self: LazyRefs, item: any) -> int {
    self._realize();
    return list.count(self, item);
}


impl LazyRefs.copy(self: LazyRefs) -> list {
    self._realize();
    return list(self);
}

impl resolve_ttg_path(
    mem: Session, q: GraphQuery, origin_id: UUID, max_rows: int
) -> (list | None) {
    if mem.store is None or not q.hops {
        return None;
    }
    with mem._lock {
        mem.read_barrier();
        upto = len(q.hops);
        setattr(mem, '_ttg_path_decline_reason', 'resolution_budget');
        acl_root = _acl_pushdown_root(q, upto, mem);
        if access_gated() and acl_root is None {
            setattr(mem, '_ttg_path_decline_reason', 'acl_unproved');
            return None;
        }
        compiled = compile_query(
            q,
            upto,
            promotions=mem.store?.promotions,
            acl_root=acl_root,
            include_type=True
        );
        if compiled.residual {
            return None;
        }
        compiled.params['origin'] = [str(origin_id)];
        key = _query_cache_key('ttg_path', compiled.sql, compiled.params, upto);
        cached = mem.query_cache_get(key);
        if cached is not None {
            return list(cached) if len(cached) <= max_rows else None;
        }
        rows = mem.store.rows(
            compiled.sql + ' LIMIT ' + str(int(max_rows) + 1), compiled.params
        );
        if len(rows) > max_rows {
            return None;
        }
        mem.query_cache_put(key, tuple([tuple(row) for row in rows]));
        native = compile_query(
            q, upto, promotions=mem.store?.promotions, acl_root=acl_root
        );
        native.params['origin'] = [str(origin_id)];
        native_key = _query_cache_key('pairs', native.sql, native.params, upto);
        pairs = tuple(
            [
                (UUID(str(row[0])), UUID(str(row[1])) if row[1] is not None else None)
                for row in rows
            ]
        );
        mem.query_cache_put(native_key, (pairs, ()));
        return rows;
    }
}


impl cache_ttg_paths(mem: Session, paths: list) -> bool {
    staged: list = [];
    for (query, origin_id, rows) in paths {
        upto = len(query.hops);
        acl_root = _acl_pushdown_root(query, upto, mem);
        if access_gated() and acl_root is None {
            return False;
        }
        typed = compile_query(
            query,
            upto,
            promotions=mem.store?.promotions,
            acl_root=acl_root,
            include_type=True
        );
        native = compile_query(
            query, upto, promotions=mem.store?.promotions, acl_root=acl_root
        );
        if typed.residual or native.residual {
            return False;
        }
        typed.params['origin'] = [str(origin_id)];
        native.params['origin'] = [str(origin_id)];
        normalized = tuple(tuple(row) for row in rows);
        pairs = tuple(
            (UUID(str(row[0])), UUID(str(row[1])) if row[1] is not None else None)
            for row in rows
        );
        staged.append(
            (_query_cache_key('ttg_path', typed.sql, typed.params, upto), normalized)
        );
        staged.append(
            (_query_cache_key('pairs', native.sql, native.params, upto), (pairs, ()))
        );
    }

    for (key, value) in staged {
        mem.query_cache_put(key, value);
    }
    return True;
}


impl try_project(q: GraphQuery, name: str, as_set: bool) -> any {
    # An eager traversal remains the reference path, including worker joins,
    # partial ACLs, pending edits and non-scalar fields.
    if len(q.hops) != 1 or not q.origin or q.from_visit or q.edges_only
        or q.order or q.slc is not None or q.limit is not None or q.offset
        or not name.isascii() or not name.isidentifier() or name.startswith('_') {
        return None;
    }
    hop = q.hops[0];
    nd = hop.nd;
    if type(nd) is not type or hop.only is not None or nd.__subclasses__() {
        return None;
    }
    # Check storage statically. Looking up a field on the class can itself
    # execute a descriptor, even before a query returns any nodes.
    import from jaclang.runtime.archetype { NodeArchetype }
    import from jaclang.runtime.ttg_continuation { _plain_scalar_field }
    if not issubclass(nd, NodeArchetype)
        or nd.__getattribute__ is not NodeArchetype.__getattribute__
        or not _plain_scalar_field(nd, name, (str, int, bool, 'str', 'int', 'bool')) {
        return None;
    }
    import from jaclang.runtime.runtime { JacRuntimeInterface }
    import from jaclang.data.store { TxnIsolation, PgStore }
    ctx = JacRuntimeInterface.get_context();
    mem = ctx.mem;
    if not isinstance(mem.store, PgStore) or mem._dirty or mem._deleted or mem._txn_changed
        or mem.store.txn_isolation() not in (TxnIsolation.SERIALIZABLE, TxnIsolation.SNAPSHOT_READ_ONLY)
        or not _acl_fully_pushed(mem, q) {
        return None;
    }
    # Installing the scheduler does not imply that it has submitted work.
    # Once a job has been submitted, even a drained mailbox can have published
    # native pairs. Preserve the normal wait, cache and profiling path there.
    background = getattr(mem, '_ttg_background_sql', None);
    if background is not None {
        import from jaclang.runtime.ttg_access_plan { BackgroundSQLRun }
        import from threading { get_ident }
        if type(background) is not BackgroundSQLRun or background.mem is not mem
            or background.owner != get_ident() or background.closed or background.draining
            or background.exporting or background.probability is not None
            or background.pending or background.counts.get('enqueued') != 0 {
            return None;
        }
    }
    origins = origin_anchors(q);
    ids = [a.ensure_id() for a in origins];
    actor = _acl_pushdown_root(q, 1, mem);
    if actor is None or _topology_node_ids(mem, ids, q, 1) is not None {
        return None;
    }
    cq = compile_query(q, 1, promotions=mem.store.promotions, acl_root=actor,
        project=name, set_result=as_set);
    if cq.residual {
        return None;
    }
    ctx.note_traversal_reads(origins);
    mem.read_barrier();
    cq.params['origin'] = [str(i) for i in ids];
    key = _query_cache_key('terminal_values', cq.sql, cq.params, 1);
    cached = mem.query_cache_get(key);
    if cached is not None {
        return set(cached) if as_set else list(cached);
    }
    import json;
    seen: set = set();
    values: list = [];
    for row in mem.store.rows(cq.sql, cq.params) {
        if not as_set {
            if row[0] in seen {
                continue;
            }
            seen.add(row[0]);
        }
        raw = row[-1];
        if raw is None {
            return None;
        }
        value = json.loads(raw);
        if type(value) not in (str, int, bool) {
            return None;
        }
        values.append(value);
    }
    mem.query_cache_put(key, tuple(values));
    return set(values) if as_set else values;
}
