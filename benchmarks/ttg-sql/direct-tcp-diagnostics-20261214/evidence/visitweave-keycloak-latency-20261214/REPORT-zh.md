# 结论：共享SSH传输放大了Keycloak Base的延迟

用户对“只是重复读取所以慢四倍”的质疑成立。相同业务在clarity1专用PG的小实验中，额外延迟主要落在前台接收阻塞；改为两条SSH承载传输后，Base从16.19秒降到3.65秒，接近同组Off的3.60秒。此结果强烈支持共享SSH承载路径是本环境的主要放大来源，而不是模型计算或重复读取本身的四倍成本。

| main evaluation，每五个HTTP的workflow | Off ms | Base ms | Base/Off | Base前台30–60ms接收次数/WF |
|---|---:|---:|---:|---:|
| 原共享SSH传输 | 3870.840 | 16193.694 | 4.184 | 291.5 |
| 共享SSH，仅应用端QUICKACK | 3784.616 | 16457.380 | 4.349 | 298.0 |
| 两条SSH承载传输 | 3597.324 | 3651.460 | 1.015 | 22.5 |

每种配置有独立pilot和main，main每模式只有一个新进程、两个evaluation workflows；pilot也是一个独立进程但单独报告，不混成统计重复。隔离pilot Off3829.209ms/Base3978.787ms（+3.90%），与main变化方向一致。未做置信区间或总体等价性结论。图见diagnostic-comparison.png/PDF，所有cold/warmup/evaluation逐组数据见diagnostic-results.csv/JSON。

**尚不能把底层细节定名为Nagle或delayed ACK bug。** 本轮没有抓包，也没有SSH内部逐事件追踪；分离SSH会同时改变承载TCP共享及SSH进程调度。应用端QUICKACK的负结果也不排除SSH承载TCP上的ACK因素。可复核结论应写成“共享SSH传输放大的前台接收尾延迟”，而不是未经证实的具体内核缺陷。

生产编译器/运行时仍为13fdb06dd，本轮没有改动。独立发现的递归helper等待键缺口依然存在；此次传输改变没有补齐它，也没有把Base的细粒度读取变成完整融合。不要因此宣称系统已优化完毕。


当前 runtime commit：13fdb06dd。业务仍为原 Keycloak attribute inheritance larger；五个操作 local/near/distant/absent/aggregate，一次 workflow 是这五个 HTTP 的总和。数据库为 clarity1 上本任务新建的独立 PostgreSQL，索引/fixture/输入不变。没有修改生产源码。

## 原行为的诊断结果

四个短单元完成：pilot Off/Base 各一个新进程（1 cold + 1 eval）；main Off/Base 各一个新进程（1 cold + 1 warm + 2 eval），共60次业务 HTTP。每个阶段全部业务输出和数据库状态校验通过、源代码未变、专用PG停止、所有子进程退出。两个模式均有同样的观察器，记录 thread CPU 和 socket 阻塞墙钟，响应后写日志。此为带观测开销的诊断，不覆盖三进程原正式结果；main每模式只有一个进程，不能推断统计置信度。

| main evaluation，每workflow | Off | Base |
|---|---:|---:|
| HTTP总延迟 ms | 3870.840 | 16193.694 |
| 前台数据库API调用数 | 2527 | 2523 |
| 前台API累计墙钟 ms | 3323.434 | 14944.974 |
| 前台API当前线程CPU ms | 539.924 | 869.849 |
| 前台socket.recv累计墙钟 ms | 2836.587 | 14166.213 |
| 30–60ms接收等待次数 | 23.5 | 291.5 |

Base额外12322.855ms，接收等待额外11329.626ms，约占91.9%。API线程CPU只多329.925ms。CPU和墙钟不是互斥可加项；socket等待包含网络、服务端处理/等待和线程唤醒，尚不能直接叫纯网络时间。

主要关系ID SQL形状：Off 1642调用/2WF，Base1634调用/2WF，API p95从1.663ms增至41.704ms；Base当前线程CPU均值仅0.369ms，但recv均值11.026ms。另一过滤关系形状也有40ms尾部。不是将相同固定成本请求简单复制两份，也不是只凭“worker抢资源”就可解释的现象。

