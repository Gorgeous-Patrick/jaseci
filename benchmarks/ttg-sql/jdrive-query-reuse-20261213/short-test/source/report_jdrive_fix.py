import csv,hashlib,json,shutil,statistics
from pathlib import Path
r=Path('/dev/shm/visitweave-jdrive-reuse-20261213/compiler-fix-short-v1')
out=Path('/home/baichuan/jaseci/project-notes/measurements/visitweave-jdrive-reuse-20261213/quick-fixed-v1')
assert not out.exists();out.mkdir()
d=json.loads((r/'analysis/results.json').read_text());assert d['passed']
requests=[]
for p in d['processes']:
 name=f"formal-cell-main-r{p['repeat']}-{p['arm']}.summary.json"
 s=json.loads((r/'analysis'/name).read_text());scopes={x['request_id']:x['background']for x in p['native_scopes']}
 for m in s['business_request_metrics']:
  if m['regime']!='evaluation':continue
  bg=scopes.get(m['request']);enabled=p['arm']!='jac-off'
  if enabled:
   assert bg is not None and bg['enqueued']==bg['completed']==bg['tree_proofs']==bg['tree_publications']==1
   assert bg['block_wait_count']==bg['block_wait_ready']==1 and bg['block_wait_fallback']==bg['worker_errors']==0
   assert len(bg['sql_blocks']['instances'])==1 and not bg['sql_blocks']['truncated']
   assert bg['published_paths']==bg['tree_cache_paths']==193
   assert m['SQL_observed_sent']==22 and m['actual_Ready_cycles']==15 and m['actual_batch_API_exchanges']==2
   assert m['purpose'].get('ordinary_path',0)==0
  else:assert m['SQL_observed_sent']==m['actual_Ready_cycles']==302 and m['actual_batch_API_exchanges']==0
  assert m['SQL_status']=={'completed':m['SQL_observed_sent']}
  requests.append(dict(arm=p['arm'],repeat=p['repeat'],request_id=m['request'],http_ms=m['HTTP_ms'],sql_sent=m['SQL_observed_sent'],ready_cycles=m['actual_Ready_cycles'],batch_exchanges=m['actual_batch_API_exchanges'],dynamic_blocks=len(bg['sql_blocks']['instances']) if enabled else None,tree_jobs=bg['enqueued']if enabled else 0,wait_count=bg['block_wait_count']if enabled else 0))
assert len(requests)==27
shutil.copytree(r/'analysis',out/'analysis')
for name in ('plan.json','complete.json','progress.json','prepare.log','pilot.log','main.log','analysis.log'):
 shutil.copyfile(r/name,out/name)
(out/'source').mkdir()
for name in ('plan.json','runtime-source.json','compiler.patch'):shutil.copyfile(r/'source'/name,out/'source'/name)
for path in [Path('/tmp/finalize_jdrive_fix.py'),Path(__file__),Path('/home/baichuan/jaseci/reproduction/visitweave-jdrive-reuse-20261213/short_fixed.py')]:shutil.copyfile(path,out/'source'/path.name)
for stage in ('pilot','main'):
 (out/stage).mkdir();shutil.copyfile(r/f'native/jdrive/{stage}/index.json',out/stage/'index.json');shutil.copyfile(r/f'native/jdrive/{stage}/sources.json',out/stage/'sources.json')
for path in (r/'native/jdrive').glob('lifecycle-*.json'):shutil.copyfile(path,out/path.name)
for name in ('catalog.json','database-schema.json','physical-types.json','prepared.json'):shutil.copyfile(r/'native/jdrive'/name,out/name)
(out/'archive-receipts').mkdir()
for p in (r/'native/jdrive/archives').rglob('*.json'):
 target=out/'archive-receipts'/p.relative_to(r/'native/jdrive/archives');target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target)
with (out/'evaluation-requests.csv').open('w')as f:
 w=csv.DictWriter(f,fieldnames=list(requests[0]));w.writeheader();w.writerows(requests)
labels={'jac-off':'Off','jac-base-wait':'Base（等待点开启）','jac-adaptive-wait':'Adaptive（等待点开启）'}
lines=[]
for arm in ('jac-off','jac-base-wait','jac-adaptive-wait'):
 g=d['groups'][arm];lines.append(f"| {labels[arm]} | {g['mean_ms']:.3f} | {g['vs_off_pct']:+.2f}% | {g['speedup_vs_off']:.3f}× | {', '.join(f'{x:.3f}'for x in g['process_means_ms'])} | {g['mean_drain_ms']:.3f} |")
