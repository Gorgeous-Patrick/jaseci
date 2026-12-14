"""Pure output-tree row proof and exact emitted native-cache staging."""
import copy
import unittest
from uuid import UUID
from unittest.mock import patch

from jaclang.runtime.ttg_output_tree import validate_tree_rows, validate_cached_tree_sources
from jaclang.runtime.ttg_access_plan import _background_tree_paths


def props(name, trashed=False):
    return {'archetype': {'name': name, 'trashed': trashed}}


def rows():
    def pair(a,b,order,count,trashed=False):
        return (UUID(int=a),UUID(int=b),UUID(int=100+a*10+order),
                'Folder','fixture',order,count,props(str(a)),props(str(b),trashed),
                'Folder','fixture')
    def empty(a):
        return (UUID(int=a),None,None,None,None,None,None,props(str(a)),None,'Folder','fixture')
    return [pair(1,2,1,4),pair(1,3,2,4),pair(1,4,3,4,True),pair(1,2,4,4),
            pair(2,5,1,1),empty(3),empty(5)]


CERT = {'predicates': [['trashed','==',False]]}
FIELDS = {'name':'str','trashed':'bool'}


def validate(value, budget=64):
    return validate_tree_rows(CERT,value,'Folder','fixture',FIELDS,UUID(int=1),budget)


class BackgroundTreeTests(unittest.TestCase):
    def test_complete_branched_paths_keep_duplicates_and_terminal_empties(self):
        groups = validate(rows())
        self.assertEqual(set(groups), {UUID(int=i) for i in (1,2,3,5)})
        self.assertEqual([p[0] for p in groups[UUID(int=1)]],
                         [UUID(int=i) for i in (2,3,2)])
        self.assertEqual(groups[UUID(int=3)], [])
        self.assertEqual(groups[UUID(int=5)], [])

    def test_all_candidate_properties_are_checked_including_pruned_rows(self):
        for index,column in ((0,7),(0,8),(2,8)):
            bad = rows(); item=list(bad[index]);item[column]=props('x','false');bad[index]=tuple(item)
            with self.assertRaisesRegex(ValueError,'Malformed'):
                validate(bad)

    def test_order_arity_closure_module_empty_and_overflow_negatives(self):
        cases = []
        cases.append(rows()[:-1])
        bad=rows();item=list(bad[1]);item[5]=3;bad[1]=tuple(item);cases.append(bad)
        bad=rows();item=list(bad[0]);item[6]=5;bad[0]=tuple(item);cases.append(bad)
        bad=rows();item=list(bad[0]);item[4]='foreign';bad[0]=tuple(item);cases.append(bad)
        bad=rows();item=list(bad[-1]);item[2]=UUID(int=9);bad[-1]=tuple(item);cases.append(bad)
        for bad in cases:
            with self.subTest(rows=bad), self.assertRaises(ValueError):
                validate(bad)
        with self.assertRaisesRegex(ValueError,'budget'):
            validate(rows(),budget=2)

    def test_cycles_preserve_complete_adjacency_order_and_duplicates(self):
        for target in (1, 2, 5):  # root backedge, inner cycle, self-loop
            value = rows()
            value[-1] = (UUID(int=5), UUID(int=target), UUID(int=999), 'Folder', 'fixture',
                         1, 1, props('5'), props(str(target)), 'Folder', 'fixture')
            before = copy.deepcopy(value)
            groups = validate(value)
            self.assertEqual(value, before)
            self.assertEqual(groups[UUID(int=5)][0][0], UUID(int=target))
            self.assertEqual([p[0] for p in groups[UUID(int=1)]],
                             [UUID(int=i) for i in (2, 3, 2)])

    def test_disconnected_cycle_is_not_complete_reachable_coverage(self):
        value = rows()
        for a, b in ((8, 9), (9, 8)):
            value.append((UUID(int=a), UUID(int=b), UUID(int=1000+a), 'Folder', 'fixture',
                          1, 1, props(str(a)), props(str(b)), 'Folder', 'fixture'))
        with self.assertRaisesRegex(ValueError, 'Disconnected'):
            validate(value)

    def test_missing_cyclic_origin_still_declines_atomically(self):
        value = rows()
        value[-1] = (UUID(int=5), UUID(int=1), UUID(int=999), 'Folder', 'fixture',
                     1, 1, props('5'), props('1'), 'Folder', 'fixture')
        with self.assertRaisesRegex(ValueError, 'closure'):
            validate(value[:-1])

    def test_shared_pure_proof_retains_old_owner_callback_order(self):
        checked=[]
        validate_tree_rows(CERT,rows(),'Folder','fixture',FIELDS,UUID(int=1),64,
                           cached_check=checked.append)
        self.assertEqual(checked,[r[0] for r in rows()])

    def test_invalid_tree_returns_no_partial_cache_or_payload_request(self):
        class Reader:
            def rows(self,sql,params):return rows()[:-1]
        job=dict(tree=dict(CERT,templates={'open':{}},native={'open':{}}),actor=None,
                 origin=str(UUID(int=1)),source_type='Folder',source_module='fixture',
                 limit=64,tree_fields=FIELDS,excluded=())
        class Bound:
            sql='WITH RECURSIVE fixture';params={}
        with patch('jaclang.runtime.ttg_templates.bind_template',return_value=Bound()):
            result=_background_tree_paths(Reader(),job)
        self.assertIn('declined',result)
        self.assertNotIn('puts',result)
        self.assertNotIn('ids',result)

    def test_owner_cached_field_and_identity_guards_remain_strict(self):
        from types import SimpleNamespace
        class Folder:
            pass
        class Anchor:
            def is_populated(self): return True
        arch=Folder();arch.name='root';arch.trashed=False
        anchor=Anchor();anchor.archetype=arch;arch.__jac__=anchor
        memory=SimpleNamespace(__mem__={UUID(int=1):anchor})
        with patch('jaclang.runtime.archetype.NodeAnchor',Anchor):
            validate_cached_tree_sources(memory,Folder,FIELDS,[UUID(int=1)])
            arch.name=42
            with self.assertRaisesRegex(ValueError,'field differs'):
                validate_cached_tree_sources(memory,Folder,FIELDS,[UUID(int=1)])
            arch.name='root';arch.__jac__=object()
            with self.assertRaisesRegex(ValueError,'storage mismatch'):
                validate_cached_tree_sources(memory,Folder,FIELDS,[UUID(int=1)])


if __name__=='__main__':
    unittest.main()
