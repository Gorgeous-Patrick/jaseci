"""Optional ordered two-hop SELECT for an exact flat-pair certificate."""
from itertools import groupby

from jaclang.runtime.ttg_call_hops import emitters
from jaclang.runtime.ttg_flat_pair import _proof, compile_pair

PREFIX = 'SELECT s.id,s.arch_type,s.arch_module,s.props,a.*,b.* FROM anchors s '
# Recognize only the exact closed hop projection, before parameter binding.
_WINDOWS = 'row_number() OVER (ORDER BY e.seq,e.id) AS ord, count(*) OVER () AS arity, '
_ORDER = 'e.seq AS edge_seq, CAST(NULL AS bigint) AS reserved, '


def compile_ordered(rules, gated, descriptor):
    """Same hop filters and first-visit marker. Only outer order is required."""
    if compile_pair(rules, gated, descriptor) is None:
        return None
    values = {}
    _, path, _, _ = emitters(gated, values)
    first = path('s.id', rules[0], payload=True, first_visit=True)
    second = path('a.target_id', rules[1], payload=True)
    if (values != descriptor['params'] or first.count(_WINDOWS) != 1
            or second.count(_WINDOWS) != 1):
        return None
    return (PREFIX
            + f'LEFT JOIN LATERAL ({first.replace(_WINDOWS, _ORDER)}) a ON TRUE '
            + f'LEFT JOIN LATERAL ({second.replace(_WINDOWS, _ORDER)} AND a.first_visit) b ON TRUE '
            + 'WHERE s.id=CAST(:origin AS uuid) '
              'ORDER BY a.edge_seq,a.edge_id,b.edge_seq,b.edge_id LIMIT :row_limit')


def confirmed_count(event, sql):
    """Accept a command count only on the same completed, idle worker batch."""
    stmts = event['statements']
    if (event['phase'] != 'ready' or event['transaction_status'] != 'I'
            or event['ready_count'] != 1 or len(stmts) not in (7, 8)
            or stmts[-3]['sql'] != sql or not sql.startswith(PREFIX)
            or stmts[-2]['sql'] != 'ROLLBACK' or stmts[-1]['sql'] != 'RESET ALL'
            or any(s['status'] != 'completed' for s in stmts)):
        raise ValueError('Incomplete ordered pair batch')
    data = stmts[-3]
    count = data['row_count']
    if type(count) is not int or data['command'] != f'SELECT {count}':
        raise ValueError('PostgreSQL count differs from decoded rows')
    return count


def _ordered_key(row, pos):
    seq, edge = row[pos + 4], row[pos + 1]
    if (row[pos + 5] is not None or not edge
            or (seq is not None and type(seq) is not int)):
        raise ValueError('Missing edge or invalid order key')
    # PostgreSQL ascending NULLS LAST, then UUID in canonical textual order.
    return (seq is None, seq, edge)


def _number(row, pos, ordinal, total):
    return (*row[pos:pos+4], ordinal, total, *row[pos+6:pos+14])


def reconstruct(rows, limit, confirmed):
    """Use only complete, uncapped, ordered results from the trusted SELECT.

    Each physical row accounts for at least one logical record. A limit+1
    sentinel therefore suffices even if the JOIN stops inside a child group.
    The original recursive validator still verifies mandatory rules, type
    bindings, predicates, branch bounds and reachability before publication.
    """
    if (type(limit) is not int or limit < 1 or not rows or len(rows) > limit
            or type(confirmed) is not int or confirmed != len(rows)
            or any(len(r) != 33 for r in rows)):
        raise ValueError('Incomplete or oversized ordered result')
    source = tuple(rows[0][:4])
    if rows[0][4] is None:
        if len(rows) != 1 or any(x is not None for x in rows[0][4:]):
            raise ValueError('Invalid empty first hop')
        return [_proof(source, rows[0][4:18], 0)]

    parents, output, expanded, edges = [], [], set(), set()
    prev = None
    for edge, copies in groupby(rows, key=lambda row: row[5]):
        group = list(copies)
        row = group[0]
        key = _ordered_key(row, 4)
        if (tuple(row[:4]) != source or row[4] is None or edge in edges
                or (prev is not None and key <= prev)):
            raise ValueError('Invalid first-hop order or source')
        prev = key
        edges.add(edge)
        parents.append(row)
        target = row[4]
        if target in expanded:
            if (row[18] is not False or len(group) != 1
                    or any(x is not None for x in row[19:])):
                raise ValueError('Invalid repeated target')
        else:
            if row[18] is not True:
                raise ValueError('Missing first occurrence')
            expanded.add(target)
            child = (target, row[6], row[7], row[10])
            if row[19] is None:
                if len(group) != 1 or any(x is not None for x in row[19:]):
                    raise ValueError('Invalid empty second hop')
                output.append(_proof(child, row[19:], 1))
            else:
                last, seen = None, set()
                for i, copy in enumerate(group, 1):
                    order = _ordered_key(copy, 19)
                    if (copy[19] is None or copy[20] in seen or copy[:19] != row[:19]
                            or (last is not None and order <= last)):
                        raise ValueError('Invalid second-hop order or source')
                    seen.add(copy[20])
                    last = order
                    output.append(_proof(child, _number(copy, 19, i, len(group)), 1))
        if len(parents) + len(output) > limit:
            raise ValueError('Logical row cap exceeded')
    output.extend(_proof(source, _number(row, 4, i, len(parents)), 0)
                  for i, row in enumerate(parents, 1))
    output.sort(key=lambda r: (str(r[0]), r[11], r[5] or 0))
    return output
