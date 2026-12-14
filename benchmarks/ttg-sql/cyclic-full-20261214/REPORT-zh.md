# VisitWeave：有环闭包修复、默认等待及 17 应用完整实验

本轮主实验已完成：**17 个应用、50 个业务操作，Jac 三臂完整 E2E；另有动态访问计数、三个应用的预测评估和 Atlas 外部系统对照**。Base+wait 在 13/17 应用比 Off 快，Adaptive+wait 在 16/17 应用比 Off 快。Atlas 两个优化臂均较慢，而且没有得到业务融合认证；这一负结果完整保留。

当前新采集合计 **255 cells / 2,220 个完整工作流 / 6,772 个业务 HTTP 请求**：247 个 Jac cells 加 8 个 Atlas 外部 cells。历史外部计数另列，既不计入这 255 个 cells，也不冒充同批五臂延迟实验。四张图已生成并由协调者逐图检查清晰度、裁切和既有布局；portable SQL 输入自动重分类也已通过：[75 个 measured 组的数值字段与 10 个 NA 位置完全一致](delivery-v1/reclassification-check/parity.json)。数据、四图及可复现输入均已具备；最终交付文件与 SHA 已封存于 [manifest](delivery-v1/manifest.json)。

本报告目录为 `project-notes/measurements/visitweave-cyclic-full-20261213`。除注明历史数据外，以下均为本轮实际结果；所有时间表以未四舍五入的紧凑数据计算。

## 1. 四张图与输入

| 图 | PNG | PDF | 可审阅数据 |
|---|---|---|---|
| HTTP E2E | [预览](delivery-v1/figures/e2e-workflows.png) | [PDF](delivery-v1/figures/e2e-workflows.pdf) | [51 个主点及完整向量](delivery-v1/evidence/current-e2e-performance.json) |
| 原生 Access、严格过程内分组、动态融合 | [预览](delivery-v1/figures/access-fusion.png) | [PDF](delivery-v1/figures/access-fusion.pdf) | [17 行 CSV](delivery-v1/evidence/current-access-fusion.csv) |
| 原生激活计数预测 | [预览](delivery-v1/figures/recursive-call-prediction.png) | [PDF](delivery-v1/figures/recursive-call-prediction.pdf) | [三应用汇总](delivery-v1/evidence/current-count-prediction-summary.csv)、[九进程分数](delivery-v1/evidence/current-count-prediction-processes.csv) |
| PostgreSQL 协议交换 | [预览](delivery-v1/figures/database-exchanges.png) | [PDF](delivery-v1/figures/database-exchanges.pdf) | [85 个位置](delivery-v1/evidence/current-database-exchanges.csv)、[逐进程数据](delivery-v1/evidence/current-database-exchange-processes.csv) |

四图沿用已验收论文绘图函数、布局、颜色和几何样式；只更新当前数据、标签及 17 应用范围。对应 SVG 也位于 `delivery-v1/figures/`。E2E/交换图误差范围是三个进程均值的最小值—最大值，不是置信区间。

## 2. 当前实现、正确性及适用边界

运行时冻结在 [source-v3-wait-default/plan.json](../visitweave-cyclic-closure-20261213/source-v3-wait-default/plan.json)，SHA `275411703d9a769ad9649077a96dec0916e4a527c090fd89f6c577bdf11a489e`。版本基于已提交 `9c95`，冻结计划逐项记录实际补丁及文件 SHA；不能仅用提交简称代替这些文件。JDrive 使用已接受的 **single-query children alias** 实现，循环和 visit 复用同一次查询结果，不回退 Dec12 double-read 实现。

两处生产行验证器 `ttg_output_tree.validate_tree_rows`、`ttg_effect_graph.validate_graph_rows` 将无环性检查改为从本次 origin 出发的可达闭包证明；仍检查所有必要 origin/rule/空结果标记，并拒绝不可达返回行或缺行。递归 SQL 原有 `UNION`、原生 visit 调度、字段过滤、重复边及边顺序均不因此改变。证明内部的 reached 集合不把动态访问次数变成唯一节点数，也不替原本不终止的业务增加 visited 语义。

