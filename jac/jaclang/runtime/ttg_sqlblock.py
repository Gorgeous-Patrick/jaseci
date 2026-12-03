"""Immutable semantic SQL blocks and bounded owner-local native provenance.

Templates describe source members, not transport statements. Bindings retain an
opaque epoch only on the owner; jobs must carry primitive IDs instead. Registry
coverage is recorded evidence, never cache completeness, ACL or permission.
"""
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
from threading import RLock
from uuid import UUID


def _text(value, name):
    if type(value) is not str or not value or len(value) > 1024:
        raise ValueError(name + " must be a nonempty bounded string")
    return value


def _uuid(value):
    if type(value) is UUID:
        return value
    if type(value) is str:
        return UUID(value)
    raise ValueError("origin/actor must be UUID or UUID string")


def _limit(value, ceiling=4096):
    if type(value) is not int or not 1 <= value <= ceiling:
        raise ValueError("limit must be a positive bounded integer")
    return value


@dataclass(frozen=True)
class BlockMember:
    member_id: str
    native_shape_key: str
    required: bool = True

    def __post_init__(self):
        _text(self.member_id, "member_id"); _text(self.native_shape_key, "native_shape_key")
        if type(self.required) is not bool:
            raise ValueError("required must be bool")


@dataclass(frozen=True)
class SQLBlockTemplate:
    source_key: str
    block_id: str
    members: tuple[BlockMember, ...]
    kind: str = "finite"
    certificate_key: str | None = None
    stats_key: str = field(init=False)

    def __post_init__(self):
        _text(self.source_key, "source_key"); _text(self.block_id, "block_id")
        if type(self.members) is not tuple or not 1 <= len(self.members) <= 64:
            raise ValueError("members must be an immutable nonempty tuple, at most64")
        if any(type(m) is not BlockMember for m in self.members):
            raise ValueError("members must be BlockMember")
        if len({m.member_id for m in self.members}) != len(self.members):
            raise ValueError("duplicate member ID")
        if self.kind not in ("finite", "output_tree"):
            raise ValueError("unsupported block kind")
        if self.certificate_key is not None:
            _text(self.certificate_key, "certificate_key")
        if self.kind == "output_tree" and self.certificate_key is None:
            raise ValueError("output_tree requires a source certificate identity")
        identity = [self.source_key, self.block_id, self.kind, self.certificate_key,
                    [(m.member_id, m.native_shape_key, m.required) for m in self.members]]
        object.__setattr__(self, "stats_key", sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest())

    @property
    def member_ids(self):
        return tuple(m.member_id for m in self.members)

    def member_need(self, member_id):
        for member in self.members:
            if member.member_id == member_id:
                return True if member.required else None
        raise ValueError("unknown block member")


@dataclass(frozen=True, eq=False)
class BoundSQLBlock:
    template: SQLBlockTemplate
    origin: UUID
    actor: UUID | None
    epoch: object = field(repr=False)
    scope_key: str
    instance_id: str = field(init=False)

    def __post_init__(self):
        if type(self.template) is not SQLBlockTemplate or self.epoch is None:
            raise ValueError("validated template and opaque epoch required")
        object.__setattr__(self, "origin", _uuid(self.origin))
        if self.actor is not None:
            object.__setattr__(self, "actor", _uuid(self.actor))
        _text(self.scope_key, "scope_key")
        identity = [self.template.stats_key, self.scope_key, id(self.epoch),
                    str(self.actor) if self.actor else None,
                    None if self.template.kind == "output_tree" else str(self.origin)]
        object.__setattr__(self, "instance_id", sha256(json.dumps(identity).encode()).hexdigest())

    @property
    def instance_key(self):
        return self.instance_id


