# Keycloak 直连 clarity1 小实验（2026-12-14）

## 执行结论

用户在clarity1放行TCP55436后，clarity3 (141.212.48.138) 已直接连接clarity1 (141.212.48.139)。新的专用PG owner、fixture和应用进程完成全部4个短单元、60次业务HTTP。输出与完整数据库状态检查通过，runtime/harness源结束哈希一致，后台错误0；本轮不使用SQL隧道。SSH只负责远程生命周期控制和归档，均在HTTP计时外。生产runtime仍为13fdb06dd，未修改等待键、SQL生成或算法。

main评价阶段，一次workflow=local/near/distant/absent/aggregate五个HTTP之和：

| 指标，每workflow | Off | Base（wait=true） |
|---|---:|---:|
| HTTP ms | 2239.579 | 2440.614 |
| 前台SQL / Ready完成交换 | 2527 / 2527 | 2523 / 2523 |
| 后台SQL / Ready完成交换 | 0 / 0 | 2287 / 570 |
| 后台入队作业 | 0 | 285 |
| 前台API累计墙钟 ms | 1820.150 | 1840.908 |
| 前台API当前线程CPU ms | 404.210 | 398.987 |
| 前台recv累计墙钟 ms | 1461.730 | 1483.510 |
| 前台30–60ms接收停顿次数 | 0 | 0 |
| 等待点次数 / 总墙钟 ms | 0 / 0 | 4 / 17.106 |
| 响应后drain和观测写出墙钟 ms | 45.820 | 117.628 |

Base多201.035ms，即+8.98%。直接观测的剩余增量只有约20.759ms在前台数据库API墙钟内，约180.277ms在这些调用之外；后者包含应用运行、后台调度/反馈/缓存发布和HTTP内观测统计，尚未单独消融，不能全部定名为模型CPU。后台时间与前台重叠，不能直接加成critical path；响应后drain已单独保留，不藏到E2E里。

## 与之前诊断对照

| 同一业务、同一fixture规格 | Off ms | Base ms | Base/Off |
|---|---:|---:|---:|
| 原共享SSH | 3870.840 | 16193.694 | 4.184 |
| 共享SSH + 应用socket QUICKACK | 3784.616 | 16457.380 | 4.349 |
| 两条SSH承载 | 3597.324 | 3651.460 | 1.015 |
| clarity3直连clarity1 | 2239.579 | 2440.614 | 1.090 |

原共享SSH与直连的Base前台SQL都是2523；后台作业287→285，后台SQL2304→2287，几乎没有减少工作量，却从16.19秒降到2.44秒，并消除了观测到的40ms尾延迟。这使“共享SSH路径放大延迟”的解释明显强于“重复读取必然慢四倍”。不能仅凭本轮确定是SSH内部调度、TCP哪段ACK/Nagle机制；没有抓包或SSH内部事件跟踪。不同配置按顺序执行，亦有机器时变因素。

Base仍比同组Off慢约9%，没有达到“Base不慢”的结论。原源码发现的recursive-helper等待键缺口仍在；本轮wait=true仅观测到外层4次等待。SQL优化收益也未增加：前台只少4条SQL，却多285个后台作业。下一步应分别修复精确wait-key绑定与评估小任务粒度，不能再把四倍退化当作算法自身成本，也不能假定修等待就必然提速。

## 协议与真实直连证明

- 两组：Jac Off、Jac Base wait=true；Adaptive未纳入此定位性小测。
- pilot各一个新应用进程，1 cold + 1 evaluation；main各一个新应用进程，1 cold + 1 warmup + 2 evaluation。共4进程/12workflow/60HTTP。cold和warmup不进入上表。
- main每模式C1，不提供置信区间、不视同请求级独立重复，不能替换正式C3论文数据。另一个pilot进程结果单列：Off2337.490ms，Base2496.562ms（+6.81%）；所有逐次值留存。
- 相同larger fixture seed42、业务源、图schema/索引、请求顺序、SQL生成、PG18.6、pool预算；仅改变数据库连接的数据传输路径。每单元新runtime/model/pool，专用PG在单元前重启，OS缓存不清空。
- 所有generation2实际连接的peer为141.212.48.139:55436，local为141.212.48.138；所有API按connection_id关联确认，无漏映射。见analysis-v2/direct-peer-proof.json。所有lifecycle的tunnel_exit为null，代码tunnel_argv直接拒绝调用。
- 新PG监听127.0.0.1和clarity1本机地址，HBA仅额外允许clarity3 /32，SCRAM鉴权；没有关闭防火墙、放行任意来源或更改共享PG。

## 失败与保留

plan-v1在用户放行前发生admin create连接超时，0性能单元，源码一致、PG停止。network-preflight/direct-network-diagnostic/firewall-readonly/BLOCKED-zh和旧输出均保留。用户放行后，network-after-firewall-v1验证实际TCP可达且PG立即停止，然后创建plan-v2、新owner和全新数据进程重跑。没有复用或池化失败请求。

## 文件与复现

- 冻结计划：plan-v2/plan.json（a4a04e7628f79f2d51000a59e339d631cf437dbc7b0c1abb508b4d51271a642d）。
- 原始命令：`python3 -B reproduction/visitweave-keycloak-direct-20261214/run_suite.py --plan project-notes/measurements/visitweave-keycloak-direct-20261214/plan-v2/plan.json`；重现时必须给prepare_plan指定新的输出路径，不能覆盖此目录。
- 控制台：native-v2.log；每阶段命令、PID和时间：plan-v2/native/suite-index.json；PG/子进程状态：各lifecycle文件与final-status-v2.json。
- 源码和补丁：reproduction/visitweave-keycloak-direct-20261214；transport-delta.patch；计划含完整source-manifest和source-copies。
- 原始HTTP、SQL/API、socket墙钟和线程CPU、connection元数据：哈希归档及analysis-v2各单元目录；summary与fixture/业务/物理状态核验不靠性能结果代替。
- 汇总：diagnostic-results.csv/JSON；图：diagnostic-comparison.png/PDF。保留各配置及cold/warmup/evaluation的独立行，旧研究结果没有覆盖。
- 后处理源码：reproduction/visitweave-keycloak-latency-analysis-20261214/{collect_direct_v2,analyze_direct_v2,finalize_direct}.py。

本轮与paper repo无写入关系；任何正式新实验应统一采用明确绑定的直连数据路径并重新测量，不能把旧SSH样本换标签当直连结果。