[小规模真实 SQL 结果](../visitweave-cyclic-closure-20261213/small-native-v1/result.json)覆盖两个验证器各自的自环、两节点 SCC、共享节点与重复边、过滤回边，共 8 个正例及 16 个拒绝检查。直接 SQL 的有序 `(target, edge)` 与发布后重复读取一致；拒绝检查在缓存写入前失败。这个小测试证明 ID 关系缓存与 owner-drain 发布，不声称覆盖异步 worker、payload hydration、完整 walker 或编译器 AST 认证；这些边界不能因完整应用实验通过而删除。[生命周期](../visitweave-cyclic-closure-20261213/small-native-v1/lifecycle.json)保留专用 PG 停止及源码校验。

初次相关测试为 [52 项](../visitweave-cyclic-closure-20261213/pure-tests-v1.json)。用户追加默认等待后，`RunConfig`、TOML 缺省值及 `dependency_prefetch` 公共 API 缺省值改为 true，显式 false 仍有效，Off 仍不预取/等待；[64 项相关测试日志](../visitweave-cyclic-closure-20261213/wait-default-tests-v1.log)及 [27 项后台 SQL 测试日志](../visitweave-cyclic-closure-20261213/wait-background-tests-v1.log)通过。这些测试有重叠，不能把 52+64+27 宣称为互不重复的测试数量。本实验仍显式设定 Off wait=false、Base/Adaptive wait=true；没有只改默认值的配对消融，因此不把跨日期变化归因于默认值本身。

### 新应用 Atlas 的真实负结果

[迁移范围与上游来源](../../../jaseci_external_tools/conditional_business_suite/atlas_lineage/README.md)固定到 Apache Atlas `22797f8164eec37b847b2abd0c5729d133245e86` 的 Dataset OUTPUT lineage 子程序；只比较不可变、有效、可见、低于结果上限的实体和关系集合。Jac 使用 typed input/output edges、真实关系 GUID 及每请求 Dataset visited 集合；原生 FIFO 与上游 DFS 的集合等价仅适用于已声明子域，不声称遍历顺序、全部 Atlas API、正深度截断或权限失败行为等价。

较大 fixture 有 161 个业务节点、193 条 lineage 边及 1 条 SuiteEntry；三个操作为 cyclic_root、alternate_scc、isolated，oracle 输出分别是 160/193、32/32、0/0 个实体/关系。完整物理字段、端点、owner 及输出 oracle 均参与前后验证。

[实际编译诊断](../../../jaseci_external_tools/conditional_business_suite/atlas_lineage/checks/compile-v1/diagnostics.json)记录 `AtlasLineageCollect` 的 edge-entry dispatch 拒绝（`Ambiguous visit dependency dispatch`）和 `edges_only=true` 查询；外层 Read 还有 `Unproved visit expression: Call`。业务 SQLBlock/SQLRegion 均为 **0**。这不是本次两处环行证明拒绝，不能用 helper 的认证冒充业务支持，也不能把 Atlas 时间解释成修复成功带来的融合收益。本轮动态计数与完整 E2E 均保留这项不支持形态。

## 3. 采集范围、聚合和生命周期

所有 Jac 业务在本地运行，PostgreSQL 在 clarity1；业务 fixture/seed、物理 schema、原生语义 oracle 由冻结计划绑定。每 cell 使用新业务进程，业务计时外执行前后验证、数据库维护及归档；不清空 OS 页缓存。 实际采集 schema receipt 记录 PostgreSQL 18.6；[停止后依赖元数据](environment-after-stop.json)记录 free-threaded Python 3.14.6（GIL-disabled build=1）、Node 18.20.8、Sequelize 6.37.7、pg 8.16.3、pg-protocol 1.16.1。后者明确是停止后元数据，不能代替各采集计划的源码/启动器绑定。main 每进程 1 cold + 2 warmup + 8 evaluation；同一应用每模式 3 个独立进程。一个工作流必须执行该应用全部操作：先相加业务 HTTP，进程内平均 8 个 evaluation 工作流，再对 3 个进程等权平均。

