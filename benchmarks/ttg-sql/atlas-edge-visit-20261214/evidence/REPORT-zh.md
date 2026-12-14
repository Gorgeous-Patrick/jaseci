# Atlas typed-edge visit 融合：修复与短测

此前成果已 commit 并 push：`508c0c6ef`，分支 `feat/ttg-sqlregion-visit-expectation`。本报告对应其后的新修复；新修复尚未 commit/push。当前 app、fixture、oracle 未修改，没有替换 paper repo 数据。

## 结论与原因

原 Atlas 慢的主要问题是融合没有生效。旧编译器不接受 typed edge entry handler 及 `visit [edge ...]` 路径；后台工作未入队，前台仍逐次读取。此前诊断的 611 条 SQL/611 个 Ready 周期并非后台争抢资源造成。

本次补齐严格受限的 edge visit 证明：edge handler 只能将边的标量字段/字面量投影追加到私有输出列表；该列表不能被 node handler 读取并影响后续读取。读取图沿 typed edge 延伸，允许查询未显式写出 endpoint 类型，但返回结果的 endpoint 必须通过已证明的 typed dispatch 闭包验证。应用仍执行原生 handler、visited 判断、visit 调度和输出构造。

后台一次取关系闭包及一次批量 payload；payload 包含边和端点。新增等待连接仅匹配该任务会发布的精确原生 SQL/参数缓存键。未知 dispatch、写操作、影响读取的边回调、条件性 edge traversal 等继续拒绝并原生回退；未放宽快照、epoch、完整性及缓存发布检查。生产源码没有 Atlas 专名分支。

实际编译：collector 从没有可用融合块变为 **1 个 SQLBlock 模板，0 个 SQLRegion**，成员为 Dataset→Input edge 与 Process→Output edge 两个读取点。每次请求实际运行 1 个融合任务；一个三请求 workflow 运行 3 个任务。不能把模板数量 1 写成整个 workflow 只有一次动态 block 执行。包装 walker 仍拒绝融合；每 workflow 记录 3 次该类 native decline。

## 性能结果

本机 runtime、clarity1 PostgreSQL 专用新实例；保持现有 Atlas larger 数据、索引、输入和 oracle。Base/Adaptive 均启用等待点。主结果为每进程 3 个 evaluation workflow 的 HTTP 时间均值，再对 3 个独立应用进程等权取均值；每 workflow 含 cyclic_root、alternate_scc、isolated 三个 HTTP。冷请求、预热、pilot 不纳入主结果。

| 模式 | HTTP ms/workflow | 3 个进程均值（ms） | 对 Off 加速 | SQL SENT/workflow | 协议 Ready 周期/workflow |
|---|---:|---|---:|---:|---:|
| Off | 719.020 | 714.672 / 710.857 / 731.532 | 1.00× | 611 | 611 |
| Base + wait | 217.970 | 220.969 / 214.959 / 217.983 | 3.30× | 65 | 45 |
| Adaptive + wait | 218.347 | 216.251 / 223.145 / 215.646 | 3.29× | 65 | 45 |

Base 延迟下降 69.685%，Adaptive 下降 69.633%。这是确定性 block 融合收益，不能归功于条件预测；本例没有 SQLRegion。三个进程是独立重复单位，不将同进程请求视为独立实验；短测不给显著性或总体等价保证。没有与旧研究计时混池。

| 请求 | Off ms | Base ms | Adaptive ms |
|---|---:|---:|---:|
| cyclic_root | 621.627 | 157.397 | 159.171 |
| alternate_scc | 88.502 | 45.242 | 43.863 |
| isolated | 8.891 | 15.331 | 15.312 |

**负结果保留：isolated 请求约慢 72%。** 小请求的快照、后台启动、等待及协议控制固定成本仍在；不能把整个 workflow 提速解释为所有请求均提速。后续若优化此类请求，应单独评估小工作量 admission，不能用已知结果的 oracle 跳过它。本次未调模型或删样本。

## SQL、协议和后台成本

SQL SENT 是驱动实际发送的语句计数；Ready 周期是所测驱动请求/响应协议计数，并非 TCP 包数。批量协议内含多条 SQL，因此二者不能互换。

Off 每 workflow：193 次关系/ID 查询、394 次 payload、24 次认证与控制，共 611 条语句/611 周期。

Base 与 Adaptive 每 workflow 相同：前台 39 条语句/39 周期，后台 26 条语句/6 周期，合计 65/45。后台 26 条中有 3 条融合关系查询、2 条非空 payload 查询和 21 条身份/事务/快照/清理控制；isolated 无 payload 数据查询。前台仍含根对象/身份等 payload 加载及快照导出。这里没有宣称完整业务请求只有两个 RTT；两个数据阶段不等于全部外围协议只有两个往返。

每 workflow：3 入队、3 完成、3 tree proof、3 成功发布、3 快照导出；193 个发布路径、415 个 payload 发布计数（跨三请求累计，非全 workflow 唯一对象数）；420 次已有任务去重。worker error、tree decline、stale publication、queue full 均为 0。3 个请求均实际等待且 ready，等待后 fallback 为 0。平均等待约 Base 50.121 ms、Adaptive 48.369 ms/workflow，已包含在 HTTP 时间中。

