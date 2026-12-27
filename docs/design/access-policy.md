# Graph access policy

This Jac build defaults to `owner_only`. Choose a policy **before the first
import of jaclang**, in the compiler, server, and worker environment. A running
process keeps the same policy for every request. Inspect `jaclang.ACCESS_POLICY`
to see the effective choice.

```sh
# Default for single-owner data
python -c 'import jaclang; print(jaclang.ACCESS_POLICY)'
# Use the original sharing semantics for applications that require grants
JAC_ACCESS_POLICY=full python -m jaclang run app.jac
```

| Behavior | owner_only (default) | full |
| --- | --- | --- |
| Standard gated graph read | Match each target's owner to the active root | Original ACL including public, named, and group grants |
| Existing sharing metadata | Ignored, retained on disk | Honored by the original ACL logic |
| Creating a grant or resolving a shared root through a configured resolver | Raises PermissionError | Original behavior |
| System root and nonpersistent local objects | Retain their privileged or local semantics | Original behavior |

This changes the visibility contract for multi-user applications. Deploy
`full` before upgrading if an application depends on sharing. Revocation remains
available. Re-enabling full access can make previously stored grants effective
again. An invalid setting prevents startup. The choice does not migrate any
stored data, change application-level authorization checks, or provide database
row-level security. Only use trusted code with the underlying store and system
root.

All traversal modes use the same process policy. Native SQL, finite fused
paths, recursive calls, and visit regions check the owner on gated targets.
Native memory traversal and direct object access use the same policy. The
query cache still distinguishes actors. JIR keys include the policy and
hydration checks the actor slots of emitted SQL. Rebuild external serialized
plans under the chosen policy before switching deployments.

## Regression checks

Run from the Jac package directory with this checkout installed. Use an
isolated test database. Run the sharing-specific legacy suites under
`JAC_ACCESS_POLICY=full`.

```sh
for policy in owner_only full; do
    for t in acl_pushdown ttg_fusion_native ttg_templates ttg_regions; do
        JAC_ACCESS_POLICY="$policy" python -m jaclang test "tests/runtimelib/test_$t.jac"
    done
done
```
