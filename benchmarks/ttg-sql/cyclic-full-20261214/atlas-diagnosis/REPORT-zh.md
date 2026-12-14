# Atlas 为什么慢：保存结果和当前源码诊断

结论：**Atlas 当前没有获得业务 SQLBlock/SQLRegion 融合，仍逐步查询关系并加载边、节点。开启 VisitWeave 后这些数据库工作没有减少，却保留了反复进入优化路径后拒绝的工作。** 本次分析没有发现后台 SQL 抢占前台资源的证据：该应用实际没有提交后台任务。环不是本轮拒绝原因。

本报告只分析已经完成、停止并保存的 Dec13 主实验，不启动数据库或新测量，不修改应用/编译器/运行时，也不改 paper 数据。9 个独立应用进程、72 个 evaluation 工作流、216 个 HTTP；每工作流含 cyclic_root、alternate_scc、isolated 三个请求。先计算各进程 8 个工作流的均值，再等权平均 3 个进程。pilot/cold/warm 和历史短测不混入。

## 1. 实际差值

| 模式 | HTTP ms/完整工作流 | 相比 Off | 3 个进程均值 ms | SQL SENT / Ready cycles |
|---|---:|---:|---|---:|
| Off | 743.191 | — | 734.924 / 750.415 / 744.233 | 611 / 611 |
| Base + wait | 775.854 | +4.40% | 772.258 / 806.373 / 748.932 | 611 / 611 |
| Adaptive + wait | 789.895 | +6.28% | 783.897 / 784.507 / 801.282 | 611 / 611 |

这里 Ready cycles 是保存的驱动/协议计数，不是逻辑 Access 数，也不是 TCP packet 数。全部为前台单次 API 调用，无批量协议交换；本例 SENT 恰好与 Ready 数一致。

| 操作 | Off HTTP ms | Base HTTP ms | Adaptive HTTP ms | 关系 ID / payload / 控制 | 合计 |
|---|---:|---:|---:|---|---:|
| cyclic_root | 641.397 | 669.015 | 681.981 | 160 / 323 / 8 | 491 |
| alternate_scc | 92.291 | 94.655 | 97.340 | 32 / 67 / 8 | 107 |
| isolated | 9.503 | 12.184 | 10.574 | 1 / 4 / 8 | 13 |
| 完整工作流 | 743.191 | 775.854 | 789.895 | 193 / 394 / 24 | 611 |

控制类包含每请求 1 次 identity、2 次 BEGIN、2 次 SET LOCAL lock_timeout、2 次 COMMIT、1 次 DISCARD ALL。原始 purpose 标签将 identity 单列，本文按已有四图分类纳入控制，没有把它混入业务 ID。

独立计数实验记录每工作流 194 个逻辑 Access、0 个认证动态 SQLBlock、194 个 singleton fallback。194 个 Access 与 193 次 ID SQL 是不同计数，不得互换。SQLBlock 为 0 表示没有认证融合组，不表示没有数据库读取。

## 2. 融合在哪里断了

真实业务源码为 `jaseci_external_tools/conditional_business_suite/atlas_lineage/app/server.jac`，核心形态如下：

```jac
can dataset with AtlasDataset entry {
    if here.guid in self.seen { return; }
    self.seen.add(here.guid);
    // 收集 dataset 字段
    visit [edge <-:AtlasProcessInput:<-];
}
can input_relation with AtlasProcessInput entry {
    self.relations.append({/* 真实 relationship GUID 和两端 GUID */});
}
can process with AtlasProcess entry {
    // 收集 process 字段
    visit [edge ->:AtlasProcessOutput:->];
}
can output_relation with AtlasProcessOutput entry {
    self.relations.append({/* 真实 relationship GUID 和两端 GUID */});
}
```

**第一个阻断：certificate grammar 只把 node 声明纳入类型集合。** `ttg_visit_dependencies.py:33–45` 先构造 `arch_type == 'node'` 的表，然后要求每个 entry 的 trigger 都在表内。两个 Atlas edge handler 不在其中，因此诊断为 `Ambiguous visit dependency dispatch`。这个信息不够精确：不等于 Atlas 有两个真实 handler 对同一个节点产生歧义；这里是 edge trigger 不属于已支持的 node-only 类型域。

**第二个独立阻断：显式拒绝 edges_only 查询。** 同文件 `:147` 拒绝 `node.edges_only`。两处 Atlas Access 的实际 AST 都是 `edges_only=true`。有限/递归读取语法也有对应拒绝。仅修改第一条诊断或放宽 trigger 检查仍不能融合。