class BlockBindings:
    """Owner-only registry. No active binding is evicted to admit another.

    summary is a JSON-ready live owner view, allowing O(1) attachment to counts.
    snapshot() copies it for a final external receipt. Native entry recording is
    explicit: binding/worker submission alone is never an observed activation.
    """
    def __init__(self, limit=256, entry_limit=4096, coverage_limit=4096):
        self.limit, self.entry_limit, self.coverage_limit = map(_limit, (limit, entry_limit, coverage_limit))
        self._bindings, self._rows, self._coverage = {}, {}, {}
        self._templates = {}
        self._entry_count = 0
        self.summary = dict(version=1, templates=[], instances=[], truncated=False,
                            dropped_bindings=0, dropped_entries=0, dropped_coverage=0)

    def bind(self, template, origin, actor, epoch, scope_key):
        candidate = BoundSQLBlock(template, origin, actor, epoch, scope_key)
        if candidate.instance_id in self._bindings:
            return self._bindings[candidate.instance_id]
        if len(self._bindings) >= self.limit:
            self.summary['dropped_bindings'] += 1; self.summary['truncated'] = True
            return None
        self._bindings[candidate.instance_id] = candidate
        if template.stats_key not in self._templates:
            row = dict(block_id=template.block_id, stats_key=template.stats_key,
                       source_key=template.source_key, kind=template.kind,
                       certificate_key=template.certificate_key,
                       member_ids=list(template.member_ids),
                       members=[dict(member_id=m.member_id, native_shape_key=m.native_shape_key,
                                     required=m.required) for m in template.members])
            self._templates[template.stats_key] = row; self.summary['templates'].append(row)
        row = dict(instance_id=candidate.instance_id, block_id=template.block_id,
                   template_key=template.stats_key, scope_key=scope_key,
                   origin=str(candidate.origin), actor=str(candidate.actor) if candidate.actor else None,
                   epoch_token=id(epoch), member_ids=list(template.member_ids), activations=[],
                   dropped_entries=0, coverage_origins=[], coverage_known=False)
        self._rows[candidate.instance_id] = row; self.summary['instances'].append(row)
        return candidate

    def _owned(self, bound):
        if type(bound) is not BoundSQLBlock or self._bindings.get(bound.instance_id) is not bound:
            raise ValueError("binding does not belong to this owner registry")
        return self._rows[bound.instance_id]

    def record_activation(self, bound, origin, member_ids):
        row = self._owned(bound); origin = _uuid(origin)
        if type(member_ids) not in (tuple, list) or len(member_ids) > 64:
            raise ValueError("bounded member IDs required")
        ids = tuple(dict.fromkeys(member_ids))
        if any(type(m) is not str or m not in bound.template.member_ids for m in ids):
            raise ValueError("activation has unknown member ID")
        if self._entry_count >= self.entry_limit:
            row['dropped_entries'] += 1; self.summary['dropped_entries'] += 1
            self.summary['truncated'] = True
            return False
        row['activations'].append(dict(origin=str(origin), member_ids=list(ids)))
        self._entry_count += 1
        return True

    def record_coverage(self, bound, origins):
        """Only caller-validated complete per-origin result evidence goes here."""
        row = self._owned(bound)
        if type(origins) not in (tuple, list, frozenset) or len(origins) > self.coverage_limit:
            raise ValueError("bounded actual origin collection required")
        actual = frozenset(_uuid(o) for o in origins)
        combined = self._coverage.get(bound.instance_id, frozenset()) | actual
        if len(combined) > self.coverage_limit:
            self.summary['truncated'] = True; self.summary['dropped_coverage'] += 1
            return False
        self._coverage[bound.instance_id] = combined
        row['coverage_origins'] = sorted(str(o) for o in combined)
        row['coverage_known'] = True
        return True

    def snapshot(self):
        # JSON-ready bounded primitives only, no epoch or Session references.
        return json.loads(json.dumps(self.summary))


class TransitionHistory:
    """Bounded immediate-next-native-block observations, not worker events.

    Only explicitly supplied eligible (source, target) opportunities are scored.
    Repeat activations of the same bound instance are one logical block entry.
    Incomplete scopes preserve observed transitions but never label absence.
    A censored/truncated trace cannot certify adjacency and records only None.
    """
    def __init__(self, window=128, max_edges=256, max_entries=256):
        self.window, self.max_edges, self.max_entries = map(_limit, (window, max_edges, max_entries))
        self._rows = OrderedDict()
        self._lock = RLock()

    def observe_native(self, entries, opportunities, *, complete, censored=False, context="native"):
        _text(context, "context")
        if type(complete) is not bool or type(censored) is not bool:
            raise ValueError("complete/censored must be explicit bool")
        if type(entries) not in (tuple, list) or len(entries) > self.max_entries:
            raise ValueError("bounded actual native entry sequence required")
        if type(opportunities) not in (tuple, list) or len(opportunities) > 64:
            raise ValueError("bounded explicit eligible opportunity set required")
        eligible = set()
        for pair in opportunities:
            if type(pair) not in (tuple, list) or len(pair) != 2 or any(type(t) is not SQLBlockTemplate for t in pair):
                raise ValueError("opportunities must be template pairs")
            eligible.add((pair[0].stats_key, pair[1].stats_key))
        unique, seen = [], set()
        for entry in entries:
            if type(entry) is not BoundSQLBlock:
                raise ValueError("only actual bound native entries may be supplied")
            if unique and (entry.scope_key != unique[0].scope_key or entry.actor != unique[0].actor
                           or entry.epoch is not unique[0].epoch):
                raise ValueError("cannot join request/actor/epoch scopes")
            if entry.instance_id not in seen:
                unique.append(entry); seen.add(entry.instance_id)
        observations = []
        for index, entry in enumerate(unique):
            following = unique[index+1].template.stats_key if index+1 < len(unique) else None
            for source, target in sorted(eligible):
                if source != entry.template.stats_key:
                    continue
                value = None if censored else True if following == target else False if complete else None
                observations.append(((context, source, target), value))
        with self._lock:
            for key, value in observations:
                if key not in self._rows:
                    if len(self._rows) == self.max_edges:
                        self._rows.popitem(last=False)
                    self._rows[key] = deque(maxlen=self.window)
                self._rows.move_to_end(key); self._rows[key].append(value)
        return len(observations)

    def estimate(self, source, target, context="native"):
        _text(context, "context")
        if type(source) is not SQLBlockTemplate or type(target) is not SQLBlockTemplate:
            raise ValueError("template identities required")
        with self._lock:
            rows = tuple(self._rows.get((context, source.stats_key, target.stats_key), ()))
        known = sum(value is not None for value in rows)
        entered = sum(value is True for value in rows)
        return dict(known=known, entered=entered, absent=known-entered,
                    censored=len(rows)-known, probability=entered/known if known else None)
