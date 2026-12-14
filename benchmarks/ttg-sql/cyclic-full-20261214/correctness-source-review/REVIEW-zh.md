# VisitWeave 正确性条件：当前源码核对

这六项更适合叫“正确性证明义务”，而不是默认成立的六条假设。机制的存在、测试覆盖和完整语义保持证明是不同层次。本次仅阅读源码并整理已有实测，不改算法、不启动新实验。

## 1. 查询含义相同

**源码确认。** `ttg_templates.jac:210` 的 `native_shape` 检查整个路径，形状包括实际边/节点类型、方向及支持的谓词字段/操作/值。该别名路径不接受 edges_only、slice、order、limit、offset、非默认level、边谓词、only及多类型节点；谓词只接受严格bool等值。`cache_key:244` 组合有序origin IDs、shape、actor。不能笼统写“任意查询参数全部支持”。其他可支持的缓存路径使用编译SQL+参数身份，具体能力应按路径分别论述。

`ttg_access_plan.py:1944` 起校验真实类型绑定/标准ACL，捕获本次walker/node/locals输入；`ttg_templates.bind_template:77` 绑定SQL参数。`query_planner.impl.jac:249` `_sql_pairs` 先read_barrier，使用实际需求构造精确key后读取缓存。存在ACL时不能以缺失actor的key命中。

**条件。** SQL生成与原生查询对当前支持子集含义等价；同一origin不是充分条件。Actor进入关系缓存身份不等于已经证明任意动态身份切换、任意自定义权限代码的安全性。

## 2. 读取的数据状态一致

**源码确认。** `ttg_access_plan.py:1802` `_snapshot` 先检查dirty/deleted/txn_changed，再执行原生read_barrier并重查；仅允许SERIALIZABLE或SNAPSHOT_READ_ONLY（REPEATABLE READ READ ONLY），通过pg_export_snapshot导出。`_background_work:1504` 在独立连接导入相同snapshot，ID和payload读取同事务。

`Session.put:535`、`mark_dirty:552`、`delete:560` 使关系缓存失效；put/delete还使topology index失效。`invalidate_query_cache:831` 通知后台取消并替换query-cache对象。`BackgroundSQLRun.invalidate:1789` 取消待处理任务、移除其raw记录并清除覆盖/snapshot/epoch。

**已有实际测试。** JDrive trashed测试3/3、增删边测试12/12通过。包括旧结果未发布、已缓存、空→非空和非空→空；实际epoch变更、旧结果拒绝/缓存清空及后续Access正确。

**假设/未证明。** 写入须经过受跟踪的Jac/Session机制。旁路SQL、直接修改对象底层dict、其他线程同时修改同一Session未由这些测试覆盖。共享快照不是每个Access都读到最新提交；如果导出提前建立首次快照，不能无条件宣称与Off在并发提交下返回逐值相同结果。跨连接共用MVCC视图也不能单凭这条机制推导完整联合事务的所有SERIALIZABLE性质。

## 3. 后续执行代码符合分析结果

**源码确认。** `ttg_dependencies.jac:1036` `_trace_entry_handlers` 使用真实typed trigger匹配，检查callback.name在已分析entries里、callback.func等于真实类方法；未知node callbacks由`_trace_node_effects`标记unknown。`ttg_access_plan.py:1996` output-tree路径要求处理器恰为认证ability并核对exit列表；visit依赖路径在`ttg_visit_region_runtime.py:9`逐handler核对、拒绝自定义存储/ACL等。

递归helper路径`ttg_recursive_call_runtime.py:133`检查实际walker类型、owner线程、当前scope、helper FunctionType、方法code等于正在执行的frame code、无实例方法覆盖和origin身份；`bind_call:63`另校验builtin/field/type绑定。各证书路径并非完全相同的一组guard。

**条件。** 运行过程中任意热替换代码、callback或描述符没有“持续监视并撤销全部已发布数据”的统一证明。应声明受支持的正常dispatch/稳定程序绑定范围，不声称能防任意monkey patch。预测不代替实际dispatch；应用仍执行原有handler/visit/业务条件。