**第三个贯穿执行层的缺口：edge visit 不只是返回 node IDs。** 原生 `query_planner.impl.jac:552–622` 从 `(node_id,edge_id)` 得到 edge 对象，校验权限；当 `from_visit` 为真时输出 edge 以及相应 endpoint，保留顺序并按原生规则去重 endpoint。于是边 handler 收集关系 GUID，随后节点 handler 继续走图。现有 checkpoint 的当前对象检查也以 `NodeAnchor` 为前提（`ttg_checkpoints.jac:33–40`）。不能把这套行为直接当成普通 node visit。

外层 `AtlasLineageRead` 另外因创建/启动 collector 的 Call 被拒绝，但这不是唯一主因：即使 collector 被原生调用后单独优化，内部仍有前面两个阻断。

实际保存的编译证据 `checks/compile-v1/diagnostics.json` 明确记录两个业务 walker 的 blocks/regions 为空。拒绝发生在数据结果的环闭包验证之前。修复环验证并不会自动补齐 edge visit 编译能力。

## 3. 为什么数据库工作这么多

两个真实 SQL 形状分别读取输入边和输出边，均只返回 `n1.id,e1.id`。cyclic_root 每请求实际执行 64 次 incoming 查询和 96 次 outgoing 查询；alternate_scc 为 16+16；isolated 为 1+0。它们没有被跨 origin 批量展开。

之后原生 resolver 分两部分物化：

1. `_materialize_ids(mem, edge_ids, local)` 加载关系对象。
2. 对 endpoint 调用 `_materialize_ids(mem, [nid], local)`，权限检查和 visit 输出均可能进入该路径；已缓存对象会避免重复 SQL，不能按函数调用数认定重复 SQL。

`Session.batch_get` 对未缓存对象调用 `PgStore.load_full`。保存的 payload SQL 是真实 `anchors` 字段读取，并为 NodeAnchor 聚合邻接 edge IDs。该 SQL 支持 ID 数组，但 caller 并未把一次 Access 的所有边与端点统一装入同一个批次。实际 workflow 有 **394 次 payload SQL**，是最大的查询类别。当前保存的 SQL-shape 证据不能给每次加载精确拆分为边数/节点数，故不拿 394 冒充对象数量，也不声称每条 SQL 都只加载一个对象。

值得注意：目前后台 payload ID 收集在 `ttg_access_plan.py:1330–1378,1638–1645` 主要取 pairs 的目标 node ID，`ttg_visit_region_runtime.py:97–108` 亦如此。即使只放宽编译器拒绝，漏掉 edge payload 仍会让原生 edge handler 发加载 SQL。完整修复必须同时覆盖关系身份、边字段、endpoint 和消费端缓存语义。

JS 外部计数是 Sequelize 和原工具 Reformulator 各 **202** 次/workflow：193 次 relationship+payload combined 查询、3 次 root payload、6 次控制。该对照也没有消除 193 次邻接读取，只把边/端点投影合在同一 SQL。它说明 611 的一大部分来自 Jac 的分阶段物化，而不是 Atlas 业务必然需要这么多访问。它不能作为两种运行时绝对延迟的单因果解释，也不能把 combined 查询叫作纯 ID 查询。

## 4. 开启 VisitWeave 多出的时间来自哪里

保存的 144 个优化模式 evaluation HTTP（Base/Adaptive 各 3×8×3）均有两层 scope 记录。按真实 request_id 和进程关联后，每完整工作流累计：

- native_declines = **426**；
- enqueued / snapshot_exports / published_paths / block_wait_count / worker_errors 全部 **0**；
- 没有后台 SQL，也没有实际等待；等待开关开启不等于发生等待。

其中 cyclic_root 为 356+1 次拒绝，alternate_scc 为 65+1，isolated 为 2+1。`ttg_checkpoint` 获取 checkpoint plan 后仍进入 `prefetch_continuation`，再进入 `BackgroundSQLRun.enqueue`；缺少可执行 program/demand 时在 `ttg_access_plan.py:1905` 返回拒绝。保存计数不区分所有拒绝分支，故这里只把该无计划路径作为由源码与空 catalog 支持的解释，不把426逐条伪装成已采样的调用栈。plan 本身有缓存，不能说每次都重新完整编译。

| 模式 | HTTP ms | 单次数据库 API 累计 wall ms | HTTP−API residual ms | 响应后 drain/control ms |
|---|---:|---:|---:|---:|
| Off | 743.191 | 575.794 | 167.397 | 7.949 |
| Base | 775.854 | 576.897 | 198.958 | 8.115 |
| Adaptive | 789.895 | 590.998 | 198.897 | 8.132 |

