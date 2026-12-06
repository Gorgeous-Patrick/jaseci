"""SQL-side expected visit expansion for certified homogeneous block chains.

The first supported region has one reusable block template and a conditional
self-transition. Each origin's ONE hop is a complete block; only future origins
are pruned. Branching/multi-type region composition is deliberately unsupported.
Counts are native queue insertions, not cache hits, SQL rows, or Bernoulli labels.
"""
from collections import OrderedDict, deque
from dataclasses import dataclass
from math import isfinite
from threading import RLock


@dataclass(frozen=True)
class VisitEstimate:
    samples: int
    mean: float | None


class VisitCountModel:
    """Bounded rolling arithmetic means; unknown is distinct from zero."""
    def __init__(self, window=4096, max_keys=256, min_samples=16):
        if not (1 <= min_samples <= window <= 16384 and 1 <= max_keys <= 4096):
            raise ValueError('Invalid visit model bounds')
        self.window, self.max_keys, self.min_samples = window, max_keys, min_samples
        self._rows, self._lock = OrderedDict(), RLock()

    def observe(self, key, count):
        if not isinstance(key, str) or not key:
            raise ValueError('Source-bound transition key required')
        if type(count) is not int or not 0 <= count <= 4096:
            raise ValueError('Native insertion count required')
        with self._lock:
            if key not in self._rows:
                if len(self._rows) == self.max_keys:
                    self._rows.popitem(last=False)
                self._rows[key] = [deque(), 0]
            row = self._rows[key]
            if len(row[0]) == self.window:
                row[1] -= row[0].popleft()
            row[0].append(count); row[1] += count
            self._rows.move_to_end(key)

    def estimate(self, key):
        with self._lock:
            row = self._rows.get(key)
            return VisitEstimate(len(row[0]), row[1] / len(row[0])) if row else VisitEstimate(0, None)


default_visit_model = VisitCountModel()


class VisitTrace:
    """One scope's native activations, including branches that do not visit.

    Only a normally completed scope trains. Observation failures/overflow censor
    the scope. Snapshot publication, query-cache epochs and BG outcomes are not
    evidence of native queue insertion. No model decisions happen here.
    """
    def __init__(self, model=default_visit_model, limit=4096):
        self.model, self.limit = model, limit
        self.rows, self.active, self.valid = [], None, True

    def entry(self, key):
        if len(self.rows) >= self.limit:
            self.valid = False; self.active = None
            return
        self.active = [key, 0, 0]
        self.rows.append(self.active)

    def confirm(self):
        # The existing compiler visit checkpoint is AFTER Jac.visit/osp_visit.
        # A real insertion callback must precede this site confirmation.
        if self.active is None or self.active[2] != 1:
            self.valid = False
        else:
            self.active[2] = 2

    def inserted(self, count):
        if self.active is None or self.active[2] != 0 or type(count) is not int or not 0 <= count <= 4096:
            self.valid = False
            return
        self.active[1] += count
        self.active[2] = 1
        if self.active[1] > 4096:
            self.valid = False

    def finish(self, complete):
        valid = complete and self.valid and not any(row[2] == 1 for row in self.rows)
        if valid:
            for key, count, _ in self.rows:
                self.model.observe(key, count)
        result = dict(activations=len(self.rows), insertions=sum(r[1] for r in self.rows),
                      trained=len(self.rows) if valid else 0, censored=not valid)
        self.rows.clear(); self.active = None
        return result


def validate_parameters(mean, threshold):
    if any(type(x) not in (float, int) or not isfinite(x) for x in (mean, threshold)):
        raise ValueError('Finite expectation parameters required')
    if not 0 <= mean <= 4096 or not 0 < threshold <= 1:
        raise ValueError('Invalid visit expectation/threshold')
    return float(mean), float(threshold)


def compile_region_sql(rule, actor):
    """One recursive ID statement, float expectation accumulated INSIDE SQL.

    Known fanout >1 is a boundary in this first linear certificate, never an
    assertion that a probabilistic count is <=1. Origin rows remain complete;
    missing descendants are not empty-result proofs. Existing row/depth caps
    bound unknown/exploratory and nondecaying transitions.
    """
    import jaclang.sql as q
    from jaclang.runtime.ttg_sql import _BuildColumns, _select, _all, _cmp
    from jaclang.runtime.ttg_fusion_sql import _native_path, _path_output
    cols = _BuildColumns()
    walk = q.cte_ref([q.field('origin_id', q.uuid_type()), q.field('depth', q.int64_type()),
                     q.field('expected_visits', q.float64_type())])
    seed = _select(None, [('origin_id', q.slot('origin', q.uuid_type())), ('depth', q.int64(0)),
                          ('expected_visits', q.param(q.float64_type(), 1.0))])
    product = q.multiply_float64(cols.col(walk, 'expected_visits'),
                                 q.slot('transition_mean', q.float64_type()))
    # Saturation only above every legal cutoff avoids floating overflow on
    # nondecaying models. It does not claim to report the saturated true mean.
    ceiling = q.param(q.float64_type(), 1e12)
    expected = q.case_([(_cmp(product, ceiling, '>'), ceiling)], product)
    matches = _native_path(cols, cols.col(walk, 'origin_id'), rule['hops'], actor, True)
    step = _select(walk, [('origin_id', cols.col(matches, 'target_id')),
                         ('depth', q.add(cols.col(walk, 'depth'), q.int64(1))),
                         ('expected_visits', expected)], joins=[q.cross_join(matches)],
        predicate=_all([_cmp(product, q.slot('min_expected_visits', q.float64_type()), '>='),
                        _cmp(cols.col(walk, 'depth'), q.slot('max_depth', q.int64_type()), '<'),
                        _cmp(cols.col(matches, 'arity'), q.int64(1)),
                        _cmp(cols.col(matches, 'arch_type'), q.slot('source_type', q.text_type())),
                        _cmp(cols.col(matches, 'arch_module'), q.slot('source_module', q.text_type()))]))
    q.define_cte(walk, q.union_all(seed, step), recursive=True)
    body = _path_output(cols, walk, cols.col(walk, 'origin_id'), cols.col(walk, 'depth'),
                        rule['hops'], 0, actor, True)
    return q.compile_sql(q.ordered(body, [q.asc(q.output(q.field('depth', q.int64_type()))),
        q.asc(q.output(q.field('ord', q.nullable(q.int64_type()))))],
        limit=q.slot('row_limit', q.int64_type())))