| 组成 | cells | 完整工作流 | 业务 HTTP |
|---|---:|---:|---:|
| Jac E2E pilot：每进程 1 cold + 1 warm + 2 eval | 51 | 204 | 600 |
| Jac E2E main：每进程 1 cold + 2 warm + 8 eval | 153 | 1,683 | 4,950 |
| 17 应用 Off/Base 动态计数 | 34 | 34 | 100 |
| 3 应用 × 3 进程预测：1 cold + 16 warm + 8 eval | 9 | 225 | 900 |
| Jac 小计 | 247 | 2,146 | 6,550 |
| Atlas Sequelize/Reformulator：2 pilot + 6 main | 8 | 74 | 222 |
| 本轮新采集总计 | 255 | 2,220 | 6,772 |

主 E2E 的最终统计只使用 153 main 进程内的 **1,224 个 evaluation 工作流 / 3,600 HTTP**。pilot、cold、warm 和短测不混入主均值。[完整验证](full-results-v1/verification.json)报告 5,248 个源码文件未变、629 个 owned child exit0、17 个新 owner PG status3/noPID；[补充验证](supplement-results-v1/verification.json)报告 129 个 owned child exit0、所有阶段/source-after、归档和 count vector 校验通过；[Atlas 外部交接](external-atlas-v1/handoff.json)报告 24 个 owned child exit0、PG3/noPID、tunnel exit0、5,319 个绑定源码文件。这三部分合计 782 个 owned child 全部 exit0（629+129+24，不含独立小测试/失败短测）。以上是相应停止时的保存证据。全部采集结束后，协调者又执行了[最终独立 owner 状态检查](final-owner-status.json)，17 个 owner 均为 PG3/noPID。

归档以完整成员清单、逐成员 SHA、远端完整读回及独立下载 SHA、member-map、释放前 journal 关联到 cell；只释放成功验证后的本轮重复本地数据。补充计划保存所有声明新源码的按内容 SHA 副本及 original→preserved map（132 个闭包引用），保留原始 observer/report 字节，后续读取器修正不覆盖采集源码。

## 4. 17 应用 E2E 主结果

单位：毫秒 / 完整工作流。变化为 `(模式/Off − 1) × 100%`，不是“耗时为 Off 的百分之几”。每点为三个进程均值的等权平均；全部 3×8 向量、进程范围和逐进程比值在 [performance.json](full-results-v1/analysis/performance.json) 与 [process-phases.csv](full-results-v1/analysis/process-phases.csv)。

| 应用 | 操作/WF | Off ms | Base+wait ms | 变化 | Adaptive+wait ms | 变化 |
|---|---:|---:|---:|---:|---:|---:|
| daytrader | 1 | 251.251 | 79.950 | -68.18% | 82.337 | -67.23% |
| jdrive | 1 | 446.335 | 114.263 | -74.40% | 118.584 | -73.43% |
| watershed_reaches | 3 | 5756.684 | 1240.214 | -78.46% | 1242.954 | -78.41% |
| assembly_bom | 3 | 2824.085 | 659.764 | -76.64% | 653.079 | -76.87% |
| escalation_org | 3 | 875.598 | 290.147 | -66.86% | 291.833 | -66.67% |
| curriculum_modules | 3 | 3986.908 | 1444.740 | -63.76% | 1437.347 | -63.95% |
| clinical_rounds | 3 | 1216.635 | 442.019 | -63.67% | 441.528 | -63.71% |
| supply_provenance | 3 | 4220.994 | 842.343 | -80.04% | 846.195 | -79.95% |
| network_faults | 3 | 1812.287 | 404.917 | -77.66% | 400.674 | -77.89% |
| legal_evidence | 3 | 2858.093 | 559.552 | -80.42% | 559.949 | -80.41% |
| energy_distribution | 3 | 4940.809 | 1261.374 | -74.47% | 1268.539 | -74.33% |
| incident_causality | 3 | 1753.204 | 345.187 | -80.31% | 343.696 | -80.40% |
| erpnext_cost_rollup | 3 | 2606.166 | 731.030 | -71.95% | 709.129 | -72.79% |
| openmrs_concept_set | 3 | 4172.107 | 5443.409 | +30.47% | 972.831 | -76.68% |
| keycloak_attribute_inheritance | 5 | 3744.079 | 16207.376 | +332.88% | 1629.693 | -56.47% |
| openfga_check | 4 | 6250.795 | 6477.641 | +3.63% | 1985.782 | -68.23% |
| atlas_lineage | 3 | 743.191 | 775.854 | +4.40% | 789.895 | +6.28% |

