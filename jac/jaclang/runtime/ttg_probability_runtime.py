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

from jaclang.runtime.ttg_probability_model import (
    ProbabilityModel, TargetKey, TargetObservation, PairObservation,
)


default_model = ProbabilityModel()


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


class BackgroundProfile:
    """Bounded, nonblocking mailbox-side policy; worker never receives self."""
    def __init__(self, owner, engine=default_model, limit=2048):
        self.owner, self.engine, self.limit = owner, engine, limit
        self.records, self.by_key, self.reads = [], {}, {}
        self.jobs = {}
        self.pair_trials = []
        self.chains = {}
        self.native_chain_snapshot = None
        self.stats = dict(opportunities=0, admitted=0, skipped=0, probes=0,
                          near_skips=0, hits=0, observed=0, censored=0,
                          overflow=0, errors=0, merged=0)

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
        selected = {d['id'] for d in job['program']['demands']}
        for r in records:
            r.executed = r.demand_id in selected
        self.jobs[job['job_id']] = (records, job.get('profile_pair'))

    @_optional_feedback
    def access(self, cache_key):
        """Called at a genuine native pairs resolver, not a planner probe."""
        now, epoch = perf_counter(), self.owner.mem._query_cache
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
        self.records.clear(); self.by_key.clear(); self.reads.clear(); self.jobs.clear()
        self.pair_trials.clear()
        self.chains.clear()
        self.native_chain_snapshot = None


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