def compile_catalog(plan):
    """Expose conditional recurrence as a region of per-origin SQLBlocks.

    Deterministic output trees keep their existing catalog and SQL unchanged.
    This first catalog supports one conditional homogeneous transition only.
    """
    import hashlib
    import json
    regions = {}
    for key, program in plan['background_sql']['programs'].items():
        if not key.endswith(':-1') or program.get('sql_block_id'):
            continue
        ds = program['demands']
        if len(ds) != 1 or not ds[0].get('region_templates'):
            continue
        identity = hashlib.sha256(json.dumps([plan['abilities'], key, ds[0]['path']],
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        block_id, region_id = 'region-block:' + identity[:24], 'sqlregion:' + identity[:24]
        spec = dict(region_id=region_id, block_ids=[block_id], entry_block=block_id,
                    kind='conditional_linear', transition_key=identity,
                    transitions=[dict(source=block_id, target=block_id, visit_demand=ds[0]['id'])],
                    max_depth=1023, min_expected_visits=0.2,
                    semantics='Complete one-hop blocks; SQL gates only next origins; native control unchanged')
        program['sql_region'] = spec
        ability = key.rsplit(':', 1)[0]
        aliases = [k for k, p in plan['background_sql']['programs'].items()
                   if k.split(':', 1)[0] == ability and len(p['demands']) == 1
                   and p['demands'][0]['path'] == ds[0]['path']]
        for alias in aliases:
            projection = plan['background_sql']['programs'][alias]
            old_id = projection.pop('sql_block_id', None)
            if old_id is not None:
                plan['sql_blocks'].pop(old_id, None)
        # The visit guard precedes this block. required=True describes the
        # block once entered, never asserts that its ability always visits.
        plan['sql_blocks'][block_id] = dict(block_id=block_id, source_key=identity, kind='finite',
            members=[dict(member_id=str(ds[0]['id']), native_shape_key=identity, required=True)],
            member_ids=[str(ds[0]['id'])], program_keys=aliases, certificate_key=None,
            ability=key.rsplit(':', 1)[0], conditional_entry=True)
        regions[region_id] = spec
    return regions


def decode_region_rows(rows, origin, source_type, source_module, max_depth):
    """Validate complete retained blocks, never infer an empty pruned block."""
    from uuid import UUID
    if not rows or len(rows) > 2048:
        raise ValueError('Region seed missing or row overflow')
    groups, arities, empties, identities = {}, {}, set(), {}
    for row in rows:
        if len(row) != 9 or row[0] != 0 or type(row[1]) is not int or not 0 <= row[1] <= max_depth:
            raise ValueError('Invalid region row/depth/slot')
        key = (row[1], UUID(str(row[2])))
        if key in empties:
            raise ValueError('Duplicate/mixed region empty marker')
        pairs = groups.setdefault(key, [])
        if row[3] is None:
            if pairs or any(x is not None for x in row[4:]):
                raise ValueError('Invalid region empty marker')
            empties.add(key)
        else:
            if type(row[7]) is not int or row[7] != len(pairs) + 1 or type(row[8]) is not int or row[8] <= 0:
                raise ValueError('Invalid region ordinality/arity')
            if arities.setdefault(key, row[8]) != row[8]:
                raise ValueError('Changing region arity')
            if type(row[5]) is not str or type(row[6]) is not str:
                raise ValueError('Missing region target identity')
            pairs.append((UUID(str(row[3])), UUID(str(row[4]))))
            identities[key] = (row[5], row[6])
    if (0, UUID(str(origin))) not in groups:
        raise ValueError('Wrong region seed')
    by_depth = {}
    for (depth, source), pairs in groups.items():
        if depth in by_depth or len(pairs) != arities.get((depth, source), 0):
            raise ValueError('Duplicate depth or incomplete region block')
        by_depth[depth] = (source, tuple(pairs), depth)
    if set(by_depth) != set(range(len(by_depth))):
        raise ValueError('Missing intermediate region block')
    for depth in range(1, len(by_depth)):
        previous, pairs, _ = by_depth[depth-1]
        if len(pairs) != 1 or pairs[0][0] != by_depth[depth][0] or identities.get((depth-1, previous)) != (source_type, source_module):
            raise ValueError('Unproved homogeneous region transition')
    return [by_depth[d] for d in range(len(by_depth))]