### 启用 wait 与发生 wait 必须分开

Base/Adaptive 的 wait 配置均已启用；下表是 evaluation 请求级 `any_wait` 实证的每完整工作流平均。一个请求只按“至少有一次 wait”计一次，不把可能重复的 scope counters 相加冒充 HTTP 等待时长。

| 应用 | Base 实际等待请求/WF | Adaptive 实际等待请求/WF | 请求/WF |
|---|---:|---:|---:|
| daytrader | 1 | 1 | 1 |
| jdrive | 1 | 1 | 1 |
| watershed_reaches | 3 | 3 | 3 |
| assembly_bom | 3 | 3 | 3 |
| escalation_org | 3 | 3 | 3 |
| curriculum_modules | 3 | 3 | 3 |
| clinical_rounds | 3 | 3 | 3 |
| supply_provenance | 3 | 3 | 3 |
| network_faults | 3 | 3 | 3 |
| legal_evidence | 3 | 3 | 3 |
| energy_distribution | 3 | 3 | 3 |
| incident_causality | 3 | 3 | 3 |
| erpnext_cost_rollup | 0 | 0 | 3 |
| openmrs_concept_set | 0 | 0 | 3 |
| keycloak_attribute_inheritance | 4 | 4 | 5 |
| openfga_check | 0 | 0 | 4 |
| atlas_lineage | 0 | 0 | 3 |

ERPNext、OpenMRS、OpenFGA、Atlas 的两个优化臂实际 any-wait 均为 0；尤其不能把 OpenMRS 或 OpenFGA 的 Base 回退解释为已观测的阻塞等待。Keycloak 两个优化臂均为 4/5 请求实际等待，但仅此仍不能把其全部时间差归因于等待。

### Base 较慢项：实际成本与可检验的后续方向

下表只用 main evaluation；数值是每完整工作流。SQL SENT 是实际发出的语句数，Ready 是协议交换完成周期，两者在批处理时不同。后台 SQL 可能与前台重叠；累计调用 wall time 不等于关键路径或纯数据库 CPU。

