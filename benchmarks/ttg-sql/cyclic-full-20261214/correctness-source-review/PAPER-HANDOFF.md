# 给 paper agent：VisitWeave 正确性章节材料

本材料按当前实现及已有执行证据编写。不修改生产算法，不启动实验。建议将英文草稿融入 `sections/05-validity.tex`，由 paper agent 保持全文语气和篇幅。该文件及其他章节已有写作改动，本次不直接覆盖。下文是实现支持的正确性论证范围，不是机器验证的 soundness theorem。

## 可直接采用的英文草稿

### Correctness of prefetched reads

VisitWeave changes when eligible database reads are issued, while leaving business conditions, visit scheduling, and output construction in the application. Its correctness obligation is that replacing an on-demand read with a cached result preserves that read's result under the supported transaction and program-binding conditions. The compiler, runtime binding checks, and result validators jointly enforce the conditions for reuse; a prediction is not evidence that a result is valid.

**Query identity and execution binding.** A starting object alone does not identify a read. For supported compiled-pair lookups, the reuse key includes the ordered origins, the ordered hop shapes, their edge and node types, directions and supported predicates, and the actor. Other native query-cache entries use compiled SQL and bound parameters. The compiler must preserve the native lookup semantics when producing a fused query; matching a cache key does not by itself establish this equivalence. Runtime checks bind the certified types, inputs, applicable handlers, and supported access-control behavior to the actual request. A failed binding check prevents the affected prefetch from being used. These checks cover supported stable program bindings, rather than arbitrary run-time replacement of methods or callbacks.

**Snapshot and write validity.** The foreground exports a PostgreSQL snapshot after its native read barrier, provided that the session has no pending dirty or deleted objects or recorded transaction writes. The worker imports that snapshot on a separate connection before reading relation IDs and object payloads. Writes through the tracked Jac/Session APIs invalidate the session's query-cache epoch, cancel pending prefetches, clear coverage information, and remove worker-installed raw records. This invalidation is conservative and session-wide; it does not require computing a precise overlap between the write and each block's read set. A worker that has already started may continue database work, but its invalidated result cannot be published through the guarded owner path.

**Complete results and native traversal semantics.** Validators check the expected row schema, identifiers and types, ordered positions and declared arities, explicit empty-result markers, and the completeness and reachability conditions required by the applicable certificate. An absent or pruned read is not converted into a cached empty result. The runtime preserves ordered relation pairs and leaves native node deduplication and visit scheduling in the foreground. A reached set can terminate validation of a cyclic prefetch closure without suppressing application visits or changing the application's termination behavior. Region prediction may omit future reads, but every read served as a cache hit must have a complete valid result. Missing payloads continue through native loading.

**Publication and fallback.** Only the owning foreground thread publishes completed work into its session. Publication rejects cancelled work, results from an obsolete cache epoch, results after the transaction ends, and worker errors or validation failures. Whole-block publication also checks cache capacity before inserting its entries. At an actual lookup, the foreground uses its current query identity to find a result and, when enabled, may wait for a matching pending job. Waiting does not waive any publication check. If no usable result is available, the original lookup executes. Adaptive estimates therefore affect speculative work and cost, not whether native application conditions or reads execute.

**Scope.** These mechanisms support reuse within the established transaction snapshot, with tracked session writes, owner-controlled session access, and stable supported program bindings. They do not promise that every read observes the latest concurrent commit. In particular, exporting a snapshot may establish the transaction's view earlier than an Off execution would; identical values across those executions under arbitrary concurrent writes do not follow from snapshot sharing alone. Sharing an MVCC snapshot across connections is also not, by itself, a proof of all joint serializability properties of the foreground and worker transactions. Bypassing tracked writes with external SQL or mutating a session concurrently requires additional treatment outside this claim.

**Targeted validation.** On PostgreSQL, we tested a JDrive visibility-field update in three cases and four edge-update operations in three cases each: no prefetch, a completed but unpublished prefetch, and an already published prefetch. All 15 cases returned the expected subsequent reads and traversal output. The edge operations include empty-to-nonempty and nonempty-to-empty transitions. The tests exercise real Jac writes and the production invalidation path. They validate these interleavings, rather than all possible concurrent executions or payload-loading races.

## 论证骨架：避免把工程检查写成无条件定理

令 Q 包含 origin、规则、绑定参数、类型、过滤及权限上下文，S 为已建立的事务快照。对每个可复用读取单元，需满足 `prefetched(Q,S) = native(Q,S)`，相等包含该路径要求的顺序、空结果与重复语义。融合 SQL 的语义保持是编译器的义务；不能把它转嫁为用户假设，也不能用 cache key 相同冒充证明。

可以按原生执行顺序给出局部替换论证：缓存命中时，以满足上述等式且仍有效的结果替换一次原生读取；失效或未覆盖时执行原生读取；业务分支、visit 与输出代码继续运行。这个论证需要明确的等式、快照和绑定前提。它并未证明任意查询 lowering、任意并发提交以及所有序列化冲突行为。不要在正文直接命名为已证明的全程序语义等价定理。

## 六项义务与实际机制

以下路径均相对 `jac-ttg/jac/jaclang/`。源码 SHA 位于配套 `source-manifest.json`；行号是当前审阅版本，不是永久 API。