report='''# JDrive 编译器修复后短测（2026-12-13）

**结论：Base 和 Adaptive 均恢复领先。当前同批短测约 3.6 倍加速，完整输出及数据库状态校验全部通过。**

## 当前同批结果

| 模式 | HTTP均值 ms | 相对Off耗时变化 | 加速比 | 三进程均值 ms | 响应后drain均值 ms |
|---|---:|---:|---:|---|---:|
'''+ '\n'.join(lines)+'''

主口径：每个独立进程 3 个 evaluation 完整 HTTP 请求求均值，再对 3 个进程等权求均值。只是一轮短测，不声明统计显著性。冷启动及两次预热排除主结果，但逐次原始值保存在 summary。drain 是响应后的等待/收尾墙钟，另列且未隐藏，不等于后台纯 CPU 时间。

## 实际机制和数据库计数

| 每个 evaluation 请求 | Off | Base wait | Adaptive wait |
|---|---:|---:|---:|
| SQL SENT | 302 | 22 | 22 |
| 实际 ReadyForQuery 周期 | 302 | 15 | 15 |
| batch API exchanges | 0 | 2 | 2 |
| 动态 SQLBlock instances | 未启用registry，不记为0 | 1 | 1 |
| 后台作业 | 0 | 1 | 1 |
| 整树proof/publication | — | 1/1 | 1/1 |
| 首次Access等待次数/ready | — | 1/1 | 1/1 |
| 已发布路径/缓存路径 | — | 193/193 | 193/193 |
| worker errors / wait fallback | — | 0/0 | 0/0 |

上表不是抽查：全部27个主测evaluation请求的wire计数，以及Base/Adaptive的18个请求的机制计数均逐一验证。Off有193条ordinary_path语句；Base/Adaptive没有剩余ordinary_path语句。整树ID与payload使用两个batch交换；完整HTTP还包括认证、初始对象及事务/snapshot控制，所以完整请求仍有15个Ready周期，不能称为总共2RTT。SQL语句数与协议Ready周期严格分列。

## 比较与正确性

- 仅编译器 `ttg_output_tree.py` 与上次冻结runtime不同；2305个来源文件逐个比对，其余运行时字节相同。补丁建立单一定义的局部查询来源关系，不删除前台循环/输出，不修改cost model或等待点策略。
- 应用仍是一次 `children = Access`，供for与visit复用。实际catalog为一个整树output_tree、一个源码读取成员；SQLRegion模板仍为0，故此例不展示预测收益。
- 本机运行Jac，clarity1新建本任务专用PostgreSQL18.6 owner `ee68818f-07ff-4bc3-8088-e15780b932bd`，旧数据库未触碰。
- fixture seed42，255 Folder/255 Contains（含actor attachment），193个可见Folder。每次完整输出的UUID、名称、深度、路径及顺序均与独立oracle一致；每单元前后物理数据检查通过。
- 3个pilot单元（每个1cold+1warm+2eval），9个main单元（每个1cold+2warm+3eval）；合计66个业务请求，main evaluation27个。三组轮换顺序，每单元新应用进程/模型/连接池；专用PG重启，OS缓存不清空。
- 12个单元全部接纳，失败业务单元0、重跑0。prepare/pilot/main各自exit0，源文件结束hash一致，37个本任务应用子进程全部exit0，PG3/noPID、隧道退出0，guard_error为空。

## 保留的收尾错误

外层 `short_fixed.py` 在所有采集阶段退出0后，误把停止回执当成平面字段读取，产生 `KeyError: pg_status`，外层exit1。真实字段是 `stopped.after.pg_status`。独立收尾reader仅读已保存的三份生命周期与源码，严格确认37个进程退出、PG停止、全部12个样本通过，再生成complete.json；没有修改采集、重新运行或删除样本。原进度/生命周期及reader脚本已保留。此错误不应被隐瞒，也不应误记为业务或编译器失败。

## 证据与复现

本目录包含结果JSON、逐进程均值CSV、27行evaluation-requests.csv、九份原始summary、pilot/main索引、冻结源hash/补丁、完整远程归档的member-map/readback/journal回执、生命周期与阶段日志。所有原始逐请求/SQL/job数据保存在clarity1归档，路径和SHA见archive-receipts和main/index.json。本地private凭据不复制。

工作区：`/dev/shm/visitweave-jdrive-reuse-20261213/compiler-fix-short-v1`。源码：`reproduction/visitweave-jdrive-reuse-20261213/`。原短测与论文数据未覆盖。复现须选择新的目录，运行 `short_fixed.py --root /dev/shm/visitweave-jdrive-reuse-20261213/<NEW>`，再用 `analyze.py --root <NEW>`；此次wrapper的收尾schema问题及独立reader修复见source。运行前仍须满足容量及专用实例所有权检查。
'''
(out/'REPORT-zh.md').write_text(report)
manifest={'passed':True,'cells':12,'main_evaluation_requests':27,'source_root':str(r),'files':[{'path':str(p.relative_to(out)),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'bytes':p.stat().st_size}for p in sorted(out.rglob('*'))if p.is_file()]}
(out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
print(json.dumps({'report':str(out/'REPORT-zh.md'),'files':len(manifest['files']),'bytes':sum(x['bytes']for x in manifest['files']),'manifest_sha256':hashlib.sha256((out/'manifest.json').read_bytes()).hexdigest()}))
