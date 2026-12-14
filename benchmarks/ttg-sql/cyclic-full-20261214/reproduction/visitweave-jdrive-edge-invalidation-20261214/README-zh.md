# JDrive 增删边后拒绝旧关系预取

实际 clarity1 PostgreSQL，12/12用例通过，首轮exit0。生产代码未修改。沿用当前JDrive Folder/Contains/VisibleFolderTree原文提取，固定A、B、C三个已持久化节点；仅修改A→B的Contains边。

| 操作 | A修改前的子节点 | 修改后的实际Access（有序） | 遍历输出（JDrive按路径排序） |
|---|---|---|---|
| 新增A→B，原有A→C | C | C、B | A、A/B、A/C |
| 删除A→B，保留A→C | B、C | C | A、A/C |
| 原来无子边，新增A→B | 空 | B | A、A/B |
| 删除最后一条A→B | B | 空 | A |

每个操作运行3种情况：Off；worker已完成但未发布时修改；预取已进入缓存后修改，共12例。后两种均显式block_wait=true。测试回调仅固定操作时序，实际worker、SQL、Session、缓存发布、Jac连接/删除及Access均使用生产实现。新增使用 `a +>:Contains:+> b`，删除使用原生 `Jac.disconnect(a,b)`（A/B之间只有Contains边）。不手工改缓存或epoch。

8个预取例均实际enqueued=1、worker_errors=0。4个未发布例stale=1、published_paths=0；4个已发布例写入前有非空关系缓存、写入后缓存为0且epoch已替换。特意检查了旧空结果不会阻止新增边被看见，旧非空结果也不会保留已删除边。

每例验证完整VisibleFolderTree输出，随后再次执行 `[a ->:Contains:->[?:Folder,trashed==False]]` 验证原始顺序，直接SQL确认A→B边数为新增1/删除0，并确认B节点仍然存在，避免把删边误测为删节点。

范围：同一Session通过Jac图操作进行的写入与后续读取。未测试旁路SQL写入后不通知Session、其他线程同时修改同一Session、外部事务的新提交即时可见或已排入walker队列后撤回visit。共享快照下外部事务提交不自动成为当前事务可见内容。对象预先加载，因此本检查聚焦关系缓存和图拓扑，不宣称覆盖全部payload失效情况。修改后等待资格失效，实际wait_count=0不等于关闭等待配置。

实现对应：`Session.put`、`Session.delete` 都调用 `invalidate_query_cache` 和 `invalidate_topology_index`；`BackgroundSQLRun.invalidate` 取消待处理任务、清除其raw缓存及覆盖记录；owner drain拒绝失效任务。此次测试提供真实执行验证，不只是源码推测。

- [简明逐例结果](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-edge-invalidation-20261214/summary.json)
- [完整计数](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-edge-invalidation-20261214/run-v1/result.json)
- [生命周期/源码SHA](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-edge-invalidation-20261214/run-v1/lifecycle.json)
- [测试源码](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-edge-invalidation-20261214/run-v1/source/check.jac)

运行命令：`python3 -B reproduction/visitweave-jdrive-edge-invalidation-20261214/run.py`。本次使用独立数据库 visitweave_jdrive_edge_invalidation_20261214_v1，运行结束子进程和tunnel退出，专用PG停止（PG3/noPID）。复跑须使用新的数据库名和输出目录；原有trashed测试和所有既有实验保留。
