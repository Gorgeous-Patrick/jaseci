"""SQLBlock layout tests independent of any benchmark types or data."""
import unittest
from uuid import UUID

from jaclang.access_policy import target_visibility
from jaclang.runtime.ttg_call_hops import emitters, entry_sql
from jaclang.runtime.ttg_flat_pair import compile_pair, reconstruct
from jaclang.runtime.ttg_recursive_call_rows import validate_recursive_rows


def uid(i):
    return str(UUID(int=i))


RULES = [
    dict(rule_id=0, origin_rule=None, source_type='X', hops=[('L', 'Y', 2)], predicates=[]),
    dict(rule_id=1, origin_rule=0, source_type='Y', hops=[('R', 'X', 1)], predicates=[]),
]
CERT = dict(source_type='X', successor_rule=1, rules=RULES)
BINDINGS = {k: dict(module='test', fields={}) for k in ('X','Y')}
PROPS = {'archetype': {}}
ROOT = (uid(10), 'X', 'test', PROPS)
EMPTY = (None,) * 14


def hop(target, edge, typ, ordinal=1, arity=1):
    return (uid(target), uid(edge), typ, 'test', ordinal, arity, PROPS,
            'NodeAnchor', 'fp', uid(1), None, None, False, 1)


def validate(rows, cap=20):
    paths = [r[:12] for r in reconstruct(rows, cap)]
    return validate_recursive_rows(CERT, paths, BINDINGS, uid(10), {}, cap, False)[0]


class FlatPairTests(unittest.TestCase):
    def test_empty_outer_and_inner_differ(self):
        self.assertEqual(validate([ROOT+EMPTY+(None,)+EMPTY]), {(UUID(int=10), 0): ()})
        groups = validate([ROOT+hop(2, 11, 'Y')+(True,)+EMPTY])
        self.assertEqual(groups[(UUID(int=2), 1)], ())
        self.assertEqual(len(groups[(UUID(int=10), 0)]), 1)

    def test_second_fanout_and_parallel_edges(self):
        first = ROOT+hop(2, 11, 'Y', 1, 2)+(True,)
        rows = [first+hop(10, 15, 'X', 1, 2), first+hop(10, 16, 'X', 2, 2),
                ROOT+hop(2, 12, 'Y', 2, 2)+(False,)+EMPTY]
        groups = validate(rows, 4)
        for k, edges in [((10, 0), [11, 12]), ((2, 1), [15, 16])]:
            self.assertEqual([edge.int for _,edge,_,_ in groups[UUID(int=k[0]), k[1]]], edges)
        with self.assertRaises(ValueError):
            validate(rows, 3)
        for invalid in (rows[:2], rows[1:], rows[::2], rows+[rows[-1]]):
            with self.assertRaises(ValueError):
                validate(invalid)

    def test_reject_bad_provenance(self):
        parent = ROOT+hop(2, 11, 'Y')
        for row in (ROOT+EMPTY+(None,)+hop(9, 7, 'X'), parent+(False,)+EMPTY,
                    parent+(True,)+EMPTY[:-1], ROOT+hop(2, 11, 'X')+(True,)+EMPTY):
            with self.assertRaises(ValueError):
                validate([row])

    def test_requires_exact_unconditional_pair_descriptor(self):
        for gated in (True, False):
            params = {}
            _, _, read, tail = emitters(gated, params)
            desc = dict(sql=entry_sql(RULES, read, tail), params=params)
            sql = compile_pair(RULES, gated, desc)
            self.assertEqual(sql.count(target_visibility()), 2 if gated else 0)
            self.assertNotIn('UNION ALL', sql)
            for delta in (dict(conditional_transition=True), dict(origin_rule=None),
                          dict(edge_visit=True), dict(hops=[])):
                self.assertIsNone(compile_pair([RULES[0], dict(RULES[1], **delta)], gated, desc))
            self.assertIsNone(compile_pair(RULES, gated, dict(desc, params={})))
            self.assertIsNone(compile_pair(RULES, gated, dict(desc, sql=desc['sql']+' LIMIT 1')))
