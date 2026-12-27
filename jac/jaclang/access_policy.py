"""Process-wide ACL contract. Set JAC_ACCESS_POLICY before importing Jac.

The same policy must apply to compiled reads, in-memory walks and worker
threads. It cannot be toggled on a request or on a running connection.
"""
import os

POLICY = os.environ.get("JAC_ACCESS_POLICY", "owner_only")
if POLICY not in ("owner_only", "full"):
    raise ValueError("JAC_ACCESS_POLICY must be owner_only or full")
OWNER_ONLY = POLICY == "owner_only"


def actor_slots():
    """Parameters of gated SQL emitted by the dependency/region builders."""
    slots = [["actor_uuid", "uuid", False]]
    if not OWNER_ONLY:
        slots.append(["actor_text", "text", False])
    return slots


def target_visibility():
    """Only for the standard target alias n in certified read rules."""
    owner = "n.root_id = CAST(:actor_uuid AS uuid)"
    if OWNER_ONLY:
        return owner
    return (
        f"({owner} OR (n.props->'access'->>'all')::int > -1 OR "
        "(n.props->'access'->'roots'->'anchors') ? CAST(:actor_text AS text) OR "
        "EXISTS (SELECT 1 FROM anchors ge WHERE ge.kind = 'EdgeAnchor' "
        "AND ge.src = CAST(:actor_uuid AS uuid) AND "
        "(n.props->'access'->'groups'->'anchors') ? CAST(ge.dst AS text)))"
    )


def validate_acl_slots(slots):
    """Reject a stale gated template before binding, including old native keys."""
    names = {s[0] for s in slots}
    for actor in names:
        if actor == "actor_uuid":
            text = "actor_text"
        elif actor.startswith("h") and actor.endswith("amu") and actor[1:-3].isdigit():
            text = actor[:-1] + "t"
        else:
            continue
        if (text in names) == OWNER_ONLY:
            raise ValueError("ACL template policy mismatch. Recompile under JAC_ACCESS_POLICY.")
