# Deep10 larger 直连性能短测（2026-12-14）

## 完成结果

10 个 Deep 应用全部完成 Off、Base（等待点开启）、Adaptive（等待点开启）对比。60/60 单元、180 个完整 workflow、540 次业务 HTTP 全部通过独立输出与完整数据库状态检查，0 失败、0 重试、0 丢弃。控制进程 exit0，全部 5254 冻结源码条目复核一致；十个任务专用数据库最终 status3/noPID。

十个应用两种优化模式均快于 Off：Base 延迟降低48.0%–71.1%，Adaptive降低46.9%–71.7%。当前证据支持“改成直连以后，Deep 的融合提速仍然存在”。这是短测 C1，不能声称与过去 SSH 数据性能等价，也不能将两次 workflow 当成独立进程重复。

## HTTP 结果

单位：秒/完整 workflow。每个 workflow 按原顺序执行3个 HTTP 操作。主值为同一新进程内两次 evaluation workflow HTTP 总和的算术平均；cold、warmup及预跑均单列保留。

| 应用（larger） | Off | Base+wait | Adaptive+wait | Base延迟降低 | Adaptive延迟降低 |
|---|---:|---:|---:|---:|---:|
| watershed_reaches | 3.908 | 1.291 | 1.222 | 67.0% | 68.7% |
| assembly_bom | 1.807 | 0.642 | 0.642 | 64.5% | 64.5% |
| escalation_org | 0.607 | 0.315 | 0.312 | 48.1% | 48.6% |
| curriculum_modules | 2.839 | 1.476 | 1.509 | 48.0% | 46.9% |
| clinical_rounds | 0.928 | 0.425 | 0.428 | 54.2% | 53.8% |
| supply_provenance | 2.701 | 0.841 | 0.824 | 68.9% | 69.5% |
| network_faults | 1.256 | 0.434 | 0.430 | 65.4% | 65.7% |
| legal_evidence | 1.825 | 0.602 | 0.549 | 67.0% | 69.9% |
| energy_distribution | 3.250 | 1.297 | 1.312 | 60.1% | 59.6% |
| incident_causality | 1.138 | 0.329 | 0.322 | 71.1% | 71.7% |

完整逐workflow向量、cold/warmup/evaluation、预跑、后台工作与响应后drain均保留在 phase-results.json/csv；没有只选择最快样本。

## 融合与SQL证据

十个业务walker实际编译目录均为 **1 个 SQLBlock 模板、0 个额外 SQLRegion 模板**。这是静态模板计数，不是一个workflow动态执行实例数，也不是HTTP或SQL计数。每workflow有3个业务请求，Base/Adaptive均观察到3次等待；没有由模板数推导动态group数量。

| 应用 | Off前台SQL | Base前台/后台SQL | Adaptive前台/后台SQL | Base前台/后台Ready | Adaptive前台/后台Ready |
|---|---:|---:|---:|---:|---:|
| watershed_reaches | 3657 | 36/27 | 36/27 | 36/6 | 36/6 |
| assembly_bom | 1758 | 36/27 | 36/27 | 36/6 | 36/6 |
| escalation_org | 612 | 36/27 | 36/27 | 36/6 | 36/6 |
| curriculum_modules | 2619 | 36/27 | 36/27 | 36/6 | 36/6 |
| clinical_rounds | 894 | 36/27 | 36/27 | 36/6 | 36/6 |
| supply_provenance | 2829 | 36/27 | 36/27 | 36/6 | 36/6 |
| network_faults | 1245 | 36/27 | 36/27 | 36/6 | 36/6 |
| legal_evidence | 1953 | 36/27 | 36/27 | 36/6 | 36/6 |
| energy_distribution | 3249 | 36/27 | 36/27 | 36/6 | 36/6 |
| incident_causality | 1194 | 36/27 | 36/27 | 36/6 | 36/6 |

SQL是实际SENT语句计数，Ready是协议ReadyForQuery消息计数；批处理可在一次协议往返执行多条SQL，因此不能把语句数直接标成网络RTT。这里保留认证、事务、快照及其他控制语句，不把36条前台SQL称为36次业务关系读取。后台计数覆盖响应后的drain阶段，后台工作没有从成本中删除。