## 与运行时机制的连接

递归helper路径的bind_call返回空graph_shapes，tree_shape也是None；_background_wait_keys因此未给该任务登记可匹配的等待键。虽然配置wait=true，此类helper读取不会加入对应后台任务。源码已确认；原全实验每workflow仅4次等待，来自外层有限读取。Base又不扩展有条件的ParentGroup递归，主要产生大量紧贴原生读取的小任务，前台2527->2523说明几乎未省掉前台SQL。需要修复这条等待键连接，不能把显式开关等同于每类工作都已实现等待。

不过该机制与40ms尾部的联系仍需单因素验证；不能将源码缺口直接宣称为全部12秒的已证实根因。后续两个独立传输诊断已完成，见下文；没有修改生产SQL或预取规则。

## 记录与复现

源码 reproduction/visitweave-keycloak-latency-20261214；运行计划 plan-v1/plan.json。run_suite在成功pilot之后因不存在的0-warmup键报错；native-v1.log和suite-index保留。pilot-continuation-receipt.json逐相验证0阶段合法，使用原冻结experiment.py直接执行main，无重新选择样本和代码改动。main命令、输出native-main-v1.log保存。analysis-v1/manifest.json记录所有归档、成员哈希和停止证明；phase-analysis.json保留cold/warmup/evaluation和所有SQL形状分解。复现汇总脚本 reproduction/visitweave-keycloak-latency-analysis-20261214/analyze.py。

## 应用端ACK单因素诊断（已完成）

独立的visitweave-keycloak-quickack-20261214命名空间完成4单元60HTTP，源代码、oracle及停止状态均通过。仅在数据库socket.recv前设置Linux TCP_QUICKACK，Off/Base同时应用；保持原生产代码、SQL、缓存和预取策略。main Off3784.616ms、Base16457.380ms；Base30–60ms接收等待298次/WF，未改善原来的291.5次。负结果保留。因此不能把原因归结为应用端接收socket的延迟ACK，也不能声称这个选项能修复系统。QUICKACK只影响该socket，并不控制SSH承载TCP及服务端socket，所以没有排除整个传输路径。Linux语义参考：https://man7.org/linux/man-pages/man7/tcp.7.html 。

原始main PG每5秒稀疏监控，在所选Base前台曾使用的backend IDs中取得36条状态样本：24 idle ClientRead、10 idle-in-transaction ClientRead、2 active；没有采到blocking PID。连接池可复用backend，且采样很稀疏，不能推断精确时长分布或排除短锁等待；仅不支持“数据库一直在执行昂贵查询”的简单解释。

## 可执行修复方向（未冒充已完成修复）

1. 修复recursive-helper待发布缓存键的注册。复用真正发布时同一native query/params/actor/input绑定逻辑，只登记当前origin且该模式实际会尝试覆盖的读取。沿用请求/epoch检查、完整性验证、工作完成条件变量和失败原生回退；不要猜测尚未确定的后继键。
2. 不应假定补等待键就能使Base获益。当前Base只取当前组属性，ParentGroup条件递归不在Base扩展中，工作粒度仍过小。等待可以消除一部分重复读，但可能把大量小后台作业串行到前台，必须单独实测。
3. 此Keycloak业务的“属性集合为空或aggregate=true”条件可考虑确定性SQL条件下推；与任意业务副作用/visited-set预测分开，证明读依赖与空结果语义后再扩展Base整条链，避免每个origin启动一次微小prefetch。该项本轮未改算法，也没有把未验证的收益写入结果。
4. 实际隔离对照已显著消除额外尾延迟。可以优先将基准中的前后台数据库流量放在独立SSH传输（或后续验证直连专用PG），仍保持相同数据库连接预算。必须验证连接池复用后的实际路由，并对各模式采用一致传输政策。生产等待键修复仍需另行小测；不要将新传输结果混入旧paper数据。

## 隔离对照的实际路由与计数

