# Keycloak Adaptive 直连补测（2026-12-14）

## 结论

完成 Adaptive（等待点开启）的独立直连短测。主阶段每个 workflow 含五次 HTTP 请求，Adaptive 平均 1102.279 ms，相对此前同协议直连 Off 降低 50.78%，相对 Base 降低 54.84%。这是一份顺序执行的小诊断，不是正式三进程实验，也不是 cost model 预测准确率证明。

| 模式 | HTTP ms/WF | 前台 SQL | 后台 SQL | 前台 Ready | 后台 Ready | 后台入队 | 响应后 drain+观察写入 ms/WF |
|---|---:|---:|---:|---:|---:|---:|---:|
| jac-off | 2239.579 | 2527 | 0 | 2527 | 0 | 0 | 45.820 |
| jac-base-wait | 2440.614 | 2523 | 2287 | 2523 | 570 | 285 | 117.628 |
| jac-adaptive-wait | 1102.279 | 853 | 162 | 853 | 36 | 18 | 34.066 |

SQL 是实际 SENT 语句计数；Ready 是协议 ReadyForQuery 消息计数，不能把每条 SQL 直接称为独立网络 RTT。后台可以批量发送多条 SQL。全部数据按完整五请求 workflow 归一；后台成本包括响应后 drain 期间的实际任务，不隐藏延迟工作。

Adaptive 主阶段两次 evaluation 的 HTTP 向量为 [1105.546365, 1099.010875] ms。cold=1112.494596 ms，warmup=1153.570830 ms，两者不并入主结果。各阶段与预跑原始值全部在 diagnostic-results.csv/analysis-v1 内保留。

## 实验一致性与范围

- clarity3（141.212.48.138）直接访问 clarity1（141.212.48.139:55436），实际所有记录的数据库 API 都能映射到已验证的直连 socket。SSH 只做实验外的远程管理和归档，不承载数据库请求。
- 同一冻结运行时 commit 13fdb06ddafc92857a6ad058740580bdf649e884、同一 larger Keycloak fixture/seed42、相同 schema/索引/连接池/观察器/五项输入。
- Adaptive 使用现有 Always 基础模式、SQLRegion prediction 开启、block_wait=true；未修改编译器、模型、等待点或预取实现。预测开启不代表每个读取都会等待；本轮实测每 workflow 四次等待，合计 14.517 ms。
- 新建本任务专用 PostgreSQL 实例和数据库；各单元独立应用进程/模型，业务前专用 PG 重启。未清空机器 OS 缓存。旧 Off/Base 来自紧邻的直连短测，未重复执行或混入本次进程统计。
- Adaptive 两个接纳单元：pilot 一进程（cold1/eval1，10 HTTP）；main 一进程（cold1/warmup1/eval2，20 HTTP）。共 30 HTTP。主结果独立进程数 C=1，不是两次请求等于两个独立重复；不能给出稳健置信区间。

## 机制观察

Adaptive 将每 workflow 前台 SQL 降至 853（Off 2527、Base 2523），后台入队 18（Base 285），后台 SQL 162（Base 2287）。这与条件续访扩展后覆盖更多父组读取相符；它解释了这一配置下减少了哪些实际工作，不能仅用总延迟证明预测已校准。

Adaptive 前台数据库 API wall 607.042 ms，其中 socket recv wall 483.392 ms；前台 API 当前线程 CPU 141.838 ms。前台 30–60ms recv 停顿数为零，与直接 TCP Off/Base 一致。CPU、socket 和后台墙钟并非可以相加的互斥业务延迟分量。worker_errors=0。

## 失败、重试、完整性

首次 plan-v1 在预跑完成业务与状态校验后，归档辅助模块被后加入的旧 python_path 选中，旧 namespace 检查拒绝新目录。已保存 attempt-v1-failure.json、日志、原始结果和源码副本；0 单元接纳，未删除、未池化。修改仅为在路径变更前导入本任务 archive_cell。plan-v2 新实例、新进程重新执行全部阶段。

成功重试 suite-index 的 prepare/pilot/main 均 exit0/passed，source_after_passed=true；两份归档 SHA、逐成员 SHA、远程完整回读、业务输出和完整数据库状态校验通过。三个阶段均记录专用 PG status3/noPID、所有应用子进程退出0、无 tunnel、无 cleanup/guard error。未改动旧实验、共享数据库或 paper repo。

## 文件与复现

- 配置/源码快照：plan-v2/plan.json、source-manifest.json、source-copy-map.json。
- 运行命令/PID/时刻/日志：plan-v2/native/suite-index.json、native-v2.log、各 controller/supervision/db-monitor 日志。
- 原始 summary、SQL/API/recv 日志及完整归档：analysis-v1（manifest 绑定远程完整归档位置、SHA 和选取成员）。
- 结果：diagnostic-results.csv/json；图：direct-three-modes.png/pdf；连接：direct-peer-proof.json。
- 源码：reproduction/visitweave-keycloak-direct-adaptive-20261214；统计：reproduction/visitweave-keycloak-latency-analysis-20261214/{collect_adaptive,analyze_adaptive,finalize_adaptive}.py。

```bash
# 原样运行命令；若重复实验，先以新的 output 目录生成新计划，不能覆盖既有目录。
python3 -B reproduction/visitweave-keycloak-direct-adaptive-20261214/run_suite.py --plan project-notes/measurements/visitweave-keycloak-direct-adaptive-20261214/plan-v2/plan.json
# 采集后统计（已有原始数据时无需重复下载）
python3 -B reproduction/visitweave-keycloak-latency-analysis-20261214/analyze_adaptive.py
python3 -B reproduction/visitweave-keycloak-latency-analysis-20261214/finalize_adaptive.py
```