独立响应后 drain 控制 HTTP 平均 Off 7.838 ms、Base 4.928 ms、Adaptive 4.862 ms/workflow，另列而不并入业务 HTTP；该量含控制请求开销，不等同后台 CPU。每请求执行实际 drain，最终无未完成任务；等待模式的等待完成包含 worker 清理与 owner 发布。完整逐次指标保留，未隐藏响应后检查。

## 验证与实验闭合

- 54 个 focused tests PASS（15.279s）：新增 typed-edge 正/负例、未知 endpoint/edge 身份、完整性/顺序/重复边、有环关系、精确等待键，以及既有 visit dependency 和 block-wait 回归。
- 实际未改动 Atlas 源码编译通过，collector 1 block/0 region；源 SHA `d64fc6e71a8328f84c40625f01a72f7cba81d774b8e169222e75e616572b550b`。
- Pilot 3 cells：每个 1 cold + 1 warm + 2 eval。Main 9 cells：每个 1 cold + 2 warm + 3 eval，三模式轮换顺序。
- 预期/实际均为 12 cells、66 workflows、198 HTTP，全部接纳；主 evaluation 27 workflows/81 HTTP。独立输出 oracle、完整前后数据库状态检查全部通过。
- 实际控制器 session 3976 exit0；分析 session 54980 exit0。37 个 owned children 全部 exit0；专用 PG status3/no PID，tunnel 已退出，5246 个冻结源文件结束哈希一致。12 份原始归档完成完整校验，合计 15,870,406 bytes，远程保留。
- 初次 unittest 使用错误模块路径（0 个实际测试）和完整实验预算预检查拒绝均保留。随后修正调用路径，以及声明仅本次 Atlas 单应用的独立预算；没有修改旧研究预算或回收旧结果。没有 native 性能失败重跑/删差样本。

## 实现与复现位置

工作根目录 `/home/baichuan/jaseci`，git repo 为其中 `jac-ttg`。

实现：`jac-ttg/jac/jaclang/runtime/ttg_visit_dependencies.py`、`ttg_visit_region_sql.py`、`ttg_visit_region_rows.py`、`ttg_visit_region_runtime.py`、`ttg_access_plan.py`，以及 `jac-ttg/jac/jaclang/data/impl/query_planner.impl.jac`。新增测试 `jac-ttg/jac/tests/runtimelib/test_ttg_edge_visits.py`。

本报告目录内：
- `source-v1/runtime.patch`、`runtime-source.json`、`plan.json`：运行时源码及补丁绑定。
- `unit-v1.log` / `unit-v2.log` / `unit-v3.log`：测试与初次失败证据。
- `catalog-v1.json`：实际完整 certificate、SQL、catalog、拒绝诊断。
- `plan-v1/plan.json` 及 manifest：冻结的协议、环境、源码、配置和预算。
- `native-v1.log`：实际阶段命令、控制器进展。
- `results-v1/completed-cell-index.json`：全部接纳单元的远程原始归档与摘要引用。
- `results-v1/verification.json`：来源/生命周期/原始归档检查。
- `results-v1/analysis/`：逐请求、逐 workflow、逐进程、分阶段、SQL 分类、等待/发布证据 CSV 及性能 JSON。
- `role-summary.json`：本报告按角色汇总的每 workflow 计数。

实际运行命令（不可复用已占用的输出 namespace；复现时创建新 plan/owner，保留相同 source 和协议）：

```bash
python3 -B reproduction/visitweave-atlas-edge-20261214/run_suite.py --plan project-notes/measurements/visitweave-atlas-edge-20261214/plan-v1/plan.json
python3 -B reproduction/visitweave-atlas-edge-20261214/postprocess/run.py --plan project-notes/measurements/visitweave-atlas-edge-20261214/plan-v1/plan.json --output project-notes/measurements/visitweave-atlas-edge-20261214/results-v1
```

源码冻结 plan SHA：`d0adc38974d011c8e3a50f4979ef2afcae53b4efa5ddaa5db9ede56381ddf0f2`。
实验 plan SHA：`b69ff88e50d93d94288b143832fae523fe77d349585d2213085444da95afb3bd`。
验证 SHA：`2fc4682f747f1afd2bbd2a63ab12e7ac0e2a5d027497c87096bb4eba0608ec15`。
性能 JSON SHA：`ab0ea0c110f7ebdfeba464dc2979ceaa714cf502ea663da0af7f20eae42c7512`。

## 范围限制

仅验证当前 Atlas 移植的已声明 fixture/业务子集（含有环、共享关系和空节点）；不等于覆盖 Apache Atlas 全部 API、任意 edge handler 或条件 edge traversal。未重跑 Deep、JDrive、完整应用集合和外部 Reformulator 对照，因此不声称全部应用性能保持不变。此次没有更换应用语义/数据/索引以获得提速，没有更改 paper 图表或样式。