在本组Deep负载中，Base和Adaptive主阶段的SQL计数相同，单块确定性融合已足以覆盖遍历。两种模式的小延迟差异不应解读为条件预测带来额外收益，也不能据此证明cost model预测准确。本轮不修改编译器、模型或等待点匹配逻辑。

## 环境与协议

- 运行端clarity3（141.212.48.138），PostgreSQL位于clarity1（141.212.48.139:55436）；实际所有记录的业务代连接均验证socket对端，未使用数据库SSH tunnel。SSH仅用于远程管理和计时外归档。
- 冻结运行时commit `13fdb06ddafc92857a6ad058740580bdf649e884`，与刚才Keycloak直连实验相同；fixture seed42、原有larger规模、查询/业务/oracle不变。具体物理类型数量、schema、索引、PG version在各app的physical-types.json/database-schema.json中。
- 每app三模式预跑（各cold1/eval1）+三模式主阶段（各cold1/warm1/eval2），各模式主阶段独立进程数C=1。模式顺序按固定app索引循环轮换，每个进程重新建立模型和池。
- 每app新的独立数据库；每单元setup/preverify后停止setup进程，重启任务专用PG，再启动业务进程，重启后不提前检查业务数据；不清空OS缓存。
- HTTP计时到完整响应体接收；JSON解析、oracle、post-response drain与归档位于计时外。固定的现有观察器会有HTTP内开销，因此报告的是带统一观察器的运行时表现，非纯CPU或网络因果估计。
- 预跑实测单元时长决定该app主阶段timeout（4倍并至少120秒），编译上限300秒；每5秒监督本任务进程CPU/内存与PG连接/阻塞。资源上限、完整源码、所有argv/PID/日志时刻均在plan-v1与suite-index.json中。
- 应用户中途查询，两次额外仅读取已关闭单元的归档summary，未改动执行顺序/样本/参数。读取时段、原始SHA和范围在user-requested-*-interim-v1.json，最终18个主值与中途报告逐项复核一致。它们是小量旁路I/O，不能声称捕获期间绝对没有其他活动。

## 监督与限制

5秒监控采样：资源194条、DB224条，观测到被阻塞连接样本0条；连接错误/间断85条保留。监控连接会被任务PG重启断开，随后重连，不与应用业务失败混淆；不能用低频采样证明不存在瞬时锁等待。

所有应用输出/完整物理状态校验通过；所有归档在释放本任务冗余本地副本前验证了完整成员SHA和独立回读，远程原始归档继续保留。十个数据库已停止，30阶段生命周期记录确认所有登记应用子进程退出、无tunnel、无guard/cleanup错误。旧结果和paper repo未覆盖。无算法/业务修改，无本次失败样本。

## 交付与复现

- 图：deep-direct-comparison.png/pdf。
- 主表：comparison.csv/json；全阶段/向量/SQL/Ready/drain：phase-results.csv/json。
- 复核：analysis-v1/manifest.json、final-status.json、monitor-audit.json、interim-crosscheck.json。
- 原始归档本地副本及摘要：analysis-v1；远程完整归档路径与SHA均在manifest，原始SQL/API/计时记录可按成员映射恢复。
- 计划及source-copies：plan-v1；命令、PID、起止时间：plan-v1/native/suite-index.json；日志：native-v1.log、各app日志。
- 脚本：reproduction/visitweave-deep-direct-20261214；统计：reproduction/visitweave-deep-direct-analysis-20261214。

```bash
# 现有实验的精确执行命令；重跑必须先指定新的计划输出目录，不能覆盖本次结果。
python3 -B reproduction/visitweave-deep-direct-20261214/run_suite.py --plan project-notes/measurements/visitweave-deep-direct-20261214/plan-v1/plan.json
# 已下载证据可直接重新统计，不需要新的数据库实验。
python3 -B reproduction/visitweave-deep-direct-analysis-20261214/analyze.py
python3 -B reproduction/visitweave-deep-direct-analysis-20261214/finalize.py
```
