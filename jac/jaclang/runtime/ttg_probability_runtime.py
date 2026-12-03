"""Owner-only online profiling for background SQL. No native work is skipped.

Reusable buckets contain source hashes, never actor/row identities. Exact cache
keys and epoch objects live only in this bounded request-local ledger. Negative
necessity requires normal scope completion. Only a real foreground cache return
can be a positive service observation; Future completion is not publication.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
from functools import wraps
from time import perf_counter
from collections import OrderedDict, deque
from threading import RLock
from weakref import WeakKeyDictionary

from jaclang.runtime.ttg_probability_model import (
    ProbabilityModel, TargetKey, TargetObservation, PairObservation, Decision,
)


default_model = ProbabilityModel()
_block_counts = WeakKeyDictionary()
_block_count_lock = RLock()


def _block_count(engine, key, value=None):
    """Rolling unique-native-key counts per completed block; O(1) mean."""
    with _block_count_lock:
        table = _block_counts.setdefault(engine, OrderedDict())
        row = table.get(key)
        if value is not None:
            if row is None:
                if len(table) >= engine.max_keys:
                    table.popitem(last=False)
                row = [deque(maxlen=engine.window), 0]
                table[key] = row
            if len(row[0]) == engine.window:
                row[1] -= row[0][0]
            row[0].append(value); row[1] += value
            table.move_to_end(key)
        return (len(row[0]), row[1]/len(row[0])) if row and row[0] else (0, None)


def _optional_feedback(function):
    """A profiling failure must never fail or alter a foreground operation."""
    @wraps(function)
    def guarded(self, *args, **kwargs):
        try:
            return function(self, *args, **kwargs)
        except Exception:
            self.stats['errors'] += 1
            # A swallowed observer error cannot certify that a demand was
            # absent when the foreground later completes normally.
            for chain in self.chains.values():
                chain['valid'] = False
            for block in self.block_states.values():
                block['valid'] = False
            return None
    return guarded


@dataclass(eq=False)
class Opportunity:
    key: TargetKey
    cache_key: tuple
    epoch: object
    hook: float
    demand_id: int
    executed: bool = False
    demand: float | None = None
    published: float | None = None
    timely: bool | None = None
    native_ms: float | None = None
    cost_ms: float | None = None
    aliases: tuple = ()
    published_keys: frozenset = frozenset()
    block_instance: str | None = None
    block_group: str | None = None
    member_ids: tuple = ()
    demand_clock: str = 'lookup'


class BackgroundProfile:
    """Bounded, nonblocking mailbox-side policy; worker never receives self."""
    def __init__(self, owner, engine=default_model, limit=2048):
        self.owner, self.engine, self.limit = owner, engine, limit
        self.records, self.by_key, self.reads = [], {}, {}
        self.jobs = {}
        self.pair_trials = []
        self.chains = {}
        self.block_states = {}
        self.block_jobs = {}
        self.native_chain_snapshot = None
        self.block_native_snapshot = None
        self.stats = dict(opportunities=0, admitted=0, skipped=0, probes=0,
                          near_skips=0, hits=0, observed=0, censored=0,
                          overflow=0, errors=0, merged=0)
        self.stats['block_policy'] = []

    def begin_resolution(self):
        return (self, perf_counter(), [])

    @_optional_feedback
    def finish_resolution(self, token):
        end_resolution(token)

    def _add(self, key, cache_key, epoch, hook, demand_id):
        if len(self.records) >= self.limit:
            self.stats['overflow'] += 1
            return None
        r = Opportunity(key, cache_key, epoch, hook, demand_id)
        self.records.append(r)
        self.by_key.setdefault(cache_key, []).append(r)
        self.stats['opportunities'] += 1
        return r

    def _block_record(self, state, group, cache_key, demand_id):
        existing = state['by_key'].get(cache_key)
        if existing is not None:
            return existing
        r = self._add(group['key'], cache_key, state['bound'].epoch, state['hook'], demand_id)
        if r is None:
            state['valid'] = False
            return None
        r.block_instance = state['bound'].instance_id
        r.block_group = group['id']; r.member_ids = tuple(group['members'])
        r.executed = bool(state['jobs'])
        state['records'].append(r); state['by_key'][cache_key] = r
        return r

    def _block_key_records(self, cache_key):
        epoch = self.owner.mem._query_cache
        if type(cache_key) is tuple and len(cache_key) == 4 and cache_key[0] == 'ttg_compiled_pairs_v1':
            _, sources, shape, actor = cache_key
            candidates = [s for s in self.block_states.values()
                if s['tree_shape'] == shape and s['bound'].epoch is epoch and s['actor'] == actor
                and len(sources) == 1]
            if len(candidates) == 1:
                state = candidates[0]
                group = next(iter(state['groups'].values()))
                self._block_record(state, group, cache_key, group['members'][0])
            elif len(candidates) > 1:
                for state in candidates:
                    state['valid'] = False
        return [r for r in self.by_key.get(cache_key, ())
                if r.block_instance is not None and r.epoch is epoch]

    def plan_block(self, identity, program, shapes, origin, root, origins, actor,
                   bound_block, immediate=False, tree_shape=None):
        """One semantic block action, never pair-plus-leftover selection.

        Service units are unique exact cache keys, grouped by native query
        shape. Structural aliases are retained but cannot duplicate service or
        native cost. Required member necessity is a source fact, not a posterior.
        Forecast = expected unique native keys * measured service lower bound
        * measured same-shape native miss cost, summed across groups, minus ONE
        observed block worker wall. This is an observational transfer forecast.
        """
        template = bound_block.template
        if bound_block.epoch is not self.owner.mem._query_cache:
            return [], dict(program, demands=[], block_admitted=False, selected_pair=None)
        prior = self.block_states.get(bound_block.instance_id)
        if prior is not None:
            return prior['records'], dict(program, demands=program['demands'] if prior['admitted'] else [],
                                          block_admitted=prior['admitted'], selected_pair=None)
        state = dict(bound=bound_block, hook=perf_counter(), records=[], by_key={}, groups={},
                     member_groups={}, jobs=set(), costs={}, valid=True, admitted=False,
                     tree_shape=tree_shape, actor=actor)
        self.block_states[bound_block.instance_id] = state
        if template.kind == 'output_tree':
            groups = [(m, tree_shape, bound_block.origin, m.member_id) for m in template.members]
        else:
            demands = {str(d['id']): d for d in program['demands']}
            groups = []
            for member in template.members:
                demand = demands.get(member.member_id)
                if demand is None:
                    state['valid'] = False; break
                spec = demand['path']
                source = origin if spec['origin'] == 'here' else root if spec['origin'] == 'root' else origins.get(spec.get('local_name')) if spec['origin'] == 'local' else None
                groups.append((member, shapes.get(demand['id']), source, demand['id']))
        if not state['valid'] or any(not shape or source is None for _, shape, source, _ in groups):
            state['valid'] = False
            return [], dict(program, demands=[], block_admitted=False, selected_pair=None)
        shape_groups = {}
        for member, shape, source, demand_id in groups:
            # Exact runtime shape equality deduplicates loop/Visit aliases.
            group = shape_groups.get(shape)
            if group is None:
                group = dict(id=member.native_shape_key, members=[], required=False, shape=shape,
                    key=TargetKey(template.stats_key, 'shape:'+member.native_shape_key,
                                  ('sql_block_service_given_native_demand',), 0))
                shape_groups[shape] = group; state['groups'][group['id']] = group
            group['members'].append(member.member_id)
            group['required'] |= member.required
            state['member_groups'][member.member_id] = group
            cache_key = ('ttg_compiled_pairs_v1', (source,), shape, actor)
            self._block_record(state, group, cache_key, demand_id)
        for record in state['records']:
            record.member_ids = tuple(state['groups'][record.block_group]['members'])
        if not state['valid']:
            return state['records'], dict(program, demands=[], block_admitted=False, selected_pair=None)
        cost_key = TargetKey(template.stats_key, '__block_cost__', ('sql_block',), 0)
        state['cost_key'] = cost_key
        cost = self.engine.estimate(cost_key).speculative_ms
        forecast, known, probability = 0.0, cost.samples >= self.engine.min_samples, None
        for group in state['groups'].values():
            estimate = self.engine.estimate(group['key'])
            count_n, count = _block_count(self.engine, (template.stats_key, group['id']))
            # One unconditional finite target is known necessary; tree fanout
            # is learned only from completed actual native unique keys.
            count = max(1.0, count or 0.0) if group['required'] else count
            if (estimate.joint.samples < self.engine.min_samples
                    or estimate.native_miss_ms.samples < self.engine.min_samples
                    or count is None or (template.kind == 'output_tree' and count_n < self.engine.min_samples)):
                known = False
            if count is not None and estimate.native_miss_ms.mean is not None:
                forecast += count * estimate.joint.lower * estimate.native_miss_ms.mean
            probability = estimate.joint.probability
        benefit = forecast-cost.mean if cost.mean is not None else None
        near = immediate and template.kind == 'finite' and sum(m.required for m in template.members) == 1 and len(template.members) == 1
        if near:
            decision = self.engine.decide(cost_key, immediate=True)
        elif known and benefit is not None and benefit > 0:
            decision = Decision('admit', 'whole_block_expected_saving', probability, benefit)
        else:
            decision = self.engine._explore_or('whole_block_unknown_or_nonpositive', probability, benefit, True)
        state['admitted'] = decision.admitted
        self.stats['admitted' if decision.admitted else 'skipped'] += 1
        self.stats['probes'] += decision.action == 'explore'
        self.stats['near_skips'] += near
        state['summary'] = dict(block_id=template.block_id, instance_id=bound_block.instance_id,
            stats_key=template.stats_key, member_ids=list(template.member_ids),
            required_member_ids=[m.member_id for m in template.members if m.required],
            service_scope='unique_native_cache_keys_grouped_by_shape_not_source_site',
            action=decision.action, reason=decision.reason, expected_saving_ms=forecast,
            worker_cost_ms=cost.mean, expected_benefit_ms=benefit,
            groups=[dict(group_id=g['id'], member_ids=list(g['members'])) for g in state['groups'].values()])
        self.stats['block_policy'].append(state['summary'])
        return state['records'], dict(program, demands=program['demands'] if decision.admitted else [],
                                     block_admitted=decision.admitted, selected_pair=None)

    def plan(self, identity, program, shapes, origin, root, origins, actor,
             immediate=False):
        """Register independently scored full-result targets BEFORE admission.

        Shape aliases are constructed from already-bound identities/types only.
        Lookup/scalar/dynamic origins without such a key stay unsupported here.
        No compiler, object getter, query, or user predicate runs in this hook.
        """
        context = sha256(str(identity[0]).encode()).hexdigest()
        hook, epoch = perf_counter(), self.owner.mem._query_cache
        records, chosen = [], []
        for d in program['demands']:
            shape, spec = shapes.get(d['id']), d['path']
            source = (origin if spec['origin'] == 'here' else root
                      if spec['origin'] == 'root' else origins.get(spec.get('local_name'))
                      if spec['origin'] == 'local' else None)
            if not shape or source is None:
                continue
            cache_key = ('ttg_compiled_pairs_v1', (source,), shape, actor)
            # id is local to an emitted region; source identity binds its shape.
            label = f'{identity[1]}:{identity[2]}:{d["id"]}'
            key = TargetKey(context, label, (str(program['trigger']),), 0)
            r = self._add(key, cache_key, epoch, hook, d['id'])
            if r is None:
                continue
            records.append(r)
            if d.get('linear_profiled') and len(shape) == 1:
                # First entry is registered even when prefetch is rejected.
                # Later origins never borrow its relative-depth survival curve.
                self.chains.setdefault((key, id(epoch)), dict(
                    base=r, origin=source, shape=shape, actor=actor,
                    edges={}, demanded=set(), valid=True))
            # Measured short lead alone is not a semantic/static proof. A
            # direct visit fallback IS at the Access and needs no exploration.
            near = bool(immediate and not d.get('recurrence'))
            decision = self.engine.decide(key, immediate=near)
            if d.get('recurrence') and not decision.admitted:
                # A late first Access is NOT a veto on a block's later targets.
                # Probe once at block admission; do not create 32 probe chances.
                for depth in range(1, 33):
                    options = dict(allow_exploration=False)
                    if d.get('linear_profiled'):
                        # The compiler certifies one homogeneous query shape;
                        # only its origin binding changes with depth. Reuse a
                        # measured base miss as a labelled cost forecast when
                        # deeper hits have no own native miss observations.
                        # Never manufacture a per-depth observation.
                        options['native_cost_reference'] = key
                    later = self.engine.decide(replace(key, depth=depth), **options)
                    if later.admitted:
                        decision = later
                        break
            if decision.admitted:
                chosen.append(d)
                self.stats['admitted'] += 1
                self.stats['probes'] += decision.action == 'explore'
            else:
                self.stats['skipped'] += 1
                self.stats['near_skips'] += near
        # Pair exploration is an actual alternative action, not an inference
        # from two independently admitted queries. It can bootstrap fusion.
        chosen_ids = {d['id'] for d in chosen}
        mapping = {r.demand_id: r for r in records}
        selected_pair = None
        pair_choices = []
        for pair in program.get('fusion_pairs', ()):
            left, right = (mapping.get(i) for i in pair['ids'])
            if left is None or right is None:
                continue
            choice = self.engine.decide_merge(left.key, right.key, immediate=immediate)
            if choice.admitted:
                pair_choices.append((choice, pair))
            self.pair_trials.append((left, right))
        if pair_choices:
            # Exploration of an earlier candidate must not preempt a proven
            # useful later pair merely because of source ordering.
            choice, selected_pair = max(
                pair_choices,
                key=lambda item: (item[0].action == 'admit',
                                  item[0].expected_benefit_ms or 0.0))
            extra = len(set(selected_pair['ids']) - chosen_ids)
            self.stats['admitted'] += extra
            self.stats['skipped'] -= extra
            self.stats['probes'] += choice.action == 'explore'
            chosen_ids.update(selected_pair['ids'])
        chosen = [d for d in program['demands'] if d['id'] in chosen_ids]
        return records, dict(program, demands=chosen, selected_pair=selected_pair)

    def choose_pair(self, program, records):
        return program.get('selected_pair')

    @staticmethod
    def _survival_key(key, depth):
        return replace(key, history=key.history + ('native_first_chain',), depth=depth)

    @_optional_feedback
    def incomplete_resolution(self):
        # A partial/unkeyed/in-memory resolver cannot certify absence along
        # the native path. Preserve observed positives, censor negative labels.
        for chain in self.chains.values():
            chain['valid'] = False
        for state in self.block_states.values():
            state['valid'] = False

    @_optional_feedback
    def resolved(self, cache_key, pairs):
        """Passive full native path output, including topology/cache results.

        Link actual origin/target identities; never infer depth from visits or
        reports. This observes demand only, not background service or latency.
        """
        if (not cache_key or cache_key[0] != 'ttg_compiled_pairs_v1'
                or len(cache_key[1]) != 1):
            self.incomplete_resolution()
            return
        _, origins, shape, actor = cache_key
        epoch, origin = self.owner.mem._query_cache, origins[0]
        for record in self._block_key_records(cache_key):
            if record.demand is None:
                record.demand = perf_counter()
                record.demand_clock = 'resolved_return_upper_bound'
                if record.executed:
                    record.timely = False
        for chain in self.chains.values():
            if (chain['base'].epoch is not epoch or chain['shape'] != shape
                    or chain['actor'] != actor):
                continue
            if len(chain['demanded']) >= self.limit:
                chain['valid'] = False
                continue
            chain['demanded'].add(origin)
            if len(pairs) > 1 or (pairs and pairs[0][0] is None):
                chain['valid'] = False
                continue
            target = pairs[0][0] if pairs else None
            if origin in chain['edges'] and chain['edges'][origin] != target:
                chain['valid'] = False
            chain['edges'][origin] = target

    def survival(self, r, maximum=64):
        """Demand survival probabilities at certified SQL-origin depths.

        These are cumulative per-origin outcomes, NOT multiplied marginals.
        Service probability must NOT gate traversal: an early origin can be
        late while a deeper target still benefits from the same query plan.
        Sparse depths explore neutrally; only well observed upper bounds prune.
        """
        chain = self.chains.get((r.key, id(r.epoch)))
        if chain is None or chain['base'].cache_key != r.cache_key:
            return (1.0,) * maximum
        values = []
        for depth in range(1, maximum + 1):
            need = self.engine.estimate_need(self._survival_key(r.key, depth))
            values.append(need.upper if need.samples >= self.engine.min_samples else 1.0)
        return tuple(values)

    @_optional_feedback
    def seal_native_scope(self):
        """Freeze native completion evidence before its normal commit revokes
        the epoch. This neither publishes data nor extends a snapshot lease.
        Learning still waits for successful outer-scope completion.
        """
        self.native_chain_snapshot = tuple(self._chain_labels(True))
        if self.block_native_snapshot is None:
            self.block_native_snapshot = {
                instance_id: (state['valid'] and state['bound'].epoch is self.owner.mem._query_cache,
                    {group_id: sum(r.demand is not None and r.block_group == group_id
                                   for r in state['records']) for group_id in state['groups']})
                for instance_id, state in self.block_states.items()}

    def _chain_labels(self, complete):
        for chain in self.chains.values():
            base = chain['base']
            valid = chain['valid'] and base.epoch is self.owner.mem._query_cache
            node, seen, depths = chain['origin'], set(), set()
            for depth in range(self.limit):
                if node not in chain['demanded']:
                    break
                if node in seen or node not in chain['edges']:
                    valid = False
                    break
                seen.add(node)
                depths.add(depth)
                node = chain['edges'][node]
                if node is None:
                    break
            # Unlinked demand cannot be assigned a depth or silently ignored.
            if seen != chain['demanded']:
                valid = False
            for depth in range(1, 65):
                needed = True if depth in depths else False if complete and valid else None
                yield self._survival_key(base.key, depth), needed

    def _observe_survival(self, complete):
        labels = (self.native_chain_snapshot if complete and self.native_chain_snapshot is not None
                  else self._chain_labels(complete))
        for key, needed in labels:
            self.engine.observe(key, TargetObservation(needed, scope_complete=complete))

    def submitted(self, job, records):
        state = self.block_states.get(job.get('sql_block_instance_id'))
        if state is not None:
            state['jobs'].add(job['job_id'])
            self.block_jobs[job['job_id']] = state
            for r in state['records']:
                r.executed = True
            self.jobs[job['job_id']] = (state['records'], None)
            return
        selected = {d['id'] for d in job['program']['demands']}
        for r in records:
            r.executed = r.demand_id in selected
        self.jobs[job['job_id']] = (records, job.get('profile_pair'))

    @_optional_feedback
    def access(self, cache_key):
        """Called at a genuine native pairs resolver, not a planner probe."""
        now, epoch = perf_counter(), self.owner.mem._query_cache
        self._block_key_records(cache_key)
        read = self.reads.setdefault((id(epoch), cache_key),
                                     dict(epoch=epoch, at=now, hit=False, native_ms=None))
        if len(self.reads) > self.limit:
            self.reads.pop(next(iter(self.reads)))
        matches = []
        for r in self.by_key.get(cache_key, ()):
            if r.epoch is epoch and r.demand is None and now >= r.hook:
                r.demand = now
                if r.executed:
                    r.timely = False
                matches.append(r)
        return (matches, read, now)

    @_optional_feedback
    def hit(self, token, actual_key):
        """A cached return is BG service only with exact publication provenance."""
        if token is None:
            return
        matches, read, _ = token
        read['hit'] = True
        for r in matches:
            if (r.executed and r.epoch is self.owner.mem._query_cache
                    and actual_key in r.published_keys
                    and r.published is not None and r.published < r.demand):
                r.timely = True
                self.stats['hits'] += 1

    @_optional_feedback
    def native(self, token, elapsed_ms):
        if token is None:
            return
        matches, read, _ = token
        read['native_ms'] = elapsed_ms
        for r in matches:
            r.native_ms = elapsed_ms

    @_optional_feedback
    def result(self, record, result):
        """Bind actual constructed keys, including late/cancelled result proofs.

        SQL supplies exact recursive-origin depth; native visit count is NEVER
        substituted for graph depth. Result timestamps are observed-at-return.
        """
        block = self.block_jobs.get(record['job_id'])
        if block is not None:
            elapsed = result.get('profile_worker_ms')
            if elapsed is not None:
                from math import isfinite
                if type(elapsed) not in (int, float) or not isfinite(elapsed) or not 0 <= elapsed <= 1e9:
                    raise ValueError('Invalid whole-block worker cost')
                block['costs'][record['job_id']] = elapsed
            for path in result.get('profile_paths', ()):
                member_id, _, cache_key = path[:3]
                group = block['member_groups'].get(str(member_id))
                if group is None:
                    continue
                if (type(cache_key) is not tuple or len(cache_key) != 4
                        or cache_key[0] != 'ttg_compiled_pairs_v1'
                        or cache_key[2] != group['shape'] or cache_key[3] != block['actor']):
                    raise ValueError('Invalid block path identity')
                r = self._block_record(block, group, cache_key, member_id)
                if r is None:
                    continue
                r.member_ids = tuple(group['members'])
                if len(path) == 4:
                    r.aliases = tuple(dict.fromkeys((*r.aliases, path[3])))
                seen = self.reads.get((id(r.epoch), cache_key))
                if r.demand is None and seen is not None and seen['at'] >= r.hook:
                    r.demand, r.native_ms, r.timely = seen['at'], seen['native_ms'], False
            return  # block wall is NEVER divided among members or keys
        records, _ = self.jobs.get(record['job_id'], ([], None))
        if not records:
            return
        if not result.get('profile_merged'):
            self.jobs[record['job_id']] = (records, None)
        else:
            self.stats['merged'] += 1
        bases = {r.demand_id: r for r in records}
        paths = result.get('profile_paths', ())
        for path in paths:
            demand_id, depth, cache_key = path[:3]
            aliases = (path[3],) if len(path) == 4 else ()
            base = bases.get(demand_id)
            if base is None or type(depth) is not int or depth < 0:
                continue
            if depth == 0:
                if base.cache_key == cache_key:
                    base.aliases = aliases
                continue
            r = self._add(replace(base.key, depth=depth), cache_key, base.epoch,
                          base.hook, demand_id)
            if r is None:
                continue
            r.executed = True
            r.aliases = aliases
            records.append(r)
            seen = self.reads.get((id(r.epoch), cache_key))
            if seen is not None and seen['at'] >= r.hook:
                r.demand, r.native_ms = seen['at'], seen['native_ms']
                r.timely = False  # This result has not been published yet.
        active = [r for r in records if r.executed]
        elapsed = result.get('profile_worker_ms')
        if elapsed is not None and active:
            # Explicit equal allocation of ONE observed shared worker wall.
            # This is a cost estimate, never per-statement latency or CPU time.
            for r in active:
                r.cost_ms = elapsed / len(active)

    @_optional_feedback
    def published(self, record, puts):
        now = perf_counter()
        keys = {key for key, value in puts}
        records, _ = self.jobs.get(record['job_id'], ([], None))
        for r in records:
            if r.executed and r.epoch is self.owner.mem._query_cache and r.cache_key in keys:
                r.published = now
                r.published_keys = frozenset(keys.intersection((r.cache_key, *r.aliases)))

    def close(self, complete):
        self._observe_survival(complete)
        observations = {}
        for r in self.records:
            if r.block_instance is not None:
                # Source-required is a semantic fact, not an invented observed
                # Access. Group service estimates condition on actual demand.
                if r.demand is None:
                    continue
                observation = TargetObservation(needed=True, scope_complete=complete,
                    executed=r.executed, covered=True if r.published is not None else None,
                    timely=r.timely, lead_ms=(r.demand-r.hook)*1000 if r.demand_clock == 'lookup' else None,
                    ready_ms=(r.published-r.hook)*1000 if r.published is not None and (
                        r.published >= r.demand or r.timely is True) and r.demand_clock == 'lookup' else None,
                    native_miss_ms=r.native_ms)
                self.engine.observe(r.key, observation)
                self.stats['observed'] += 1
                continue
            needed = True if r.demand is not None else False if complete else None
            # A later invalidation must not erase an already observed demand.
            # A cached native hit that wasn't ours is NOT a BG service hit.
            observation = TargetObservation(
                needed=needed, scope_complete=complete, executed=r.executed,
                covered=True if r.published is not None else None,
                timely=r.timely if needed else None,
                lead_ms=(r.demand-r.hook)*1000 if needed else None,
                ready_ms=(r.published-r.hook)*1000 if r.published is not None and (
                    r.demand is None or r.published >= r.demand or r.timely is True) else None,
                native_miss_ms=r.native_ms, speculative_ms=r.cost_ms)
            self.engine.observe(r.key, observation)
            observations[r] = observation
            self.stats['observed'] += 1
            self.stats['censored'] += needed is None
        for left, right in self.pair_trials:
            if left not in observations or right not in observations:
                continue
            merged = any(pair is not None and pair['ids'] == [left.demand_id, right.demand_id]
                         and left in records and right in records
                         for records, pair in self.jobs.values())
            cost = left.cost_ms + right.cost_ms if left.cost_ms is not None and right.cost_ms is not None else None
            self.engine.observe_pair(left.key, right.key, PairObservation(
                observations[left], observations[right], action='merged' if merged else 'separate',
                merged_cost_ms=cost if merged else None,
                separate_cost_ms=cost if not merged else None))
        for state in self.block_states.values():
            if state['costs']:
                self.engine.observe(state['cost_key'], TargetObservation(None, executed=True,
                    speculative_ms=sum(state['costs'].values())))
            sealed_valid, sealed_counts = (self.block_native_snapshot or {}).get(
                state['bound'].instance_id, (False, {}))
            valid = complete and state['valid'] and sealed_valid
            measured = []
            for group in state['groups'].values():
                records = [r for r in state['records'] if r.block_group == group['id'] and r.demand is not None]
                if valid:
                    _block_count(self.engine, (state['bound'].template.stats_key, group['id']), sealed_counts[group['id']])
                measured.append(dict(group_id=group['id'], member_ids=list(group['members']),
                    native_unique_keys=len(records), BG_served_unique_keys=sum(r.timely is True for r in records),
                    actual_native_miss_ms=sum(r.native_ms for r in records if r.native_ms is not None)))
            if 'summary' in state:
                state['summary'].update(observed_groups=measured,
                    actual_worker_ms=sum(state['costs'].values()) if state['costs'] else None,
                    native_scope_complete=valid)
        self.records.clear(); self.by_key.clear(); self.reads.clear(); self.jobs.clear()
        self.pair_trials.clear()
        self.chains.clear()
        self.native_chain_snapshot = None
        self.block_native_snapshot = None
        self.block_states.clear(); self.block_jobs.clear()


def begin_resolution(mem):
    bg = getattr(mem, '_ttg_background_sql', None)
    profile = getattr(bg, 'probability', None)
    return (profile, perf_counter(), []) if profile is not None else None


def end_resolution(token):
    if token is not None:
        profile, start, accesses = token
        # A resolver normally uses one SQL pairs lookup. Avoid attributing its
        # full wall repeatedly if future resolver implementations use several.
        if len(accesses) == 1 and not accesses[0][1]['hit']:
            profile.native(accesses[0], (perf_counter()-start)*1000)
