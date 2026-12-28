# Explicit terminal reads in Jac

The Python backend recognizes three ordinary Jac calls. There are no new
reserved words. Import the operations from the graph query module.

```jac
import from jaclang.runtime.graph_query { unordered, project_field, field_set }
```

Use these expressions in place of a direct graph read when the consumer
has a weaker result contract. For example, in a navigation walker

```jac
pages = [->:NavChild:->[?:NavPage, published == True, hidden == False]];
pages.sort(key=lambda (p: NavPage) { p.position; });
self.branches.update(field_set(
    [pages ->:NavChild:->[?:NavPage, published == True, hidden == False]],
    "parent_id"
));
visit : 0 : pages;
```

Only the separate probe for the existence of subpages consumes a set.
The display traversal still sees every candidate in the original order.
The parent field is a stored attribute of the child. The read still uses
edges, predicates, and the session's access policy.

| Expression | Contract | Example for distinct nodes A,B,C with labels x,x,y |
| --- | --- | --- |
| `unordered([-->])` | Normal node list, no promise about relative order | Any permutation of A,B,C |
| `project_field([-->], "label")` | Ordered list with one field value per resulting node | x,x,y |
| `field_set([-->], "label")` | Set of distinct field values | {x,y} |

Use an ordered read for indexing, pagination, ordered side effects or scheduling
visits whose order matters. Unordered reads still deduplicate nodes by identity.
Do not use a field set to count nodes. The ordered projection needs node identity
to handle multiple edges to the same node. A field set can discard both IDs.

## Execution

The compiler recognizes a synchronous direct traversal and a literal field
argument. At runtime the callable is checked by identity. Aliases, computed
field arguments and already evaluated lists work through ordinary Jac calls.
The PostgreSQL fast path is conservative. It targets a typed, single-hop node
read with plain stored scalar fields, a stable transaction, fully pushed
permissions and filters, no dirty or deleted state, and no previously submitted
background SQL in this scheduler. An idle scheduler owned by the caller
can project before its first submission if no separate probability profiler
is active. Draining a worker does not make a scheduler eligible again. The usual traversal is retained for unsupported cases, including
reads that must wait for prefetched objects. The field access then executes
against those objects. There is no new prefetch algorithm.

Only the terminal projection returns scalars and caches them separately from
ordinary node and edge pairs. No partially loaded node enters the object cache.
The visit analysis can certify private string-set updates from a batch with the
same typed path and predicates as its parent traversal. It checks the live
binding before using the certificate. Other consumers may still fall back.

Current scope is the Python backend and well-typed persisted Jac objects.
SQL pushdown is optional. Code should not depend on the number of queries,
the iteration order of a set, or a particular permutation of unordered results.
