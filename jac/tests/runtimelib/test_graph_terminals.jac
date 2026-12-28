"""Direct terminal reads, identity, ordering, and fallback behavior."""
import from jaclang.runtime.graph_query {
    GraphQuery, QHop, QOrder, QPred, unordered, project_field, field_set
}
import from jaclang.data.sqlcompile { compile_query }
import from jaclang.data.query_planner { try_project }
import from unittest.mock { patch }
import jaclang.data.query_planner as planner;

node TerminalItem { has label: str, visible: bool = True; }
edge TerminalLink {}

test "one value per node, one set element per value, ordered queries unchanged" {
    a = TerminalItem(label="a");
    b = TerminalItem(label="b");
    c = TerminalItem(label="b");
    a +>:TerminalLink:+> b;
    a +>:TerminalLink:+> c;
    a +>:TerminalLink:+> b;
    assert project_field([a ->:TerminalLink:->[?:TerminalItem]], "label") == ["b", "b"];
    assert field_set([a ->:TerminalLink:->[?:TerminalItem]], "label") == {"b"};
    hits = unordered([a ->:TerminalLink:->[?:TerminalItem]]);
    assert len(hits) == 2 and b in hits and c in hits;
    assert field_set([b ->:TerminalLink:->[?:TerminalItem]], "label") == set();
    assert project_field([b ->:TerminalLink:->[?:TerminalItem]], "label") == [];
    assert [a ->:TerminalLink:->[?:TerminalItem]] == [b, c];
}

test "direct terminal lowering and runtime identity check" {
    a = TerminalItem(label="a");
    with patch.object(planner, "try_project", return_value={"sentinel"}) as stub {
        assert field_set([a ->:TerminalLink:->[?:TerminalItem]], "label") == {"sentinel"};
        stub.assert_called_once();
    }
    def shadow(field_set: any) -> any {
        return field_set([a ->:TerminalLink:->[?:TerminalItem]], "label");
    }
    def custom(items: list, name: str) -> tuple {
        return (items, name);
    }
    assert shadow(custom) == ([], "label");
}

test "unordered calls cannot remove a requested order or bound" {
    hop = QHop(dir=2, nd=TerminalItem, preds=[QPred("visible", "==", True)]);
    q = GraphQuery([], hops=[hop]);
    sql = compile_query(q, 1, acl_root="actor");
    assert " ORDER BY f0.ord, e1.seq, e1.id" in sql.sql;
    only = compile_query(q, 1, acl_root="actor", project="label", set_result=True);
    assert only.sql.startswith("SELECT n1.props->'archetype'->'label' FROM ");
    assert " ORDER BY " not in only.sql;
    assert sql.params == only.params;
    assert sql.sql.split(" FROM ",1)[1].split(" ORDER BY ")[0] == only.sql.split(" FROM ",1)[1];
    ordered = compile_query(q, 1, project="label");
    assert ordered.sql.startswith("SELECT n1.id, n1.props");
    assert " ORDER BY " in ordered.sql;
    q.unordered_result = True;
    assert " ORDER BY " not in compile_query(q, 1).sql;
    q.limit = 1;
    assert " ORDER BY " in compile_query(q, 1).sql;
    q.limit = None;
    q.order = [QOrder("label")];
    assert " ORDER BY " in compile_query(q, 1).sql;
    assert try_project(q, "label", True) is None;
    raised = False;
    try {
        compile_query(q, 1, project="bad'field");
    } except ValueError {
        raised = True;
    }
    assert raised;
    raised = False;
    try {
        compile_query(q, 1, set_result=True);
    } except ValueError {
        raised = True;
    }
    assert raised;
}

test "projection preserves filters, negative results, and refuses unproven bindings" {
    a = TerminalItem(label="a");
    b = TerminalItem(label="b", visible=False);
    a +>:TerminalLink:+> b;
    assert field_set([a ->:TerminalLink:->[?:TerminalItem, visible == True]], "label") == set();
    assert field_set([a ->:TerminalLink:->[?:TerminalItem]], "visible") == {False};
    name = "label";
    values = project_field([a ->:TerminalLink:->[?:TerminalItem]], name);
    assert values == ["b"];
    q = GraphQuery(a, hops=[QHop(dir=2, nd=TerminalItem)]);
    assert try_project(q, "__class__", True) is None;
    assert try_project(q, "missing", True) is None;
    q.from_visit = True;
    assert try_project(q, "label", True) is None;
}

test "a descriptor must not run during projection planning" {
    a = TerminalItem(label="a");
    q = GraphQuery(a, hops=[QHop(dir=2, nd=TerminalItem)]);
    def explode(value: any) -> str {
        raise AssertionError("descriptor was evaluated");
    }
    with patch.object(TerminalItem, "label", property(explode), create=True) {
        assert try_project(q, "label", True) is None;
    }
}
