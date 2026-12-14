# Deep10 larger 直连诊断

仅既有10个Deep larger，Off/Base+wait/Adaptive+wait，固定seed42，当前冻结运行时13fdb06dd，无业务/模型/编译器修改。clarity3直连clarity1端口55436，SSH仅管理/归档。
每app预跑3个独立进程（cold1/eval1），主阶段3个独立进程（cold1/warm1/eval2），各模式主阶段C1。共60cells/180workflows/540HTTP。按固定app索引轮换三模式次序。非正式C3全实验，不将每个HTTP作为独立重复。
严格现有输出+全物理数据校验；保存实际business walker catalog及SQLBlock/SQLRegion模板数量，独立于动态SQL语句/Ready数。
局部500MiB原始单元上限（实际512MiB），128MiB压缩上限，2GiB磁盘剩余底线。新study累计PG1GiB、archive256MiB、remote free10GiB原有限额保持；每次新owner admission至少留10GiB+128MiB，agent再强制累计上限。成功关闭单元原始副本仅在原有完整SHA回读成功后按既有受限方法释放；远程原始归档、旧数据、失败证据保留。容量失败停止并保留，不删旧数据。
业务HTTP内观察开销与Keycloak直连一致；响应后drain另记。预跑决定主阶段cell timeout，单编译上限300秒。每5秒记录资源和DB连接/锁等待。专用PG逐阶段停止。
