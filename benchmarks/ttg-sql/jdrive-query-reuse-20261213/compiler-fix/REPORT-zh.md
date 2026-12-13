# JDrive 查询结果复用导致整树 SQLBlock 断裂：编译器修复

## 实际结论

修复已落到当前 `jac-ttg/jac/jaclang/runtime/ttg_output_tree.py`。当前真实 `JDrive/server.jac` + `server.impl.jac` 编译成功：产生 **一个 output_tree SQLBlock、一个实际读取成员**，ID SQL 为 `WITH RECURSIVE`，过滤仍为 `trashed == False`。此前同一复用写法降级为 finite block；静态模板虽然也是一个，其覆盖范围却仅为单个 origin 的一层查询。

这次没有运行数据库、HTTP 或性能实验，因此不声称已实测恢复性能领先。三个不同 origin、同 scope/actor/epoch 的绑定检查复用一个实例，是使用真实生成模板的合成 registry 测试，不能标为本轮原生执行计数。

## 修复内容

编译器为 ability 顶层 `children = [here -> ...]` 建立局部查询来源关系。后续循环 collection 和尾部 `visit children` 均解析到同一原始读取。只有查询赋值从“普通输出表达式”检查中分离；循环体仍完整通过已有副作用摘要和运行时类型/所有权检查，前台 AST 不改写，循环与输出计算不删除。

接受范围：单一定义、无条件的局部 graph-query 赋值；读取结果仅作后续顶层循环集合或尾部 visit 目标；原有 typed dispatch 闭包、固定 origin、常量谓词和输出副作用限制继续生效。没有应用名称判断，不特判 JDrive。

拒绝范围：变量重新赋值/重复定义、列表 append/sort/索引写、别名逃逸/存入 walker/传给未知函数、定义前使用、条件定义或条件 visit、循环变量覆盖查询变量、循环体图写入/未知调用、依赖 walker 状态的查询谓词。复杂别名链、分支合流等本补丁没有新增支持。

## 验证

- 实际 Jac 编译及运行时证明相关测试 **62/62 PASS**（4.458 秒测试主体，首次编译器缓存初始化另计）。含新增 7 项测试（多个正反例），以及既有 effect、跨 ability、visit dependency 和 node exit 测试。
- 原直接查询与新复用查询生成的 effects/exits/node_fields/self_fields/calls/hops/predicates 相同；现有类型和私有输出状态检查通过。
- 正反例测试检查编译过程没有重写原生 AST。
- 当前完整 JDrive 源码实际编译：一个 output_tree、一个读取成员（impl 第 56 行）、递归 ID SQL；重复 checkpoint 编译目录一致。
- 真实模板合成绑定：三个 origin 复用一个实例；实际原生业务执行次数为 0。
- 第一轮两个负例在 Jac 类型检查阶段提前失败，未到达目标证明检查；已修正测试输入并保留原失败日志，第二轮全部通过。

## 复现

在仓库根目录，指定当前源码及独立缓存：

```bash
export TTG_RUNTIME_SOURCE="$PWD/jac-ttg"
export TTG_RUNTIME_CACHE=/tmp/visitweave-alias-fix/cache
export TTG_CACHE_DIR=/tmp/visitweave-alias-fix/compiler
export TTG_PYTHON="$PWD/reproduction/ttg-littlex-freethreaded/python.sh"
bash reproduction/ttg-continuation-performance/runtime.sh -m unittest discover -s jac-ttg/jac/tests/runtimelib -p test_ttg_output_tree_aliases.py -v
bash reproduction/ttg-continuation-performance/runtime.sh reproduction/visitweave-jdrive-reuse-20261213/check_alias_fix.py
```

完整 62 项测试模块：`test_ttg_output_tree_aliases`、`test_ttg_effect_certificates`、`test_ttg_effects`、`test_ttg_node_exit_effects`、`test_ttg_access_dependency_compiler`、`test_ttg_visit_dependencies`。在 Python 中将 `jac-ttg/jac/tests/runtimelib` 加入 sys.path 后使用 unittest.loadTestsFromNames 运行。

本目录保留源文件副本、补丁、测试日志、真实 JDrive 编译计划和 SHA256 manifest。旧实验数据未覆盖，论文数据与图未修改。