| 义务 | 当前源码依据 | 正文应该说什么 / 不该说什么 |
|---|---|---|
| 查询含义一致 | `runtime/ttg_templates.jac:210,244` native_shape/cache_key；`runtime/ttg_output_tree.py:598` compile_tree_templates；`data/impl/query_planner.impl.jac:249` _sql_pairs | 相同 origin 不够；支持的查询规则、参数、类型、过滤、actor 要匹配。原生 descriptor 使用 native compile_query，但 fused SQL 仍须语义保持。不能说所有查询都是同一个 SQL 字符串。 |
| 数据状态一致 | `runtime/ttg_access_plan.py:1802` _snapshot；`:1504` worker 导入；`server/impl/session.impl.jac:535,552,560,831` tracked writes/invalidation；`ttg_access_plan.py:1789` invalidate | 已建立快照一致、同 Session 写入使旧结果失效。不是每次读最新；不是细粒度相关性分析。其他 Session 提交不自动清此 Session 的缓存。 |
| 执行绑定一致 | `runtime/ttg_dependencies.jac:1036,1067`；`ttg_access_plan.py:1996`；`ttg_visit_region_runtime.py:9`；`ttg_recursive_call_runtime.py:63,133` | 检查真实 typed handlers、函数和字段绑定；各 certificate family 的 guard 不完全相同。不要宣称对任意 monkey patch 持续监控。 |
| 每个缓存读取完整有序 | `runtime/ttg_output_tree.py:637`；`ttg_recursive_call_rows.py:167`；`ttg_access_plan.py:1547` | ordinal、arity、empty marker、类型、闭包/规则完整性；预算截断或未预取不能冒充空。Region 可只覆盖部分后继。 |
| 属于当前 Session/epoch | `runtime/ttg_sqlblock.py:89`；`ttg_access_plan.py:1750,2216,2306` | run/Session/owner 归属与 epoch/cancel/事务状态保证发布条件。不要写 drain 每次显式比较 request_id、actor、snapshot 三个字符串；源码没有这套统一检查。 |
| 失败回原生 | `runtime/ttg_access_plan.py:2186,2239`；`data/impl/query_planner.impl.jac:249` | 等待后仍验证；miss 执行原生 lookup。不是吞掉原生业务错误，也不是所有框架错误都一定透明恢复。 |

`native_shape` 的一条具体别名路径拒绝 edges_only、slice/order/limit/offset、非默认 level、edge predicates、only、多节点类型，并只接受严格 bool 等值谓词。这是该路径的边界，不能扩大成整个编译器仅支持这些操作，也不能反过来宣称任意 predicate 支持。

## 对当前稿件的具体修改建议

1. `sections/05-validity.tex` 当前只有等待/命中段落。加入查询身份、snapshot/write invalidation、结果证明及 fallback，并保留作用域限定。
2. `sections/04-regions.tex` 的红色段落仍称 JDrive output-tree validator 拒绝 A→B→A。这是已修复的历史行为。建议替换为：

   > The runtime validates the reached closure while preserving the ordered relation pairs for each lookup. Revisiting an origin during validation does not reject a cyclic closure or remove its outgoing pairs. Native code retains responsibility for visit scheduling, application-level visited sets, and termination.

   不能改成“JDrive 能正确输出任意有环图的树”：数据闭包可以接受，与应用输出/终止语义是两件事。
3. Algorithm 1 的黑盒可用现有实现补充：Read-rule collection 记录完整查询形状；Effect checking 区分私有输出状态和读取相关写；Dispatch linking 记录 typed-entry 预期并在绑定时复核；SQL emission 为每个 origin/rule 产生有序 pairs 和 empty/arity 证明；Return certificate 记录 types/handlers/rules，并由运行时校验。不要画成一个能证明任意副作用/任意条件的通用黑盒。
4. Algorithm submit 的 snapshot 描述加上先执行 read barrier、排除当前 dirty/deleted/changed，并明确 epoch 是当前 query-cache 对象身份；等待不改变这些条件。
5. 六项是系统义务。仅标准 storage/ACL、tracked writes、owner Session、稳定程序绑定、既定快照等属于目前支持域/前提。预测准确度不属于正确性前提。

## 已验证与尚未验证

- 源码确认：上表机制；当前源码与配套 SHA 绑定。
- 实际小测试：字段写入 3/3；增删边 12/12；真实 clarity1 PostgreSQL、原生 Jac 赋值/connect/disconnect、真实后台工作。
- 测试调度先等待 worker 完成，再选择发布前或发布后写入，未测试 worker 正在 SQL 执行时写入。两个测试的对象都预加载；不是完整 payload race 测试。等待开关开启，但失效后实际等待次数为 0。
- 字段测试前五个准备失败已保留，run-v6 首次通过；边测试 run-v1 首次通过。失败原因/生命周期见对应 README 和 receipts。
- 尚不能据此声称：跨事务新提交即时可见；任意热替换/自定义 ACL；任意 raw SQL 旁路写入；多线程共享 Session；完整联合 SERIALIZABLE 证明。

配套小证据包放在 paper repo `evidence/2026-12-14-correctness/`；完整源码及日志保留于 jaseci 下同名 measurement/reproduction 路径。复制的是小型校验结果及其来源记录，不是重新执行或新的性能数据。