Base−Off 的 32.664 ms 中，API wall 差值为 1.103 ms，API 外 residual 差值为 31.561 ms。Adaptive−Base 的 14.041 ms 中，API wall 差值为 14.101 ms，而 residual 为 −0.060 ms。**现有数据不支持“Adaptive 的预测计算比 Base 多耗 14 ms”**；本 app 没有认证 region，因而也没有可归因的 region 预测收益。

API wall 包含数据库、网络、驱动等耗时，不是数据库服务器纯执行时间。residual 包括应用执行、优化 hooks、序列化、观测和调度，不是纯 CPU，也不是已隔离的模型成本。后台 drain/control 是计时外控制 RPC，其约8ms不能叫后台 worker 工作时间。本次没有增加 hot-path timer 或做因果 ablation；只能把反复失败的优化尝试列为具体、可验证的优化对象，不能保证消掉全部 31ms。

## 5. 具体修复顺序

### A. 先让无可执行计划的 walker 快速返回

在编译/首次绑定时产生并缓存可执行 checkpoint 集合。对确认没有有限读取程序、tree/visit/recursive-call 证书及其后继入口的 scope，跳过后台 planner 的创建/重复 enqueue；保持原生查询及必要的独立观测语义。不能只检查 SQLBlock catalog 是否为空就全局关掉，否则可能误伤其他仍有可执行 legacy demand 的路径。预期收益是降低无效 hook 开销，**不会减少611次数据库往返**。验收：Atlas 输出/物理状态不变、SQL数不变、无 worker、fast-path 生效次数与原426拒绝对应；实测是否回到 Off 附近。

### B. 完整支持 typed edge visit 的读依赖

证书区分 edge 与 node handler；证明 Atlas 两个 edge handler 只是读取关系字段、追加私有输出，不改变后续读取。保留原生 edge→endpoint 调度、edge ACL、endpoint ACL、关系 GUID、平行边和顺序语义。SQL 生成输入/输出两种读取规则及其 endpoint 依赖；worker 一次收集所需 node+edge IDs 并加载两者 payload；消费路径接受严格匹配的 edge-result 缓存，而不是删除 `edges_only` 检查后强行冒充节点查询。

Dataset 的 `seen` 判断依然在应用端执行。可以先保守预取安全有界的可达读取，或在证书支持后让 Adaptive 对未决 continuation 做预测；两者都不能通过预取去重改变原生关系输出。是否得到一个递归 block/region 取决于这套证书的实际边界，**本报告不先承诺1个block或2次总RTT**。理想业务数据阶段可以是一次 ID closure 加一次 node+edge payload，但认证/事务控制仍需另列。

### C. 独立改善原生 edge resolver 的加载批次

在明确边和端点权限/过滤及副作用条件后，把同一次 Access 已知的 edge IDs 与 endpoint IDs 一起物化，再按原顺序执行过滤/visit 输出。不能把未授权端点提前暴露给应用，也不能跳过原生 ACL。这条可以降低未融合应用的 payload 往返，且应同样作用于 Off，不能只给优化模式特殊待遇。具体下降幅度须补测。

建议先做 A 的小型固定 SQL 诊断，再做 B 的能力补齐；C 是独立原生引擎改善。必要正确性测试：自环、SCC、共享 process、多输入/重复到达、平行关系、空邻接、edge 与 endpoint 权限不同、关系字段写入失效、输出 GUID 和顺序。然后同 fixture/clarity1/三独立进程复测三臂。当前仅完成诊断，未实施这些代码修改。

## 6. 复核入口

- 派生结果：[results-v1/summary.json](results-v1/summary.json)、[processes.csv](results-v1/processes.csv)、[sql-shapes.json](results-v1/sql-shapes.json)。全部保留3进程数据。
- 再分析脚本：`reproduction/visitweave-atlas-diagnosis-20261214/analyze.py`；命令 `python3 -B reproduction/visitweave-atlas-diagnosis-20261214/analyze.py --output /tmp/atlas-diagnosis-new`，输出目录必须不存在。
- 输入：Dec13 `full-results-v1/analysis/{requests,mechanism-scope-rows}.csv`，读取前核对原 manifest SHA；SQL-shape 输入为该次交付的 `current-database-exchanges.jsonl.gz`，新 manifest 绑定其 SHA。
- 应用与实际编译诊断：`jaseci_external_tools/conditional_business_suite/atlas_lineage/{app/server.jac,checks/compile-v1/diagnostics.json}`。
- 所有生产源码位置均以本次 source-binding.json 为准；未将“当前源码阅读”伪称新编译/新原生测试。
