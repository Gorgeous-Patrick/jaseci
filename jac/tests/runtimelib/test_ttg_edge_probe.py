"""A sibling edge batch is a block member, never evidence for visiting children."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_visit_dependencies import compile_visit_certificate
from jaclang.runtime.ttg_visit_region_runtime import visit_paths
from jaclang.runtime.ttg_visit_region_sql import compile_visit_templates

SOURCE = """
node Item { has name: str, tags: list[str], rank: int, locked: bool; }
edge L { has usable: bool, label: str; }
walker Walk {
    has inherited: dict[str, list[str] | None], labels: set[str] = set();
    def allowed(item: Item, keys: list[str] | None) -> bool {
        if keys is None { return True; }
        return "ok" in keys;
    }
    can step with Item entry {
        keys = self.inherited.pop(here.name);
        if here.locked { keys = here.tags; }
        if not self.allowed(here,keys) { return; }
        items = [->:L:->[?:Item]];
        if not items { return; }
        items.sort(key=lambda (p: Item) { p.rank; });
        links = [edge items ->:L:->];
        for link in links {
            if link.usable { self.labels.add(link.label); }
        }
        for child in items { self.inherited[child.name] = keys; }
        visit : 0 : items;
    }
}
"""


def compile_code(source):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "probe.jac"
        path.write_text(source)
        program = JacProgram()
        module = program.compile(str(path), no_cgen=True)
        if program.errors_had:
            raise AssertionError([str(e) for e in program.errors_had])
        return next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == "Walk")


class ProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        arch = compile_code(SOURCE)
        diagnostics = []
        proof = compile_visit_certificate(arch, diagnostics)
        if not proof:
            raise AssertionError(diagnostics)
        cls.cert = compile_visit_templates(proof)
        cls.plan = compile_checkpoint_plan(arch)["access_plan"]

    def test_catalog(self):
        block, = self.plan["sql_blocks"].values()
        region, = self.plan["sql_regions"].values()
        self.assertEqual([m["required"] for m in block["members"]], [True, False])
        self.assertEqual(region["block_ids"], [block["block_id"]])
        transition, = region["transitions"]
        self.assertEqual(transition["target"], transition["source"])
        self.assertTrue(self.cert["depth_profile"])

    def test_reject_effects_and_different_direction(self):
        for before, after in [
            ("link.usable", "self.allowed(here,keys)"),
            ("self.labels.add(link.label)", "self.labels.clear()"),
            ("keys = here.tags;", 'keys = here.tags; keys.append("bad");'),
            ("edge items ->:L:->", "edge items <-:L:<-"),
            ('return "ok" in keys;', 'self.labels.add("x"); return True;'),
        ]:
            with self.subTest(after=after):
                self.assertIsNone(compile_visit_certificate(compile_code(SOURCE.replace(before, after))))

    def setUp(self):
        a,b,c,d = [uuid4() for _ in range(4)]
        self.a,self.b,self.c,self.d = a,b,c,d
        self.job = dict(tree=self.cert, origin=str(a), actor=None, walker={}, limit=128,
                        excluded=[], graph_bindings={name:dict(module="m", fields=fields)
                        for name,fields in self.cert["primitive_fields"].items()})
        props = {x:dict(archetype=dict(name=str(x), tags=[], rank=i, locked=False))
                 for i,x in enumerate([a,c,b,d])}
        def row(origin,rid,target=None,k=1,n=1):
            head = [origin,target,uuid4(),"Item","m",k,n] if target else [origin]+[None]*6
            tail = ["L","m",dict(archetype=dict(label="s", usable=True))] if target else [None]*3
            return head+[props[origin],props.get(target),"Item","m",rid]+tail
        self.rows = [row(a,-1),row(a,0,b,1,2),row(a,0,c,2,2),
                     row(b,1,d),row(c,1,b)]

    def test_order_and_payload(self):
        result = visit_paths(self.job,self.rows)
        self.assertEqual(result["coverage"], [self.a])
        self.assertEqual(len(result["puts"]),2)
        self.assertEqual(result["puts"][1][1][0],((self.b,self.rows[4][2]),(self.d,self.rows[3][2])))
        self.assertEqual(set(result["ids"]),{self.b,self.c,self.d,self.rows[3][2],self.rows[4][2]})

    def test_single_empty_is_a_real_batch(self):
        self.rows[1][6]=1
        marker=self.rows[0].copy()
        marker[0],marker[7],marker[11]=self.b,self.rows[1][8],1
        result=visit_paths(self.job,self.rows[:2]+[marker])
        self.assertEqual(result["puts"][1][1],((),()))
        self.assertEqual(result["coverage"],[self.a])

    def test_missing_probe_or_wrong_edge_type(self):
        with self.assertRaises(ValueError):
            visit_paths(self.job,self.rows[:-1])
        self.rows[-1][12]="Other"
        with self.assertRaises(ValueError):
            visit_paths(self.job,self.rows)


BOUNDED = """
node Item { has name: str, visible: bool; }
edge L { has usable: bool, label: str; }
walker Walk {
    has max_size: int, levels: dict[str,int], labels: set[str] = set();
    can step with Item entry {
        n = self.levels.pop(here.name);
        if n > 0 {
            if self.max_size and n >= self.max_size { return; }
        }
        items = [->:L:->[?:Item, visible == True]];
        if not items { return; }
        if not self.max_size or n + 1 < self.max_size {
            links = [edge items ->:L:->];
            for link in links {
                if link.usable { self.labels.add(link.label); }
            }
        }
        for child in items { self.levels[child.name] = n + 1; }
        visit : 0 : items;
    }
}
"""


class BoundedProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reasons = []
        proof = compile_visit_certificate(compile_code(BOUNDED), reasons)
        if not proof:
            raise AssertionError(reasons)
        cls.cert = compile_visit_templates(proof)

    def setUp(self):
        self.a,self.b,self.c,self.d = [uuid4() for _ in range(4)]
        self.job = dict(tree=self.cert, origin=str(self.a), actor=None, walker={}, limit=128,
                        excluded=[], graph_bindings={name:dict(module="m", fields=fields)
                        for name,fields in self.cert["primitive_fields"].items()},
                        source_module="m", visit_means={0:1.0}, depth_means=[])

    def row(self,source,rid,target=None,k=1,n=1):
        def props(node):
            return dict(archetype=dict(name=str(node),visible=node!=self.d))
        head = [source,target,uuid4(),"Item","m",k,n] if target else [source]+[None]*6
        tail = ["L","m",dict(archetype=dict(label="s",usable=True))] if target else [None]*3
        return head+[props(source),props(target) if target else None,"Item","m",rid]+tail

    def test_bound(self):
        from jaclang.runtime.ttg_visit_region_runtime import probe_stop
        from jaclang.runtime.ttg_access_plan import _background_tree_query
        self.assertEqual(self.cert['probe_depth_hint'],dict(limit='max_size',mapping='levels',key='name'))
        for value,depth,expected in [(1,0,0),(2,0,1),(0,0,65),(-1,0,65),(1,1,65),(True,0,65)]:
            stop=probe_stop(self.cert,dict(max_size=value,levels={'seed':depth}),dict(name='seed'))
            self.assertEqual(stop,expected)
            q=_background_tree_query(dict(self.job,probe_stop=stop))
            self.assertEqual(q.params['max_depth'],min(expected,64))
            self.assertEqual(q.params['probe_stop'],expected)
        q=_background_tree_query(dict(self.job,tree=dict(self.cert,max_depth=0),probe_stop=2))
        self.assertEqual((q.params['max_depth'],q.params['probe_stop']),(0,2))

    def test_unmatched_lookahead_and_increment(self):
        for altered in (BOUNDED.replace('n + 1 <','n + 1 <='), BOUNDED.replace('= n + 1;', '= n + 2;')):
            cert=compile_visit_certificate(compile_code(altered))
            self.assertNotIn('probe_depth_hint',cert)

    def test_graph_read_first_keeps_original_certificate(self):
        # A Jac graph expression is not a Python expression. A missing depth
        # hint should not invalidate a supported sibling probe.
        source = BOUNDED.replace("n = self.levels.pop(here.name);", "")
        source = source[:source.index("if n > 0")] + source[source.index("items = ["):]
        source = source.replace("if not self.max_size or n + 1 < self.max_size", "if self.max_size")
        source = source.replace("for child in items { self.levels[child.name] = n + 1; }", "")
        proof = compile_visit_certificate(compile_code(source))
        self.assertIn('probe_edge_type', proof)
        self.assertNotIn('probe_depth_hint', proof)

    def test_bound_omits_probe_without_negative_cache(self):
        rows=[self.row(self.a,-1),self.row(self.a,0,self.b)]
        result=visit_paths(dict(self.job,probe_stop=0),rows)
        self.assertEqual(len(result['puts']),1)
        self.assertEqual(result['ids'],[self.b])
        with self.assertRaises(ValueError):
            visit_paths(dict(self.job,probe_stop=1),rows)
        with self.assertRaises(ValueError):
            visit_paths(dict(self.job,probe_stop=0),rows+[self.row(self.b,1)])

    def test_filter_key_order_parallel_edges_and_actor(self):
        for actor in (None,str(uuid4())):
            rows=[self.row(self.a,-1),self.row(self.a,0,self.b),
                  self.row(self.b,1,self.c,1,3),self.row(self.b,1,self.d,2,3),self.row(self.b,1,self.c,3,3)]
            job=dict(self.job,actor=actor,probe_stop=1)
            projected=visit_paths(job,rows)
            self.assertEqual(projected['coverage'],[self.a])
            direct=visit_paths(dict(job,origin=str(self.b),probe_stop=0),
                [self.row(self.b,-1),self.row(self.b,0,self.c,1,2),self.row(self.b,0,self.c,2,2)])
            key,value=projected['puts'][-1]
            self.assertEqual(key,direct['puts'][0][0])
            self.assertEqual(value,(((self.c,rows[2][2]),(self.c,rows[4][2])),()))
            self.assertIn(self.d,projected['ids'])  # still needed by the edge ACL
            with self.assertRaises(ValueError):
                visit_paths(job,rows[:-1])

    def test_no_alias_for_already_reached_origin(self):
        rows=[self.row(self.a,-1),self.row(self.a,0,self.b),self.row(self.b,1,self.c),
              self.row(self.b,-1),self.row(self.b,0,self.c)]
        result=visit_paths(dict(self.job,probe_stop=1),rows)
        self.assertEqual(len(result['puts']),3)
        self.assertEqual(result['coverage'],[self.a,self.b])

    def test_proven_empty_contributes_exact_empty_key(self):
        for target in (self.d,None):
            rows=[self.row(self.a,-1),self.row(self.a,0,self.b),self.row(self.b,1,target)]
            result=visit_paths(dict(self.job,probe_stop=1),rows)
            self.assertEqual(len(result['puts']),3)
            self.assertEqual(result['puts'][-1][1],((),()))
