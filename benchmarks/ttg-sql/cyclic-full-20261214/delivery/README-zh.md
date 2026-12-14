# VisitWeave 完整实验交付（2026-12-13）

等待点已默认开启；本轮 Base/Adaptive 均显式启用，Off 不预取。主任务含255个新采集单元，全部通过；详细中文报告见[完整报告](../REPORT-zh.md)。Atlas保留为未融合的探索性负例。

- [E2E图](figures/e2e-workflows.pdf)：17应用、Off/Base/Adaptive，每组3进程，每进程8个测量workflow。
- [动态访问/融合图](figures/access-fusion.pdf)：逻辑Access、严格同调用分组+单例、动态认证块+未覆盖单例。CSV另列认证块本身。
- [预测误差图](figures/recursive-call-prediction.pdf)：三个条件应用，同一有效cohort的原生激活计数预测，保留未知标签。不是端到端时间预测。
- [数据库交换图](figures/database-exchanges.pdf)：每应用5柱，ID、payload、关系+属性、控制四类；协议Ready周期不是物理RTT。历史外部22有效组+10语义无效NA经过兼容性核验，本轮Atlas外部2组；不冒充同批五臂延迟实验。

`evidence/`含CSV/JSON、逐进程向量、完整预测观测gzip、SQL形状gzip及来源。`source/`含测量对应的生产补丁、测试日志和核验脚本；基准为commit9c95ea110d3edc1eb3112a05f8158be64abd3e4b。没有改变论文图的几何/配色样式。

仅重建图，无需数据库或Jac运行时（需Python、Matplotlib、NumPy）：

```bash
MPLCONFIGDIR=/tmp/visitweave-plot-cache python3 -B scripts/rebuild_current_four_figures.py
python3 -B scripts/plot_database_exchanges.py --input evidence/current-database-exchanges.jsonl.gz --output /tmp/visitweave-reclassification-NEW
```

原始业务采集、oracle、源码冻结和全成员归档索引位于父study目录；不要在已完成目录重跑采集。完整复现必须使用新owner/输出并保持clarity1数据库、固定fixture、模式和缓存协议。失败短测和离线reader诊断均保留，未混入主统计。`manifest.json`记录交付SHA与各阶段验收；`reclassification-check/parity.json`证明自动重分类数值一致。