## 4. 查询结果完整、有序，保留原生重复语义

**源码确认。** `ttg_output_tree.py:637`验证行数上限、UUID、source/target类型模块、字段类型、显式空标记、ordinal/arity、每条path完整性、origin集合和可达闭包。新reached集合只避免证明过程反复走环，不删除groups内的有序重复边。`ttg_access_plan.py:1547`起有限融合路径检验slot身份、缺失branch、空marker和arity。`ttg_recursive_call_rows.py:167`按规则及条件检查完整性；缺失/剪枝分支不能伪造成空结果。

**重要区分。** SQLRegion允许少预取部分后继；“整个可能区域全部返回”不是必要条件，但“每个发布成缓存命中的读取单元必须完整”是必要条件。未覆盖需求须miss→原生执行。payload预算不足不等于可以把不存在的payload当空对象。后台fetch-origin去重与前台节点/边重复访问语义不同；前台队列/原生去重仍负责业务执行。

## 5. 结果仍适用于当前请求

**源码确认。** `BackgroundSQLRun:1750`绑定state/Session/owner线程；`BoundSQLBlock`在`ttg_sqlblock.py:89`将template/scope/origin/actor/opaque epoch纳入实例身份。`drain:2216`限制owner线程，拒绝cancelled/epoch不相同/事务结束的结果，校验行证明和缓存容量后由owner发布。`close:2306`关闭run并invalidate。消费端重新按实际query+actor匹配key。

**准确措辞。** 当前drain没有每次显式对比worker回传的request_id、actor、snapshot三个字符串。请求隔离来自run/Session归属、作用域身份、精确查询key和失效生命周期；不能把日志标签写成已存在的显式校验。事务和身份切换必须遵守原生Session生命周期。

## 6. 条件不满足时保持原生语义

**源码确认。** worker异常/declined/overflow/cancelled不发布；`drain`拒绝过期结果。`wait_for_query:2186`等待后仍调用owner drain，未得到可用key就返回；`query_planner.impl.jac:249`实际key未命中继续构造/执行原生查询。整块缓存容量不足在写入前拒绝，不能只写半块却宣布整块完成。

**边界。** “安全回退”指优化结果不可用不伪造业务结果，不是吞掉所有原生业务异常，也不是所有编译/框架异常都已有回退证明。数据库真实错误仍按原生机制处理。cost model错误判断只能改变预取范围、命中率和成本，不能决定原生Access是否执行或将unknown标成empty。

## 建议在论文中显式写出的前提

1. 使用支持的标准存储/权限/类型和已认证查询子集；非确定性外部动作不作为可随意提前执行的读取。
2. 同一Session由owner控制，业务写入经受跟踪API，事务与认证上下文按原生生命周期变化。
3. 程序绑定在检查及使用期间稳定；不能推导任意热替换代码的安全性。
4. 优化保证限定在既定事务快照与原生调用/visit语义下；额外提前建立快照的并发边界需独立验证。
5. Adaptive预测只负责投机覆盖，不是正确性证据。

上述前提需要与静态证明、运行时guard、结果验证、失败回退分开陈述。不要写“若六条假设成立则正确”却遗漏系统实际如何检查和不支持时如何处理。

## 已有测试证据

- [字段写入3例](../visitweave-jdrive-invalidation-20261214/README-zh.md)
- [增删边12例](../visitweave-jdrive-edge-invalidation-20261214/README-zh.md)
- [完整实验与有环行证明](../visitweave-cyclic-full-20261213/REPORT-zh.md)

这不是全面并发/权限/动态dispatch正确性验收。待补的定向测试包括查询同origin不同predicate/actor、callback/参数绑定变化、事务切换后late result、跨事务写入可见性、各证书family的完整性拒绝；其中若已有单元测试，应绑定实际执行receipt再标记为验证。
