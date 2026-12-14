# JDrive：trashed 写入后拒绝旧预取结果

实际 clarity1 PostgreSQL 小测试，3/3通过。没有修改生产编译器或运行时。

复用当前 JDrive 的 Folder、Contains、FolderTreeEntry、FolderTreeView、VisibleFolderTree 声明和 walk/done 函数原文，省略无关HTTP/文件存储端点。源文件SHA见 source-binding.json。最小图为 A→B、A→C，初始均 trashed=false。

```jac
# 旧预取结果包括 B、C。
b.trashed = True;
children = [a ->:Contains:->[?:Folder, trashed == False]];
# 必须得到 C；完整遍历路径为 A、A/C。
```

| 实际用例 | 旧结果处理 | 下一次Access | 遍历输出 |
|---|---|---|---|
| Off，先写入后读取 | 无预取 | C | A、A/C |
| worker已完成、尚未发布时写入 | stale=1，published_paths=0 | C | A、A/C |
| 结果已发布后写入 | 9个关系缓存键清为0，epoch替换 | C | A、A/C |

后两例均实际提交1个后台任务、导出1个快照、worker_errors=0，并断言旧预取确实含B。字段赋值走原生Jac对象写入和Session.mark_dirty，不手动清缓存或手动替换epoch。完整walker执行后再次执行同一过滤Access，仍只得到C；直接查询数据库确认B.trashed=true。

测试用 background_job_submitted 回调固定交错顺序：等待真实Future完成；第二个场景通过真实owner drain发布再修改。该回调只是测试调度，不替换SQL、Session、查询解析器、过滤器或生产结果。两个优化用例 block_wait=true，但修改使等待资格失效，所以实际block_wait_count=0；不声称证明实际等待过程中的并发写入。三个对象已在Session内，因此published_payloads=0；本测试证明关系缓存失效和过滤读取正确，不证明未加载对象payload失效的全部情况。验证的是同一Session读到自己的写入，不是跨事务提交后必须看到最新数据。

实际运行：`python3 -B reproduction/visitweave-jdrive-invalidation-20261214/run.py`。控制器使用本任务专用clarity1 owner，创建独立命名数据库，采用已测source-v3-wait-default冻结运行时；每次结束关闭子进程、SSH tunnel及专用PG。run-v6原始命令/PID/源码SHA在started.json，最终exit0、source_after和PG3/noPID在lifecycle.json。复跑须选择新结果目录及新数据库名称，不能覆盖此证据。

前五次准备失败均保留：v1错误的ConnInfo导入路径；v2–v4测试Jac语法；v5独立脚本不支持的相对模块导入。均未得到业务验收，没有生产实现失败或修复的结论。v6是首个完成全部业务断言的运行；未选择或删除不利样本。

- [实际结果](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v6/result.json)
- [生命周期与源码校验](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v6/lifecycle.json)
- [最终测试源码副本](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v6/source/check.jac)
- [真实运行日志](/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-invalidation-20261214/run-v6/native.log)