| 应用/模式 | SQL SENT | Ready | 后台 SENT | 后台 Ready | 响应后 drain 控制 ms | finished jobs/WF | native_cancelled_result jobs/WF |
|---|---:|---:|---:|---:|---:|---:|---:|
| openmrs_concept_set/off | 3094.000 | 3094.000 | 0.000 | 0.000 | 29.721 | 0.000 | 0.000 |
| openmrs_concept_set/base | 4831.875 | 3150.250 | 2162.375 | 480.750 | 91.042 | 238.458 | 1.917 |
| openmrs_concept_set/adaptive | 359.000 | 344.750 | 18.333 | 4.083 | 9.401 | 2.000 | 0.042 |
| keycloak_attribute_inheritance/off | 2527.000 | 2527.000 | 0.000 | 0.000 | 27.952 | 0.000 | 0.000 |
| keycloak_attribute_inheritance/base | 4838.458 | 3099.833 | 2315.458 | 576.833 | 96.248 | 287.792 | 0.625 |
| keycloak_attribute_inheritance/adaptive | 984.042 | 858.042 | 162.000 | 36.000 | 23.831 | 17.000 | 1.000 |
| openfga_check/off | 4282.000 | 4282.000 | 0.000 | 0.000 | 41.928 | 0.000 | 0.000 |
| openfga_check/base | 4282.000 | 4282.000 | 0.000 | 0.000 | 42.057 | 0.000 | 0.000 |
| openfga_check/adaptive | 672.333 | 645.583 | 34.667 | 7.917 | 39.142 | 3.000 | 0.958 |
| atlas_lineage/off | 611.000 | 611.000 | 0.000 | 0.000 | 7.949 | 0.000 | 0.000 |
| atlas_lineage/base | 611.000 | 611.000 | 0.000 | 0.000 | 8.115 | 0.000 | 0.000 |
| atlas_lineage/adaptive | 611.000 | 611.000 | 0.000 | 0.000 | 8.132 | 0.000 | 0.000 |

OpenMRS Base 的前台 SENT 从 3,094 降至 2,669.5，但新增 2,162.375 条后台 SENT，总 SENT 升到 4,831.875，Ready 从 3,094 升到 3,150.25；Base 平均另有 1 个 `cancelled_before_start` job/WF。它确实进行了大量额外后台工作，但没有 actual wait。后续可分别检查提交前收益门槛、同一需求重复预取及过早作废的任务；必须用相同 fixture 的新受控实验验证，不能从这些计数直接推出 CPU 竞争是原因。

Keycloak Base 前台 SENT 为 2,523，接近 Off 的 2,527；新增后台 SENT 2,315.458、后台 Ready 576.833，finished job 287.792/WF。其 HTTP 是 Off 的 **4.3288 倍（+332.88%）**，实际 wait 为 4 请求/WF；相对而言 Adaptive 后台只有 162 SENT、36 Ready 和 17 finished jobs/WF。可检验的方向是有限单成员任务提交粒度、重复/低收益预取和等待的有效需求关联，而不是直接调整 worker 数后宣布修复。

OpenFGA Base 与 Off 都是 4,282 SENT/Ready、无后台 jobs、无 actual wait，drain 控制均约 42 ms，仍有 +3.63% HTTP 差异。Atlas 三臂均为 611 SENT/Ready、无后台 jobs、无 actual wait；Base +4.40%、Adaptive +6.28%。这些证据排除了“观测到新增 SQL 或实际等待”这一解释，但不足以定位剩余差值的 CPU 原因。OpenFGA 可另测无有效后台工作时策略 bookkeeping 的路径；Atlas 首先缺的是 edge-handler/edges-only 的可验证编译支持，而不是等待参数调优。所有方向均为待验证项，本轮未做事后调参或选择性重跑。

响应后 drain 控制单独报告，未加进 HTTP E2E 均值；表中每个请求最终 pending=0。OpenMRS Adaptive 的 main evaluation 共记录 1 条 error 和 2 条 skipped SQL，OpenFGA Adaptive 为 23 条 error 和 46 条 skipped；业务/物理 oracle 仍全部通过，相关后台任务的完成/作废状态均保留；这些紧凑记录不足以逐条关联 SQL 错误原因，本文不推断未检查的 SQLSTATE。详细计数来自 [requests.csv](full-results-v1/analysis/requests.csv)、[request-role-counts.csv](full-results-v1/analysis/request-role-counts.csv) 和 [本报告局部归约](four-figures-results-v1/report-slowcase-compact-v1.json)。

## 5. 动态访问与认证块

