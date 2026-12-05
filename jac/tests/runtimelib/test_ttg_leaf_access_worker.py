"""Actual worker + owner publication for a leaf, using only fake DB transport."""
import sys
import unittest
import test_ttg_effect_graph_worker as existing


class LeafWorkerTests(unittest.TestCase):
    def setUp(self):
        assert sys._is_gil_enabled() is False
        self.w=existing.EffectGraphWorkerTests();self.w.setUp()
        self.w.cert['handlers']=[h for h in self.w.cert['handlers'] if h['source_type']!='Material']
        self.w.cert['access_types']={'Material':['available','mass']}
        self.w.cert['rules'][2]['traversal']=False
        self.rows=self.w.fixture.rows()[:-1]

    def test_one_id_and_payload_batch_leaf_published_without_dispatch(self):
        r=self.w.execute(self.rows)
        self.assertNotIn('declined',r)
        self.assertNotIn(self.w.fixture.material,r['source_types'])
        self.assertIn(self.w.fixture.material,r['loaded'])
        self.assertEqual(sum(c[0]=='rows_batch' for c in self.w.calls),1)
        self.assertEqual(sum(c[0]=='load_full' for c in self.w.calls),1)
        owner,state,mem=self.w.drain(r)
        self.assertTrue(mem._query_cache)
        self.assertIn(self.w.fixture.material,mem.__raw_mem__)

    def test_absent_leaf_branch_rejects_every_publication(self):
        self.w.assert_rejected(self.rows[:2]+self.rows[3:])

    def test_partial_leaf_branch_rejects_every_publication(self):
        self.rows[2][6]=2
        self.w.assert_rejected(self.rows)


if __name__=='__main__':unittest.main()
