import json,hashlib,csv,datetime
from pathlib import Path
R=Path('/home/baichuan/jaseci');E=R/'project-notes/measurements/visitweave-deep-direct-20261214';P=E/'plan-v1/plan.json';plan=json.loads(P.read_text());N=Path(plan['output']);index=json.loads((N/'suite-index.json').read_text());assert index['passed'] and index['source_after_passed'] and all(r['exit_code']==0 for r in index['rows'])
comp=json.loads((E/'comparison.json').read_text());rows=json.loads((E/'phase-results.json').read_text());m=json.loads((E/'analysis-v1/manifest.json').read_text());assert len(m['cells'])==60 and len(m['lifecycles'])==30
monitor=dict(resource_samples=0,db_samples=0,db_connection_error_samples=0,blocked_connection_samples=0,max_observed_connections=0,max_single_owned_process_RSS_bytes=0,min_observed_local_free_bytes=None)
for q in N.glob('*/supervision.jsonl'):
 for line in q.read_text().splitlines():
  r=json.loads(line);monitor['resource_samples']+=1;free=r['disk_free'];monitor['min_observed_local_free_bytes']=min(monitor['min_observed_local_free_bytes'] or free,free)
  for proc in r['processes']:
   if 'VmRSS' in proc:monitor['max_single_owned_process_RSS_bytes']=max(monitor['max_single_owned_process_RSS_bytes'],int(proc['VmRSS'].split()[0])*1024)
for q in N.glob('*/db-monitor-*.jsonl'):
 for line in q.read_text().splitlines():
  r=json.loads(line);monitor['db_samples']+=1
  if 'connection_error' in r:monitor['db_connection_error_samples']+=1;continue
  monitor['max_observed_connections']=max(monitor['max_observed_connections'],len(r['connections']));monitor['blocked_connection_samples']+=sum(bool(c['blocked_by']) for c in r['connections'])
monitor['scope']='5-second sampling, includes setup/restart/drain; not exhaustive lock/leak or peak RSS proof. Monitor reconnects after DB stop/restart; gaps retained.'
(E/'monitor-audit.json').write_text(json.dumps(monitor,indent=2)+'\n')
# Independent interim crosscheck; no original archive reread.
interim=[]
for name in ['user-requested-watershed-interim-v1.json','user-requested-completed-interim-v1.json']:
 d=json.loads((E/name).read_text())
 for r in d['rows']:
  app=r.get('app','watershed_reaches');row=next(x for x in rows if x['app']==app and x['stage']=='main' and x['phase']=='evaluation' and x['arm']==r['arm']);assert abs(row['http_ms']-r['mean_http_ms'])<1e-8;assert row['summary_sha256']==r['summary_sha256'];interim.append(dict(app=app,arm=r['arm'],delta_ms=row['http_ms']-r['mean_http_ms']))
(E/'interim-crosscheck.json').write_text(json.dumps(interim,indent=2)+'\n')
table='\n'.join(f"| {r['app']} | {r['off_ms']/1000:.3f} | {r['base_ms']/1000:.3f} | {r['adaptive_ms']/1000:.3f} | {-r['base_vs_off_percent']:.1f}% | {-r['adaptive_vs_off_percent']:.1f}% |" for r in comp)
sqltable=[]
for r in comp:
 rr=[x for x in rows if x['app']==r['app'] and x['stage']=='main' and x['phase']=='evaluation'];off=next(x for x in rr if x['arm']=='jac-off');base=next(x for x in rr if x['arm']=='jac-base-wait');ad=next(x for x in rr if x['arm']=='jac-adaptive-wait')
 sqltable.append(f"| {r['app']} | {off['foreground_SQL']:g} | {base['foreground_SQL']:g}/{base['background_SQL']:g} | {ad['foreground_SQL']:g}/{ad['background_SQL']:g} | {base['foreground_Ready']:g}/{base['background_Ready']:g} | {ad['foreground_Ready']:g}/{ad['background_Ready']:g} |")