有效隔离命名空间是visitweave-keycloak-splitssh2-20261214。连接创建时按真实background_prefetch角色选择第二条SSH连接；保留原连接池键、大小、checkout/release、PG版本、fixture、索引、SQL生成逻辑和数据库位置。由于原池可跨角色复用，不能凭创建时标记推断使用角色。三套main Base各观察到4个物理连接对象，evaluation均实际使用3个；连接预算和实际评价连接数均未增加。

逐次调用connection_id和peer_port核对：pilot评价阶段前台2523次与后台492次完全分离。main评价两个workflow共有前台5046次：5036次业务/事务等读取走一条传输、948次后台API走另一条；10次identity_users认证查询共用后台传输，但没有与任何后台API区间重叠。两边在main里恰好交换了“创建时角色”，并不影响实际使用分离。路由核验完整记录actual-routing-proof.json，没有假称所有前台查询都永久隔离。

| main，每workflow | 原Base | 隔离Base |
|---|---:|---:|
| 前台SQL语句 / Ready交换 | 2523 / 2523 | 2523 / 2523 |
| 后台SQL语句 / Ready交换 | 2304 / 574 | 1903 / 474 |
| 后台入队作业 | 287 | 237 |
| 等待点次数 | 4 | 4 |
| 等待点总墙钟 ms | 19.264 | 18.686 |
| 响应后drain+写观测日志墙钟 ms | 125.386 | 106.031 |
| worker errors | 0 | 0 |

SQL语句数不是网络RTT；Ready计数是实际协议完成交换，不是模板数或逻辑Access数。后台实际任务数有内生变化：前台更快会改变取消/重复调度时序，不能宣称实际后台SQL序列完全相同；没有改调度策略、阈值或SQL规则。后台SQL减少约17.4%，前台SQL不变，Base HTTP减少约77.5%，配合40ms尾部消失，有力支持传输放大，而非以更少业务读取替代比较。

原Base两次eval共583次30–60ms前台API调用，其中546次在重叠后台API结束后仍要等，尾段中位数40.662ms。记录只是本地同钟API区间，不是完整worker生命周期/服务器CPU。不能把这一尾段叫后台SQL在持续执行。

## 全部尝试、验证与限制

- 三套有效诊断共12个新应用单元、180个业务HTTP，所有输出与完整数据库状态校验通过；各自source_end通过，专用PG全部停止，应用与SSH任务均已回收。
- 原共享传输总控在成功pilot之后因0-warmup键缺失报错，原suite-index保留失败；独立逐阶段验证后原冻结main直接运行成功。没有重跑选择pilot样本。
- 首次splitssh尝试在发现角色名错误后中断pilot，controller exit1，保留原source_end、所有partial、PG停止和双tunnel终止记录；没有作为有效传输干预数据。新splitssh2从新namespace/fixture/进程重新执行，旧样本未池化。
- 分析reader初次把connections.jsonl当作API行导致KeyError，随后排除该元数据文件；路由核验最初假定创建角色不变而失败，最终改为报告实际peer集合和重叠关系。所有reader失败说明和原脚本均保留，未改变原测量。
- 单因素配置依次执行，main C1不能消除机器时变/缓存差异。结论是定位性证据，不替换原C3论文结果，不以+1.5%宣称正式通过全系统性能阈值。
- 尚未重测Adaptive或其他应用。没有把新的传输安排悄悄应用于旧结果，paper repo未改。

## 复现入口

三个有效harness分别在 reproduction/visitweave-keycloak-{latency,quickack,splitssh2}-20261214。每个目录的prepare_plan.py创建新路径、绑定当前源码和新资源；run_suite.py负责prepare/pilot/main。原latency总控0阶段检查问题及其直接main续跑命令已记录，不应覆盖旧输出重跑。runtime-plan中的原代码commit、环境、观测器、完整源文件哈希与副本均保留。

分析脚本目录：reproduction/visitweave-keycloak-latency-analysis-20261214。collect*.py仅取本任务停止后的哈希归档；analyze*.py按阶段/SQL形状计算；verify_routes.py核对实际路由，finalize.py导出最终表和图。计划、native-v1.log、suite-index、每阶段index、lifecycle、summary、socket原始JSONL、归档映射/哈希都在对应project-notes/measurements目录。final-status.json是最后一次只读远程停止核对。