每应用 Off/Base 各捕获一个完整工作流，17 对原生访问数量、操作输入及有序向量 SHA 全部相同。表中“严格 intra 有效单元”为同调用分组加未分组单例；“动态有效单元”为动态认证块加未覆盖回退访问。未覆盖不代表未知：最终所有 unknown 均为 0。**有效单元不是 SQL SENT、Ready、唯一节点数或静态模板数。**

| 应用 | 原生 Access | 严格 intra 有效单元 | 动态认证块 | 未覆盖回退访问 | 动态有效单元 |
|---|---:|---:|---:|---:|---:|
| daytrader | 101 | 101 | 1 | 0 | 1 |
| jdrive | 193 | 193 | 1 | 0 | 1 |
| watershed_reaches | 2352 | 2352 | 3 | 0 | 3 |
| assembly_bom | 1149 | 576 | 3 | 0 | 3 |
| escalation_org | 291 | 147 | 3 | 0 | 3 |
| curriculum_modules | 1377 | 1020 | 3 | 0 | 3 |
| clinical_rounds | 432 | 384 | 3 | 0 | 3 |
| supply_provenance | 1515 | 1020 | 3 | 0 | 3 |
| network_faults | 693 | 693 | 3 | 0 | 3 |
| legal_evidence | 1041 | 1041 | 3 | 0 | 3 |
| energy_distribution | 1776 | 1074 | 3 | 0 | 3 |
| incident_causality | 678 | 294 | 3 | 0 | 3 |
| erpnext_cost_rollup | 1107 | 1107 | 3 | 446 | 449 |
| openmrs_concept_set | 1531 | 1531 | 384 | 1147 | 1531 |
| keycloak_attribute_inheritance | 1661 | 1661 | 1656 | 5 | 1661 |
| openfga_check | 3453 | 3453 | 3453 | 0 | 3453 |
| atlas_lineage | 194 | 194 | 0 | 194 | 194 |

10 个 Deep 应用各有 3 个操作，因此表中的 3 个动态块是完整工作流实际入口次数；DayTrader/JDrive 的 1 对应各自一个操作。Atlas 必须写成 **0 个认证块 + 194 次回退访问**，不能把有效单元 194 或空 inventory 改写成“1 个融合块”。

ERPNext 的嵌套 snapshot 汇合及 Keycloak/OpenFGA 的有限单成员严格 intra 验证按既有证明规则做了停止后修复；[三个 override](four-figures-results-v1/counts-repaired/count-overrides.json)保留原始 raw SHA、业务 PID、完整操作和失败错误，零新增 native/compiler 执行。Keycloak 保留的 `mapping_error` 是原 snapshot 不完整历史证据，不能忽略已接受的动态入口 fallback 和修复后 complete intra 结果，也不能删除错误伪造最初即成功。[独立数值核对](four-figures-results-v1/independent-count-prediction-review-v1.json)验证了所有加法及原生向量。

## 6. 预测结果及覆盖范围

仅 OpenMRS、Keycloak、OpenFGA 各 3 个 Adaptive+wait 进程；没有新增 Atlas 预测目标。每进程在相同的有效配对 evaluation 行上计算模型和 constant-1 分数，再等权平均 3 个进程；unknown/censored 不填零。预测值来自实际生产 estimate 返回，严格早于对应原生入口，不另行调用模型产生实验估计。

| 应用 | 有效/未知 eval 行（3 进程合计） | 模型 MSE | constant-1 MSE | MSE 降幅 |
|---|---:|---:|---:|---:|
| openmrs_concept_set | 9192/72 | 0.00519468578906 | 0.00522193211488 | 0.521767% |
| keycloak_attribute_inheritance | 19944/96 | 0.0203391231958 | 0.0216606498195 | 6.101048% |
| openfga_check | 91728/96 | 0.0802820335814 | 0.100470957614 | 20.094288% |