assert all(r['all_entry_one_block'] and len(r['business_catalog'])==1 and r['business_catalog'][0]['sqlregion_templates']==0 for r in comp)
text=f'''# Deep10 larger 直连性能短测（2026-12-14）

## 完成结果

10 个 Deep 应用全部完成 Off、Base（等待点开启）、Adaptive（等待点开启）对比。60/60 单元、180 个完整 workflow、540 次业务 HTTP 全部通过独立输出与完整数据库状态检查，0 失败、0 重试、0 丢弃。控制进程 exit0，全部 5254 冻结源码条目复核一致；十个任务专用数据库最终 status3/noPID。

十个应用两种优化模式均快于 Off：Base 延迟降低48.0%–71.1%，Adaptive降低46.9%–71.7%。当前证据支持“改成直连以后，Deep 的融合提速仍然存在”。这是短测 C1，不能声称与过去 SSH 数据性能等价，也不能将两次 workflow 当成独立进程重复。

## HTTP 结果

单位：秒/完整 workflow。每个 workflow 按原顺序执行3个 HTTP 操作。主值为同一新进程内两次 evaluation workflow HTTP 总和的算术平均；cold、warmup及预跑均单列保留。

| 应用（larger） | Off | Base+wait | Adaptive+wait | Base延迟降低 | Adaptive延迟降低 |
|---|---:|---:|---:|---:|---:|
{table}

完整逐workflow向量、cold/warmup/evaluation、预跑、后台工作与响应后drain均保留在 phase-results.json/csv；没有只选择最快样本。

## 融合与SQL证据

十个业务walker实际编译目录均为 **1 个 SQLBlock 模板、0 个额外 SQLRegion 模板**。这是静态模板计数，不是一个workflow动态执行实例数，也不是HTTP或SQL计数。每workflow有3个业务请求，Base/Adaptive均观察到3次等待；没有由模板数推导动态group数量。

| 应用 | Off前台SQL | Base前台/后台SQL | Adaptive前台/后台SQL | Base前台/后台Ready | Adaptive前台/后台Ready |
|---|---:|---:|---:|---:|---:|
{chr(10).join(sqltable)}

SQL是实际SENT语句计数，Ready是协议ReadyForQuery消息计数；批处理可在一次协议往返执行多条SQL，因此不能把语句数直接标成网络RTT。这里保留认证、事务、快照及其他控制语句，不把36条前台SQL称为36次业务关系读取。后台计数覆盖响应后的drain阶段，后台工作没有从成本中删除。

在本组Deep负载中，Base和Adaptive主阶段的SQL计数相同，单块确定性融合已足以覆盖遍历。两种模式的小延迟差异不应解读为条件预测带来额外收益，也不能据此证明cost model预测准确。本轮不修改编译器、模型或等待点匹配逻辑。

## 环境与协议

- 运行端clarity3（141.212.48.138），PostgreSQL位于clarity1（141.212.48.139:55436）；实际所有记录的业务代连接均验证socket对端，未使用数据库SSH tunnel。SSH仅用于远程管理和计时外归档。
- 冻结运行时commit `13fdb06ddafc92857a6ad058740580bdf649e884`，与刚才Keycloak直连实验相同；fixture seed42、原有larger规模、查询/业务/oracle不变。具体物理类型数量、schema、索引、PG version在各app的physical-types.json/database-schema.json中。
- 每app三模式预跑（各cold1/eval1）+三模式主阶段（各cold1/warm1/eval2），各模式主阶段独立进程数C=1。模式顺序按固定app索引循环轮换，每个进程重新建立模型和池。
- 每app新的独立数据库；每单元setup/preverify后停止setup进程，重启任务专用PG，再启动业务进程，重启后不提前检查业务数据；不清空OS缓存。
- HTTP计时到完整响应体接收；JSON解析、oracle、post-response drain与归档位于计时外。固定的现有观察器会有HTTP内开销，因此报告的是带统一观察器的运行时表现，非纯CPU或网络因果估计。
- 预跑实测单元时长决定该app主阶段timeout（4倍并至少120秒），编译上限300秒；每5秒监督本任务进程CPU/内存与PG连接/阻塞。资源上限、完整源码、所有argv/PID/日志时刻均在plan-v1与suite-index.json中。
- 应用户中途查询，两次额外仅读取已关闭单元的归档summary，未改动执行顺序/样本/参数。读取时段、原始SHA和范围在user-requested-*-interim-v1.json，最终18个主值与中途报告逐项复核一致。它们是小量旁路I/O，不能声称捕获期间绝对没有其他活动。

## 监督与限制

5秒监控采样：资源{monitor['resource_samples']}条、DB{monitor['db_samples']}条，观测到被阻塞连接样本{monitor['blocked_connection_samples']}条；连接错误/间断{monitor['db_connection_error_samples']}条保留。监控连接会被任务PG重启断开，随后重连，不与应用业务失败混淆；不能用低频采样证明不存在瞬时锁等待。

所有应用输出/完整物理状态校验通过；所有归档在释放本任务冗余本地副本前验证了完整成员SHA和独立回读，远程原始归档继续保留。十个数据库已停止，30阶段生命周期记录确认所有登记应用子进程退出、无tunnel、无guard/cleanup错误。旧结果和paper repo未覆盖。无算法/业务修改，无本次失败样本。

## 交付与复现

- 图：deep-direct-comparison.png/pdf。
- 主表：comparison.csv/json；全阶段/向量/SQL/Ready/drain：phase-results.csv/json。
- 复核：analysis-v1/manifest.json、final-status.json、monitor-audit.json、interim-crosscheck.json。
- 原始归档本地副本及摘要：analysis-v1；远程完整归档路径与SHA均在manifest，原始SQL/API/计时记录可按成员映射恢复。
- 计划及source-copies：plan-v1；命令、PID、起止时间：plan-v1/native/suite-index.json；日志：native-v1.log、各app日志。
- 脚本：reproduction/visitweave-deep-direct-20261214；统计：reproduction/visitweave-deep-direct-analysis-20261214。

```bash
# 现有实验的精确执行命令；重跑必须先指定新的计划输出目录，不能覆盖本次结果。
python3 -B reproduction/visitweave-deep-direct-20261214/run_suite.py --plan project-notes/measurements/visitweave-deep-direct-20261214/plan-v1/plan.json
# 已下载证据可直接重新统计，不需要新的数据库实验。
python3 -B reproduction/visitweave-deep-direct-analysis-20261214/analyze.py
python3 -B reproduction/visitweave-deep-direct-analysis-20261214/finalize.py
```
'''
(E/'REPORT-zh.md').write_text(text)
def ref(p):return dict(path=str(p.resolve()),sha256=hashlib.sha256(p.read_bytes()).hexdigest())
src=json.loads(Path(plan['source_manifest']['path']).read_text());assert len(src['files'])==5254 and all(ref(Path(r['path']))==r for r in src['files'])
outputs=[E/x for x in ['REPORT-zh.md','comparison.csv','comparison.json','phase-results.csv','phase-results.json','deep-direct-comparison.png','deep-direct-comparison.pdf','analysis-v1/manifest.json','final-status.json','monitor-audit.json','interim-crosscheck.json','user-requested-watershed-interim-v1.json','user-requested-completed-interim-v1.json','plan-v1/plan.json','plan-v1/native/suite-index.json']]
outputs+=list((R/'reproduction/visitweave-deep-direct-analysis-20261214').glob('*.py'))
(E/'final-manifest.json').write_text(json.dumps(dict(passed=True,controller_exit=0,accepted_cells=60,business_HTTP=540,failed_cells=0,retries=0,main_processes_per_mode_app=1,evaluation_workflows_per_process=2,source_files_verified=5254,all_business_entries_one_sqlblock_template=True,outputs=[ref(p) for p in outputs]),indent=2)+'\n')
print(json.dumps(dict(final_passed=True,monitor=monitor)))
