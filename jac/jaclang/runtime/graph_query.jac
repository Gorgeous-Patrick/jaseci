import from uuid { UUID }
import from jaclang.runtime.archetype { Anchor, anchor_key }

glob QUERY_OPS: frozenset[str] = frozenset(
         {'==', '!=', '<', '<=', '>', '>=', 'in'}
     ),
     ORDERED_OPS: frozenset[str] = frozenset({'<', '<=', '>', '>='}),
     SCALARS: tuple[type, ...] = (str, int, float, bool, UUID);


obj QPred {
    has field: str | tuple[str, ...],
        op: str,
        value: any;

    def postinit -> None;
    def _check_composite -> None;
    def matches(subject: any) -> bool;
    def repr -> str;
}


obj QOrder {
    has field: str,
        desc: bool = False,
        on_edge: bool = False;
}


obj QHop {
    has dir: int,
        `edge: (type | None) = None,
        nd: (type | tuple | None) = None,
        epreds: list[QPred] = [],
        preds: list[QPred] = [],
        only: any = None;

    def add_node_constraint(node_type: (type | None)) -> None;
    def only_ids -> (set | None);
    def only_anchors -> list[Anchor];
    def only_keys -> (set | None);
    def repr -> str;
}


obj GraphQuery {
    has origin: list,
        hops: list[QHop] = [],
        edges_only: bool = False,
        from_visit: bool = False,
        unordered_result: bool = False,
        slc: (slice | None) = None,
        order: list[QOrder] = [],
        limit: (int | None) = None,
        offset: int = 0,
        level: str = 'default';

    def init(
        origin: any,
        hops: (list[QHop] | None) = None,
        edges_only: bool = False,
        slc: (slice | None) = None,
        order: (list[QOrder] | None) = None,
        limit: (int | None) = None,
        offset: int = 0,
        level: str = 'default'
    ) -> None;

    def `visit -> GraphQuery;
    def narrow(
        nd: (type | None) = None, preds: (list[QPred] | None) = None, only: any = None
    ) -> GraphQuery;

    def repr -> str;
}


# Public eager semantics also apply to aliases, dynamic fields and precomputed lists.
def unordered(items: list) -> list {
    return items;
}


def project_field(items: list, name: str) -> list {
    return [getattr(item, name) for item in items];
}


def field_set(items: list, name: str) -> set {
    return {getattr(item, name) for item in items};
}


def _read_terminal(fn: any, resolve: any, q: GraphQuery, name: (str | None) = None) -> any {
    if name is None {
        if fn is unordered and not q.order and q.limit is None and not q.offset
            and q.slc is None and not q.from_visit and not q.edges_only {
            q.unordered_result = True;
        }
        return fn(resolve(q));
    }
    if fn is field_set or fn is project_field {
        import from jaclang.data.query_planner { try_project }
        result = try_project(q, name, fn is field_set);
        if result is not None {
            return result;
        }
    }
    return fn(resolve(q), name);
}