完整 378,525 行 normalized observations 保留为 [portable gzip](delivery-v1/evidence/current-prediction-observations.json.gz)，同时保留逐 cell archive/member SHA 引用。[独立全行重算](four-figures-results-v1/full-prediction-arithmetic-check.json)已通过；这是在紧凑核对之外对原始完整观测的独立算术验证。Keycloak 每进程全部 125 请求中有 25 请求没有原生标签；另有 32 个未知 evaluation 行。这两个分母不同，均不算零误差。OpenMRS/OpenFGA 没有整请求缺标签，但仍有相应未知评估行。

这些 MSE 只评价 **实际观测的 pre-entry native-source activation count**，不是未访问前沿的预测、整个 SQL frontier 的基数、SQL 总数或运行时间。不得用结果推出对未使用/未访问模型目标的准确率，也不能把 MSE 改善直接当作 E2E 改善的因果证明。

## 7. 五臂协议交换及外部工具

图包含 17×5=85 个位置：Jac 当前三臂 51 个 measured 组、历史 16 应用外部 22 个 measured 组、Atlas 新外部 2 个 measured 组、10 个 Deep 原工具 Reformulator semantic-invalid NA。最终为 **75 measured / 10 NA / 0 missing**；NA 不是 0。原工具无效生成代码不手改后伪称原工具成功。

每个 measured 组先按自己的实际 evaluation 工作流数计算进程均值，再等权平均 3 进程。历史 Keycloak JS 每进程 3 个 evaluation，其余沿用各组实际声明；当前 Jac/Atlas 外部为 8。图是经过 fixture、操作、schema/索引/物理类型和业务语义核对的**跨批次计数组合**，不是同一新 runtime/连接批次的五臂延迟对照。[兼容性](delivery-v1/evidence/current-database-compatibility.json)、[每柱批次与计数](delivery-v1/evidence/current-database-exchanges.json)明确保留来源。历史 JDrive 只接受已审阅的精确 children-alias 查询复用差异，不假定新旧逻辑 Access 数相等。

分类单位为实际 PostgreSQL 协议交换，按 ID、payload、combined、control 四类堆栈；并非物理网络 RTT，也不等同于 SQL 语句数。分类读取真实投影和已审核 view 定义，unknown SQL=0；后台批量多语句可能只产生一个 Ready 周期。共 51 个当前 Jac 组已和本轮实际 Ready 计数对齐。

Atlas 外部实际选中 upstream-style DFS，实现及原版工具输出都通过严格 oracle；原工具生成代码 **未改变**，因此它是有效外部基线，不能声称工具进行了优化。[选择、工具、生命周期与全部归档交接](external-atlas-v1/handoff.json)保留原始成功证明。

[Atlas 紧凑逐操作比较](external-atlas-v1/compact-count-comparison.json)显示，cyclic_root / alternate_scc / isolated 的 Jac ordinary_path 为 160/32/1，与两外部臂关系 SELECT 数一致；外部每请求另有一个 Dataset 根 payload SELECT 和两个事务 control。外部 Ready 因而为 163/35/4，总计 **202/WF**；Jac 为 491/107/13，总计 **611/WF**。外部关系视图同时投影边属性与端点 payload，Jac 单列 payload 获取；不能把这些实现投影差异说成逻辑遍历次数不同或声称总流量相同。194 个逻辑 Access 也不等于 194 条物理 ID SQL。紧凑记录不能证明逐 origin-key 完全相等，本文不作该断言。

Atlas 的独立外部批次也保存了 [3 进程 × 8 evaluation 的延迟汇总](external-atlas-v1/performance-summary.json)：Sequelize 原始实现为 201.668 ms/WF，原工具未改变的生成实现为 199.592 ms/WF（比值 0.989703）。两臂业务代码相同，这约 1% 的观测差异不能称为工具优化效果。它不与 Jac 同批采集，不追加到三臂 E2E 图中。

## 8. 失败、重试及未混样原则

Atlas short-v1 在准备阶段 SuiteInspect 辅助代码遇到驱动返回 JSONB 文本，错误调用 `.items()`；零业务样本，修复只解码并严格校验对象。[辅助检查修复记录](../../../jaseci_external_tools/conditional_business_suite/atlas_lineage/checks/provision-inspection-fix-v1.json)及 `atlas-short-plan-v1/` 保留失败。

