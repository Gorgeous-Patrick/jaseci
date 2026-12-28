"""An attached scheduler may be idle. Do not bypass a wait, published result or profiler."""
from dataclasses import dataclass
from threading import get_ident
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

from jaclang.data import query_planner as qp
from jaclang.data.store import PgStore, TxnIsolation
from jaclang.runtime.archetype import NodeArchetype
from jaclang.runtime.graph_query import GraphQuery, QHop
from jaclang.runtime.runtime import JacRuntimeInterface
from jaclang.runtime.ttg_access_plan import BackgroundSQLRun


@dataclass
class ProjectionTarget(NodeArchetype):
    label: str = ""


class TerminalBackgroundTests(TestCase):
    def setUp(self):
        store = Mock(spec=PgStore)
        store.txn_isolation.return_value = TxnIsolation.SERIALIZABLE
        store.promotions = {}
        store.rows.return_value = [('"x"',), ('"x"',)]
        mem = self.mem = SimpleNamespace(
            _dirty={}, _deleted=set(), _txn_changed=set(), store=store,
            read_barrier=Mock(), query_cache_get=Mock(return_value=None),
            query_cache_put=Mock(),
        )
        ctx = SimpleNamespace(mem=mem, note_traversal_reads=Mock())
        bg = self.bg = mem._ttg_background_sql = object.__new__(BackgroundSQLRun)
        bg.owner, bg.mem = get_ident(), mem
        bg.closed = bg.draining = bg.exporting = False
        bg.probability = None
        bg.pending, bg.counts = {}, {'enqueued': 0}
        self.q = GraphQuery([object()], hops=[QHop(dir=2, nd=ProjectionTarget)])
        self.enterContext(patch.object(JacRuntimeInterface, 'get_context', return_value=ctx))
        self.enterContext(patch.object(qp, '_acl_fully_pushed', return_value=True))
        self.enterContext(patch.object(qp, '_acl_pushdown_root', return_value=str(UUID(int=3))))
        self.enterContext(patch.object(qp, '_topology_node_ids', return_value=None))
        self.enterContext(patch.object(qp, 'origin_anchors', return_value=[
            SimpleNamespace(ensure_id=lambda: UUID(int=4))]))

    def test_idle_uses_scalar_cache_only(self):
        self.assertEqual(qp.try_project(self.q, 'label', True), {'x'})
        self.mem.store.rows.assert_called_once()
        self.assertEqual(self.mem.query_cache_put.call_args.args[0][0], 'terminal_values')

    def test_no_projection_with_pending_or_previously_submitted_work(self):
        for attr, value in [('pending', {object(): {}}), ('counts', {'enqueued': 1}),
                            ('counts', {}), ('probability', object()), ('closed', True),
                            ('draining', True), ('exporting', True), ('owner', -1),
                            ('mem', object())]:
            with self.subTest(attr=attr), patch.object(self.bg, attr, value):
                self.assertIsNone(qp.try_project(self.q, 'label', True))
        self.mem.store.rows.assert_not_called()

    def test_unrecognized_scheduler_and_written_state_fall_back(self):
        with patch.object(self.mem, '_ttg_background_sql', object()):
            self.assertIsNone(qp.try_project(self.q, 'label', True))
        self.mem._txn_changed.add(UUID(int=8))
        self.assertIsNone(qp.try_project(self.q, 'label', True))
        self.mem.store.rows.assert_not_called()