short-v2 已有 3 pilot、6 main 成功，随后 postverification 的 SSH stop 遇到 DNS 解析失败；1 个 partial main、2 个未运行，全部排除，不拼接到重试。[failure-closure.json](atlas-short-plan-v2/failure-closure.json)保留源码和生命周期恢复。fresh short-v3 用独立新计划完成 12 cells，main 为 3 evaluation/进程；[短测验证](atlas-short-results-v3/verification.json)单列。最终 full-plan-v1 是 fresh 完整 8-evaluation 协议，本文所有主均值只来自这一批。

计数的三处停止后 reader 修复、原始失败诊断和 override 均保留；没有通过增加采集样本或排除慢进程来修正图。历史 Dec12 数字、short-v2 成功片段、short-v3 均未混入本轮 E2E 主统计。

## 9. 复现入口与证据定位

仓库根目录执行。已有输出不可覆盖；重新采集须建立新的计划/owner/输出路径、绑定实际源文件和 fresh capacity，不对已完成目录直接再次执行 runner。以下是已使用的接口及本轮输入定位：

```bash
# 已完成采集的固定输入（不要在原目录重跑）
E=project-notes/measurements/visitweave-cyclic-full-20261213
python3 -B reproduction/visitweave-cyclic-full-20261213/run_suite.py --plan "$E/full-plan-v1/plan.json"
python3 -B reproduction/visitweave-cyclic-figures-20261213/run.py --plan "$E/supplement-plan-v1/plan.json"
python3 -B reproduction/visitweave-cyclic-external-20261213/run_external.py --plan "$E/external-atlas-v1/plan.json"

# 停止后新输出目录：完整 E2E 验证/归约/分析
python3 -B reproduction/visitweave-cyclic-full-20261213/postprocess/run.py   --plan "$E/full-plan-v1/plan.json" --output /tmp/visitweave-e2e-recheck-NEW

# 已交付 portable 数据：按原样式重绘全部四图
python3 -B "$E/delivery-v1/scripts/rebuild_current_four_figures.py"

# 从 portable SQL 形状自动重分类到独立新目录
python3 -B "$E/delivery-v1/scripts/plot_database_exchanges.py"   --input "$E/delivery-v1/evidence/current-database-exchanges.jsonl.gz"   --output /tmp/visitweave-exchanges-recheck-NEW
```

四图 stage 的完整构建入口为 `reproduction/visitweave-cyclic-figures-20261213/delivery/build.py --plan "$E/supplement-plan-v1/plan.json" --output <新的 stage 目录>`。该计划 paths 固定指向 completed index、performance、external bundle、交换 composition、E2E bundle、count-overrides 和完整 prediction gzip；不能只复制 PNG 而遗失这些输入。`delivery-v1/scripts/` 可直接使用已打包证据重绘，无需启动数据库或导入 Jac 运行时。

关键验证： [E2E](full-results-v1/verification.json)、[补充](supplement-results-v1/verification.json)、[独立紧凑算术](four-figures-results-v1/independent-count-prediction-review-v1.json)、[完整预测算术](four-figures-results-v1/full-prediction-arithmetic-check.json)、[Atlas 外部](external-atlas-v1/handoff.json)。完整归档检索以各 cell index 的 archive/member-map/journal 引用为准，不根据文件名猜测成员。本文不发布数据库私有配置。

最终 [portable SQL 重分类核对](delivery-v1/reclassification-check/parity.json)已通过：75 个 measured 组的四类交换、Ready、范围、逐进程总量及进程数完全一致，10 个 NA 位置相同。独立分类器的通用 `no_valid_transformation` 标签由 canonical `semantic_invalid` 证据补充；绘图使用 canonical 状态，不把无效或缺测画成零。
